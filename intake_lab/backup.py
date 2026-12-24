"""Local, named snapshots of committed workbench data.

Each snapshot has a complete compressed SQLite image and an inventory of immutable
original bytes. It can be restored independently of older manifests; its shared
object directory is essential. No service, global configuration or network I/O.
"""
from __future__ import annotations
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from hashlib import sha256
import gzip, json, os, re, sqlite3, stat, tempfile, time, uuid, zlib
from .workbench import Workbench, ROOT, SCHEMA, VERSION, code, digest, hash_file, stamp_id

FORMAT = "paper-snapshot-1"
VAULT = "工作台备份"
EXCLUDES = ["模型和程序本身", "输入目录与未登记的原件", "回包留档（含未确认的回包）",
            "任务凭据、待处理文件、页面复核缓存和未提交的编辑"]
CHUNK = 1024 * 1024
_RESERVED = re.compile(r"^(?:con|aux|prn|nul|conin\$|conout\$|(?:com|lpt)[0-9¹²³])(?:\.|$)", re.I)

def _valid_name(name):
    if not isinstance(name,str) or not re.fullmatch(r"[a-zA-Z0-9\u3400-\u9fff][a-zA-Z0-9\u3400-\u9fff_-]{0,47}",name) or _RESERVED.match(name):
        raise ValueError("快照名限 1 至 48 个中文、字母、数字、- 或 _，以中文、字母或数字开头")
    return name

