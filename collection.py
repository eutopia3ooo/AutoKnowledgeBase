"""One live, versioned catalog shared by the reading room, MCP and maintenance."""
from __future__ import annotations
from collections import Counter
from contextlib import closing
from pathlib import Path
import json,sqlite3,unicodedata,re,itertools
from kb4.archive import ROOT,compact,digest
from intake_lab.workbench import parse,make_ref,stamp_id
from intake_lab.published import Viewer

def normal(s):
    return ' '.join(unicodedata.normalize("NFKC",s).casefold().split())


def fuse(literal,dense,kind,q,offset,limit):
    """Weighted reciprocal ranks, with guaranteed precedence for literal phrase hits."""
    def key(r):
        if kind=='all': return r['sid']
        if kind=='page': return (r['sid'],r['page'])
        return r['sid'],r['reference'],r.get('point_id')
    merged={}
    scores=Counter()
    exact=set()
    for i,r in enumerate(literal):
        k=key(r)
        merged[k]=dict(r,retrieval='lexical')
        scores[k]+=1/(20+i)
        if normal(q) in normal(r["preview"]) or r.get('match_reference'):
            exact.add(k)
    for i,r in enumerate(dense):
        k=key(r)
        scores[k]+=.9/(20+i)
        if k not in merged:
            merged[k]=r
        else:
            merged[k].update(retrieval='hybrid',similarity=r['similarity'])
    ranked=sorted(merged,key=lambda k:(k not in exact,-scores[k]))
    end=offset+limit
    return dict(items=[merged[k] for k in ranked[offset:end]],total=len(ranked),
                next_offset=end if end<len(ranked) else None,retrieval='hybrid')


