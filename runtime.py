"""Local runtime; all mutable paths are created relative to the extracted package."""
from contextlib import closing
from collections import Counter
import threading,secrets,os,sqlite3,time,json,importlib.util,sys
from kb4.archive import ro,ROOT,PACKAGE,PACKAGED,inside,save,get,compact
from intake_lab.workbench import Workbench
from intake_lab.desk import action,overview
from intake_lab.preflight.formats import SUPPORTED
from inbox import Inbox
from collection import Catalog
from kbplus.service import Desk

VERSION='1.0.4'
from enhancements import DEFAULT,validate as validate_enhancements
CONFIG='运行选项.json'
def capabilities():
    available=lambda n:importlib.util.find_spec(n) is not None
    with closing(sqlite3.connect(':memory:')) as c:
        try:c.execute('create virtual table probe using fts5(value)');fts=True
        except sqlite3.OperationalError:fts=False
    return dict(python=sys.version.split()[0],sqlite=sqlite3.sqlite_version,fts5=fts,
                pdf=available('pymupdf'),mcp=available('mcp'),
                semantic=inside('本地向量.json').is_file(),formats=sorted(SUPPORTED))

class Hub:
    def __init__(self):
        if not capabilities()['fts5']:raise RuntimeError('请使用含 SQLite FTS5 的 Python 3.11 或更高版本。')
        if PACKAGED:
            if any((PACKAGE/name).exists() for name in ('运行选项.json','入库工作台','kb.py')):
                raise ValueError('请将完整发布包解压到独立目录，避免覆盖旧库。')
            if ROOT.resolve()!=ROOT:
                raise ValueError('数据目录不能使用链接。')
            ROOT.mkdir(exist_ok=True,mode=0o700)
        if any((ROOT/k).exists() for k in ('分发清单.json','library/current.json','kbplus-manifest.json')):
            raise ValueError('请将空库包解压到独立目录，不能覆盖已有版本。')
        self.lock=threading.RLock()
        self.path=inside(CONFIG)
        if not self.path.exists():
            try:
                with self.path.open('x',encoding='utf8') as f:
                    json.dump(dict(id=secrets.token_hex(16),version=VERSION,autoArchive=True,autoDraft=False,interval=5,
                                   maintenance=False,maintenanceHours=24,automation=None,enhancements=DEFAULT),f,indent=2)
            except FileExistsError:pass
        self.settings=self.read_settings()
        if get(self.path).get("version") in ("1.0.1","1.0.2"):
            # A previously enrolled chat endpoint was authorized only for new arrivals.
            save(self.path,self.settings)
        self.w=Workbench(inside('入库工作台'))
        self.inbox=Inbox(ROOT,self.w,drop_root=PACKAGE)
        self.lib=Catalog(self.w.home,self.settings['id'])
        self.desk=Desk(self.lib,viewer=self.lib.viewer)
        self.watching=False
        self.failure=''
        self.last_scan=None
        self.maintaining=False
        self.maintenance_due=None
        self.maintenance_error=''
        self.model_busy=None
        self.model_error=''
        self.model_awake=threading.Event()
        from semantic import Engine
        self.engine=self.lib.engine=Engine(self)
    def read_settings(self):
        cfg=get(self.path)
        # Old instances keep the operator's chosen intake settings and legacy behavior.
        if cfg.get('version')=='1.0.1':
            cfg.update(version=VERSION,enhancements=dict(DEFAULT,review_links="off"))
        if cfg.get('version') in ('1.0.2','1.0.3'):
            if cfg.get('gapReview')=='balanced':cfg['gapReview']='core'
            cfg['version']=VERSION
        cfg.setdefault('modelWorkers',0)
        cfg.setdefault('gapReview','core')
        cfg.setdefault('modelWindow',24000)
        cfg.setdefault('perspectives','auto')
        cfg.setdefault('enhancements',dict(DEFAULT))
        cfg.setdefault('automation',None)
        cfg.setdefault('maintenance',False)
        cfg.setdefault('maintenanceHours',24)
        self.validate_settings(cfg)
        return cfg
    @staticmethod
    def validate_settings(cfg):
        if not cfg.get('id') or cfg.get('version')!=VERSION:raise ValueError('运行选项版本不一致。')
        if any(type(cfg[k])!=bool for k in ('autoArchive','autoDraft','maintenance')):raise ValueError('自动选项仅支持 true/false')
        if type(cfg['interval'])!=int or not 2<=cfg['interval']<=3600:raise ValueError('扫描间隔应在 2 至 3600 秒。')
        if type(cfg['maintenanceHours'])!=int or not 1<=cfg['maintenanceHours']<=720:
            raise ValueError('维护周期应在 1 至 720 小时。')
        if type(cfg['modelWindow'])!=int or not 4000<=cfg['modelWindow']<=96000:
            raise ValueError('模型正文窗口应在 4000 至 96000 字符之间。')
        if cfg['perspectives'] not in ('auto','local'):
            raise ValueError('侧写可选 auto 或 local。')
        if cfg['gapReview'] not in ('core','balanced','full'):
            raise ValueError('留空复核可选 core、balanced 或 full。')
        if type(cfg['modelWorkers'])!=int or cfg['modelWorkers'] not in (0,1,2):
            raise ValueError('模型并发可选 0 自动、1 串行或 2 并行。')
        validate_enhancements(cfg['enhancements'])
        if cfg['automation'] is not None:
            from model_service import validate
            validate(cfg['automation'])
    def configure(self,values):
        with self.lock:
            v=self.read_settings()
            for k,val in values.items():
                if k not in ('autoArchive','autoDraft','automation','maintenance','maintenanceHours','enhancements','modelWorkers','gapReview','modelWindow','perspectives'):raise ValueError('无法识别该选项。')
                v[k]=val
            self.validate_settings(v)
            save(self.path,v);self.settings=v
            self.engine.configure(v)
            return dict(ok=True,message='已更新设置，对新来件生效。',**v)
    def auto(self,sid):
        d=self.w.describe(sid)
        info=d.get('identity') or {}; policy=d.get('policy') or {}
        main=bool(policy.get('main_only'))
        if (main and not self.settings['autoArchive']) or (not main and not self.settings['automation'] and not self.settings['autoDraft']):
            return '已收件，等待人工编目。'
        if d['status']=='published':return '该版本已在资料库。'
        if d['status']=='failed':return '预检失败，请由 Agent 查看原因和重试。'
        if (d['status'] not in ('proposed','class_review') or d.get('mode_conflict') or info.get('duplicates')
                or info.get('needs_ocr') or info.get('ocr_pages')):
            return '需要核对版本、转写或处理状态，请交由 Agent 复核。'
        if self.settings['automation']:
            self.model_awake.set()
            return '已收件，等待模型处理。'
        # Never invent a category tree. Optional fallback labels appear only after the first import.
        category=policy.get('category') if policy.get('status')!='review' else None
        topics=policy.get('topic_path') if category else None
        self.w.plan(sid,category=category or '未分类',topics=topics or ['待整理'],
                   actor='本地自动收件',reason='无未决版本或转写问题。分类可由 Agent 修订。')
        if main:
            self.w.archive_whole(sid,actor='本地自动收件',reason='来件明确指定仅主库，保留原件与全文，不生成知识点。')
            return '已整篇归档，可以检索全文。'
        self.w.preview_drafts(sid)
        return '已生成原句草稿，请复核后发布。'
    def scan(self,force=False):
        with self.lock:
            self.settings=self.read_settings()
            res=self.inbox.tick(force=force)
            for r in res.get('files',[]):
                if not r.get('sid') or r.get('error'):continue
                try:r['note']=self.auto(r['sid'])
                except (ValueError,KeyError,OSError,RuntimeError,sqlite3.Error) as e:
                    r['note']='待人工处理 '+str(e)[:180]
            self.last_scan=time.time();self.failure=''
            return res
    def upload(self,fields):
        with self.lock:
            self.settings=self.read_settings()
            res=action(self.w,dict(op='upload',name=fields['name'],data=fields['data'],main_only=fields.get('main_only',False)))
            sid=res['sid']
            try:message=self.auto(sid)
            except (ValueError,KeyError,RuntimeError) as exc:message='已接收，待核对 '+str(exc)[:120]
            r=self.w.describe(sid)
            if r['status']=='failed':raise ValueError('已留存原件，预检失败。'+str(r['identity'].get('error','请核对格式。')))
            return dict(ok=True,sid=sid,status=r['status'],message=message)
    def watch(self,stop):
        import maintenance, model_service
        maint=threading.Thread(target=maintenance.worker,args=(self,stop),name='local-maintenance',daemon=True)
        model=threading.Thread(target=model_service.worker,args=(self,stop),name='local-model',daemon=True)
        self.engine.background=True
        indexer=threading.Thread(target=self.engine.worker,args=(stop,),name="local-index",daemon=True)
        indexer.start()
        maint.start()
        model.start()
        self.watching=True
        try:
            while not stop.is_set():
                try:self.scan()
                except Exception as exc:self.failure=str(exc)[:260]
                stop.wait(self.settings['interval'])
        finally:
            self.watching=False
            stop.set()
            self.model_awake.set()
            model.join(timeout=3)
            maint.join()
            indexer.join(timeout=4)
    def home(self):
        import maintenance, model_service
        self.settings=self.read_settings()
        docs=self.lib.docs(False);published=[d for d in docs if d['status']=='published']
        with closing(ro(self.w.home/'收件记录.sqlite')) as db:
            q=[self.inbox._public(row) for row in db.execute('SELECT * FROM tasks ORDER BY created,id')]
            issues=[dict(row) for row in db.execute('SELECT name,error FROM problems ORDER BY updated DESC LIMIT 200')]
        if self.failure:issues.insert(0,dict(name='收件服务',error=self.failure))
        stats=overview(self.lib.viewer)
        for d in stats['sources']:
            if d.get('conflict') or d['status']=='failed':
                issues.append(dict(name=d['name'],error='收录要求冲突' if d.get('conflict') else '预检失败，请核对文件与依赖'))
        self.engine.configure(self.settings)
        features=self.engine.status()
        return dict(enhancements=features,watching=self.watching,scanError=bool(self.failure),lastScan=self.last_scan,interval=self.settings['interval'],
            maintenance=maintenance.summary(self,options=self.settings),automation=model_service.summary(self),
            autoArchive=self.settings['autoArchive'],autoDraft=self.settings['autoDraft'],
            version=VERSION,model={**capabilities(),"semantic":bool(features["indexed"] or inside("本地向量.json").is_file())},recent=docs[:12],queue=q,issues=issues,
            counts=dict(received=len(docs),published=len(published),points=sum(d['points'] for d in published),
                pending=sum(d['status'] not in ('published','withdrawn','superseded','failed') for d in docs),
                drafts=stats['pending_drafts'],instructions=len(q),issues=len(issues),bytes=sum(d['size'] for d in docs)),
            categories=[dict(name=k,count=n) for k,n in Counter(d['category'] for d in published if d['category']).most_common()],
            paths=dict(input=str(PACKAGE/'输入'),only=str(PACKAGE/'输入'/'仅主库'),preinput=str(PACKAGE/'预输入'),data=str(ROOT)))
