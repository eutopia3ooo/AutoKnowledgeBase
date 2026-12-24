"""Local durable handoff. Model-facing files have no lease tokens or publication privileges."""
from __future__ import annotations
from .workbench import Workbench,code,digest,stamp_id,nonempty
from contextlib import closing
from pathlib import Path
import json,os,re,time,sqlite3
from functools import lru_cache

def inside(home,*names):
    root=Path(home).resolve()
    path=root
    for name in names:
        if str(name) in ('','.','..') or any(x in str(name) for x in '/\\:'):raise ValueError('目录无效')
        path=path/name
        if path.is_symlink() or getattr(path,'is_junction',lambda:False)() or path.resolve().parent!=path.parent:
            raise ValueError('处理中目录不能链接到其他位置')
        path.mkdir(exist_ok=True)
    return path

def _json(value):
    return (json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode()
def _unique(p,b):
    if p.is_symlink() or p.resolve().parent!=p.parent:raise ValueError('输出位置异常')
    if p.exists():
        if p.read_bytes()!=b:raise ValueError('已有同名文件，内容不同')
    else:
        import uuid
        tmp=p.parent/('stage-'+uuid.uuid4().hex+'.part')
        try:
            with tmp.open('xb') as f:
                f.write(b);f.flush();os.fsync(f.fileno())
            try:
                if os.name=='nt':os.rename(tmp,p)
                else:os.link(tmp,p)
            except FileExistsError:
                if p.read_bytes()!=b:raise ValueError('同名文件冲突')
        finally:
            if tmp.exists():tmp.unlink()
    return p

def _read(p):
    if p.is_symlink() or p.resolve().parent!=p.parent or not p.is_file():raise ValueError('任务文件无效')
    return json.loads(p.read_bytes())
def _ticket(w,key):
    name=stamp_id(key)
    p=inside(w.home,'任务凭据')/(name+'.json')
    t=_read(p)
    if code(t)!=name:raise ValueError('工作票内容不符')
    return t
def take(w,stage='packet',sid=None,*,ocr=False,lines=False):
    if lines and stage!='packet':raise ValueError('原文行号只适用于正文任务')
    if stage not in ('packet','ocr'):raise ValueError('阶段无效')
    if ocr and stage!='ocr':raise ValueError('仅可为待核原页生成转写建议')
    t=w.claim(stage,w.resolve(sid) if sid else None)
    if not t:return dict(taken=False,stage=stage)
    try:
        key=code(t)
        _unique(inside(w.home,'任务凭据')/(key+'.json'),_json(t))
        folder=inside(w.home,'待处理',key)
        obj=w.packet(t)
        request=_unique(folder/'任务.json',_json(obj))
        res=dict(taken=True,key=key,expires_unix=t['expires'],request=str(request),source_id=t['sid'],stage=stage)
        if stage=='packet':
            reply={k:obj[k] for k in ['job','work_rev','source_id']}
            reply['blocks']=[dict(bid=b['bid'],claims=[],reason='') for b in obj['blocks']]
            res['template']=str(_unique(folder/'回复模板.json',_json(reply)))
            res['blocks']=len(obj['blocks'])
            if lines:
                from .lineform import write_brief
                res.update(write_brief(w,key))
        else:
            res['page']=obj['page']
            res.update(propose(w,t,folder,ocr))
        return res
    except Exception as exc:
        try:w.fail(t,'导出失败 '+str(exc)[:180])
        except (ValueError,sqlite3.Error):pass
        raise

@lru_cache(maxsize=1)
def _engine():
    import cv2,rapidocr_onnxruntime
    cv2.setNumThreads(1)
    return rapidocr_onnxruntime.RapidOCR(intra_op_num_threads=2,inter_op_num_threads=1,use_cls=False)

def propose(w,t,folder,ocr):
    """Offer a local transcription without requiring any automatic recognition package."""
    from .preflight.formats import MEDIA
    sid=t['sid']
    n=int(t['target'])
    info=w.describe(sid)['identity']
    fmt=info['format']
    media=info.get('media','document')
    result=dict(requires_review=True,media=media,format=fmt)
    raw=w.original(sid)
    if fmt=='pdf':
        import pymupdf
        from .preflight import _PDF_LOCK
        with _PDF_LOCK,pymupdf.open(stream=raw,filetype='pdf') as doc:
            page=doc[n-1]
            scale=1850/max(page.rect.width,page.rect.height)
            image=page.get_pixmap(matrix=pymupdf.Matrix(scale,scale),alpha=False)
            raw=image.tobytes('png')
            result['image']=str(_unique(folder/'原页.png',raw))
    else:
        # Agents read the immutable object once. They return only a proposal under the current ticket.
        result['original']=str(w.objects/sid[:2]/sid)
        if fmt in MEDIA and media=='image':result['image']=result['original']
    lines=[]
    meta=dict(source_id=sid,page=n,media=media,format=fmt,engine='manual',approved=False)
    if ocr and media in ('image','pdf'):
        try:
            from importlib.metadata import version
            import cv2,numpy as np
            data=cv2.imdecode(np.frombuffer(raw,dtype=np.uint8),cv2.IMREAD_GRAYSCALE)
            if data is None:raise ValueError('image_decode')
            found,_=_engine()(data,use_cls=False,text_score=.63)
            for box,txt,confidence in found or []:
                if txt.strip():lines.append(dict(text=txt.strip(),confidence=round(float(confidence),6),
                        corners=[[round(float(x),2),round(float(y),2)] for x,y in box]))
            meta.update(engine='RapidOCR',package=version('rapidocr-onnxruntime'),width=data.shape[1],
                        height=data.shape[0],image_sha256=digest(raw))
        except Exception as exc:
            lines=[]
            result['warning']='本地自动识别未启用或读取失败，可直接手工转写。'
            meta.update(engine='manual',recognition_error=type(exc).__name__)
    if media in ('audio','video'):
        result['warning']='可核对后导入纯文本或含时间码的字幕，保留原始时间码。'
    text='\n'.join(v['text'] for v in lines)
    meta.update(lines=lines,transcript_sha256=digest(text.encode()))
    result.update(proposal=str(_unique(folder/'建议.txt',text.encode())),boxes=str(_unique(folder/'识别记录.json',_json(meta))),
                  lines=len(lines),characters=len(text))
    return result

def input_bytes(path,maxlen=12800000):
    f=Path(path).absolute()
    if not f.is_file() or f.is_symlink() or f.stat().st_size>maxlen:raise ValueError('需要有效的本地文件，或文件超过处理上限')
    data=f.read_bytes()
    if len(data)>maxlen:raise ValueError('输入过大')
    return data

def submit(w,key,record,actor,*,salvage=False):
    t=_ticket(w,key)
    if t['stage']!='packet':raise ValueError('该票不能提交正文')
    obj=dict(key=key,record=record,actor=actor,salvage=salvage,stage='packet')
    return _deliver(w,t,obj)
def approve_page(w,key,text,actor,note,*,confirmed=False,blank=False):
    t=_ticket(w,key)
    if not confirmed:raise ValueError('请先逐页复核原图，再明确确认')
    if t['stage']!='ocr':raise ValueError('该票不能提交原页')
    obj=dict(key=key,text=text,actor=actor,note=note,confirmed=confirmed,blank=blank,stage='ocr')
    return _deliver(w,t,obj)
def _deliver(w,t,obj):
    # Stash the exact reply before touching the database. A network model call is never required by recovery.
    uid=code(obj)
    stash=inside(w.home,'回包留档',obj['key'])
    _unique(stash/(uid+'.json'),_json(obj))
    if obj['stage']=='packet':
        res=w.submit(t,obj['record'],producer=obj['actor'],salvage=obj['salvage'])
    else:
        res=w.submit_ocr(t,obj['text'],actor=obj['actor'],note=obj['note'],confirmed=obj['confirmed'],blank=obj['blank'])
    _unique(stash/(uid+'.ok'),_json(dict(job=t['id'],saved=uid)))
    return dict(saved=uid,**res)
def retry_delivery(w,key,uid):
    t=_ticket(w,key)
    filename=inside(w.home,'回包留档',key)/(stamp_id(uid)+'.json')
    obj=_read(filename)
    if code(obj)!=uid or obj['key']!=key:raise ValueError('留档校验失败')
    return _deliver(w,t,obj)
def unacknowledged(w):
    pending=[]
    for f in inside(w.home,'回包留档').glob('*/*.json'):
        if not f.with_suffix('.ok').exists():
            pending.append(dict(key=f.parent.name,saved=f.stem))
    return pending
def reject(w,key,reason):
    t=_ticket(w,key)
    return dict(state=w.fail(t,nonempty(reason,'失败原因',1200)))
def files_in(w):
    folder=inside(w.home,'输入')
    def iterate(current):
        for path in sorted(current.iterdir()):
            if path.name.startswith(('.','~$')) or path.is_symlink() or getattr(path,'is_junction',lambda:False)():continue
            if path.is_dir():yield from iterate(path)
            elif path.is_file() and path.suffix.casefold() not in ('.part','.tmp','.download','.crdownload'):
                yield path
    return iterate(folder)
def scan(w):
    rows=[]
    for path in files_in(w):
        try:
            before=path.stat();b=path.read_bytes()
            now=path.stat()
            if before.st_size!=len(b) or now.st_mtime_ns!=before.st_mtime_ns:raise ValueError('文件仍在写入')
            rel=path.relative_to(w.home/'输入')
            # Do not persist full private paths. A repeated scan of one unchanged drop is the same receipt.
            folder=next((s for s in rel.parts[:-1] if w._only(s)),path.parent.name)
            rid=code(['input',rel.as_posix(),digest(b)])
            rows.append(dict(name=path.name,**w.receive(b,path.name,folder=folder,receipt=rid)))
        except (OSError,ValueError,sqlite3.Error) as exc:
            rows.append(dict(name=path.name,error=str(exc)[:200]))
    return dict(files=rows,inspected=w.inspect_pending(limit=max(200,len(rows))))
