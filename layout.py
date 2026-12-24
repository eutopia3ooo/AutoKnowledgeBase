"""A disposable reading order. Original bytes, Unicode offsets, and page revisions never change."""
from __future__ import annotations
import re
from collections import Counter
from math import isfinite
import lines
from pdfview import _source, _region
from intake_lab.workbench import make_ref

_CAPTION = re.compile(r'^(?:(?:supplementary\s+)?(?:fig(?:ure)?\.?|table|scheme|chart|算法|表|图|圖|附图|附表)\s*[A-Z]?\s*(?:\d+(?:[.-]\d+)*|[IVXLCDM]{1,6})[a-z]?(?:[\s:：.、|—–\-]|$))',re.I)
_HEAD = re.compile(r'^(?:(?:\d+\.)*\d+\.?\s+)?(?:abstract|background|introduction|related work|discussion|results|conclusions?|acknowledg[e]?ments?|references|limitations|methods?|methods and materials|materials and methods|摘要|引言|结论|讨论|参考文献|参考资料|第[一二三四五六七八九十\d]+[章节])$',re.I)
_NUM = re.compile(r'^(?:[-–—]?\s*(?:p(?:age)?\.?\s*)?\d{1,5}(?:\s*[/／]\s*\d{1,5})?\s*[-–—]?|[ivxlcdm]{1,6})$',re.I)

def union(boxes):
    return [min(b[0] for b in boxes),min(b[1] for b in boxes),
            max(b[2] for b in boxes),max(b[3] for b in boxes)]

def _matches(line,box):
    a,b,c,d=line
    x,y,u,v=box
    width=max(0,min(u,c)-max(x,a))
    height=max(0,min(d,v)-max(y,b))
    return width*height>=.68*(c-a)*(d-b) or (
        x<=(a+c)/2<=u and y<=(b+d)/2<=v and width>=.72*(c-a))

def _spans(group,text):
    out=[]
    for r in sorted(group,key=lambda r:r['start']):
        if out and not text[out[-1]['end']:r['start']].strip():
            out[-1]['end']=r['end']
        else:out.append(dict(start=r['start'],end=r['end']))
    return out

def _classify(group,normal,height,width):
    first=group[0]
    s=' '.join(r['text'].strip() for r in group).strip().rstrip()
    a,b,c,d=union([r['box'] for r in group])
    size=max(r['size'] for r in group)
    if ((b>height*.9 or d<height*.085) and _NUM.fullmatch(s)) or (
        d<height*.054 and (size<normal*.94 or re.search(r'preprint|doi|copyright|license|版权',s,re.I))
    ) or ((c<width*.065 or a>width*.935) and len(s)<120):
        return 'margin'
    if _HEAD.fullmatch(s.rstrip('.:：')):return 'heading'
    if _CAPTION.match(s) and (len(s)<200 or size<normal or first['bold'] or re.match(
        r'^(?:figure|fig\.?|table)\s+\S{1,5}(?:\s+[A-Z]|[.:|])',s,re.I)):return 'caption'
    if len(s)<180 and (size>=normal*1.17 or (first['bold'] and len(s)<110 and not s.endswith(('.',',','。','；')))
                       or (size>normal*1.025 and re.match(r'^(?:\d+\.)*\d+\.?\s+[A-Z]',s))):return 'heading'
    if re.match(r'^[•●▪◆]\s',s):return 'list'
    return 'paragraph'

def _group(rows,body,normal,width):
    group=[]
    for r in rows:
        if group:
            prev=group[-1];p=prev['box'];q=r['box']
            split=(prev['block']!=r['block'] or bool(body[prev['end']:r['start']].strip())
                   or q[1]-p[3]>normal*.93 or q[1]<p[1]-normal*1.3
                   or (q[0]-p[2]>normal*3.6 and q[1]<p[3])
                   or (q[0]>p[0]+normal*.76 and q[0]<p[0]+normal*3.1
                      and p[2]-p[0]>width*.32 and q[1]>=p[3]-normal*.15
                      and prev['text'].rstrip().endswith(('.','?','!','。','！','？')))
                   or bool(re.match(r'^[•●▪◆]\s',r['text'].strip())))
            if split:
                yield group
                group=[]
        group.append(r)
    if group:yield group

