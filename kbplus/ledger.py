"""One advisory SQLite file. Committed states are append-only events, independent of the knowledge index."""
from __future__ import annotations
from contextlib import contextmanager
from pathlib import Path
import json,os,sqlite3,stat,zlib
from kb4.archive import ROOT,digest,compact
from .context import now
SCHEMA="""
create table if not exists tasks(id text primary key,lane text,goal text,created text,blob blob,hash text);
create table if not exists replies(batch text primary key,task text references tasks(id),blob blob,hash text,created text);
create table if not exists items(id text primary key,batch text references replies(batch),pos integer,blob blob,hash text);
create table if not exists history(id text references items(id),rev integer,state text,actor text,reason text,at text,primary key(id,rev));
create index if not exists idx_batch on items(batch,pos);
create index if not exists idx_task on replies(task);
"""
def pack(v):
    b=compact(v).encode()
    return zlib.compress(b,4),digest(b)
def unpack(row):
    b=zlib.decompress(row['blob'])
    if digest(b)!=row['hash']:raise ValueError("本地协作记录校验失败。")
    return json.loads(b)
def validate(path,isdir):
    if not os.path.lexists(path):return
    s=path.lstat()
    if (path.resolve()!=path or stat.S_ISLNK(s.st_mode) or getattr(s,'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT
       or (not isdir and (not stat.S_ISREG(s.st_mode) or s.st_nlink!=1))
       or (isdir and not stat.S_ISDIR(s.st_mode))):
        raise ValueError("协作记录仅允许独立目录与本地普通文件。")

class Ledger:
    def __init__(self,home=None):
        self.folder=Path(home or ROOT/'AI协作记录').absolute()
        if self.folder.parent!=ROOT and not self.folder.is_relative_to(ROOT/'studies') and not self.folder.is_relative_to(ROOT/'experiments'):
            raise ValueError('协作区要在项目内。')
        if self.folder.parent==ROOT and self.folder.name!='AI协作记录':
            raise ValueError('请使用独立的协作目录。')
        self.path=self.folder/'建议.sqlite'
    @contextmanager
    def transaction(self,write=False):
        base=ROOT
        for name in self.folder.relative_to(ROOT).parts:
            if name in ('.','..'):raise ValueError('目录无效')
            base=base/name
            if write:base.mkdir(exist_ok=True)
            validate(base,True)
        for suffix in ('','-wal','-shm','-journal'):validate(Path(str(self.path)+suffix),False)
        if not write and not self.path.exists():
            yield None
            return
        db=sqlite3.connect(self.path.as_uri()+('?mode=rwc' if write else '?mode=ro'),uri=True,timeout=8,isolation_level=None)
        try:
            db.row_factory=sqlite3.Row
            db.execute('pragma trusted_schema=off')
            db.execute('pragma foreign_keys=on')
            db.execute('pragma temp_store=memory')
            if write:
                db.execute('pragma synchronous=FULL')
                db.executescript(SCHEMA)
                db.execute('begin immediate')
            else:
                db.execute('pragma query_only=on')
                db.execute('begin')
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:db.close()
    def create(self,packet):
        with self.transaction(True) as db:
            db.execute("insert into tasks values(?,?,?,?,?,?)",
                    (packet['id'],packet['lane'],packet['goal'],packet['created'],*pack(packet)))
        return packet
    def task(self,key):
        with self.transaction() as db:
            r=db.execute("select * from tasks where id=?",(key,)).fetchone() if db else None
            if not r:raise ValueError("任务编号不存在。")
            return unpack(r)
    def save(self,task,reply,proposals,producer):
        stamp=now()
        data,h=pack(reply)
        batch=digest(compact([task['id'],h,producer]).encode())
        with self.transaction(True) as db:
            if db.execute("select 1 from replies where batch=?",(batch,)).fetchone():
                return [r['id'] for r in db.execute('select id from items where batch=? order by pos',(batch,))],True
            db.execute('insert into replies values(?,?,?,?,?)',(batch,task['id'],data,h,stamp))
            keys=[]
            for i,proposal in enumerate(proposals):
                key=digest((batch+'|'+str(i)).encode())
                db.execute("insert into items values(?,?,?,?,?)",(key,batch,i,*pack(proposal)))
                keys.append(key)
            return keys,False
    def review(self,key,state,actor,reason,expected_state=None,expected_rev=None):
        if state not in ('keep','defer','dismiss','pending'):raise ValueError("未知复核状态。")
        if not all(isinstance(v,str) and v.strip() for v in (actor,reason)):
            raise ValueError('复核变更请留下操作者和理由。')
        with self.transaction(True) as db:
            if not db.execute('select 1 from items where id=?',(key,)).fetchone():raise ValueError("未找到建议。")
            r=db.execute('select * from history where id=? order by rev desc limit 1',(key,)).fetchone()
            rev=r['rev'] if r else 0
            was=r['state'] if r else 'pending'
            if expected_rev is not None and rev!=expected_rev or expected_state is not None and expected_state!=was:
                raise ValueError("此建议已被另一个窗口复核，请先刷新。")
            db.execute('insert into history values(?,?,?,?,?,?)',(key,rev+1,state,actor.strip(),reason.strip(),now()))
    def listing(self,key=None,only_kept=False):
        with self.transaction() as db:
            if not db:return [],[]
            tasks=[dict(r) for r in db.execute('select id,lane,goal,created from tasks order by created desc')]
            condition="where i.id=?" if key else "where h.state='keep'" if only_kept else ""
            rows=db.execute("""select i.*,r.task,r.created,t.lane,h.rev,h.state,h.actor,h.reason
                from items i join replies r using(batch) join tasks t on t.id=r.task
                left join history h on i.id=h.id and h.rev=(select max(rev) from history where id=i.id)
                """+condition+" order by r.created desc,i.pos",(key,) if key else ())
            items=[]
            for r in rows:
                item=unpack(r)
                item.update(id=r['id'],task=r['task'],lane=r['lane'],created=r['created'],rev=r['rev'] or 0,
                    state=r['state'] or 'pending',actor=r['actor'] or '',reason=r['reason'] or '')
                if key:
                    item['history']=[dict(x) for x in db.execute('select * from history where id=? order by rev',(key,))]
                    item['raw']=unpack(db.execute('select * from replies where batch=?',(r['batch'],)).fetchone())
                items.append(item)
            return tasks,items


    def snapshot(self,name):
        """Consistent backup of tasks, replies, proposals and all decisions. New targets only."""
        import re
        if not isinstance(name,str) or not re.fullmatch(r'[\w-]{1,64}',name):
            raise ValueError('备份名为 1 至 64 个中文、字母、数字、下划线或短横线。')
        with self.transaction() as db:
            if db is None:raise ValueError('未创建协作记录。')
            with_memory=sqlite3.connect(':memory:')
            try:
                db.backup(with_memory)
                with_memory.row_factory=sqlite3.Row
                with_memory.execute('pragma trusted_schema=off')
                if with_memory.execute('pragma integrity_check').fetchone()[0]!='ok' or with_memory.execute('pragma foreign_key_check').fetchone():
                    raise ValueError('协作记录一致性检查失败。')
                counts={}
                for table in ('tasks','replies','items','history'):
                    counts[table]=with_memory.execute('select count(*) from '+table).fetchone()[0]
                    if table!='history':
                        for r in with_memory.execute('select blob,hash from '+table):unpack(r)
                image=with_memory.serialize()
            finally:with_memory.close()
        dest=self.folder/'备份'
        dest.mkdir(exist_ok=True)
        validate(dest,True)
        target=dest/('建议-'+name+'.sqlite')
        with target.open('xb') as f:
            f.write(image);f.flush();os.fsync(f.fileno())
        if digest(target.read_bytes())!=digest(image):raise ValueError("备份落盘后校验失败。")
        return dict(file=target.name,sha256=digest(image),counts=counts,activated=False)
