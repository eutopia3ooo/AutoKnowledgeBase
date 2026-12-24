"""Read standard text and OOXML without opening local paths, macros, external URLs or formula engines."""
from __future__ import annotations

import io
import posixpath
import re
import zipfile
from xml.etree import ElementTree as ET

TEXT = {"md": "md", "mdown": "md", "markdown": "md", "txt": "txt", "csv": "csv", "tsv": "tsv"}
OFFICE = {"docx", "pptx", "xlsx"}
MIME = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp", "gif": "image/gif",
    "mp3": "audio/mpeg", "wav": "audio/wav", "ogg": "audio/ogg", "flac": "audio/flac", "m4a": "audio/mp4",
    "mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm"
}
MEDIA = {k: v.split("/")[0] for k, v in MIME.items()}
SUPPORTED = frozenset({"pdf", *MEDIA, *TEXT, *OFFICE})


def media_header(data, kind):
    """Only a signature check. No claims are made about playback or duration."""
    iso = data[4:8] == b"ftyp"
    riff = data.startswith(b"RIFF")
    if len(data) < 12:
        return False
    return {
        "png": data.startswith(b"\x89PNG\r\n\x1a\n") and data[12:16] == b"IHDR",
        "jpg": data.startswith(b"\xff\xd8\xff"),
        "jpeg": data.startswith(b"\xff\xd8\xff"),
        "gif": data.startswith((b"GIF87a", b"GIF89a")),
        "webp": riff and data[8:12] == b"WEBP",
        "wav": riff and data[8:12] == b"WAVE",
        "ogg": data.startswith(b"OggS"),
        "flac": data.startswith(b"fLaC"),
        "mp3": data.startswith(b"ID3") or (data[0] == 255 and data[1] & 0xe0 == 0xe0),
        "m4a": iso,
        "mp4": iso,
        "mov": iso or data[4:8] in (b"moov", b"mdat", b"wide"),
        "webm": data.startswith(b"\x1a\x45\xdf\xa3"),
    }.get(kind, False)


def decode_text(data):
    text = data.decode("utf16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
    if not text.strip():
        raise ValueError("empty_text")
    if "\x00" in text or sum(ord(x) < 32 and not x.isspace() for x in text) > max(1, .001 * len(text)):
        raise ValueError("binary_text")
    return text


def _tag(node):
    return node.tag.rsplit("}", 1)[-1]


def _word_or_slide(tree):
    lines = []
    for p in tree.iter():
        if _tag(p) != "p":
            continue
        parts = []
        for t in p.iter():
            name = _tag(t)
            if name == "t":
                parts.append(t.text or "")
            elif name == "tab":
                parts.append("\t")
            elif name in ("br", "cr"):
                parts.append("\n")
        if parts:
            lines.append("".join(parts))
    return "\n".join(lines)


def _cell_text(node):
    return "".join(t.text or "" for t in node.iter() if _tag(t) == "t")


def _sheet(tree, strings):
    lines = []
    for row in tree.iter():
        if _tag(row) != "row":
            continue
        fields = []
        for cell in row:
            if _tag(cell) != "c":
                continue
            typ = cell.get("t")
            parts = {_tag(t): t for t in cell}
            if typ == "inlineStr":
                value = _cell_text(cell)
            else:
                value = parts["v"].text if "v" in parts else None
                if typ == "s" and value is not None:
                    idx = int(value)
                    if not 0 <= idx < len(strings):
                        raise ValueError("invalid_shared_string")
                    value = strings[idx]
                if "f" in parts:
                    formula = parts["f"].text or ""
                    value = "=" + formula + (" [cached " + value + "]" if value else "")
            if value:
                fields.append((cell.get("r", "") + " " + value).strip())
        if fields:
            lines.append("\t".join(fields))
    return "\n".join(lines)


def _sequence(load, prefix, docname, marker):
    main = load(f"{prefix}/{docname}.xml")
    rels = load(f"{prefix}/_rels/{docname}.xml.rels")
    links = {n.get("Id"): n.get("Target") for n in rels if n.get("TargetMode") != "External"}
    for n in main.iter():
        if _tag(n) != marker:
            continue
        key = next((v for k, v in n.attrib.items() if k.endswith("}id")), None)
        target = links.get(key)
        if not target or ":" in target or "\\" in target:
            raise ValueError("invalid_office_relationship")
        member = posixpath.normpath(posixpath.join(prefix, target)).lstrip("/")
        if not member.startswith(prefix + "/"):
            raise ValueError("invalid_office_relationship")
        yield n.get("name"), load(member)


def office_pages(data, kind):
    """Return logical page text, labels and known limits. The original file remains authoritative."""
    warnings = ["office_text_only"]
    pages, labels = [], []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        entries = z.infolist()
        if len(entries) > 12000 or len(entries) != len(set(z.namelist())):
            raise ValueError("invalid_office_container")
        budget = 128 * 1024**2
        def load(name):
            nonlocal budget
            item = z.getinfo(name)
            budget -= item.file_size
            if budget < 0 or item.file_size > 48 * 1024**2 or item.flag_bits & 1:
                raise ValueError("office_xml_limit_or_encryption")
            xml = z.read(item)
            if re.search(br"<!\s*(?:ENTITY|DOCTYPE)", xml.replace(b"\0", b""), re.I):
                raise ValueError("unsupported_office_xml")
            return ET.fromstring(xml)
        if any("/media/" in entry.filename for entry in entries):
            warnings.append("embedded_media_not_transcribed")
        if kind == "docx":
            pages.append(_word_or_slide(load("word/document.xml")))
            labels.append("正文")
        elif kind == "pptx":
            for i, (_, slide) in enumerate(_sequence(load, "ppt", "presentation", "sldId"), 1):
                pages.append(_word_or_slide(slide))
                labels.append(f"幻灯片 {i}")
        elif kind == "xlsx":
            warnings.append("spreadsheet_raw_values_and_formulas")
            shared = []
            if "xl/sharedStrings.xml" in z.namelist():
                shared = [_cell_text(n) for n in load("xl/sharedStrings.xml") if _tag(n) == "si"]
            for title, sheet in _sequence(load, "xl", "workbook", "sheet"):
                pages.append(_sheet(sheet, shared))
                labels.append(title or str(len(pages)))
        else:
            raise ValueError("unsupported_format")
    if not pages:
        raise ValueError("empty_office_document")
    return pages, labels, warnings
