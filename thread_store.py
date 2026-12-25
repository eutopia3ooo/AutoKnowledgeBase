"""A derived reading layer. Never copy generated text into the source or claim tables."""
from __future__ import annotations

from contextlib import closing, contextmanager
import sqlite3
import time

from intake_lab.workbench import code, compact, parse, stamp_id
from agent_tools import _CLAIMS

FILE = "入库工作台/研究脉络.sqlite"
SCHEMA = """
CREATE TABLE IF NOT EXISTS threads(
  id TEXT PRIMARY KEY, support TEXT NOT NULL, body TEXT NOT NULL,
  updated REAL NOT NULL, active INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS by_date ON threads(active,updated DESC);
CREATE INDEX IF NOT EXISTS by_support ON threads(support,active);
CREATE TABLE IF NOT EXISTS ends(
  id TEXT NOT NULL, pid TEXT NOT NULL, sid TEXT NOT NULL, pin TEXT NOT NULL,
  PRIMARY KEY(id,pid)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS by_source ON ends(sid,id);
CREATE TABLE IF NOT EXISTS attempt(
  key TEXT PRIMARY KEY, state TEXT NOT NULL, due REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS watermarks(sid TEXT PRIMARY KEY, pin TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cycle(n INTEGER PRIMARY KEY, step INTEGER NOT NULL);
"""


@contextmanager
def store(hub, write=False):
    path=hub.inbox._path(FILE)
    if not write and not path.is_file():
        yield None
        return
    for ext in ('-wal','-shm','-journal'):
        hub.inbox._path(FILE+ext)
    uri=path.as_uri()+('?mode=rwc' if write else '?mode=ro')
    with closing(sqlite3.connect(uri,uri=True,timeout=2 if write else .3,isolation_level=None)) as db:
        db.row_factory=sqlite3.Row
        db.execute('pragma trusted_schema=off')
        if write:
            db.execute('pragma journal_mode=WAL')
            db.executescript(SCHEMA)
            db.execute('begin immediate')
        else:
            db.execute('pragma query_only=on')
            db.execute('begin')
            if not db.execute("select 1 from sqlite_master where name='threads'").fetchone():
                yield None
                return
        try:
            yield db
            if write:db.commit()
        except BaseException:
            if write:db.rollback()
            raise


def sources(viewer,db,ids):
    """Verify accepted PID, current page, text hash, active edition and publication pin in one snapshot."""
    nodes={}
    keys=list(dict.fromkeys(ids))
    for i in range(0,len(keys),240):
        batch=keys[i:i+240]
        sql=_CLAIMS.replace("SELECT p.*,","SELECT p.*, w.policy, u.id as pin,") + \
            " AND p.kind='point' AND p.pid in ("+','.join('?' for _ in batch)+")"
        for row in db.execute(sql,batch):
            try:
                proof=viewer._proof(db,row)
                if not proof['quote'].strip() or len(proof['quote'])>8192:continue
                policy=parse(row['policy'])
                pid=row['pid']
                nodes[pid]=dict(id=pid,sid=row['sid'],pin=row['pin'],claim=row['claim'],quote=proof['quote'],
                                ref=proof['reference'],page=proof['page'],title=policy['title'],
                                category=policy.get('category',''))
            except (KeyError,ValueError,UnicodeError):
                continue
    return nodes


def _pins(nodes,ids):
    # Include the precise text as a digest only. The reader resolves the original on demand.
    return {k:[nodes[k]['sid'],nodes[k]['pin'],code(nodes[k])] for k in sorted(set(ids))}


def _record(viewer,work,key,body):
    try:
        item=parse(body)
        if code(item)!=key: return None
        keys=item['pins']
        live=sources(viewer,work,keys)
        if len(live)!=len(keys) or _pins(live,keys)!=keys:return None
        return dict(id=key,title=item['title'],summary=item['summary'],questions=item['questions'],
                    steps=item['steps'],sources=[live[k] for k in keys],updated=item['updated'])
    except (ValueError,TypeError,KeyError):
        return None


def visible_threads(hub, *, limit=24, sid=None, thread_id=None):
    """A stale, withdrawn, damaged or incomplete relation disappears even before the next maintenance pass."""
    if sid:stamp_id(sid)
    if thread_id:stamp_id(thread_id)
    if type(limit)!=int or not 1<=limit<=100:raise ValueError('脉络展示范围无效')
    rows=[]
    try:
        with store(hub) as db:
            if db is None:return []
            sql="select id,body from threads where active=1"
            args=[]
            if sid:
                sql+=" and id in (select id from ends where sid=?)"
                args.append(sid)
            if thread_id:
                sql+=" and id=?"
                args.append(thread_id)
            with closing(hub.lib.viewer.db()) as work:
                work.execute('begin')
                for row in db.execute(sql+" order by updated desc limit ?",[*args,limit*3]):
                    result=_record(hub.lib.viewer,work,row['id'],row['body'])
                    if result:
                        # Prefer a current expanded edition with the same question. Its withdrawal
                        # must immediately reveal the older, still-supported thread again.
                        refs={r['id'] for r in result['sources']}
                        title=result['title'].strip().casefold()
                        if any(x['title'].strip().casefold()==title and
                               refs < {r['id'] for r in x['sources']} for x in rows):
                            continue
                        rows.append(result)
                        if len(rows)>=limit:break
    except (sqlite3.Error,ValueError,OSError):
        return []
    return rows