def _order(items,width):
    # A gutter must separate several substantial pieces of prose on BOTH sides.
    # When it doesn't, trust the PDF's own flow. Full-width objects separate column runs.
    def prose(i):return i['kind']=='paragraph' and i['end']-i['start']>46
    def left(i):return i['_rect'][2]<=width*.503
    def right(i):return i['_rect'][0]>=width*.497
    def y(i):return (i['_rect'][1],i['_rect'][0])
    lhs=[i for i in items if prose(i) and left(i)]
    rhs=[i for i in items if prose(i) and right(i)]
    def spans(side):return sum(r['_rect'][3]-r['_rect'][1] for r in side)
    twin=min(spans(lhs),spans(rhs))>=65 and bool(lhs and rhs) and (
        min(max(i['_rect'][3] for i in side) for side in (lhs,rhs))-
        max(min(i['_rect'][1] for i in side) for side in (lhs,rhs))>38)
    if not twin:
        # PDF drawing operators and captions are often stored before the paragraphs.
        # Reinsert figures next to their own captions without scrambling inline arithmetic.
        out=sorted((i for i in items if 'box' not in i),key=lambda i:i['start'])
        for v in sorted((i for i in items if 'box' in i),key=y):
            x,b,u,d=v['_rect']
            around=[]
            for j,p in enumerate(out):
                a,top,c,bot=p['_rect']
                if p['kind']=='caption' and min(c,u)>max(x,a):
                    above=bot<=b+3
                    gap=b-bot if above else top-d
                    if -4<=gap<58:around.append((abs(gap),j+int(above)))
            if around:
                at=min(around)[1]
            else:
                at=next((j for j,p in enumerate(out) if p['kind']!='margin' and p['_rect'][1]>=d-2),len(out))
            out.insert(at,v)
        return out
    result=[]
    run=[]
    def flush():
        result.extend(sorted(run,key=lambda x:(0 if left(x) else 1,*y(x))))
        run.clear()
    for i in sorted(items,key=y):
        if left(i) or right(i):run.append(i)
        else:
            flush()
            result.append(i)
    flush()
    return result

def build(pdf,pg,body,rows,visuals,sid,page):
    width,height=pg.cropbox.width,pg.cropbox.height
    histogram=Counter()
    for r in rows:histogram[round(r['size']*2)/2]+=len(r['text'].strip())
    normal=histogram.most_common(1)[0][0] if histogram else 10.
    normal=max(6.,min(24.,normal))
    visible=[r for r in rows if r['text'].strip()]
    items=[]
    for v in visuals[:50]:
        rect=pdf.Rect(v['box']) & pdf.Rect(0,0,width,height)
        if rect.is_empty or not all(isfinite(f) for f in rect) or rect.width<3 or rect.height<3:continue
        norm=(rect*pg.rotation_matrix)&pg.rect
        if norm.is_empty:continue
        box=[max(0.,min(1.,n/(pg.rect.width if j%2==0 else pg.rect.height))) for j,n in enumerate(norm)]
        affected=[r for r in visible if _matches(r['box'],rect)]
        used={r['start'] for r in affected}
        visible=[r for r in visible if r['start'] not in used]
        spans=_spans(affected,body)
        at=next((r['start'] for r in visible if r['box'][1]>=rect.y1),len(body))
        items.append(dict(kind=v['kind'],_rect=list(rect),box=box,ranges=spans,
            start=spans[0]['start'] if spans else at,end=spans[-1]['end'] if spans else at,
            visual_reference=_region(sid,page,box)))
    for group in _group(visible,body,normal,width):
        kind=_classify(group,normal,height,width)
        items.append(dict(kind=kind,start=group[0]['start'],end=group[-1]['end'],
                          _rect=union([r['box'] for r in group])))
    ordered=_order(items,width)
    for i in ordered:del i['_rect']
    return ordered

def reflow(lib,sid,page):
    with _source(lib,sid,page,text=True) as (pdf,pg,channel,revision,body):
        answer=dict(reference=make_ref(sid,page,channel,revision),page=page,blocks=[],characters=len(body),
                    width=pg.rect.width,height=pg.rect.height)
        if channel!='native' or len(body)>90000:
            answer['notice']='保留本页转写，不推测图文坐标。'
            return answer
        rows=lines.extract(pg,body)
        if not rows and body.strip():
            answer['notice']='文字与原图未逐字对齐，保留原有文字顺序。'
            return answer
        from figures import detect
        visuals=detect(pg,rows)
        answer['blocks']=build(pdf,pg,body,rows,visuals,sid,page)
        return answer
