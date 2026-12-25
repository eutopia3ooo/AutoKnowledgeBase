"""PDF pixels and text coordinates. Only the disposable geometry cache is writable.

Boxes use normalized, displayed (rotated and cropped) page coordinates, top-left origin.
Text uses the active page's Python Unicode offsets, with an exclusive end.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
from hashlib import sha256
from math import isfinite
from pathlib import Path
from struct import Struct
from tempfile import NamedTemporaryFile
import os
import stat
import zlib

from intake_lab.preflight import _PDF_LOCK
from intake_lab.workbench import make_ref, parse, stamp_id


_MAX_PIXELS = 20_000_000
_MAX_SIDE = 10_000
_MAX_CHARS = 90_000
_MAX_RUNS = 2500
_FULL = (0., 0., 1., 1.)


def _number(x):
    return type(x) in (int, float) and -10**8 <= x <= 10**8 and isfinite(x)


def _box(values):
    if values is None:
        return _FULL
    if (not isinstance(values, (list, tuple)) or len(values) != 4
            or not all(_number(v) and 0 <= v <= 1 for v in values)
            or values[0] >= values[2] or values[1] >= values[3]):
        raise ValueError("选区请用页面左上角至右下角的四个 0 到 1 之间的坐标。")
    return tuple(float(x) for x in values)


def _region(sid, page, rect):
    coords = ",".join(format(v, ".12g") for v in rect)
    return f"paper-region://{sid}?page={page}&box={coords}"


def _record(viewer, sid, page, *, text=False):
    if not viewer.dbfile.is_file():
        raise ValueError("没有已发布的 PDF。")
    with closing(viewer.db()) as db:
        db.execute("begin")
        row = db.execute("""select p.identity, p.size, u.id, a.channel, a.revision
                          from papers p join publications u using(sid)
                          join active_pages a using(sid)
                          where p.sid=? and p.status='published' and u.visible=1 and a.n=?""",
                         (sid, page)).fetchone()
        if not row or parse(row["identity"]).get("format") != "pdf":
            raise ValueError("需要已发布的 PDF 原件及有效页码。")
        body = viewer._read_page(db, sid, page, row["channel"], row["revision"]) if text else None
        return (row["id"], row["channel"], row["revision"], row["size"]), body


def _cache_enabled(lib):
    engine = getattr(lib, "engine", None)
    return engine is None or getattr(engine, "pdf_cache", False) is True


@contextmanager
def _source(lib, sid, page, *, text=False, coordinates=False):
    stamp_id(sid)
    if type(page) != int or not 1 <= page <= 2_147_483_647:
        raise ValueError("PDF 页码从 1 开始。")
    viewer = lib.viewer
    # Use the same lock as ingestion. Leave the optional reader unloaded on machines without PDFs.
    with _PDF_LOCK:
        before, body = _record(viewer, sid, page, text=text)
        try:
            import pymupdf as pdf
        except ImportError as exc:
            raise ValueError("此功能需要安装 PyMuPDF。") from exc
        path = viewer.objects / sid[:2] / sid
        if (path.is_symlink() or not path.resolve().is_relative_to(viewer.objects.resolve())
                or not path.is_file() or path.stat().st_size != before[3]):
            raise ValueError("原件缺失或大小发生变化。")
        # Stream the provenance check and let MuPDF read only the original it needs.
        from intake_lab.workbench import hash_file
        if hash_file(path) != sid:
            raise ValueError("原件校验失败。")
        original = path.stat()
        try:
            with pdf.open(filename=str(path), filetype="pdf") as doc:
                if not doc.is_pdf or doc.needs_pass or page > len(doc):
                    raise ValueError("原件格式不符、已加密或页码无效。")
                pdf_page = doc[page - 1]
                rect = pdf_page.rect
                if not all(_number(x) and 0 < x <= 1_000_000 for x in (rect.width, rect.height)):
                    raise ValueError("页面尺寸无效或过大。")
                source = pdf, pdf_page, before[1], before[2], body
                if coordinates:
                    cache = (_PageCache(viewer.home, sid, page, before, pdf, pdf_page)
                             if _cache_enabled(lib) else None)
                    yield (*source, cache)
                else:
                    yield source
        except (RuntimeError, OverflowError, MemoryError) as exc:
            raise ValueError("无法读取此 PDF 页面，请检查原件或减小选区。") from exc
        after = path.stat()
        if ((original.st_ino, original.st_mtime_ns, original.st_size) != (after.st_ino, after.st_mtime_ns, after.st_size)
                or _record(viewer, sid, page)[0] != before):
            raise ValueError("本次读取期间原件或发布版本发生变化。")
        # Commit geometry only after the publication and original have been rechecked.
        if coordinates and cache is not None and cache.pending and _cache_enabled(lib):
            cache.store()


def render(lib, sid, page, box=None, scale=1.8):
    """Render the original at the requested resolution, clipping before rasterization."""
    rect = _box(box)
    if not _number(scale) or not .05 <= scale <= 24:
        raise ValueError("PDF 渲染倍率须在 0.05 至 24 之间。")
    with _source(lib, sid, page) as (pdf, pg, *_):
        displayed = pg.rect
        matrix = pdf.Matrix(scale, scale)
        clip = pdf.Rect(*(value * (displayed.width if i % 2 == 0 else displayed.height)
                          for i, value in enumerate(rect)))
        target = (clip * matrix).irect
        if (target.is_empty or target.is_infinite or max(target.width, target.height) > _MAX_SIDE
                or target.width * target.height > _MAX_PIXELS):
            raise ValueError("选区过小或渲染超出 2000 万像素或单边 10000 像素，请调整倍率或选区。")
        pix = pg.get_pixmap(matrix=matrix, clip=clip, colorspace=pdf.csRGB, alpha=False)
        return pix.tobytes("png")


class _Uncertain(Exception):
    pass


def _union(rects):
    return [min(r[0] for r in rects), min(r[1] for r in rects),
            max(r[2] for r in rects), max(r[3] for r in rects)]


# One record per glyph, without the text itself. Doubles preserve the exact normalized
# coordinates, including the boundaries used by reverse rectangle lookups.
_GLYPH = Struct("<III4d")  # line, start, end, x0, y0, x1, y1
_CACHE_DIR = "pdf-coordinates-v1"
_SLOTS = 512
_SLOT_BYTES = 128 * 1024


class _PageCache:
    """Direct-mapped, 64 MiB maximum. A slot collision is just a cache miss."""
    def __init__(self, home, sid, page, snapshot, pdf, pg):
        # snapshot contains the publication, channel, text revision and original size.
        source = (_CACHE_DIR, sid, page, snapshot, pdf.VersionBind, pdf.VersionFitz,
                  tuple(pg.rect), tuple(pg.cropbox), pg.rotation)
        self.key = sha256(repr(source).encode()).digest()
        slot = int.from_bytes(self.key[:4], "little") % _SLOTS
        self.path = home / _CACHE_DIR / f"page-{slot:03}.bin"
        self.pending = None

    def _safe(self):
        # The viewer supplies a resolved workspace. Reject both symlinks and
        # Windows reparse points (including junctions) below it.
        def linked(info):
            return getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        try:
            folder = self.path.parent.lstat()
            if not stat.S_ISDIR(folder.st_mode) or linked(folder):
                return False
            info = self.path.lstat()
        except FileNotFoundError:
            return True
        return stat.S_ISREG(info.st_mode) and not linked(info) and info.st_nlink == 1

    def load(self, chars):
        try:
            if not self._safe():
                return None
            with self.path.open("rb") as f:
                data = f.read(_SLOT_BYTES + 1)
            if (len(data) > _SLOT_BYTES or data[:32] != self.key
                    or data[32:64] != sha256(self.key + data[64:]).digest()):
                return None
            decoder = zlib.decompressobj()
            raw = decoder.decompress(data[64:], chars * _GLYPH.size + 1)
            if decoder.eof and not decoder.unused_data and raw and len(raw) % _GLYPH.size == 0:
                return raw
        except (OSError, RuntimeError, zlib.error):
            pass  # A cache failure must never prevent reading the original.
        return None

    def store(self):
        try:
            data = zlib.compress(self.pending, 3)
            if len(data) + 64 > _SLOT_BYTES or not self._safe() or self.path.parent.resolve() != self.path.parent:
                return
            self.path.parent.mkdir(mode=0o700, exist_ok=True)
            temp = None
            try:
                with NamedTemporaryFile(dir=self.path.parent, delete=False) as f:
                    temp = Path(f.name)
                    f.write(self.key + sha256(self.key + data).digest() + data)
                if self._safe() and self.path.parent.resolve() == self.path.parent:
                    os.replace(temp, self.path)
                    temp = None
            finally:
                if temp is not None:
                    temp.unlink(missing_ok=True)
        except (OSError, RuntimeError, zlib.error):
            pass


def _glyphs(pdf, pg, body):
    """Reconcile the *whole* unsorted native stream before trusting any glyph locations."""
    flags = pdf.TEXTFLAGS_TEXT & ~pdf.TEXT_PRESERVE_IMAGES
    page_text = pg.get_textpage(flags=flags)
    if page_text.extractText(sort=False) != body:
        raise _Uncertain("原生文字与存档文字层不一致，无法精确标注。")
    data = page_text.extractRAWDICT(sort=False)
    bounds = pg.rect
    turn = pg.rotation_matrix
    width, height = bounds.width, bounds.height
    identity = tuple(turn) == (1, 0, 0, 1, 0, 0) and bounds.x0 == bounds.y0 == 0
    pos = line_no = 0
    raw = bytearray()
    for block in data["blocks"]:
        for line in block.get("lines", ()):
            line_no += 1
            for span in line["spans"]:
                for ch in span["chars"]:
                    c = ch["c"]
                    if not c or not body.startswith(c, pos):
                        raise _Uncertain("原文字形与字符顺序不能逐一核对，请查看原页。")
                    a, b = pos, pos + len(c)
                    pos = b
                    # Native coordinates start at the unrotated crop box, not the media box.
                    x0, y0, x1, y1 = ch["bbox"]
                    if not identity:
                        x0, y0, x1, y1 = pdf.Rect(ch["bbox"]) * turn
                    if not (all(map(isfinite, (x0, y0, x1, y1)))
                            and max(0., x0) < min(width, x1) and max(0., y0) < min(height, y1)):
                        point = (0., 0., 0., 0.)
                    else:
                        point = (max(0., x0)/width, max(0., y0)/height,
                                 min(width, x1)/width, min(height, y1)/height)
                    raw.extend(_GLYPH.pack(line_no, a, b, *point))
            if pos < len(body) and body[pos] == "\r":
                pos += 1
            if pos < len(body) and body[pos] == "\n":
                pos += 1
    if pos != len(body):
        raise _Uncertain("无法完整复原本页字符顺序，请在原页查看。")
    return raw


def _positions(pdf, pg, body, interval, region, cache):
    if len(body) > _MAX_CHARS:
        raise _Uncertain("本页文字过密，保留原页图像和原始文字，未生成字符坐标。")
    raw = cache.load(len(body)) if cache is not None else None
    if raw is None:
        raw = _glyphs(pdf, pg, body)
        if cache is not None:
            cache.pending = raw
    runs = []
    boxes = []
    first = last = line_no = None

    def flush():
        if boxes:
            if len(runs) >= _MAX_RUNS:
                raise _Uncertain("页面内片段过多，请缩小选区。")
            runs.append((first, last, _union(boxes)))
            boxes.clear()

    for line, a, b, x0, y0, x1, y1 in _GLYPH.iter_unpack(raw):
        if interval:
            if b <= interval[0]:
                continue
            if a >= interval[1]:
                break
            if a < interval[0] or b > interval[1]:
                raise _Uncertain("选区切开了一个合并字形，无法确定完整范围。")
        if line != line_no:
            flush()
            line_no = line
        if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
            if interval and not body[a:b].isspace():
                raise _Uncertain("原文含无法映射的字形，仅保留文字引用。")
            flush()
            continue
        if region and not (region[0] <= (x0+x1)/2 < region[2] and region[1] <= (y0+y1)/2 < region[3]):
            flush()
            continue
        if not boxes:
            first = a
        last = b
        boxes.append((x0, y0, x1, y1))
    flush()
    return [r for r in runs if body[r[0]:r[1]].strip()]


def locate(lib, sid, page, start=None, end=None, box=None):
    """Link an exact page interval to its highlights, or a rectangle to selected text runs."""
    region = _box(box) if box is not None else None
    interval = None
    if start is not None or end is not None:
        if region or type(start) != int or type(end) != int or not 0 <= start < end:
            raise ValueError("使用一个字符区间或一个图像选区。字符起点从 0 开始，终点不包含在内。")
        interval = start, end
    with _source(lib, sid, page, text=True, coordinates=True) as (pdf, pg, channel, revision, body, cache):
        if interval and end > len(body):
            raise ValueError("文字区间超出本页。")
        def ref(a=None, b=None):
            return make_ref(sid, page, channel, revision, a, b)
        out = dict(page=page, width=pg.rect.width, height=pg.rect.height, boxes=[], text="",
                   reference=ref(), matched=False, notice="", visual_reference=_region(sid, page, region or _FULL),
                   ranges=[], rotation=pg.rotation, channel=channel, characters=len(body))
        if interval:
            out.update(text=body[start:end], reference=ref(start, end))
        if channel != "native" or not body.strip():
            out["notice"] = "本页没有可靠的原生字形坐标。可截取原图，转写内容仅供对照。"
            return out
        if not interval and not region:
            return out
        try:
            runs = _positions(pdf, pg, body, interval, region, cache)
        except _Uncertain as exc:
            out["notice"] = str(exc)
            return out
        if not runs:
            out["notice"] = "选区内没有可定位的原生文字，仍可查看和导出图像。"
            return out
        out.update(matched=True, boxes=[r[2] for r in runs])
        if interval:
            out.update(visual_reference=_region(sid, page, _union(out["boxes"])),
                       ranges=[dict(start=start, end=end, reference=ref(start, end))])
            return out
        # If unselected words lie between two hits, a single text interval would misquote them.
        spans = []
        for a, b, _ in runs:
            if spans and not body[spans[-1][1]:a].strip():
                spans[-1][1] = b
            else:
                spans.append([a, b])
        out["ranges"] = [dict(start=a, end=b, reference=ref(a, b)) for a, b in spans]
        out["text"] = "\n".join(body[a:b] for a, b in spans)
        if len(spans) == 1:
            out["reference"] = out["ranges"][0]["reference"]
        else:
            out["notice"] = "框内文字来自多个不连续片段，按原件顺序分行。整框引用指向原页，片段可分别回读。"
        return out
