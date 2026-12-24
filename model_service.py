"""One opt-in model consumer per local workspace. No keys, timers or global services."""
from __future__ import annotations

import http.client
import sqlite3
import time
from contextlib import closing, contextmanager

JOURNAL = "入库工作台/模型处理.sqlite"
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS cursor(start INTEGER PRIMARY KEY,seq INTEGER NOT NULL)",
    """CREATE TABLE IF NOT EXISTS dispatch(
           sid TEXT PRIMARY KEY, seq INTEGER NOT NULL, state TEXT NOT NULL, tries INTEGER NOT NULL,
           due REAL NOT NULL, updated REAL NOT NULL, note TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS model_queue ON dispatch(state,due,seq)",
)
END = ('published','deferred','pending','changed')


def validate(config):
    if (not isinstance(config,dict) or set(config)!={'primary','review','after'}
            or type(config['after']) is not int or config['after']<0):
        raise ValueError('模型接入记录无效。请核对运行选项。')
    for endpoint in [config['primary']]+([] if config['review'] is None else [config['review']]):
        if not (isinstance(endpoint,dict) and set(endpoint)=={'name','port'}
                and isinstance(endpoint['name'],str) and endpoint['name'].strip()==endpoint['name']
                and 0<len(endpoint['name'])<=145 and endpoint['name'].isprintable()
                and '://' not in endpoint['name'] and type(endpoint['port']) is int and 1<=endpoint['port']<=65535):
            raise ValueError('需要本机模型名称和 1 至 65535 的服务端口。请勿填入密钥或网址。')


def attach(hub,args):
    """The explicit deploy switch is the entire enrollment operation. Probe without materials."""
    old=hub.read_settings()['automation']
    if args.disconnect_model:
        return hub.configure({'automation':None})
    if not args.model:
        return
    cfg=dict(primary=dict(name=args.model,port=args.model_port),
             review=dict(name=args.review_model,port=args.review_port) if args.review_model else None,
             after=old['after'] if old else 0)
    validate(cfg)
    from kbplus.providers import local_chat
    from pipeline import _json
    for endpoint in [cfg['primary']]+([cfg['review']] if cfg['review'] and cfg['review']!=cfg['primary'] else []):
        try:
            reply=local_chat(endpoint['name'],endpoint['port'],[
                dict(role='system',content='你正在检查结构化输出。只返回 JSON 对象 {"ready":true}。'),
                dict(role='user',content='{"task":"probe","ready":true}')],timeout=45)
            if _json(reply).get('ready') is not True:
                raise ValueError()
        except Exception as exc:
            raise ValueError('本机模型端口 '+str(endpoint['port'])+' 未通过 JSON 连通测试（'+type(exc).__name__+'）。保留原设置。') from None
    # Capture the initial activation boundary after both probes. Rebinding an
    # existing consumer retains its queue, including requests in backoff.
    if not old:
        with closing(hub.lib.viewer.db()) as db:
            cfg['after']=db.execute('SELECT coalesce(max(seq),0) FROM events').fetchone()[0]
    return hub.configure(dict(automation=cfg,maintenance=True))


@contextmanager
def _db(hub,write=False):
    path=hub.inbox._path(JOURNAL)
    if not write and not path.exists():
        yield None
        return
    for ext in ('-wal','-shm','-journal'):
        hub.inbox._path(JOURNAL+ext)
    uri=path.as_uri()+('?mode=rwc' if write else '?mode=ro')
    with closing(sqlite3.connect(uri,uri=True,timeout=.4,isolation_level=None)) as db:
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA trusted_schema=OFF')
        if write:
            db.execute('BEGIN IMMEDIATE')
            for sql in SCHEMA:
                db.execute(sql)
        else:
            db.execute('PRAGMA query_only=ON')
        try:
            yield db
            if write:
                db.commit()
        except BaseException:
            if write:
                db.rollback()
            raise


def summary(hub):
    cfg=hub.settings.get('automation')
    result=dict(enabled=bool(cfg),running=bool(cfg and hub.watching),busy=bool(hub.model_busy),
                mode=('separate_models' if cfg and cfg['review'] and cfg['review']['name'].casefold()!=cfg['primary']['name'].casefold()
                      else 'same_model_fresh_context' if cfg else 'off'),
                waiting=0,retry=0,held=0,nextRetry=None,last=None,error=hub.model_error if cfg else '')
    if not cfg:
        return result
    result.update(model=cfg['primary']['name'],reviewer=(cfg['review'] or cfg['primary'])['name'])
    try:
        with _db(hub) as db:
            if db is None or not db.execute("SELECT 1 FROM sqlite_master WHERE name='dispatch'").fetchone():
                return result
            boundary=(cfg['after'],)
            for state,count,due in db.execute("""SELECT state,count(*),min(due) FROM dispatch
                                   WHERE seq>? AND state IN ('waiting','retry','pending','deferred') GROUP BY state""",boundary):
                if state in ('pending','deferred'):
                    result['held']+=count
                else:
                    result[state]=count
                if state=='retry':
                    result['nextRetry']=due
            last=db.execute("""SELECT sid,state,updated,note FROM dispatch
                          WHERE seq>? AND tries>0 ORDER BY updated DESC LIMIT 1""",boundary).fetchone()
            if last:
                result['last']=dict(last)
    except (sqlite3.Error,OSError,ValueError):
        result['error']='模型任务记录暂时不可读。'
    return result


def _collect(hub,db,cfg):
    """Advance a durable event cursor. A crash after receiving still leaves a discoverable receipt."""
    start=cfg['after']
    row=db.execute("SELECT seq FROM cursor WHERE start=?",(start,)).fetchone()
    with closing(hub.lib.viewer.db()) as work:
        events=work.execute('SELECT seq,sid,kind FROM events WHERE seq>? ORDER BY seq LIMIT 512',
                            (row[0] if row else start,)).fetchall()
    if events:
        db.executemany("INSERT OR IGNORE INTO dispatch VALUES(?,?,'waiting',0,0,?,'')",
            [(sid,seq,time.time()) for seq,sid,kind in events if kind=='received'])
        db.execute("DELETE FROM cursor WHERE start!=?",(start,))
        db.execute("INSERT OR REPLACE INTO cursor VALUES(?,?)",(start,events[-1][0]))
    return len(events)==512


def _process(hub,stop,settings):
    """Only lock the dispatch journal during inference. Intake and reads use separate databases."""
    cfg=settings['automation']
    def cancelled():
        now=hub.read_settings() if not stop.is_set() else {}
        return now.get('automation')!=cfg or now.get('autoArchive')!=settings['autoArchive']
    with _db(hub,True) as db:
        if cancelled():
            return False
        more=_collect(hub,db,cfg)
        row=db.execute("""SELECT * FROM dispatch WHERE seq>? AND state IN ('waiting','retry')
                          AND due<=? ORDER BY due,seq LIMIT 1""",(cfg['after'],time.time())).fetchone()
        if not row:
            return more
        sid=row['sid']
        with closing(hub.lib.viewer.db()) as work:
            doc=work.execute("SELECT status,policy FROM papers WHERE sid=?",(sid,)).fetchone()
        state=doc['status'] if doc else None
        if state=='received':
            db.execute("UPDATE dispatch SET due=? WHERE sid=?",(time.time()+5,sid))
            return True
        from intake_lab.workbench import parse
        from pipeline import auto_one
        def pair(endpoint):
            return (endpoint['name'],endpoint['port']) if endpoint else None
        if state not in ('class_review','proposed'):
            # Also covers an earlier COMMIT followed by a crash before journal update.
            code='published' if state=='published' else 'deferred' if state in (
                'quality_review','identity_review','failed') else 'changed'
        elif not settings['autoArchive'] and parse(doc['policy']).get('main_only'):
            code='deferred'
        else:
            hub.model_busy=sid
            try:
                outcome=auto_one(hub,pair(cfg['primary']),pair(cfg['review']),stop=cancelled,allowed={sid})
                code=outcome['status']
                if code=='idle':
                    code='deferred'
            except (ValueError,OSError,sqlite3.Error,RuntimeError,http.client.HTTPException):
                code='retry'
            finally:
                hub.model_busy=None
        if code not in END:
            code='retry'
        if cancelled() and code!='published':
            return False
        n=row['tries']+1
        due=time.time()+min(1800,10*2**min(n-1,8)) if code=='retry' else 0
        note={'published':'已发布','pending':'已有草稿，待核对','changed':'已由其他流程处理或资料已变化',
              'deferred':'需核对原件、版本、模式或模型判断','retry':'模型处理暂未完成，将自动重试。'}[code]
        db.execute('UPDATE dispatch SET state=?,tries=?,due=?,updated=?,note=? WHERE sid=?',
                   (code,n,due,time.time(),note,sid))
        return True


def worker(hub,stop):
    """Started and stopped by the service. Network errors never trigger fallback publication."""
    while not stop.is_set():
        wait=2
        try:
            opts=hub.read_settings()
            if opts['automation'] and _process(hub,stop,opts):
                wait=.05
            hub.model_error=''
        except Exception as exc:
            hub.model_error='模型任务暂缓（'+type(exc).__name__+'），稍后重试。'
            wait=10
        if not stop.is_set():
            hub.model_awake.wait(wait)
            hub.model_awake.clear()

