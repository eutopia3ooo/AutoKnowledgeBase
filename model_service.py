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
    """CREATE TABLE IF NOT EXISTS progress(
           sid TEXT PRIMARY KEY, token TEXT NOT NULL, expires REAL NOT NULL, started REAL NOT NULL,
           details TEXT NOT NULL)""",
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
    return hub.configure(dict(automation=cfg,maintenance=True,**getattr(args,'budget',{})))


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


def intake_due(hub, seconds=60):
    """Do not start background model work between two receipts or just before a retry."""
    if getattr(hub,'model_busy',None):return True
    cfg=hub.read_settings().get('automation')
    if not cfg:return False
    with _db(hub) as db:
        if db is None or not db.execute("select 1 from sqlite_master where name='dispatch'").fetchone():
            return False
        return bool(db.execute("""select 1 from dispatch where seq>? and
                   (state='running' or (state in ('waiting','retry','pending','deferred') and due<=?)) limit 1""",
                   (cfg['after'],time.time()+seconds)).fetchone())


def summary(hub):
    cfg=hub.settings.get('automation')
    result=dict(enabled=bool(cfg),running=bool(cfg and hub.watching),busy=bool(hub.model_busy),
                mode=('separate_models' if cfg and cfg['review'] and cfg['review']['name'].casefold()!=cfg['primary']['name'].casefold()
                      else 'same_model_fresh_context' if cfg else 'off'),
                waiting=0,retry=0,held=0,tasks=[],nextRetry=None,last=None,error=hub.model_error if cfg else '')
    if not cfg:
        return result
    from kbplus.providers import usage_snapshot
    result.update(callUsage=usage_snapshot(),budget={k:hub.settings.get(k) for k in
                  ('modelWindow','modelWorkers','gapReview','perspectives')})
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
            result['tasks']=_tasks(hub,db,boundary)
            if db.execute("select 1 from sqlite_master where name='progress'").fetchone():
                from intake_lab.workbench import parse
                result['completed']={}
                for key,raw in db.execute("""select d.sid,p.details from dispatch d join progress p using(sid)
                        where d.seq>? and d.state='published' order by d.updated desc limit 12""",boundary):
                    saved=parse(raw)
                    if saved.get('publication'):
                        result['completed'][key]=dict(publication=saved['publication'],archived=saved.get('archived',0))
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


def _tasks(hub,db,boundary):
    from core_flow import approval_target
    from intake_lab.workbench import parse
    if not db.execute("select 1 from sqlite_master where name='progress'").fetchone():
        return []
    rows=db.execute("""select d.*,p.details,p.started from dispatch d left join progress p using(sid)
                where seq>? and state in ('waiting','running','pending','retry','deferred')
                order by (state='running') desc,(state='pending') desc,d.updated desc limit 80""",boundary).fetchall()
    tasks=[]
    with closing(hub.lib.viewer.db()) as work:
        work.execute('begin')
        for row in rows:
            sid=row['sid']
            doc=work.execute("""select p.name,p.policy,p.status,u.visible,u.manifest from papers p
                             left join publications u using(sid) where p.sid=?""",(sid,)).fetchone()
            if not doc or doc['status'] in ('withdrawn','superseded'):
                continue
            info=parse(row['details']) if row['details'] else {}
            visible=doc['status']=='published' and bool(doc['visible'])
            if visible and parse(doc['manifest']).get('core_stage') not in ('original','pending'):
                continue
            if visible:
                snapshot=parse(doc['manifest'])
                if snapshot.get('core_stage')=='pending':
                    info['supplement']=True
                    info['gaps_pending']=len(snapshot.get('gaps_pending',{}))
            if row['state']!='running':
                counts=dict(work.execute("select state,count(*) from points where sid=? group by state",(sid,)))
                info.update(approved=counts.get('accepted',0),pending=counts.get('pending',0)+counts.get('needs_edit',0))
            revision=approval_target(work,sid)
            info.setdefault('stage','queued')
            info.update(sid=sid,state=row['state'],title=(parse(doc['policy']) if doc['policy'] else {}).get('title') or doc['name'],
                        updated=row['updated'],attempts=row['tries'],note=row['note'],readable=visible,
                        canApprove=bool(revision),revision=revision,nextRetry=row['due'] or None)
            if row['started']:
                info['elapsed']=max(0,int((time.time() if row['state']=='running' else row['updated'])-row['started']))
            tasks.append(info)
    return tasks


def sync_approval(hub,sid,status):
    """The workbench is authoritative if a concurrent worker has just stopped or crashed."""
    try:
        with _db(hub,True) as db:
            db.execute("delete from progress where sid=?",(sid,))
            db.execute("update dispatch set state=?,due=?,updated=?,note=? where sid=?",
                       (status,time.time()+30 if status=='pending' else 0,time.time(),'已按用户决定批准',sid))
    except sqlite3.Error:
        pass
    hub.model_awake.set()


