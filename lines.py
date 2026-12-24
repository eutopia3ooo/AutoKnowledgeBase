"""Map unrotated MuPDF layout lines to the exact Unicode offsets of the active native page."""
from __future__ import annotations

import math
import re
from collections import Counter

from intake_lab.preflight import _PDF_LOCK


_BOLD = re.compile(r"bold|black|heavy|demi", re.IGNORECASE)


def _style(spans):
    weights = Counter()
    for s in spans:
        size = float(s.get("size", 0))
        if not math.isfinite(size) or size <= 0:
            continue
        bold = bool((s.get("flags", 0) & 16) or _BOLD.search(s.get("font") or ""))
        # Count visible glyphs, so a superscript or a small marker cannot label an entire line.
        weight = sum(not ch.isspace() for ch in s["text"])
        weights[(size, bold)] += weight
    return weights.most_common(1)[0][0] if weights else (0., False)


def extract(pg, body):
    """Use the PDF's native block order. Return nothing if the streams cannot be reconciled.

    Some MuPDF versions join lines in plain text but keep separate layout boxes.
    Only CR/LF separators may differ. In particular literal hyphens, whitespace,
    glyph substitutions and repeated text must match their exact positions.
    """
    if not isinstance(body, str):
        raise TypeError("需要本页的原生文字。")
    if not body:
        return []
    with _PDF_LOCK:
        # Keep image blocks while numbering, so the block is the original dict index.
        layout = pg.get_text("dict", sort=False)
    rows = []
    pos = 0
    for index, block in enumerate(layout["blocks"]):
        if block.get("type", 0) != 0:
            continue
        for line in block.get("lines", ()):
            spans = line["spans"]
            text = "".join(s["text"] for s in spans).replace("\r", "").replace("\n", "")
            if not text:
                continue
            while pos < len(body) and body[pos] in "\r\n":
                pos += 1
            start = pos
            if body.startswith(text, pos):
                pos += len(text)
            else:
                # Reconcile line separators without searching ahead for a later, repeated phrase.
                for ch in text:
                    while pos < len(body) and body[pos] in "\r\n":
                        pos += 1
                    if pos == len(body) or body[pos] != ch:
                        return []
                    pos += 1
            box = list(line["bbox"])
            if (len(box) != 4 or not all(math.isfinite(x) for x in box)
                    or box[0] >= box[2] or box[1] >= box[3]):
                return []
            size, bold = _style(spans)
            rows.append(dict(text=body[start:pos], start=start, end=pos, box=box, size=size,
                             bold=bold, block=index))
    if body[pos:].strip("\r\n"):
        return []
    return rows
