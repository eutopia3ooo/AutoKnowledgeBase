"""One local, deliberate submission. Uses the same receipts as folder intake."""
from __future__ import annotations

import hashlib
import io
import json
import re
import sqlite3
import zipfile
from pathlib import Path
from urllib.parse import unquote

from inbox import (_DOCUMENTS, _NOTES, _PRE, _IN, _HOME, _ONLY, _parts, _ignore, _only,
                   _sha, _json, _text, _locked_file, _stamp, _write_new)
from intake_lab.preflight.formats import TEXT, OFFICE, MEDIA, media_header, decode_text
from preinput import VERSION, parse

MAX_BYTES = 128 * 1024**2
MAX_NOTE = 2 * 1024**2
# Windows .url files are shell shortcuts. Paste the address, or use a text note.
NOTES = _NOTES - {".url"}
PREINPUT = _DOCUMENTS | NOTES
ATTACHMENTS = _HOME + "/预输入附件"


def options(token):
    return dict(token=token, maxBytes=MAX_BYTES, maxNoteBytes=MAX_NOTE,
                input=sorted(_DOCUMENTS), preinput=sorted(PREINPUT), notes=sorted(NOTES))


def metadata(headers):
    """Reject ambiguous headers and paths before reading the request body."""
    def one(key):
        values = headers.get_all("X-AKB-" + key, [])
        if len(values) != 1 or not values[0]:
            raise ValueError("请重新选择上传方式和文件。")
        return values[0]
    uid, route, flag, raw = (one(k) for k in ("Id", "Route", "Only", "Name"))
    if not re.fullmatch(r"[0-9a-f]{32}", uid) or route not in ("preinput", "input") or flag not in ("0", "1"):
        raise ValueError("上传信息有误，请重新选择文件。")
    try:
        if not raw.isascii() or len(raw) > 1800 or re.search(r"%(?![a-fA-F0-9]{2})", raw):
            raise ValueError
        name = unquote(raw, errors="strict")
        if (len(_parts(name)) != 1 or _ignore(name) or len(name.encode("utf-16-le")) > 300
                or re.search(r"[\x7f-\x9f\u202a-\u202e\u2066-\u2069]", name)):
            raise ValueError
    except ValueError:
        raise ValueError("文件名无效或太长，请改用简短的文件名。") from None
    suffix = Path(name).suffix.casefold()
    if suffix not in (PREINPUT if route == "preinput" else _DOCUMENTS):
        raise ValueError("暂不支持这种文件。链接请粘贴到预输入。")
    if not int(flag) and _only(name):
        raise ValueError("文件名标了仅主库，请勾选「仅主库」或改名。")
    return uid, route, flag == "1", name, suffix


def _validate(data, suffix, note, only):
    if not data or len(data) > (MAX_NOTE if note else MAX_BYTES):
        raise ValueError("文件为空或超过大小限制。")
    kind = suffix[1:]
    if note:
        try:
            text = _text(data)
            if any(ord(c) < 32 and not c.isspace() for c in text):
                raise ValueError
            envelope = parse(text, only)
            _json(envelope).encode("utf-8")
        except (ValueError, RecursionError):
            raise ValueError("请用纯文字写题名、链接或要求。") from None
        if not envelope["ok"]:
            raise ValueError(envelope["issues"][0])
        if "attachments" in envelope["payload"]:
            raise ValueError("请直接选择附件上传，不能在文字里指定附件路径。")
        if not only and envelope["mode"] == "main_only":
            raise ValueError("文字中标了仅主库，请勾选「仅主库」。")
        return
    if kind in TEXT:
        try:
            decode_text(data)
        except ValueError:
            raise ValueError("请上传有正文的 UTF-8 或 UTF-16 文本。") from None
        return
    if kind == "pdf":
        if b"%PDF-" in data[:1024] and b"%%EOF" in data[-8192:]:
            return
    if kind in MEDIA and media_header(data, kind):
        return
    if kind in OFFICE and data.startswith(b"PK\x03\x04"):
        required = {"docx": "word/document.xml", "pptx": "ppt/presentation.xml", "xlsx": "xl/workbook.xml"}
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                names = archive.namelist()
                if (required[kind] in names and 0 < len(names) <= 12000 and len(set(names)) == len(names)
                        and not any(n.casefold().endswith("vbaproject.bin") for n in names)):
                    return
        except (OSError, ValueError, zipfile.BadZipFile):
            pass
    raise ValueError("文件格式不符或内容不完整，请检查原件。")


def _put(inbox, name, data):
    """No replacing files or following links, even during a retry."""
    inbox._path(name.rsplit("/", 1)[0], create=True)
    path = inbox._path(name)
    if not path.exists():
        _write_new(path, data)
    stamp = _stamp(path.lstat())
    with _locked_file(path, stamp) as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != _sha(data):
            raise ValueError("本机已有不同内容，请重新选择文件。")
    return stamp