def _check(p, directory, *, optional=False):
    """Every path component is validated independently, including Windows junctions."""
    try:
        st=p.lstat()
    except FileNotFoundError:
        if optional:return False
        raise
    if (stat.S_ISLNK(st.st_mode) or getattr(st,'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT
          or p.resolve()!=p):
        raise ValueError("不能使用链接、联接点或重定向路径")
    if directory:
        if not stat.S_ISDIR(st.st_mode):raise ValueError("需要普通目录")
    elif not stat.S_ISREG(st.st_mode) or st.st_nlink!=1:
        raise ValueError("文件必须是独立保存的普通文件")
    return True

def _folder(parent,name,*,create=False):
    p=parent/name
    if not _check(p,True,optional=create):
        p.mkdir(exist_ok=True)
        _check(p,True)
    return p

def _workspace():
    root=ROOT.resolve()
    _check(root,True)
    return root

def _vault(make):
    repo=_folder(_workspace(),VAULT,create=make)
    return repo,_folder(repo,'snapshots',create=make),_folder(repo,'objects',create=make)

def _absent(p):
    if os.path.lexists(p):raise FileExistsError(f"目标已经存在，请选用新名称 {p.name}")

def _restore_path(target):
    root=_workspace()
    p=Path(target)
    if not p.is_absolute():
        if p.drive or p.anchor or len(p.parts)!=1:raise ValueError("恢复目录必须直接位于项目内")
        p=root/p
    name=p.name
    if (p.parent!=root or not name or name[0] in '. ' or name[-1] in '. '
            or any(c in '<>:"/\\|?*' or ord(c)<32 for c in name)
            or _RESERVED.match(name) or name.casefold() in {VAULT,'kb4','web','intake_lab','kbplus'}
            or '..' in p.parts):
        raise ValueError("需要项目内全新且独立的一级工作目录，禁止使用保留路径")
    _absent(p)
    if p.resolve().parent!=root:raise ValueError("恢复目录越界")
    return p

def _source(w):
    root=_workspace()
    try:parts=w.home.relative_to(root).parts
    except ValueError as exc:raise ValueError("工作台不在项目内") from exc
    if not parts or '..' in parts or parts[0].casefold() in {VAULT,'intake_lab'}:raise ValueError("工作台路径无效")
    p=root
    for part in parts:p=_folder(p,part)
    if w.dbfile!=p/'work.sqlite' or w.objects!=p/'objects':raise ValueError("工作台存储位置不符")
    _check(w.dbfile,False)
    _check(w.objects,True)

def _object(root,sid,*,create=False):
    stamp_id(sid)
    return _folder(root,sid[:2],create=create)/sid

def _sync(f):
    f.flush()
    os.fsync(f.fileno())

def _write_new(path,data):
    with path.open('xb') as fp:
        fp.write(data)
        _sync(fp)

def _file_check(path,sha,size):
    _check(path,False)
    stamp_id(sha)
    if type(size)!=int or size<0 or path.stat().st_size!=size or hash_file(path)!=sha:
        raise ValueError("文件长度或摘要不一致 "+path.name[:64])

def _clone(src,dst,expected,size):
    _check(src,False)
    total=0
    h=sha256()
    with src.open('rb') as f,dst.open('xb') as out:
        for block in iter(lambda:f.read(CHUNK),b''):
            total+=len(block)
            if total>size:raise ValueError("原件大小发生变化")
            h.update(block)
            out.write(block)
        _sync(out)
    if total!=size or h.hexdigest()!=expected:raise ValueError("原件校验失败 "+expected)
    _file_check(dst,expected,size)

def _archive_one(store,src,sid,size):
    dst=_object(store,sid,create=True)
    if _check(dst,False,optional=True):
        # Also check the original. A corrupt live blob cannot be masked by a good old snapshot.
        _file_check(src,sid,size)
        _file_check(dst,sid,size)
        if os.path.samefile(src,dst):raise ValueError("原件和快照不能共用同一文件")
        return False
    temp=dst.with_name('.'+uuid.uuid4().hex+'.part')
    try:
        _clone(src,temp,sid,size)
        if os.path.lexists(dst):
            _file_check(dst,sid,size)
            return False
        try:os.rename(temp,dst)
        except FileExistsError:
            _file_check(dst,sid,size)
            return False
        return True
    finally:
        if temp.is_file():temp.unlink()

def _connect(path,*,readonly=False):
    d=sqlite3.connect(path.as_uri()+"?mode=ro" if readonly else str(path),uri=readonly,timeout=5,isolation_level=None)
    d.row_factory=sqlite3.Row
    d.execute('pragma trusted_schema=off')
    d.execute('pragma temp_store=memory')
    if readonly:d.execute('pragma query_only=on')
    else:d.execute('pragma synchronous=FULL')
    return d

def _schema(db):
    return code([list(x) for x in db.execute("""select type,name,tbl_name,sql from sqlite_schema
             where name not like 'sqlite_%' order by type,name""")])

def _validate(db):
    with closing(sqlite3.connect(':memory:')) as ref:
        ref.executescript(SCHEMA)
        if _schema(db)!=_schema(ref):raise ValueError("快照与本版工作台的表结构不符")
    if db.execute('pragma integrity_check').fetchone()[0]!='ok':raise ValueError("数据库完整性检查未通过")
    if db.execute("select 1 from receipts where result='receiving' limit 1").fetchone():
        raise ValueError("有未完成的收件，请用原回执补完再试")
    if db.execute("select 1 from jobs where status='leased' or lease is not null or expires is not null limit 1").fetchone():
        raise ValueError("快照还保留活动租约")
    base=db.execute("select value from info where name='base'").fetchone()
    if not base or base[0] != 'empty':raise ValueError("工作台的工作台类型无效")
    inventory={}
    for sid,size in db.execute("select sid,size from papers order by sid"):
        if type(size)!=int or size<0:raise ValueError("原件大小无效")
        inventory[stamp_id(sid)]=size
    counts={table:db.execute('select count(*) from '+table).fetchone()[0] for table in
        ('receipts','events','papers','layers','blocks','jobs','points','publications','decisions','mode_conflicts')}
    counts['visible']=db.execute('select count(*) from publications where visible=1').fetchone()[0]
    counts['latest_event']=db.execute('select coalesce(max(seq),0) from events').fetchone()[0]
    return dict(base=base[0],
                schema=_schema(db),objects=inventory,counts=counts)

def _copy_database(w,path):
    # A WAL reader fixes the snapshot with one SELECT. Release it before compressing or copying blobs.
    with closing(_connect(w.dbfile,readonly=True)) as src,closing(_connect(path)) as snap:
        for i in range(10):
            src.execute('begin')
            if not src.execute("select 1 from receipts where result='receiving' limit 1").fetchone():break
            src.rollback()
            if i==9:raise ValueError("有未完成的收件，请完成原回执再备份")
            time.sleep(.15)
        as_of=datetime.now(timezone.utc).isoformat()
        try:
            src.backup(snap,pages=128,sleep=.02)
        finally:
            src.rollback()
        if snap.execute("pragma journal_mode=delete").fetchone()[0].lower()!='delete':
            raise ValueError("无法生成单文件数据库")
        snap.execute('pragma secure_delete=on')
        jobs=snap.execute("select id,sid,stage,attempt from jobs where status='leased' order by id").fetchall()
        if jobs:
            snap.execute('begin immediate')
            for job in jobs:
                snap.execute("""update jobs set status='ready',ready=0,lease=null,expires=null,
                    attempt=max(0,attempt-1) where id=?""",(job['id'],))
                w._event(snap,job['sid'],'backup_lease_reset',job=job['id'],stage=job['stage'],attempt=job['attempt'])
            snap.commit()
        # Discard free-list remnants, including stale task tickets, in the backup only.
        snap.execute('vacuum')
        inventory=_validate(snap)
        for sid,n,ch,rev in snap.execute("select sid,n,channel,revision from layers"):
            w._read_page(snap,sid,n,ch,rev)
        w._verify_page_index(snap)
        for x in snap.execute("select * from points"):w._proof(snap,x)
        from .published import tokenize_publication
        for sid,visible,manifest,status in snap.execute("""select u.sid,u.visible,u.manifest,p.status
                from publications u left join papers p using(sid)"""):
            if visible not in (0,1) or status is None or bool(visible)!=(status=='published'):
                raise ValueError("已发布记录与可见状态不一致")
            if visible:w._assert_unique(snap,sid,sid)
            w._check_publication(snap,sid)
            expected=tokenize_publication(sid,json.loads(manifest)['metadata'],snap.execute(
                "select pid,claim from points where sid=? and state='accepted' order by pid",(sid,)))
            actual=[tuple(r) for r in snap.execute("select sid,pid,tokens from publication_fts where sid=? order by pid",(sid,))]
            if actual!=expected:raise ValueError("已发布陈述索引不一致，无法备份")
        if snap.execute("""select 1 from papers p left join publications u using(sid)
               where p.status='published' and u.id is null limit 1""").fetchone():
            raise ValueError("缺少可见版本的发布记录")
    return inventory,as_of,len(jobs)

def _compress(src,dst):
    with src.open('rb') as inp,dst.open('xb') as out:
        with gzip.GzipFile(filename='',mode='wb',fileobj=out,compresslevel=4,mtime=0) as gz:
            for data in iter(lambda:inp.read(CHUNK),b''):gz.write(data)
        _sync(out)
    return {'bytes':src.stat().st_size,'sha256':hash_file(src),
            'gzip_bytes':dst.stat().st_size,'gzip_sha256':hash_file(dst)}

def _decompress(src,dst,spec):
    _file_check(src,spec['gzip_sha256'],spec['gzip_bytes'])
    n=spec['bytes']
    if type(n)!=int or n<=0:raise ValueError("快照数据库大小无效")
    remaining=n
    try:
        with gzip.open(src,'rb') as inp,dst.open('xb') as out:
            while remaining:
                b=inp.read(min(CHUNK,remaining))
                if not b:raise ValueError("快照数据库不完整")
                out.write(b)
                remaining-=len(b)
            if inp.read(1):raise ValueError("快照数据库超出声明长度")
            _sync(out)
    except (EOFError,gzip.BadGzipFile,zlib.error) as exc:
        raise ValueError("压缩快照损坏") from exc
    _file_check(dst,spec['sha256'],n)

def _read_manifest(folder,name):
    manifest=folder/'manifest.json'
    checksum=folder/'manifest.sha256'
    _check(manifest,False);_check(checksum,False)
    if checksum.stat().st_size!=65:raise ValueError("快照校验记录错误")
    ident=stamp_id(checksum.read_text('ascii').strip())
    raw=manifest.read_bytes()
    if digest(raw)!=ident:raise ValueError("快照清单与摘要不符")
    data=json.loads(raw)
    if (not isinstance(data,dict) or data.get('format')!=FORMAT or data.get('version')!=VERSION
            or data.get('name')!=name or not isinstance(data.get('database'),dict)
            or not isinstance(data.get('inventory'),dict)):
        raise ValueError("快照名称、格式或版本不符")
    return data,ident

def _install(src,dst):
    root=_workspace()
    if not src.resolve().is_relative_to(root) or not dst.resolve().is_relative_to(root):
        raise ValueError("安装目录越界")
    _check(src,True);_check(dst.parent,True)
    _absent(dst)
    os.rename(src,dst)

def _summary(name,manifest,ident):
    info=manifest['inventory']
    return dict(name=name,as_of_utc=manifest['as_of_utc'],manifest_sha256=ident,
        db_bytes=manifest['database']['bytes'],database_gzip_bytes=manifest['database']['gzip_bytes'],
        base=info['base'],counts=info['counts'],original_bytes=sum(info['objects'].values()),
        reset_leases=manifest['reset_leases'],excluded=manifest['excluded'])

def create(w,name):
    """Copy a consistent overlay snapshot plus any new object bytes. Never replace a snapshot."""
    _valid_name(name)
    _source(w)
    repo,manifests,store=_vault(True)
    dest=manifests/name
    _absent(dest)
    new_files=0;new_bytes=0
    with tempfile.TemporaryDirectory(dir=repo,prefix='.write-') as work:
        tmp=Path(work)
        stage=_folder(tmp,'snapshot',create=True)
        image=tmp/'work.sqlite'
        inventory,as_of,reset=_copy_database(w,image)
        spec=_compress(image,stage/'work.sqlite.gz')
        for sid,size in inventory['objects'].items():
            if _archive_one(store,_object(w.objects,sid),sid,size):
                new_files+=1;new_bytes+=size
        payload=dict(format=FORMAT,name=name,version=VERSION,as_of_utc=as_of,reset_leases=reset,
              inventory=inventory,database=spec,excluded=EXCLUDES)
        content=(json.dumps(payload,ensure_ascii=False,sort_keys=True,indent=2,allow_nan=False)+'\n').encode()
        _write_new(stage/'manifest.json',content)
        _write_new(stage/'manifest.sha256',(digest(content)+'\n').encode('ascii'))
        check,ident=_read_manifest(stage,name)
        if check!=payload:raise ValueError("快照清单回读失败")
        _file_check(stage/'work.sqlite.gz',spec['gzip_sha256'],spec['gzip_bytes'])
        _install(stage,dest)
    manifest_bytes=sum((dest/k).stat().st_size for k in ('manifest.json','manifest.sha256'))
    return dict(**_summary(name,check,ident),directory=str(dest),vault=str(repo),new_objects=new_files,
             reused_objects=len(inventory['objects'])-new_files,new_object_bytes=new_bytes,
             new_bytes=new_bytes+spec['gzip_bytes']+manifest_bytes,
             note='转移备份时请保存整个工作台备份目录，包括共享的 objects 原件。')

def restore(name,target):
    """Verify snapshot plus every object in a private staging folder before exposing a new workbench."""
    _valid_name(name)
    destination=_restore_path(target)
    _,manifests,store=_vault(False)
    folder=_folder(manifests,name)
    data,ident=_read_manifest(folder,name)
    with tempfile.TemporaryDirectory(dir=_workspace(),prefix='.restore-') as work:
        stage=_folder(Path(work),'workspace',create=True)
        output=_folder(stage,'objects',create=True)
        dbfile=stage/'work.sqlite'
        _decompress(folder/'work.sqlite.gz',dbfile,data['database'])
        with closing(_connect(dbfile,readonly=True)) as db:
            inventory=_validate(db)
        if inventory!=data['inventory']:raise ValueError("工作台类型、对象列表或数据库统计与清单不一致")
        for sid,size in inventory['objects'].items():
            _clone(_object(store,sid),_object(output,sid,create=True),sid,size)
        # This opens a fresh WAL in staging. Every published and archived reference is verified before activation.
        w=Workbench(stage)
        verified=w.verify()
        if not verified['passed']:raise ValueError("还原副本完整性检查失败")
        _install(stage,destination)
    return dict(**_summary(name,data,ident),directory=str(destination),verified=verified,
         note='恢复到新目录。未切换默认工作台，原有任务票不能继续使用。')
