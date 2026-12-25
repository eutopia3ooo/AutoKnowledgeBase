"""Bounded housekeeping. Optional semantic link review never takes the intake gate."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import closing, contextmanager

from inbox import _ordinary
from intake_lab.workbench import stamp_id

FILENAME = "入库工作台/维护记录.sqlite"
RESCAN = 30
SLICE = 32
BUDGET = 128 * 1024 * 1024
EMPTY = dict(count=0, items=[])
_SCHEMA = """CREATE TABLE IF NOT EXISTS checks(
   num INTEGER PRIMARY KEY, finished REAL NOT NULL, stamp TEXT NOT NULL,
   cursor TEXT NOT NULL, report TEXT NOT NULL)"""


@contextmanager
def _log(hub, write=False):
    path = hub.inbox._path(FILENAME)
    if not write and not path.exists():
        yield None
        return
    for ext in ("-wal", "-shm", "-journal"):
        hub.inbox._path(FILENAME + ext)
    uri = path.as_uri() + ("?mode=rwc" if write else "?mode=ro")
    with closing(sqlite3.connect(uri, uri=True, timeout=0.5, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        if not write:
            db.execute("PRAGMA query_only=ON")
        else:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute(_SCHEMA)
        try:
            yield db
            if write:
                db.commit()
        except BaseException:
            if write:
                db.rollback()
            raise


def _last(db):
    if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='checks'").fetchone():
        return {}
    row = db.execute("SELECT * FROM checks ORDER BY num DESC LIMIT 1").fetchone()
    return dict(row) if row else {}


def _signature(hub):
    """Only revision and publication changes require an additional discovery pass."""
    sig = hashlib.sha256()
    with closing(hub.lib.viewer.db()) as db:
        db.execute('BEGIN')
        present = db.execute("SELECT 1 FROM papers LIMIT 1").fetchone()
        if not present:
            return ""
        for row in db.execute("""SELECT p.sid,p.rev,u.id FROM papers p JOIN publications u USING(sid)
                              WHERE p.status='published' AND u.visible=1 ORDER BY p.sid"""):
            sig.update(('|'.join(map(str, row))+'\n').encode('utf8'))
    return sig.hexdigest()


def _inspect(hub, cursor, stop):
    """Rotate through originals. A large source is streamed, never loaded into memory."""
    report = dict(checked=0, bytes=0, warnings=[], integrity="sample")
    def issue(kind, sid=""):
        report["warnings"].append(dict(kind=kind, sid=sid))
    with closing(hub.lib.viewer.db()) as db:
        db.execute("BEGIN")
        if hub.w.dbfile.stat().st_size <= 64 * 1024**2:
            passed = db.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"
            report["integrity"] = "ok" if passed else "failed"
            if not passed:
                issue("工作台结构需核对")
                return report, cursor
        report["deadJobs"] = db.execute("SELECT count(*) FROM jobs WHERE status='dead'").fetchone()[0]
        report["conflicts"] = db.execute("SELECT count(*) FROM mode_conflicts").fetchone()[0]
        report["sources"] = db.execute("SELECT count(*) FROM papers").fetchone()[0]
        template = """SELECT p.sid,p.size,p.status,coalesce(u.visible,0) visible
                      FROM papers p LEFT JOIN publications u USING(sid)
                      WHERE p.sid {} ? ORDER BY p.sid LIMIT ?"""
        rows = list(db.execute(template.format('>'), (cursor, SLICE)))
        if cursor and len(rows)<SLICE:
            rows += list(db.execute(template.format('<='), (cursor, SLICE-len(rows))))
        for row in rows:
            if (stop and stop.is_set()) or (report["checked"] and report["bytes"]+row["size"]>BUDGET):
                break
            sid = row["sid"]
            if (row["status"]=='published') != bool(row["visible"]):
                issue("发布状态与可见性不一致", sid)
            if row["visible"]:
                page = db.execute("""SELECT a.n,a.channel,a.revision,l.sid FROM active_pages a
                     LEFT JOIN layers l USING(sid,n,channel,revision) WHERE a.sid=? ORDER BY n LIMIT 1""",(sid,)).fetchone()
                if not page or not page["sid"]:
                    issue("发布记录缺少可读原页",sid)
                else:
                    try:
                        hub.lib.viewer._read_page(db,sid,page["n"],page["channel"],page["revision"])
                    except Exception:
                        issue("原页文字无法回读",sid)
            try:
                stamp_id(sid)
                file = hub.inbox._path(f"入库工作台/objects/{sid[:2]}/{sid}")
                if _ordinary(file.lstat()).st_size!=row["size"]:
                    raise ValueError
                # No exclusive reader locks here: web users may be reading the same file.
                hasher=hashlib.sha256()
                with file.open("rb") as f:
                    while chunk:=f.read(1024**2):
                        if stop and stop.is_set():
                            return report, cursor
                        hasher.update(chunk)
                        report["bytes"]+=len(chunk)
                if hasher.hexdigest()!=sid:
                    issue("原件校验不符",sid)
            except (ValueError, OSError):
                issue("原件缺失、大小不符或暂时不可读",sid)
            report["checked"]+=1
            cursor=sid
    return report, cursor


def _perform(hub, limit, *, expected=None, stop=None):
    # Separate SQLite gate is also released on process failure. The latest
    # maintenance stamp is rechecked inside the gate against competing workers.
    if getattr(hub,'model_busy',None):
        return False
    hub.engine.refresh()
    if hub.engine.four and stop is not None and not hub.engine.complete():
        return False
    if hub.engine.four and stop is None:
        result=hub.engine.build()
        if not result["ok"] or result.get("busy"):
            raise ValueError(result.get("error","索引正在构建，完成后再运行关联检查。"))
    with _log(hub,True) as db:
        last = _last(db)
        if expected is not None and last.get("num",0)!=expected:
            return False
        stamp = _signature(hub)
        report, cursor = _inspect(hub,last.get('cursor',''),stop)
        if stop and stop.is_set():
            return False
        report["discovery"] = dict(created=0,scanned=0)
        if not report["warnings"] and stamp and stamp!=hashlib.sha256().hexdigest():
            from thread_service import maintenance_pass
            report["discovery"] = maintenance_pass(hub,limit,stop)
        if stop and stop.is_set():
            return False
        if not report["discovery"].get('ok',True):
            raise RuntimeError("关联检查未完成")
        # Retain at most 32 summaries, without document text, lease keys or model prompts.
        db.execute("INSERT INTO checks(finished,stamp,cursor,report) VALUES(?,?,?,?)",
                   (time.time(),stamp,cursor,json.dumps(report,ensure_ascii=False,allow_nan=False)))
        db.execute("DELETE FROM checks WHERE num<=(SELECT max(num)-32 FROM checks)")
    hub.maintenance_error=''
    return True


def summary(hub, *, limit=5, options=None):
    cfg=options if options is not None else hub.read_settings()
    enabled=cfg["maintenance"]
    result=dict(ok=True,enabled=enabled,hours=cfg["maintenanceHours"],lastRun=None,nextRun=None,
                running=hub.maintaining,report={},requests=dict(EMPTY),error=hub.maintenance_error)
    try:
        with _log(hub) as db:
            row=_last(db)
        if row:
            result['report']=json.loads(row['report'])
            result['lastRun']=row['finished']
            if enabled:
                result['nextRun']=row['finished']+cfg["maintenanceHours"]*3600
        if enabled and hub.maintenance_due:
            result['nextRun']=min(result['nextRun'] or hub.maintenance_due,hub.maintenance_due)
        if hub.desk.ledger.path.exists():
            from association import pending
            result['requests']=pending(hub,limit=limit)
    except Exception:
        result['error']='维护记录暂时不可读，请让 AI 助手检查。'
    result["ok"]=not result["error"] and not result["report"].get('warnings')
    return result


def run(hub, *, limit=8):
    if type(limit) is not int or not 1<=limit<=50:
        raise ValueError("每次最多提出 1 到 50 条关联。")
    try:
        _perform(hub,limit)
    except sqlite3.OperationalError as exc:
        if 'locked' not in str(exc).lower():
            raise
        raise ValueError("本机维护正在进行，请稍后查看结果。") from None
    return summary(hub,limit=limit)


def worker(hub,stop):
    """Lives inside Hub.watch. Nothing is registered with the computer's scheduler."""
    sequence=stamp=None
    change_due=None
    while not stop.is_set():
        wait=5
        try:
            cfg=hub.read_settings()
            if cfg["maintenance"] and cfg.get("automation"):
                # Debounce the successive original / accepted / rechecked publications of one receipt.
                from model_service import _db
                if hub.model_busy:continue
                with _db(hub) as journal:
                    if (journal is not None and journal.execute("select 1 from sqlite_master where name='dispatch'").fetchone()
                            and journal.execute("""select 1 from dispatch where seq>? and
                                state in ('running','waiting','retry','pending') and due<=? limit 1""",
                                (cfg['automation']['after'],time.time()+60)).fetchone()):
                        continue
            if not cfg["maintenance"]:
                change_due=hub.maintenance_due=None
                sequence=None
                continue
            with closing(hub.lib.viewer.db()) as db:
                seq=db.execute("SELECT max(seq) FROM events").fetchone()[0]
            if seq is None:
                continue
            if seq!=sequence:
                stamp=_signature(hub)
                sequence=seq
            with _log(hub) as db:
                last=_last(db)
            now=time.time()
            due=last.get("finished",0)+cfg["maintenanceHours"]*3600 if last else now
            if stamp and stamp!=last.get('stamp'):
                change_due=change_due or now+RESCAN
            else:
                change_due=None
            hub.maintenance_due=change_due
            if stamp and (now>=due or (change_due and now>=change_due)):
                hub.maintaining=True
                if _perform(hub,8,expected=last.get('num',0),stop=stop):
                    change_due=hub.maintenance_due=None
            hub.maintenance_error=''
        except Exception as exc:
            hub.maintenance_error="维护未完成，稍后重试（"+type(exc).__name__+"）。收件继续。"
            wait=60
        finally:
            hub.maintaining=False
            stop.wait(wait)
