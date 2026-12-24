"""Locate displayed illustrations, tabular material and isolated formulae.

All boxes use unrotated MuPDF page coordinates. The original document stays
unchanged. Conservative proposals leave ambiguous prose in the text stream.
"""
from __future__ import annotations

from math import isfinite
from statistics import median
import re


_LABEL = re.compile(
    r"^\s*(?P<kind>(?i:fig(?:ure)?\.?|table|图|表))\s*"
    r"(?:(?:[A-Z]-?)?\d+(?:[.-]\d+)*|[IVX]{1,6})"
    r"(?=\s*[:：.]|\s+[A-Z0-9\u3400-\u9fff(（]|\s*$|[\u3400-\u9fff])")
_NOTE = re.compile(r"^\s*(?:图注|表注|图例|[Nn]otes?\s*[:.])")
_TAG = re.compile(r"^\s*[(（]\s*[A-Za-z]?\d+(?:[.-]\d+)*[a-z]?\s*[)）]\s*$")
_REL = re.compile(r"[=≠≡≈≤≥∑∏∫∂∇√∝⇒⇔]")
_WORDS = re.compile(r"[A-Za-z]{3,}")
_HAN = re.compile(r"[\u3400-\u9fff]")


def _box(v):
    return len(v) == 4 and all(isfinite(x) for x in v) and v[0] <= v[2] and v[1] <= v[3]


def _w(r):
    return r[2] - r[0]


def _h(r):
    return r[3] - r[1]


def _area(r):
    return max(0, _w(r)) * max(0, _h(r))


def _cut(a, b):
    return max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])


def _union(boxes):
    a, b, c, d = zip(*boxes)
    return min(a), min(b), max(c), max(d)


def _pad(r, n):
    return r[0]-n, r[1]-n, r[2]+n, r[3]+n


def _inside(a, b):
    return b[0] <= (a[0]+a[2])/2 <= b[2] and b[1] <= (a[1]+a[3])/2 <= b[3]


def _label(text):
    m = _LABEL.match(text)
    if m:
        return "table" if m["kind"].lower() in ("table","表") else "figure"
    return None


def _prose(text):
    return len(_WORDS.findall(text)) >= 5 or len(_HAN.findall(text)) >= 15


def _paths(pg, bounds):
    """Keep outer form/clip boxes. Clip plot bars that extend beyond their axes."""
    try:
        raw = pg.get_cdrawings(extended=True)
    except (TypeError, AttributeError):
        raw = pg.get_drawings()
    clips, marks, stack = set(), [], []
    for obj in raw:
        depth = obj.get("level", 0)
        while stack and stack[-1][0] >= depth:
            stack.pop()
        r = obj.get("scissor") if obj.get("type") == "clip" else obj.get("rect")
        if r is None or not _box(r):
            continue
        r = _cut(r, stack[-1][1] if stack else bounds)
        if obj.get("type") in ("clip", "group"):
            stack.append((depth, r))
            if _w(r) >= _w(bounds)*.095 and _h(r) >= _h(bounds)*.04 and _area(r) < .88*_area(bounds):
                clips.add(r)
        elif _box(r) and max(_w(r), _h(r)) > 2 and _area(r) < .88*_area(bounds):
            marks.append(r)
    return clips, marks


def _captions(lines, r, unit):
    matches = []
    for b, text in lines:
        if _w(_cut(b, r)) <= 0:
            continue
        gap = max(b[1]-r[3], r[1]-b[3])
        if -unit*.35 <= gap < unit*8:
            kind = _label(text)
            if kind:
                # Figures usually have a caption underneath. Table captions may
                # also be above a multi-line explanation that precedes the grid.
                penalty = 0 if kind == "table" or b[1] >= r[3]-1 else .5*unit
                matches.append((gap+penalty, kind, b))
    return min(matches) if matches else None