class Catalog:
    def __init__(self,home,stamp):
        self.viewer=Viewer(home)
        self.stamp=stamp
        self._graph=None
        self.engine=None

    def docs(self,public=True):
        with closing(self.viewer.db()) as db:
            db.execute('begin')
            counts=dict(db.execute("select sid,count(*) from points where state='accepted' and kind='point' group by sid"))
            items=[]
            rows=db.execute("""select p.sid,p.name,p.status,p.updated,p.size,p.identity,p.policy,p.rev,u.id as pub,u.visible
                from papers p left join publications u on u.sid=p.sid order by p.updated desc,p.sid""")
            for r in rows:
                if public and (not r['visible'] or r['status']!='published'):continue
                policy=parse(r['policy']) or {} if r['policy'] else {}
                info=(parse(r['identity']) or {}) if r['identity'] else {}
                items.append(dict(sid=r['sid'],name=r['name'],title=policy.get('title') or r['name'],
                    category=policy.get('category') or '',main_only=bool(policy.get('main_only')),
                    format=info.get('format',''),page_count=info.get('page_count',0),status=r['status'],updated=r['updated'],preview='',topics=policy.get('topic_path') or [],
                    points=counts.get(r['sid'],0),size=r['size'],publication=r['pub'],rev=r['rev']))
            return items

    def get_doc(self,sid):
        stamp_id(sid)
        item=next((r for r in self.docs() if r['sid']==sid),None)
        if not item:raise ValueError('未找到已发布的这一版资料。')
        return item

    def read(self,sid,page=1,offset=0,limit=5000):
        doc=self.get_doc(sid)
        if not 1<=limit<=30000 or offset<0 or page<1:raise ValueError('页码或读取范围无效。')
        with closing(self.viewer.db()) as db:
            db.execute('begin')
            pages={r['n']:r for r in db.execute('select * from active_pages where sid=? order by n',(sid,))}
            if not pages:raise ValueError('找不到可读的页面。')
            if page==1 and 1 not in pages:page=min(pages)
            if page not in pages:raise ValueError('此页不存在。')
            p=pages[page]
            ref=make_ref(sid,page,p['channel'],p['revision'])
            claims=[]
            for x in db.execute("""select p.* from points p join blocks b on p.bid=b.bid
                where p.sid=? and p.state='accepted' and b.n=? order by p.lo""",(sid,page)):
                proof=self.viewer._proof(db,x)
                claims.append({k:proof[k] for k in ('kind','claim','page','reference','quote')})
        t=self.viewer.read(ref)['text']
        if offset>len(t):raise ValueError('超出本页。')
        end=min(offset+limit,len(t))
        return dict(doc=doc,pages=list(pages),page=page,text=t[offset:end],characters=len(t),offset=offset,
                    next_offset=end if end<len(t) else None,reference=ref,claims=claims)

    def find(self,q='',*,category=None,allowed=None,mode='all',kind='all',limit=20,offset=0,lexical=False):
        if mode not in ('all','main_only','full') or not 1<=limit<=100 or offset<0:raise ValueError('无效范围或分页。')
        if kind not in ('all','point','summary','document','page'):raise ValueError('无效的检索范围。')
        q=q.strip()
        if len(q)>512:raise ValueError('检索词一次最多 512 字符。')
        docs={d['sid']:d for d in self.docs() if (allowed is None or d['sid'] in allowed) and
              (not category or d['category']==category) and (mode=='all' or (mode=='main_only')==d['main_only'])}
        items=[]
        def result(d,preview,ref,page,scope):
            return dict(d,preview=preview[:450],reference=ref,page=page,scope=scope)
        if not docs:return dict(items=[],total=0,next_offset=None)
        dense=self.engine.search(q,docs,kind) if q and self.engine and not lexical else []
        if q and kind=='all':
            hits=self.viewer.lookup(q,limit,offset=offset,allowed=set(docs),_all_hits=bool(dense))
            for x in hits:
                if x['sid'] in docs:
                    items.append(dict(result(docs[x['sid']],x['preview'],x['reference'],x['page'],x['scope']),match_offset=x.get('match_offset',0),match_reference=x.get('match_reference')))
            if dense:return fuse(items,dense,kind,q,offset,limit)
            total=self.viewer.matched_total
            return dict(items=items,total=total,next_offset=offset+limit if offset+limit<total else None)
        def matches(text):
            pos=normal(text).find(normal(q))
            if pos<0:return None
            return text[max(pos-60,0):pos+250]
        with closing(self.viewer.db()) as db:
            db.execute('begin')
            for sid,d in docs.items():
                if kind in ('point','summary'):
                    for row in db.execute("select * from points where sid=? and state='accepted' and kind=? order by bid,lo",(sid,kind)):
                        pre=matches(row['claim'])
                        if pre is None:continue
                        x=self.viewer._proof(db,row)
                        items.append(dict(result(d,pre,x['reference'],x['page'],kind),point_id=x['pid']))
                    continue
                for p in db.execute("select * from active_pages where sid=? order by n",(sid,)):
                    ref=make_ref(sid,p['n'],p['channel'],p['revision'])
                    if kind=='page':
                        text=self.viewer._read_page(db,sid,p['n'],p['channel'],p['revision'])
                        pre=matches(text)
                    else:pre=matches(' · '.join(filter(None,[d['title'],d['category'],*d['topics']])))
                    if pre is not None:items.append(dict(result(d,pre if q else '',ref,p['n'],kind),match_offset=max(0,normal(text).find(normal(q))) if kind=='page' else 0))
                    if kind!='page':break
        if dense:return fuse(items,dense,kind,q,offset,limit)
        return dict(items=items[offset:offset+limit],total=len(items),next_offset=offset+limit if offset+limit<len(items) else None)

    def library(self,desk,q='',also=(),facet='',**params):
        facets=desk.views()['facets']
        allowed=None
        if facet:allowed={e['sid'] for f in facets if f['label']==facet for e in f['sources']}
        args={**params,'allowed':allowed}
        alt=list(dict.fromkeys(s.strip() for s in also if s.strip() and s.strip()!=q))
        out=self.find(q,**args)
        if alt:
            # Original is kept first. Merge alternate hits once per source, paginate after deduplication.
            offset=params.get('offset',0);limit=params.get('limit',20)
            found={}
            for word in [q,*alt]:
                if not word:continue
                at=0
                while at is not None:
                    part=self.find(word,**dict(args,offset=at,limit=100))
                    for row in part['items']:found.setdefault(row['sid'],dict(row,query=word))
                    at=part['next_offset']
            out=dict(items=list(found.values())[offset:offset+limit],total=len(found),
                     next_offset=offset+limit if offset+limit<len(found) else None)
        return dict(**out,facets=[f['label'] for f in facets])

    def graph(self,desk=None):
        from similarity import graph
        docs=self.docs()
        cache=ROOT/'本地向量.json'
        key=(cache.stat().st_mtime_ns if cache.is_file() else None,tuple((x['sid'],x['rev'],x['publication']) for x in docs))
        if not self._graph or self._graph[0]!=key:
            self._graph=(key,graph(self.viewer,docs))
        data=self._graph[1]
        edges=list(data['edges']);sids={d['sid'] for d in docs}
        if desk:
            for kept in desk.views()['links']:
                ids=sorted({r['sid'] for r in kept['refs']} & sids)
                for a,b in itertools.combinations(ids,2):
                    edges.append(dict(source=a,target=b,kind='kept',label=kept['text'][:150],score=1))
        return dict(data,nodes=docs,edges=edges)