def _result(hub, item):
    sid = item.get("sid")
    main = item["main_only"]
    if item.get("error") or not sid:
        return dict(ok=True, status="failed", main_only=main, message="原件已保留，检查未通过。请到进度页查看。")
    duplicate = (item.get("result") or "").startswith("duplicate")
    if not duplicate:
        try:
            hub.auto(sid)
        except (ValueError, KeyError, OSError, RuntimeError, sqlite3.Error):
            pass  # Receipt is durable. Report the actual saved state, never promise publication.
    d = hub.w.describe(sid)
    actual = bool((d.get("policy") or {}).get("main_only") or d.get("archive_whole"))
    status = d["status"]
    conflict = bool(d.get("mode_conflict") or (duplicate and main != actual))
    if conflict:
        message = "已有同一份原件，收录方式不同，已保留原记录。请让 AI 助手核对。"
    elif duplicate:
        message = "已有相同文件，未重复收录。"
    elif status == "published":
        message = "已整篇收录，可在资料库阅读。" if actual else "已发布，可在资料库阅读。"
    elif status == "failed":
        message = "原件已保留，检查未通过。请到进度页查看。"
    elif status == "review":
        message = "已收到，草稿待审核。"
    elif (status in ("class_review","proposed") and hub.settings.get("automation")
          and (not actual or hub.settings["autoArchive"])):
        message = "已收到，交给模型整理。"
    else:
        message = "已收到，等待核对。"
    return dict(ok=True, status=status, sid=sid, main_only=actual or (main and not duplicate),
                duplicate=duplicate, conflict=conflict, message=message)


def submit(hub, meta, data):
    uid, route, only, leaf, suffix = meta
    pre = route == "preinput"
    note = pre and suffix in NOTES
    _validate(data, suffix, note, only)
    digest = _sha(data)
    fingerprint = _sha(_json([route, only, leaf, digest]))
    inbox = hub.inbox
    folder = (_PRE if pre else _IN) + ("/" + _ONLY if only else "") + "/网页-" + uid
    # The scanner and other processes share this writer gate. A browser retry must
    # also be safe if a worker already claimed or completed the submitted task.
    with hub.lock, inbox._db() as db:
        hub.settings = hub.read_settings()
        db.execute("""CREATE TABLE IF NOT EXISTS web_deposits(
                   id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, response TEXT)""")
        prior = db.execute("SELECT * FROM web_deposits WHERE id=?", (uid,)).fetchone()
        if prior:
            if prior["fingerprint"] != fingerprint:
                raise ValueError("这次上传的内容已改变，请重新选择文件。")
            if prior["response"]:
                return dict(json.loads(prior["response"]), replay=True)
        else:
            db.execute("INSERT INTO web_deposits(id,fingerprint) VALUES(?,?)", (uid, fingerprint))
        if pre and not note:
            rel = f"{ATTACHMENTS}/{digest}{suffix}"
            _put(inbox, rel, data)
            payload = dict(protocol=VERSION, mode="main_only" if only else "full", access="local_only",
                           request=f"请核对并收录附件《{leaf}》。",
                           attachments=[dict(name=leaf, path=rel, sha256=digest, bytes=len(data))])
            data = (_json(payload) + "\n").encode("utf-8")
            leaf = "附件说明.json"
        path = f"{folder}/{leaf}"
        # A restart after intake but before writing the response may already
        # have archived this exact path. Never create a second task or original.
        journal = db.execute("SELECT * FROM journal WHERE name=? ORDER BY rowid DESC LIMIT 1", (path,)).fetchone() if prior else None
        if journal and journal["digest"] != _sha(data):
            raise ValueError("回执与原件不符，请让 Agent 核对。")
        if journal and not journal["done"]:
            if not inbox._recover(db, inbox._stats(), only_name=path):
                raise RuntimeError("归档中")
        if pre:
            task = None
            if not journal:
                stamp = _put(inbox, path, data)
                task = inbox._new_task(db, path, stamp, data)
            result = dict(ok=True, status="queued" if not journal else "completed", task=task, main_only=only,
                          message="已收到，等待 AI 助手领取。" if not journal else "这份任务已处理。")
        else:
            if journal:
                result = _result(hub, inbox._summary(json.loads(journal["entry"])))
            else:
                _put(inbox, path, data)
                stats = inbox._stats()
                inbox._ingest(db, stats, [path], {}, expected=digest)
                if not stats["files"]:
                    # The original is still in the input directory. It may be
                    # retried by the browser (same id) or the usual watcher.
                    raise RuntimeError("收件尚未完成")
                result = _result(hub, stats["files"][0])
        db.execute("UPDATE web_deposits SET response=? WHERE id=?", (_json(result), uid))
        if not pre:
            # Only the now-empty, per-request staging directory can be removed.
            try:
                inbox._path(path).parent.rmdir()
            except (OSError, ValueError):
                pass
        return result