def _aligned_tables(lines, labels, width, unit):
    """Unruled grids need a nearby table caption and at least three repeated cell rows."""
    if not any(_label(text)=="table" for _,text in labels):
        return
    rows = []
    for b,s in sorted(lines, key=lambda r:r[0][1]+r[0][3]):
        if _label(s) or _w(b)>.44*width or _h(b)>unit*2 or _prose(s):
            continue
        y = (b[1]+b[3])/2
        if not rows or y-rows[-1][0]>.32*unit:
            rows.append((y,[]))
        rows[-1][1].append(b)
    groups = []
    for y,cells in rows:
        columns = []
        for b in sorted(cells):
            if columns and b[0]-columns[-1][2]<.7*unit:
                columns[-1] = _union((columns[-1],b))
            else:
                columns.append(b)
        if len(columns)<3 or columns[-1][2]-columns[0][0]<width*.18:
            continue
        lefts = [b[0] for b in columns]
        if (not groups or y-groups[-1][-1][0] > unit*2.6 or
                sum(any(abs(x-u)<unit for u in groups[-1][-1][2]) for x in lefts)<2):
            groups.append([])
        groups[-1].append((y,_union(columns),lefts))
    for group in groups:
        if len(group)>=3:
            b = _union([r[1] for r in group])
            cap = _captions(labels,b,unit)
            if cap and cap[1]=="table":
                yield b


def _graphic_regions(pg, lines, bounds, unit):
    w, h = _w(bounds), _h(bounds)
    labels = [(b,s) for b,s in lines if _label(s) or _NOTE.match(s)]
    prose = [b for b,s in lines if _prose(s) and _w(b) > .31*w]
    clips, marks = _paths(pg, bounds)
    images = []
    for item in pg.get_image_info():
        b = item["bbox"]
        if not _box(b):
            continue
        b = _cut(b,bounds)
        if _w(b) > w*.034 and _h(b) > h*.018 and _area(b) < _area(bounds)*.88:
            images.append(b)
    regions = []

    def obstructs(r, ruled=False):
        # A table may have an entire paragraph inside a wide right-hand column.
        # In that case only prose spanning the full rule separates two tables.
        return (any(_inside(b,r) for b,_ in labels) or
                sum(_inside(b,r) for b in prose if not ruled or _w(b)>.87*_w(r)) >= 3)

    def covered(r):
        return any(_inside(r, _pad(b,1)) for b,_ in regions)

    def add(r, default="figure", extend=False):
        if (_w(r) < .085*w or _h(r) < .027*h or _area(r) > .88*w*h or
                obstructs(r, default=="table") or any(_area(_cut(r,b)) > .58*min(_area(r),_area(b)) for b,_ in regions)):
            return
        m = _captions(labels,r,unit)
        kind = m[1] if m else default
        # Subpanel labels often sit below the raster (a, b, ...). Restrict to
        # that column, stop before the full caption, and do not annex prose.
        if extend and m and m[2][1] > r[3] and kind == "figure":
            for b,s in sorted(lines,key=lambda x:x[0][1]):
                if (r[3]-unit <= b[1] <= r[3]+unit*1.45 and b[3] < m[2][1] and
                        b[0] >= r[0]-2 and b[2] <= r[2]+2 and not _prose(s) and not _label(s)):
                    r = _union((r,b))
        regions.append((r,kind))

    # Form boundaries preserve axes, labels and margins of vector artwork.
    # Prefer one outer rectangle over separate subplots or repeated clip masks.
    for b in sorted(clips,key=_area,reverse=True):
        if covered(b) or obstructs(b):
            continue
        count = sum(_inside(r,b) for r in marks)
        raster = any(_inside(r,b) and _area(r) >= .08*_area(b) for r in images)
        if (count >= 5 or raster) and (_captions(labels,b,unit) or count >= 10 or raster):
            add(b)

    # Ruled tables may only have the top, header and bottom lines, with a large
    # whitespace-separated body. Avoid mistaking chart grid lines for tables.
    rules = sorted((r for r in marks if _h(r)<1.8 and _w(r)>.185*w and not covered(r)),
                   key=lambda b:b[1])
    families = {}
    for b in rules:
        families.setdefault((round(b[0]/3),round(b[2]/3)),[]).append(b)
    for family in families.values():
        groups = []
        for b in family:
            if not groups or obstructs(_union((groups[-1][-1],b)), ruled=True):
                groups.append([])
            groups[-1].append(b)
        for group in groups:
            if len(group)<3:
                continue
            b = _union(group)
            cap = _captions(labels,b,unit)
            if cap and cap[1] == 'figure':
                continue
            cells = [r for r,s in lines if _inside(r,b) and _w(r)<.42*_w(b)]
            if cap or len(cells) >= 8:
                add(b,"table")

    # Mixed panels and ungrouped drawings. Thin short strokes are typically
    # underlines or fraction bars. Never bridge a caption or dense paragraph.
    pieces = [(r,False) for r in marks
              if (_h(r)>2 or _w(r)>.18*w) and not covered(r) and
              not (_area(r)>.12*w*h and obstructs(r))]
    pieces.extend((r,True) for r in images if not covered(r))
    bands = []
    for b,is_image in sorted(pieces,key=lambda x:x[0][1]):
        if (not bands or b[1] > bands[-1][0][3]+unit*3.8 or
                (b[1]>bands[-1][0][3] and obstructs(_union((bands[-1][0],b))))):
            bands.append([b,0,False])
        band = bands[-1]
        band[0] = _union((band[0],b))
        band[1] += 1
        band[2] |= is_image
    for b,n,raster in bands:
        if not raster and (b[3]<.11*h or b[1]>.91*h) and _h(b)<unit*5:
            continue
        if (raster and _h(b) > .033*h or n >= 4 or (n >= 2 and _captions(labels,b,unit))):
            add(b,extend=True)
    for b in _aligned_tables(lines,labels,w,unit):
        if not covered(b):
            add(b,"table")
    return regions


