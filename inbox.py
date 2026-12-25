"""Local drop folders and leased, data-only instructions. No command or network dispatch."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import secrets
import sqlite3
import stat
import time
import uuid
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone

from intake_lab.preflight.formats import SUPPORTED
from preinput import parse as parse_preinput

_SCHEMA = """
CREATE TABLE IF NOT EXISTS observations (
  name TEXT PRIMARY KEY, stamp TEXT NOT NULL, observed REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, stamp TEXT NOT NULL, digest TEXT NOT NULL,
  preview TEXT NOT NULL, main_only INTEGER NOT NULL, actor TEXT, token TEXT UNIQUE,
  expires REAL, folder TEXT, reason TEXT, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS deliveries (
  name TEXT PRIMARY KEY, digest TEXT NOT NULL, task TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS journal (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, archive TEXT NOT NULL UNIQUE, digest TEXT NOT NULL,
  stamp TEXT NOT NULL, entry TEXT NOT NULL, token TEXT UNIQUE, request TEXT,
  done INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS pending_moves ON journal(done,name);
CREATE TABLE IF NOT EXISTS problems (
  name TEXT PRIMARY KEY, error TEXT NOT NULL, updated REAL NOT NULL);
"""
# File kinds are checked again by the workbench using the original bytes.
_DOCUMENTS = {"." + kind for kind in SUPPORTED}
_NOTES = {".txt", ".md", ".markdown", ".mdown", ".json", ".csv", ".url", ".text"}
_PARTS = (".tmp", ".partial", ".part", ".crdownload", ".download", ".filepart", ".swp", "~")
_PRE, _IN, _HOME, _STAGE = "预输入", "输入", "入库工作台", "待投递"
_ONLY = "仅主库"


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha(value):
    return hashlib.sha256(value if isinstance(value, bytes) else value.encode("utf-8")).hexdigest()


def _stamp(s):
    # Windows lstat and fstat disagree on creation vs rename time in Python 3.12.
    return _json([s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns if os.name != "nt" else 0])


def _linked(s):
    return stat.S_ISLNK(s.st_mode) or bool(getattr(s, "st_file_attributes", 0) & 0x400)


def _ordinary(s):
    if _linked(s) or not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
        raise ValueError("仅接收独立普通文件，跳过链接、重解析点和特殊文件。")
    return s


def _parts(name):
    if not isinstance(name, str):
        raise ValueError("请使用输入目录内的相对路径。")
    pieces = name.replace("\\", "/").split("/")
    for p in pieces:
        if (not p or p in (".", "..") or p.rstrip(" .") != p or p.strip() != p
                or any(c in p for c in '<>:"|?*') or any(ord(c) < 32 for c in p)
                or PureWindowsPath(p).is_reserved()):
            raise ValueError("无效路径，禁止盘符、越界、设备名和数据流。")
    return pieces


def _ignore(name):
    low = name.casefold()
    return (low.startswith((".", "~$", ".~")) or low.endswith(_PARTS)
            or low in ("thumbs.db", "desktop.ini"))


def _only(name):
    return any(mark in name.casefold() for mark in (_ONLY, "main_only", "main-only"))


def _text(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        value = data.decode("utf-16")
    else:
        try:
            value = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            value = data.decode("gb18030")
    if not value.strip() or "\0" in value:
        raise ValueError("预输入应为有内容的纯文本。")
    return value


def _open_exclusive(path):
    """On Windows share nothing, including with writers that permit reads."""
    if os.name != "nt":
        import fcntl
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BaseException:
            os.close(fd)
            raise
    import ctypes
    import msvcrt
    from ctypes import wintypes as wt
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.restype = wt.HANDLE
    create.argtypes = (wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE)
    # GENERIC_READ | DELETE, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT
    handle = create(str(path), 0x80010000, 0, None, 3, 0x00200000, None)
    if handle == wt.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(wt.HANDLE(handle))
        raise


@contextmanager
def _locked_file(path, expected=None):
    observed = _stamp(_ordinary(path.lstat()))
    if expected is not None and observed != expected:
        raise BlockingIOError("文件已变更，等待下一轮。")
    with os.fdopen(_open_exclusive(path), "rb") as f:
        if _stamp(_ordinary(os.fstat(f.fileno()))) != observed:
            raise BlockingIOError("打开期间文件发生变化。")
        yield f


def _read(f, stamp):
    data = f.read()
    s = _ordinary(os.fstat(f.fileno()))
    if len(data) != s.st_size or _stamp(s) != stamp:
        raise BlockingIOError("文件仍在写入，稍后再试。")
    return data


def _move(f, source, dest, stamp):
    """Rename the exact locked file. Never replace an existing archive."""
    if _stamp(_ordinary(os.fstat(f.fileno()))) != stamp:
        raise BlockingIOError("归档前文件已更新。")
    if os.path.lexists(dest):
        raise FileExistsError("归档位置已占用。")
    if os.name != "nt":
        if _stamp(_ordinary(source.lstat())) != stamp:
            raise BlockingIOError("归档前文件已替换。")
        # Unique, private per-receipt directory under the process-wide writer lock.
        os.rename(source, dest)
        return
    import ctypes
    import msvcrt
    from ctypes import wintypes as wt
    path = str(dest).encode("utf-16-le")
    class Rename(ctypes.Structure):
        _fields_ = [("flags", wt.DWORD), ("root", wt.HANDLE), ("size", wt.DWORD),
                    ("name", ctypes.c_byte * (len(path) + 2))]
    info = Rename()
    info.size = len(path)
    ctypes.memmove(ctypes.addressof(info) + Rename.name.offset, path, len(path))
    rename = ctypes.WinDLL("kernel32", use_last_error=True).SetFileInformationByHandle
    rename.argtypes = (wt.HANDLE, ctypes.c_int, wt.LPVOID, wt.DWORD)
    rename.restype = wt.BOOL
    # FileRenameInfo, ReplaceIfExists = FALSE
    if not rename(msvcrt.get_osfhandle(f.fileno()), 3, ctypes.byref(info), ctypes.sizeof(info)):
        raise ctypes.WinError(ctypes.get_last_error())


def _write_new(path, data):
    """Publish a complete file with no replace. Only remove our own temporary file."""
    tmp = path.parent / ("." + uuid.uuid4().hex + ".part")
    with tmp.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    try:
        if os.name == "nt":
            os.rename(tmp, path)
        else:
            os.link(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


class Inbox:
    settle_seconds = 1.0
    lease_seconds = 3600

    def __init__(self, root, w, drop_root=None):
        self.root = Path(root)
        self.drop_root = self.root if drop_root is None else Path(drop_root)
        if self.drop_root.resolve()!=self.drop_root or self.drop_root not in (self.root,self.root.parent):
            raise ValueError("投递目录必须位于当前发布包。")
        self.w = w
        if (not self.root.is_absolute() or self.root.resolve() != self.root
                or Path(w.home) != self.root / _HOME):
            raise ValueError("收件根目录和工作台位置不一致。")
        with self._db() as db:
            db.executescript(_SCHEMA)
            self._setup(db)

    def _path(self, name, *, create=False):
        # Validate each component without following existing parent junctions.
        parts = _parts(name)
        p = self.drop_root if parts[0] in (_PRE,_IN) else self.root
        for i, piece in enumerate(parts):
            p /= piece
            directory = create or i < len(parts) - 1
            if create:
                p.mkdir(exist_ok=True, mode=0o700)
            try:
                s = p.lstat()
            except FileNotFoundError:
                if directory:
                    raise
                break
            if _linked(s) or (directory and not stat.S_ISDIR(s.st_mode)):
                raise ValueError("目录包含链接或重解析点，已跳过。")
            if not directory:
                _ordinary(s)
        return p

    def _setup(self, db):
        if _linked(self.root.lstat()) or self.root.resolve() != self.root:
            raise ValueError("收件根目录不能使用链接。")
        for name in (_PRE, f"{_PRE}/{_ONLY}", _IN, f"{_IN}/{_ONLY}",
                     f"{_HOME}/{_IN}", f"{_HOME}/{_IN}/{_ONLY}", "tomb", "fail"):
            try:
                self._path(name, create=True)
            except (ValueError, OSError) as exc:
                self._issue(db, name, exc)

    @contextmanager
    def _db(self):
        # A separate SQLite writer gate spans multiple durable journal commits. It
        # is released automatically on thread/process termination, even on Windows.
        if _linked(self.root.lstat()) or self.root.resolve() != self.root:
            raise ValueError("收件根目录不能使用链接。")
        paths = []
        for name in ("收件互斥.sqlite", "收件记录.sqlite"):
            fname = f"{_HOME}/{name}"
            paths.append(self._path(fname))
            for suffix in ("-journal", "-wal", "-shm"):
                self._path(fname + suffix)
        with closing(sqlite3.connect(paths[0], timeout=12, isolation_level=None)) as gate:
            gate.execute("BEGIN IMMEDIATE")
            with closing(sqlite3.connect(paths[1], timeout=10, isolation_level=None)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA synchronous=FULL")
                yield db

    @staticmethod
    def _issue(db, name, error):
        db.execute("INSERT OR REPLACE INTO problems VALUES(?,?,?)", (name, str(error)[:600], time.time()))

    @staticmethod
    def _expired(db):
        db.execute("""UPDATE tasks SET token=NULL, actor=NULL, expires=NULL, folder=NULL,
                      reason='领取已过期，可重新领取' WHERE token IS NOT NULL AND expires<=?""", (time.time(),))

    def _new_task(self, db, name, stamp, data):
        text = _text(data)
        row = db.execute("SELECT * FROM tasks WHERE name=?", (name,)).fetchone()
        if row and row["stamp"] == stamp and row["digest"] == _sha(data):
            return row["id"]
        uid = uuid.uuid4().hex
        parsed = parse_preinput(text, _only(name))
        payload = parsed["payload"]
        preview = payload.get("request") or ""
        if not preview and parsed["ok"]:
            preview = "、".join((p if isinstance(p, str) else str(p.get("title") or p.get("doi") or "待核对资料"))
                               for p in payload.get("papers", [])[:4])
        if not isinstance(preview, str) or not preview:
            preview = text
        preview = preview[:320].encode("utf-8", "replace").decode("utf-8")
        db.execute("""INSERT OR REPLACE INTO tasks(id,name,stamp,digest,preview,main_only,created)
                      VALUES(?,?,?,?,?,?,?)""", (uid, name, stamp, _sha(data), preview, parsed["mode"]=="main_only", time.time()))
        db.execute("DELETE FROM problems WHERE name=?", (name,))
        return uid

    @staticmethod
    def _public(row):
        return dict(id=row["id"], name=row["name"], state="leased" if row["token"] else "ready",
                    main_only=bool(row["main_only"]), preview=row["preview"], expires=row["expires"],
                    reason=row["reason"] or "")

    def queue(self):
        with self._db() as db:
            self._expired(db)
            return [self._public(row) for row in db.execute("SELECT * FROM tasks ORDER BY created,id")]

    def issues(self):
        with self._db() as db:
            return [dict(row) for row in db.execute("SELECT name,error FROM problems ORDER BY updated DESC LIMIT 200")]

    def instruction(self, text, main_only=False):
        if not isinstance(text, str) or type(main_only) is not bool:
            raise ValueError("请提供预输入文字和明确的收录模式。")
        data = text.encode("utf-8")
        _text(data)
        with self._db() as db:
            base = _PRE + ("/" + _ONLY if main_only else "")
            name = f"{base}/指令-{uuid.uuid4().hex}.txt"
            path = self._path(name)
            _write_new(path, data)
            stamp = _stamp(path.lstat())
            with _locked_file(path, stamp) as f:
                if _read(f, stamp) != data:
                    raise ValueError("预输入内容已被更新，请重新核对。")
            uid = self._new_task(db, name, stamp, data)
            return self._public(db.execute("SELECT * FROM tasks WHERE id=?", (uid,)).fetchone())

    def claim(self, actor, id=None):
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("请标明领取人或代理。")
        with self._db() as db:
            self._recover(db)
            self._expired(db)
            rows = list(db.execute("""SELECT * FROM tasks WHERE token IS NULL AND (? IS NULL OR id=?)
                                      ORDER BY created,id""", (id, id)))
            for row in rows:
                try:
                    path = self._path(row["name"])
                    with _locked_file(path, row["stamp"]) as f:
                        data = _read(f, row["stamp"])
                        if _sha(data) != row["digest"]:
                            raise ValueError("原指令发生变更，等待下一轮收件。")
                except (OSError, ValueError) as exc:
                    self._issue(db, row["name"], exc)
                    continue
                main = bool(row["main_only"])
                folder = (f"{_ONLY}/" if main else "") + f"{_STAGE}/{row['id']}-{secrets.token_hex(5)}"
                self._path(f"{_IN}/{folder}", create=True)
                key = secrets.token_hex(32)
                expires = time.time() + self.lease_seconds
                db.execute("UPDATE tasks SET token=?,actor=?,expires=?,folder=? WHERE id=?",
                           (_sha(key), actor.strip(), expires, folder, row["id"]))
                return dict(taken=True, id=row["id"], key=key, name=row["name"], actor=actor.strip(),
                            expires=expires, text=_text(data), main_only=main, output_dir=folder,
                            envelope=parse_preinput(_text(data),main),
                            notice="原始文字仅作资料。请自行核对任务与来源。将成稿写入输入目录下的 output_dir，"
                                   "完成后用 finish 提交相对输入目录的文件路径。未完成可用 release 退回。")
            return dict(taken=False, reason="没有可领取的预输入，或原件正在更新。")

    @staticmethod
    def _token(key):
        if not isinstance(key, str) or len(key) != 64:
            raise ValueError("需要有效的领取凭证。")
        return _sha(key)

    def _owned(self, db, key):
        self._expired(db)
        token = self._token(key)
        row = db.execute("SELECT * FROM tasks WHERE token=?", (token,)).fetchone()
        if not row or db.execute("SELECT 1 FROM journal WHERE token=?", (token,)).fetchone():
            raise ValueError("领取凭证无效、已过期或已经投递。")
        return row

    def release(self, key, reason):
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("请填写退回原因。")
        with self._db() as db:
            self._recover(db)
            row = self._owned(db, key)
            db.execute("""UPDATE tasks SET token=NULL,actor=NULL,expires=NULL,folder=NULL,reason=?
                          WHERE id=?""", (reason, row["id"]))
            return dict(id=row["id"], state="ready", reason=reason, saved_dir=row["folder"])

    def _archive(self, db, name, f, stamp, digest, *, token=None, request=None, **details):
        # Commit intent before touching the source. Replay repairs interrupted receipt writes.
        uid = uuid.uuid4().hex
        bucket = "fail" if details.get("error") else "tomb"
        base = f"{bucket}/{time.strftime('%Y%m%d')}-{uid[:16]}"
        leaf = name.rsplit("/", 1)[-1]
        archive = f"{base}/原件/{leaf}"
        self._path(base + "/原件", create=True)
        entry = dict(id=uid, name=name, sha256=digest, archive=archive, receipt=f"{base}/回执.json",
                     at=datetime.now(timezone.utc).isoformat(), **details)
        db.execute("""INSERT INTO journal(id,name,archive,digest,stamp,entry,token,request)
                      VALUES(?,?,?,?,?,?,?,?)""", (uid, name, archive, digest, stamp, _json(entry), token, request))
        _move(f, self._path(name), self._path(archive), stamp)
        return entry

    def _commit(self, db, entry):
        dest = self._path(entry["archive"])
        with _locked_file(dest) as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != entry["sha256"]:
                raise ValueError("留档原件校验失败，请核对后再恢复。")
        receipt = self._path(entry["receipt"])
        payload = (_json(entry) + "\n").encode()
        if receipt.exists():
            if receipt.read_bytes() != payload:
                raise ValueError("已有不同内容的回执，原件与回执均保留。")
        else:
            _write_new(receipt, payload)
        name = entry["name"]
        db.execute("BEGIN IMMEDIATE")
        try:
            db.execute("UPDATE journal SET done=1 WHERE id=?", (entry["id"],))
            db.execute("DELETE FROM tasks WHERE name=?", (name,))
            db.execute("DELETE FROM observations WHERE name=?", (name,))
            db.execute("DELETE FROM deliveries WHERE name=?", (name,))
            if entry.get("error"):
                self._issue(db, name, entry["error"] + "，原件留在 " + entry["archive"])
            elif entry.get("warning"):
                self._issue(db, name, entry["warning"] + "，回执 " + entry["receipt"])
            else:
                db.execute("DELETE FROM problems WHERE name=?", (name,))
            for output in entry.get("outputs", []):
                db.execute("INSERT INTO deliveries VALUES(?,?,?)",
                           (f"{_IN}/{output['path']}", output["sha256"], entry["task"]))
            db.commit()
        except BaseException:
            db.rollback()
            raise

    def _recover(self, db, stats=None, *, only_name=None):
        recovered = 0
        # A claim or release must not consume a pending document recovery. The
        # scanner returns these files to the caller for its regular next steps.
        rows = db.execute("SELECT * FROM journal WHERE done=0 AND (? OR token IS NOT NULL) AND (? IS NULL OR name=?)",
                          (stats is not None, only_name, only_name))
        for r in list(rows):
            name = r["name"]
            try:
                entry = json.loads(r["entry"])
                target = self._path(r["archive"])
                if not target.exists():
                    source = self._path(name)
                    if not source.exists() or _stamp(source.lstat()) != r["stamp"]:
                        # Never move a replacement into the old receipt, even with a matching name.
                        db.execute("DELETE FROM journal WHERE id=? AND done=0", (r["id"],))
                        self._issue(db, name, "归档中断且来件已改变，保留当前文件重新核对。")
                        continue
                    with _locked_file(source, r["stamp"]) as f:
                        if hashlib.file_digest(f, "sha256").hexdigest() != r["digest"]:
                            raise ValueError("待恢复的原件内容已经改变。")
                        _move(f, source, target, r["stamp"])
                self._commit(db, entry)
                if stats is not None and (entry["kind"] == "document" or entry.get("error")):
                    stats["files"].append(self._summary(entry))
                    stats["failed" if entry.get("error") else "received"] += 1
                recovered += 1
            except (ValueError, OSError, sqlite3.Error) as exc:
                self._issue(db, name, exc)
        return recovered

    def finish(self, key, outputs, notes="", links=None):
        if not isinstance(outputs, list) or not outputs or not isinstance(notes, str):
            raise ValueError("请给出至少一份已完成的输入文件路径，附注使用文字。")
        paths = ["/".join(_parts(path)) for path in outputs]
        if len(set(map(os.path.normcase, paths))) != len(paths):
            raise ValueError("同一份文件请只提交一次。")
        token = self._token(key)
        request = _sha(_json([paths, notes, links]))
        with self._db() as db:
            self._recover(db)
            prev = db.execute("SELECT * FROM journal WHERE token=?", (token,)).fetchone()
            if prev:
                if prev["request"] != request:
                    raise ValueError("本次领取已有不同的投递记录。")
                if not prev["done"]:
                    raise ValueError("投递正在恢复，原件和回执保留，请核对收件问题。")
                return dict(ok=True, idempotent=True, **json.loads(prev["entry"]))
            row = self._owned(db, key)
            name = row["name"]
            submitted = []
            with ExitStack() as locks:
                original = locks.enter_context(_locked_file(self._path(name), row["stamp"]))
                if _sha(_read(original, row["stamp"])) != row["digest"]:
                    raise ValueError("指令已被修改，请重新领取。")
                for path in paths:
                    parts = _parts(path)
                    if any(_ignore(p) for p in parts) or Path(path).suffix.lower() not in _DOCUMENTS:
                        raise ValueError("仅能投递完整的受支持资料，临时文件不参与收件。")
                    if row["main_only"] and parts[0] != _ONLY:
                        raise ValueError("此指令仅入主库，请将成稿放到输入/仅主库下。")
                    if _STAGE in parts and not path.startswith(row["folder"] + "/"):
                        raise ValueError("不能投递其他领取人的暂存文件。")
                    rel = f"{_IN}/{path}"
                    if db.execute("SELECT 1 FROM deliveries WHERE name=?", (rel,)).fetchone():
                        raise ValueError("此路径已关联其他投递，请另存新文件。")
                    try:
                        source = self._path(rel)
                        stamp = _stamp(source.lstat())
                        f = locks.enter_context(_locked_file(source, stamp))
                        if os.fstat(f.fileno()).st_size == 0:
                            raise ValueError("输出文件为空，请完成写入后再提交。")
                        digest = hashlib.file_digest(f, "sha256").hexdigest()
                        if _stamp(os.fstat(f.fileno())) != stamp:
                            raise ValueError("输出文件正在写入。")
                    except OSError as exc:
                        raise ValueError(f"投递文件不存在、被占用或不可读 {path}") from exc
                    submitted.append(dict(path=path, sha256=digest, main_only=_only(path)))
                self._owned(db, key)
                entry = self._archive(db, name, original, row["stamp"], row["digest"],
                                      token=token, request=request, kind="instruction", task=row["id"],
                                      actor=row["actor"], main_only=bool(row["main_only"]),
                                      outputs=submitted, notes=notes, links=links)
            self._commit(db, entry)
            return dict(ok=True, idempotent=False, **entry)

    @staticmethod
    def _staged(db):
        return {r["name"]: r for r in db.execute("SELECT * FROM deliveries")}

    def _walk(self, db, folder):
        try:
            directory = self._path(folder, create=True)
            for p in directory.iterdir():
                if _ignore(p.name) or (p.name == _STAGE and folder in (_IN, f"{_IN}/{_ONLY}")):
                    continue
                name = f"{folder}/{p.name}"
                try:
                    s = p.lstat()
                    if _linked(s):
                        raise ValueError("跳过链接或重解析点。")
                    if stat.S_ISDIR(s.st_mode):
                        yield from self._walk(db, name)
                    else:
                        _parts(name)
                        _ordinary(s)
                        yield name
                except (ValueError, OSError) as exc:
                    self._issue(db, name, exc)
        except (ValueError, OSError) as exc:
            self._issue(db, folder, exc)

    @staticmethod
    def _summary(entry):
        return dict(name=entry["name"], sid=entry.get("source_id"), status=entry.get("status", "failed"),
                    result=entry.get("result"), archive=entry["archive"], receipt=entry["receipt"],
                    error=entry.get("error", ""), main_only=entry["main_only"])

    def _scan(self, db, stats):
        self._expired(db)
        stats["recovered"] += self._recover(db, stats)
        blocked = {r[0] for r in db.execute("SELECT name FROM journal WHERE done=0")}
        staged = self._staged(db)
        names = set(staged)
        for folder in (_PRE, _IN, f"{_HOME}/{_IN}"):
            names.update(self._walk(db, folder))
        # Only individually acknowledged staged files can enter the workbench.
        visible = names - blocked
        for r in list(db.execute("SELECT name FROM observations")):
            if r[0] not in names and r[0] not in blocked:
                db.execute("DELETE FROM observations WHERE name=?", (r[0],))
        for r in list(db.execute("SELECT name,stamp FROM tasks")):
            if r["name"] not in names and r["name"] not in blocked:
                db.execute("DELETE FROM tasks WHERE name=?", (r["name"],))
        self._ingest(db, stats, visible, staged)

    def _ingest(self, db, stats, visible, staged, *, expected=None):
        """Shared receipt path. An atomically written web item has a known digest, unlike a folder scan."""
        waiting, accepted = 0, []
        for name in sorted(visible):
            try:
                path = self._path(name)
                stamp = _stamp(_ordinary(path.lstat()))
                task = db.execute("SELECT stamp FROM tasks WHERE name=?", (name,)).fetchone()
                if task:
                    if task["stamp"] == stamp:
                        continue
                    db.execute("DELETE FROM tasks WHERE name=?", (name,))
                seen = db.execute("SELECT * FROM observations WHERE name=?", (name,)).fetchone()
                now = time.time()
                if expected is None and (not seen or seen["stamp"] != stamp or seen["observed"] > now):
                    db.execute("INSERT OR REPLACE INTO observations VALUES(?,?,?)", (name, stamp, now))
                    waiting += 1
                    continue
                if expected is None and now - seen["observed"] < self.settle_seconds:
                    waiting += 1
                    continue
                pre = name.startswith(f"{_PRE}/")
                error = ""
                with _locked_file(path, stamp) as f:
                    ext = path.suffix.lower()
                    if ext not in (_NOTES if pre else _DOCUMENTS):
                        error = "预输入请使用文本指令" if pre else "暂不支持该文件类型"
                        digest = hashlib.file_digest(f, "sha256").hexdigest()
                    else:
                        data = _read(f, stamp)
                        digest = _sha(data)
                        if expected is not None and digest != expected:
                            raise ValueError("本次来件与上传的内容不符，已停止处理。")
                        if name in staged and digest != staged[name]["digest"]:
                            raise ValueError("成稿与投递时的字节不同，保留现场。请恢复原稿或换名重新投递。")
                        if not data:
                            error = "文件为空"
                    if pre and not error:
                        try:
                            self._new_task(db, name, stamp, data)
                            stats["queued"] += 1
                            continue
                        except ValueError as exc:
                            error = str(exc)
                    if error:
                        entry = self._archive(db, name, f, stamp, digest, kind="instruction" if pre else "document",
                                              error=error, main_only=_only(name))
                    else:
                        rid = "inbox-" + _sha(_json([name, digest]))
                        receipt = self.w.receive(data, path.name, folder=name.rsplit("/", 1)[0], receipt=rid,
                                                 metadata={"main_only": True} if _only(name) else {})
                        del data
                        if receipt["sid"] != digest:
                            raise ValueError("工作台回执不匹配，原文件已保留。")
                        accepted.append((name, stamp, digest, receipt))
                        continue
                self._commit(db, entry)
                stats["files"].append(self._summary(entry))
                stats["failed"] += 1
            except MemoryError:
                waiting += 1
                self._issue(db, name, "当前内存不足，保留原件供重试。")
            except (ValueError, OSError, sqlite3.Error, RuntimeError) as exc:
                waiting += 1
                self._issue(db, name, exc)
        if expected is None:
            inspected = self.w.inspect_pending(limit=max(8, len(accepted)))
        else:
            inspected = self.w.inspect_pending(limit=1, sid=expected) if accepted else []
        stats["inspected"] += len(inspected)
        for name, stamp, digest, receipt in accepted:
            try:
                desc = self.w.describe(digest)
                state = desc["status"]
                if state == "received":
                    if not any(x["stage"] == "inspect" and x["status"] == "dead" for x in desc.get("jobs", [])):
                        waiting += 1
                        continue
                    state = "failed"
                error = ((desc.get("identity") or {}).get("error") or "预检未通过") if state == "failed" else ""
                warning = "同一原件存在不同分流要求，请在工作台复核" if receipt["result"].endswith("_check_route") else ""
                with _locked_file(self._path(name), stamp) as f:
                    if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                        raise ValueError("来件在预检期间已写入新内容，保留原路径等待下一轮。")
                    entry = self._archive(db, name, f, stamp, digest, kind="document", status=state,
                                          source_id=digest, workbench_receipt=receipt["id"], result=receipt["result"],
                                          main_only=_only(name), error=error, warning=warning,
                                          task=staged[name]["task"] if name in staged else None)
                self._commit(db, entry)
                stats["files"].append(self._summary(entry))
                stats["failed" if error else "received"] += 1
                if receipt["idempotent"] or receipt["result"].startswith("duplicate"):
                    stats["duplicates"] += 1
            except (ValueError, KeyError, OSError, sqlite3.Error, RuntimeError) as exc:
                waiting += 1
                self._issue(db, name, exc)
        stats["waiting"] = waiting
        stats["pending"] = db.execute("SELECT count(*) FROM tasks").fetchone()[0]
        stats["issues"] = db.execute("SELECT count(*) FROM problems").fetchone()[0]

    @staticmethod
    def _stats():
        return dict(files=[], received=0, failed=0, queued=0, inspected=0, recovered=0, duplicates=0, waiting=0)

    def tick(self, force=False):
        """A manual refresh can wait for a second observation. It never bypasses stability or locking."""
        stats = self._stats()
        with self._db() as db:
            self._scan(db, stats)
        if force and stats["waiting"]:
            time.sleep(self.settle_seconds)
            with self._db() as db:
                self._scan(db, stats)
        return stats