def next_cycle(hub,live):
    """Changed editions go first. Expire old edges and rotate even when a candidate is skipped."""
    with store(hub,True) as db:
        row=db.execute("select step from cycle where n=1").fetchone()
        step=row[0] if row else 0
        db.execute("insert or replace into cycle values(1,?)",(step+1,))
        old=dict(db.execute("select sid,pin from watermarks"))
        changed=[s for s in live if old.get(s)!=live[s]]
        # A walk can reach an item outside this pass's seed slice. Validate all referenced
        # publications, including ones not yet recorded by the rotating seed cursor.
        invalid={key for key,sid,pin in db.execute(
            "select distinct e.id,e.sid,e.pin from ends e join threads t using(id) where t.active=1")
            if live.get(sid)!=pin}
        db.executemany("update threads set active=0 where id=?",((key,) for key in invalid))
        db.executemany("delete from watermarks where sid=?",((s,) for s in old if live.get(s)!=old[s]))
        db.execute("delete from attempt where due<? and updated<?",(time.time(),time.time()-30*86400))
    return step,changed


def visited(hub,docs):
    with store(hub,True) as db:
        db.executemany("insert or replace into watermarks values(?,?)",docs.items())


def candidate_key(nodes,candidate,stamp):
    return code(['thread-v1',stamp,_pins(nodes,candidate['ids'])])


def cooling(hub,key):
    with store(hub) as db:
        return db is not None and bool(db.execute(
            "select 1 from attempt where key=? and due>?",(key,time.time())).fetchone())


def _stored(key,body):
    try:
        record=parse(body)
        if code(record)==key and isinstance(record.get('pins'),dict):
            return set(record['pins'])
    except (ValueError,TypeError,AttributeError):
        pass
    return set()


def remembered(hub,key,ids):
    selected=set(ids)
    with store(hub) as db:
        if db is None:return False
        if db.execute("select 1 from attempt where key=? and due>?",(key,time.time())).fetchone():
            return True
        for ident,body in db.execute("select id,body from threads where active=1 order by updated desc limit 128"):
            prior=_stored(ident,body)
            if not prior:continue
            if selected<=prior or (len(prior&selected)>=.85*len(prior|selected) and not prior<selected):
                return True
    return False


def cooldown(hub,key,status):
    now=time.time()
    delay={'deferred':6*3600,'rejected':7*86400,'reviewed':180*86400,'duplicate':7*86400}.get(status,600)
    with store(hub,True) as db:
        db.execute("insert or replace into attempt values(?,?,?,?)",(key,status,now+delay,now))


class DuplicateThread(Exception):
    """Reviewer retained no evidence beyond an existing thread."""


def save(hub, nodes, candidate, verdict, *, stop=None):
    """Re-read all evidence, including counterexamples, after both model calls and before commit."""
    if verdict.get('status')!='reviewed' or not verdict.get('steps'):return None
    ids={pid for step in verdict['steps'] for pid in step['ids']}
    if not ids.issubset(candidate['ids']) or len({nodes[k]['sid'] for k in ids})<3:return None
    if len(verdict['steps'])!=len(verdict['checks']):return None
    for step,check in zip(verdict['steps'],verdict['checks'],strict=True):
        for label in ('','review_'):
            if len(check[label+'spans'])!=len(step['ids']):return None
            if len(check[label+'quotes'])!=len(step['ids']):return None
            for pid,(a,b),q in zip(step['ids'],check[label+'spans'],check[label+'quotes'],strict=True):
                if a<0 or a>=b or b>len(nodes[pid]['quote']) or nodes[pid]['quote'][a:b]!=q:return None
    with store(hub,True) as db, closing(hub.lib.viewer.db()) as work:
        work.execute("begin")
        fresh=sources(hub.lib.viewer,work,candidate['ids'])
        if any(fresh.get(k)!=nodes[k] for k in candidate['ids']):return None
        if stop and stop():return None
        pins=_pins(nodes,ids)
        support=code(pins)
        for ident,body in db.execute("select id,body from threads where support=? and active=1",(support,)):
            if _stored(ident,body):raise DuplicateThread
        parents=[]
        for old in db.execute("select id,body from threads where active=1 order by updated desc limit 128"):
            before=_stored(old['id'],old['body'])
            if not before:continue
            if ids<=before:raise DuplicateThread
            if before<ids:parents.append(old['id'])
        now=time.time()
        # Keep offsets, not duplicate copies of the original quotations.
        checks=[{k:r[k] for k in ('reason','spans','review_spans')} for r in verdict['checks']]
        body=dict(pins=pins,updated=now,checks=checks,parents=parents,
                  **{k:verdict[k] for k in ('title','summary','steps','questions','review_mode','reason')})
        ident=code(body)
        db.execute('insert into threads values(?,?,?,?,1)',(ident,support,compact(body),now))
        db.executemany('insert into ends values(?,?,?,?)',
                       [(ident,k,nodes[k]['sid'],nodes[k]['pin']) for k in ids])
        if stop and stop():raise InterruptedError
        return ident
