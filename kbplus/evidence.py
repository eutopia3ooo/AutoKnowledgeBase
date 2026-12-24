"""Evidence is resolved locally, never fetched from model-supplied paths or URLs."""
from __future__ import annotations
import re, sqlite3
from contextlib import closing
from urllib.parse import urlsplit, parse_qs
from kb4.archive import get,digest,compact
from intake_lab.workbench import make_ref

def catalog(lib):
    return lib.stamp

def as_list(value):
    if value is None:return []
    return value if isinstance(value,list) else [value]

def strings(value):
    return list(dict.fromkeys(v.strip() for v in as_list(value) if isinstance(v,str) and v.strip()))

def primary(lib,viewer,source,private):
    if not source:return None,None
    if not isinstance(source,str):raise ValueError("来源请用编号或原件散列。")
    key=source.strip()
    token=key.removeprefix('paper:')
    if not re.fullmatch(r'[a-f0-9]{6,64}',token):raise ValueError("请输入至少六位来源编号。")
    with closing(viewer.db()) as db:
        query='select sid from papers where sid like ?' if private else "select sid from papers join publications using(sid) where visible=1 and status='published' and sid like ?"
        found=[r[0] for r in db.execute(query,(token+'%',))]
    if len(found)!=1:raise ValueError('当前范围内的资料不存在或编号不唯一。')
    return found[0],'paper'

def peek(lib,viewer,ref,*,private=False,limit=700,offset=0):
    """Short excerpt plus immutable reference identity. Private pages cannot back a public overlay."""
    if not isinstance(ref,str) or not ref or len(ref)>1700 or ref!=ref.strip() or '#' in ref:
        raise ValueError("引用格式不符")
    if ref.startswith(('paper://','draft://')):
        draft=ref.startswith('draft://')
        if draft and not private:raise ValueError("待审资料只能在专用工作台查看")
        if not viewer.dbfile.is_file():raise ValueError("找不到论文工作台")
        real=ref.replace('draft://','paper://',1)
        obj=viewer.read(real,archive=draft)
        sid=obj['sid']
        with closing(viewer.db()) as db:
            record=db.execute("""select p.rev,p.work_rev,p.status,u.id,p.policy,u.visible from papers p
              left join publications u using(sid) where p.sid=?""",(sid,)).fetchone()
            if not record:raise ValueError("原件未登记")
            if draft and record['status'] in ('published','withdrawn','superseded'):
                raise ValueError('该草稿不再处于当前待审状态。')
            if not draft and (record['status']!='published' or not record['visible']):raise ValueError("版本已撤回")
            if not db.execute("""select 1 from active_pages where sid=? and n=? and channel=? and revision=?""",
                     (sid,obj['page'],obj['channel'],obj['revision'])).fetchone():raise ValueError('页面已换版')
        from intake_lab.workbench import parse as unpack
        meta=unpack(record['policy'])
        title=meta.get('title') or obj['title']
        cat=meta.get('category','')
        main=meta.get('main_only')
        audit=record['status']
        public=not draft
        level='draft' if draft else 'local_publication'
        params=parse_qs(urlsplit(real).query)
        ident=[sid,obj['revision'],obj['channel'],obj['page'],int(params['start'][0]) if 'start' in params else 0,
               int(params['end'][0]) if 'end' in params else len(obj['text'])]
        support=[]
        if public and 'start' in params:
            with closing(viewer.db()) as db:
                matches=db.execute("select p.kind from points p join blocks b using(bid) where p.sid=? and b.n=? and b.revision=? and p.lo=? and p.hi=? and p.state='accepted'",(sid,obj['page'],obj['revision'],ident[4],ident[5]))
                support=sorted({r[0] for r in matches})
        pin=record['id'] if public else str((record['work_rev'],record['rev']))
    else:raise ValueError("地址仅按本地资料引用解析，其他内容保留为备注。")
    text=obj.get('text','')
    anchor=digest(compact([ident,digest(text.encode())]).encode())
    if not 0<=offset<=len(text):raise ValueError('偏移超出当前文字。')
    value=dict(ref=ref,ok=True,sid=sid,title=title,category=cat,main_only=main,kind=level,audit=audit,
               excerpt=text[offset:offset+limit],characters=len(text),page=obj.get('page'),public=public,
               anchor=anchor,pin=pin)
    if obj.get('page_status'):value['page_status']=obj['page_status']
    if obj.get('warning'):value['warning']=obj['warning']
    value.update(whole_page='start' not in params,support=support)
    return value

def safe_peek(lib,viewer,ref,*,private=False,limit=700):
    try:return peek(lib,viewer,ref,private=private,limit=limit)
    except (KeyError,TypeError,ValueError,IndexError,FileNotFoundError,sqlite3.Error,OverflowError,OSError,RuntimeError) as e:
        return dict(ok=False,ref=ref if isinstance(ref,str) else '',title="待补充或已失效",excerpt="",public=False,
                    error=(str(e) if isinstance(e,ValueError) else "目前无法在本机回读该地址。")[:240])
