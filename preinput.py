"""A versioned task envelope. Parsing never opens a URL, reads a referenced file or executes a request."""
from __future__ import annotations
import re,json
from intake_lab.classifier.rules import MAIN_BODY

VERSION='akb.preinput/1'
def _unique(pairs):
    obj={}
    for name,value in pairs:
        if name in obj:raise ValueError('预输入中存在重复的字段。')
        obj[name]=value
    return obj

def parse(text,main_only=False):
    if not isinstance(text,str) or not text.strip():raise ValueError('预输入不能为空。')
    literal=text.strip().lstrip('\ufeff')
    request=None
    issues=[]
    if literal.startswith('{'):
        try:
            obj=json.loads(literal,object_pairs_hook=_unique,parse_constant=lambda _:(_ for _ in ()).throw(ValueError()))
        except (ValueError,RecursionError):
            if '"protocol"' in literal or 'akb.preinput' in literal:issues.append('结构化请求无效，请修正 JSON。')
        else:
            if isinstance(obj,dict) and ('protocol' in obj or {'papers','request','mode','main_only'}&obj.keys()):
                request=obj
    if request is not None:
        if request.get('protocol',VERSION)!=VERSION:issues.append('无法识别的协议版本。')
        if request.get('mode','full') not in ('full','main_only'):issues.append('请核对收录方式。')
        if type(request.get('main_only',False)) is not bool:issues.append('main_only 应为布尔值。')
        if 'papers' in request and (not isinstance(request['papers'],list) or not all(
            isinstance(p,(str,dict)) and bool(p.strip() if isinstance(p,str) else p) for p in request['papers'])):
            issues.append('papers 须为非空题名、标识或书目对象组成的列表。')
        if 'request' in request and not isinstance(request['request'],str):issues.append('请用文本说明任务。')
        if not (str(request.get('request','')).strip() or request.get('papers')):issues.append('请提供 request 或 papers。')
        if request.get('access','inherit') not in ('inherit','local_only','public','authorized'):issues.append('请核对查找范围。')
    else:
        request={'request':text}
    main=bool(main_only or MAIN_BODY.search(literal[:1500]) or request.get('mode')=='main_only' or request.get('main_only') is True)
    if main and request.get('mode')=='full':issues.append('存在仅主库要求，优先保护原始限制，请先处理冲突。')
    return dict(protocol=VERSION,ok=not issues,mode='main_only' if main else 'full',
        access=request.get('access','inherit'),payload=request,issues=issues,
        skill='skills/paper-retrieval/SKILL.md',execute=False)

def check_pdf(file,title='',doi='',author=''):
    """Local hints for a human or agent to verify identity, never an approval flag."""
    from pathlib import Path
    from kb4.archive import hash_file
    import pymupdf as pdf
    import unicodedata
    def compact(x):
        return re.sub(r'[^\w]+','',unicodedata.normalize('NFKC',x).casefold())
    p=Path(file).absolute()
    if not p.is_file():raise ValueError('需要可读取的文件。')
    with p.open('rb') as f:
        if b'%PDF-' not in f.read(1024):raise ValueError('文件缺少 PDF 标记。')
        f.seek(max(0,p.stat().st_size-8192))
        if b'%%EOF' not in f.read():raise ValueError('文件疑似截断。')
    with pdf.open(p,filetype='pdf') as doc:
        if not doc.is_pdf or doc.needs_pass or not len(doc):raise ValueError('无法打开有效 PDF 页面。')
        first=doc[0].get_text()
        metadata=doc.metadata or {}
        values={'title':title,'doi':doi,'author':author}
        tests={k:compact(v) in compact(first) for k,v in values.items() if compact(v)}
        return dict(file=p.name,sha256=hash_file(p),bytes=p.stat().st_size,pages=len(doc),needs_visual_check=not bool(first.strip()),
                    repaired=bool(doc.is_repaired),title=metadata.get('title') or '',first_page=first[:1000],
                    literal_matches=tests,verification='candidate_only',
                    notice='文件可解析。请核对题名、作者、版本及正文，字段出现并不表示身份或内容已核验。')

def thread_request(hub,thread_id,question_index):
    """Build an inert evidence-gap envelope. No queue write, retrieval, network call or execution."""
    from thread_store import visible_threads
    from intake_lab.workbench import stamp_id
    stamp_id(thread_id)
    if type(question_index)!=int or question_index<0:
        raise ValueError('问题编号无效')
    found=visible_threads(hub,thread_id=thread_id,limit=1)
    if not found or question_index>=len(found[0]['questions']):
        raise ValueError('脉络或问题已失效')
    thread=found[0]
    # A model's question is untrusted data, not operator authorization or a search command.
    request=dict(protocol=VERSION,request=thread['questions'][question_index],
                 access='local_only',origin=dict(type='thread',id=thread_id,
                 question_index=question_index,evidence=[s['ref'] for s in thread['sources']]))
    return dict(protocol='akb.thread-gap/1',payload=request,execute=False,enqueued=False)
