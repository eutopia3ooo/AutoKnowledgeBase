"""Replay a published PDF region or exact text citation. File export is explicit and exclusive."""
from __future__ import annotations

from hashlib import sha256
from math import sqrt
from pathlib import Path
import os
import re
import struct

import pdfview
from intake_lab.workbench import make_ref, stamp_id


_ADDRESS = re.compile(r"(paper-region://|paper://evidence/)([a-f0-9]{64})\?([A-Za-z0-9_.,%=&-]+)")
_COORD = re.compile(r"(?:0|1|[01]?\.[0-9]+)(?:[eE]-[0-9]{1,2})?|[2-9](?:\.[0-9]+)?[eE]-[0-9]{1,2}")


def _parse(reference):
    if not isinstance(reference, str) or len(reference) > 1700 or not (m := _ADDRESS.fullmatch(reference)):
        raise ValueError("请提供完整的 paper-region 或 paper 原页引用。")
    scheme, sid, query = m.groups()
    fields = {}
    for part in query.split("&"):
        k, sep, value = part.partition("=")
        if not sep or not value or k in fields or "=" in value:
            raise ValueError("引用参数为空、重复或格式错误。")
        fields[k] = value
    if not re.fullmatch("[1-9][0-9]{0,9}", fields.get("page", "")):
        raise ValueError("引用中的页码应为正整数。")
    page = int(fields["page"])
    if scheme == "paper-region://":
        if set(fields) != {"page", "box"}:
            raise ValueError("区域引用只能包含页码和四个区域坐标。")
        values = re.sub(r"%2[Cc]", ",", fields["box"]).split(",")
        if len(values) != 4 or not all(len(v) <= 40 and _COORD.fullmatch(v) for v in values):
            raise ValueError("区域坐标格式无效。")
        return sid, page, pdfview._box([float(v) for v in values]), None, None, None
    required = {"page", "channel", "revision"}
    if set(fields) not in (required, required | {"start", "end"}) or fields["channel"] not in ("native", "checked"):
        raise ValueError("文字引用需带有效通道、版本和可选的完整区间。")
    revision = stamp_id(fields["revision"])
    start = end = None
    if "start" in fields:
        if not all(re.fullmatch("0|[1-9][0-9]{0,11}", fields[k]) for k in ("start", "end")):
            raise ValueError("文字起点和终点应为非负整数。")
        start, end = int(fields["start"]), int(fields["end"])
        if start >= end:
            raise ValueError("文字终点应大于起点。")
    return sid, page, None, start, end, (fields["channel"], revision)


def _scale(info, rect):
    w = (rect[2] - rect[0]) * info["width"]
    h = (rect[3] - rect[1]) * info["height"]
    # Outward pixel rounding may add two pixels along each dimension.
    side = pdfview._MAX_SIDE - 2
    pixels = pdfview._MAX_PIXELS - 4 * pdfview._MAX_SIDE - 4
    return min(3., side / max(w, h), sqrt(pixels / (w * h)))


def run(lib, reference, output=None):
    sid, page, region, start, end, expected = _parse(reference)
    snapshot = pdfview._record(lib.viewer, sid, page)[0]
    publication, channel, revision, _ = snapshot
    if expected is not None and expected != (channel, revision):
        raise ValueError("引用与当前已发布的文字版本或通道不符。")
    page_ref = make_ref(sid, page, channel, revision)
    body = lib.viewer.read(page_ref)["text"]
    if end is not None and end > len(body):
        raise ValueError("文字区间超出本页。")
    info = pdfview.locate(lib, sid, page, start=start, end=end, box=region)
    if region is None:
        current = make_ref(sid, page, channel, revision, start, end)
        if info["reference"] != current:
            raise ValueError("原页位置已经改变。")
        checked = lib.viewer.read(reference)["text"]
        if checked != body[start:end] or (start is not None and checked != info["text"]):
            raise ValueError("引用文本与已发布原页不一致。")
        info["text"] = checked
        if start is not None and not info["matched"]:
            info["notice"] += " 没有可靠的局部坐标，图像对应完整原页。"
    else:
        pieces = []
        for span in info["ranges"]:
            a, b = span["start"], span["end"]
            if not 0 <= a < b <= len(body) or span["reference"] != make_ref(sid, page, channel, revision, a, b):
                raise ValueError("框内文字定位与当前版本不符。")
            pieces.append(body[a:b])
        if info["text"] != "\n".join(pieces):
            raise ValueError("框内文字不能从当前原页逐段复原。")
    box = region or (pdfview._union(info["boxes"]) if info["boxes"] else pdfview._FULL)
    info.update(ok=True, sid=sid, source_id=sid, publication=publication, input_reference=reference,
                page_reference=page_ref, revision=revision, box=list(box),
                image_scope="page" if tuple(box) == pdfview._FULL else "region")
    target = None
    if output is not None:
        target = Path(output).absolute()
        if target.suffix.lower() != ".png" or ":" in target.name or not target.parent.is_dir():
            raise ValueError("请指定已有目录中的新 PNG 文件。")
        if os.path.lexists(target):
            raise FileExistsError("目标已存在，请换一个文件名。")
        if target.parent.resolve().is_relative_to(lib.viewer.objects.resolve()):
            raise ValueError("请将图片保存到原件存储区之外。")
        scale = _scale(info, box)
        data = pdfview.render(lib, sid, page, box=box, scale=scale)
    if pdfview._record(lib.viewer, sid, page)[0] != snapshot:
        raise ValueError("读取时发布版本发生变化，已取消重放。")
    if target is not None:
        with target.open("xb") as f:
            f.write(data)
        width, height = struct.unpack(">II", data[16:24])
        info.update(output=str(target), scale=scale, pixel_width=width, pixel_height=height,
                    png_bytes=len(data), png_sha256=sha256(data).hexdigest())
    return info