def _process(hub,stop,settings):
    """Lease one receipt. Never hold the scheduler database open across model calls."""
    import json,os,threading,uuid
    from intake_lab.workbench import parse
    from pipeline import auto_one
    cfg=settings['automation']
    lost=threading.Event()
    token=uuid.uuid4().hex
    def cancelled():
        if stop.is_set() or lost.is_set():
            return True
        now=hub.read_settings()
        return now.get('automation')!=cfg or now['autoArchive']!=settings['autoArchive']
    with _db(hub,True) as db:
        if cancelled():return False
        more=_collect(hub,db,cfg)
        now=time.time()
        db.execute("""update dispatch set state='retry',due=0,note='恢复上次进度' where state='running'
                      and not exists(select 1 from progress p where dispatch.sid=p.sid and p.expires>?)""",(now,))
        row=db.execute("""select * from dispatch where seq>? and state in ('waiting','retry','pending','deferred')
                       and due<=? order by case state when 'waiting' then 0 when 'retry' then 1 else 2 end,due,seq limit 1""",(cfg['after'],now)).fetchone()
        if not row:return more
        sid=row['sid']
        db.execute("update dispatch set state='running',updated=?,note='' where sid=?",(now,sid))
        db.execute("insert or replace into progress values(?,?,?,?,?)",(sid,token,now+90,now,'{}'))
    finished=threading.Event()
    details={}
    def heartbeat():
        while not finished.wait(20):
            try:
                with _db(hub,True) as db:
                    if not db.execute('update progress set expires=? where sid=? and token=?',
                                      (time.time()+90,sid,token)).rowcount:
                        lost.set()
                        return
            except sqlite3.Error:
                lost.set()
                return
    def report(stage,done,total,**kw):
        if stage=='review_gap' and 'pending' in kw:
            kw['gaps_pending']=kw.pop('pending')
        if stage=='recheck':
            details['supplement']=True
        stage={'review_gap':'gaps','quality_recheck':'quality'}.get(stage,stage)
        details.update(stage=stage,done=done,total=total,**kw)
        with _db(hub,True) as db:
            if not db.execute("update progress set expires=?,details=? where sid=? and token=?",
                              (time.time()+90,json.dumps(details),sid,token)).rowcount:
                lost.set()
                raise RuntimeError("审核已由其他流程完成")
    def pair(endpoint):
        return (endpoint['name'],endpoint['port']) if endpoint else None
    def process():
        with closing(hub.lib.viewer.db()) as work:
            doc=work.execute("""select p.status,p.policy,p.identity,u.manifest from papers p
                             left join publications u using(sid) where p.sid=?""",(sid,)).fetchone()
        if not doc:
            return dict(status='changed')
        state=doc['status']
        phase=parse(doc['manifest']).get('core_stage') if doc['manifest'] else None
        primary=pair(cfg['primary'])
        review=pair(cfg['review']) or primary
        if state=='received':
            return dict(status='waiting',reason='等待原件预检')
        if state=='quality_review':
            from quality_recheck import recover
            pages=parse(doc['identity']).get('ocr_pages',[])
            report('quality',0,len(pages))
            if not recover(hub.w,sid,primary,review,cancelled,report):
                return dict(status='deferred',reason='原页需再次识别，将自动复查。页码 '+', '.join(map(str,pages)))
            state='class_review'
        if state=='published' and phase not in ('original','pending'):
            return dict(status='published',reason='资料已发布')
        if state=='review' and row['state']=='pending':
            from core_flow import resume_legacy
            if resume_legacy(hub.w,sid,cancelled):
                state,phase='published','original'
        if state not in ('class_review','proposed','published'):
            return dict(status='changed',reason='已由其他流程处理或原件存在冲突')
        if not settings['autoArchive'] and parse(doc['policy']).get('main_only'):
            return dict(status='changed',reason='仅主库自动归档已关闭')
        workers=settings.get('modelWorkers',0) or (2 if (os.cpu_count() or 1)>=8 else 1)
        if row['state'] in ('retry','deferred','pending'):
            workers=1
        if phase=='pending':details['supplement']=True
        return auto_one(hub,primary,review,stop=cancelled,allowed={sid},workers=workers,
                        progress=report,recheck=phase=='pending')
    keeper=threading.Thread(target=heartbeat,daemon=True)
    keeper.start()
    hub.model_busy=sid
    try:
        # An in-flight maintenance call may outlive cancellation. Let it finish first.
        from reflection import _SLOT
        if _SLOT.acquire(timeout=60):
            try:
                outcome=process()
            finally:
                _SLOT.release()
        else:
            outcome=dict(status='retry',reason='等待后台推理请求结束。')
    except Exception as exc:
        from pipeline import _error
        outcome=dict(status='retry',reason=_error(exc))
    finally:
        hub.model_busy=None
        finished.set()
        keeper.join(2)
    state=outcome['status']
    if state=='idle':state='changed'
    if state not in END and state!='waiting':state='retry'
    n=row['tries']+int(state!='waiting')
    delay={'waiting':5,'pending':45,'deferred':min(21600,300*2**min(n-1,7)),
           'retry':min(1800,10*2**min(n-1,8))}.get(state,0)
    note=str(outcome.get('reason') or '资料状态已更新')[:300]
    details.update({k:outcome[k] for k in ('approved','pending','repaired','archived','gaps_pending','publication') if k in outcome})
    if state in ('published','pending','retry'):
        details.update(stage={'published':'done','pending':'recheck','retry':'retry'}[state])
    if state=='pending':details['supplement']=True
    with _db(hub,True) as db:
        if not db.execute('update progress set details=?,expires=0 where sid=? and token=?',
                          (json.dumps(details),sid,token)).rowcount:
            return True
        db.execute('update dispatch set state=?,tries=?,due=?,updated=?,note=? where sid=?',
                   (state,n,time.time()+delay if delay else 0,time.time(),note,sid))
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