def _equations(lines, regions, bounds, unit):
    """Keep display mathematics intact, including baselines, indices and equation tags."""
    w, h = _w(bounds), _h(bounds)
    ordinary, candidates = [], []
    for b,s in lines:
        if (b[3]<.05*h or b[1]>.925*h or
                any(_inside(b,_pad(r,1)) for r,_ in regions)):
            continue
        if (_label(s) or _NOTE.match(s) or "://" in s or _prose(s) or
                (s.endswith((":","：")) and _WORDS.search(s)) or
                (len(_WORDS.findall(s))>=3 and not _REL.search(s)) or len(_HAN.findall(s))>=6):
            ordinary.append(b)
        else:
            candidates.append((b,s))
    if not any(_REL.search(s) or _TAG.fullmatch(s) for b,s in candidates):
        return []
    groups = []
    for b,s in sorted(candidates,key=lambda x:x[0][1]):
        if any(p[1] <= (b[1]+b[3])/2 <= p[3] for p in ordinary):
            continue
        if not groups or b[1] > groups[-1][0][3] + unit*.54:
            groups.append([b,[]])
        groups[-1][0] = _union((groups[-1][0],b))
        groups[-1][1].append((b,s))
    result = []
    for box, rows in groups:
        if _h(box)>.26*h or _w(box)<.07*w:
            continue
        tags = [b for b,s in rows if _TAG.fullmatch(s) and b[0]>.68*w]
        body = [(b,s) for b,s in rows if b not in tags]
        if not body:
            continue
        core = _union([b for b,s in body])
        formula = ' '.join(s for b,s in body)
        if not tags and (not _REL.search(formula) or len(_WORDS.findall(formula))>=4 or
                         core[0]<.115*w or core[2]>.885*w or
                         abs((core[0]+core[2])/2 - w/2) > .14*w):
            continue
        if not tags and not any(_REL.search(s) and not re.fullmatch(r"[a-zA-Z]=\d+",s) for _,s in body):
            continue
        if tags and not (_REL.search(formula) or any(z in formula for z in '[]{}∫π∑√∈−')):
            continue
        if any(_area(_cut(box,p))>.22*_area(p) for p in ordinary):
            continue
        result.append((box,"equation"))
    return result


def detect(pg, lines):
    """Return only layout regions. No publication changes and no file or network calls."""
    bounds = (0.,0.,float(pg.cropbox.width),float(pg.cropbox.height))
    rows = []
    for row in lines:
        b, s = row.get("box"), (row.get("text") or "").strip()
        if not s or b is None or not _box(b):
            continue
        b = _cut(b, bounds)
        if _area(b)>0:
            rows.append((b,s))
    sizes = [_h(b) for b,s in rows if 5 < _h(b) < 23 and len(s)>=20]
    unit = max(9,min(13,median(sizes))) if sizes else 10.
    regions = _graphic_regions(pg, rows, bounds, unit)
    regions += _equations(rows,regions,bounds,unit)
    return [dict(kind=k,box=[round(v,3) for v in _cut(_pad(b,1.35),bounds)])
            for b,k in sorted(regions,key=lambda r:(r[0][1],r[0][0]))]
