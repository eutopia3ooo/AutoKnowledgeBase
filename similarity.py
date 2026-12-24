"""Corpus-derived links. Weak edges are navigation aids, never evidence."""
from __future__ import annotations
from collections import Counter,defaultdict
from contextlib import closing
from itertools import combinations
import re,math,unicodedata,http.client,json,os
from kb4.archive import ROOT,inside,save,get,compact,digest

CACHE='本地向量.json'
def sample(viewer,d):
    with closing(viewer.db()) as db:
        db.execute('begin')
        pages=list(db.execute("""select a.* from active_pages a join publications p using(sid)
             join papers w using(sid) where a.sid=? and p.id=? and p.visible=1 and w.status='published' order by a.n""",
             (d['sid'],d['publication'])))
        if not pages:raise ValueError('原文版本已改变，请刷新。')
        ix=sorted({round(i*(len(pages)-1)/min(7,max(len(pages)-1,1))) for i in range(min(8,len(pages)))})
        parts=[d['title']]
        for i in ix:
            r=pages[i];t=viewer._read_page(db,d['sid'],r['n'],r['channel'],r['revision'])
            parts.append(t if len(t)<=2400 else t[:1100]+' '+t[len(t)//2-300:len(t)//2+300]+' '+t[-700:])
    return '\n'.join(parts)
def words(t):
    for w in re.findall(r'[\u3400-\u9fff]+|[^\W\d_][\w-]*',unicodedata.normalize('NFKC',t).casefold()):
        if w and '\u3400'<=w[0]<='\u9fff':
            yield from (w[i:i+2] for i in range(len(w)-1))
        elif len(w)>2:yield w

def unit(v):
    if not isinstance(v,list) or not v or len(v)>32768 or not all(type(x) in (int,float) and math.isfinite(x) for x in v):
        raise ValueError('向量格式无效。')
    norm=math.sqrt(sum(x*x for x in v))
    if not norm or not math.isfinite(norm):raise ValueError('向量为空或无效。')
    return [x/norm for x in v]
def request_vector(text,model,port):
    if not model.strip() or type(port)!=int or not 1<=port<=65535:raise ValueError('需要本机端口和模型。')
    conn=http.client.HTTPConnection('127.0.0.1',port,timeout=90)
    try:
        conn.request('POST','/v1/embeddings',body=compact(dict(model=model,input=text)).encode(),headers={'Content-Type':'application/json'})
        res=conn.getresponse()
        if res.status!=200:raise ValueError('本机向量服务未完成，HTTP '+str(res.status))
        obj=json.loads(res.read(2**20))
        return unit(obj['data'][0]['embedding'])
    finally:conn.close()
def build(lib,model,port):
    result={}
    f=inside(CACHE)
    prev=get(f) if f.exists() else {}
    saved=prev.get('vectors',{}) if prev.get('model')==model and prev.get('port')==port else {}
    n=0;dim=None
    docs=lib.docs()
    for d in docs:
        body=sample(lib.viewer,d)
        text=(body if len(body)<3300 else body[:1600]+'\n'+body[len(body)//2-450:len(body)//2+450]+'\n'+body[-750:])
        sign=digest(text.encode())
        old=saved.get(d['sid'],{})
        if old.get('digest')==sign:
            vec=unit(old['vector'])
        else:
            vec=request_vector(text,model,port);n+=1
        if dim and dim!=len(vec):raise ValueError('模型返回向量维度不一致。')
        dim=len(vec)
        result[d['sid']]=dict(publication=d['publication'],vector=vec,digest=sign)
    if docs!=lib.docs():raise ValueError('生成期间资料已变化，请重试。')
    save(f,dict(model=model,port=port,vectors=result))
    lib._graph=None
    return dict(documents=len(result),refreshed=n,dimensions=dim,model=model)

def dense(docs):
    f=inside(CACHE)
    if not f.is_file():return {},{}
    raw=get(f);data=raw['vectors']
    return raw,{d['sid']:unit(data[d['sid']]['vector']) for d in docs
        if data.get(d['sid'],{}).get('publication')==d['publication'] and d['sid'] in data}
def nearest(lib,text,model,port,limit=10):
    docs=lib.docs()
    meta,vecs=dense(docs)
    if not vecs or meta['model']!=model or meta['port']!=port:raise ValueError('请先使用相同模型和端口构建本机向量索引。')
    query=request_vector(text,model,port)
    scored=[dict(d,score=round(sum(a*b for a,b in zip(query,vecs[d['sid']],strict=True)),6)) for d in docs if d['sid'] in vecs]
    return dict(items=sorted(scored,key=lambda x:-x['score'])[:limit],indexed=len(vecs))
def graph(viewer,docs):
    # No category labels, tags, AI replies or old links enter the feature computation.
    n=len(docs)
    freq=Counter();terms={}
    for d in docs:
        c=dict(Counter(words(sample(viewer,d))).most_common(900))
        terms[d['sid']]=c;freq.update(c.keys())
    postings=defaultdict(list)
    for sid,t in terms.items():
        w={s:(1+math.log(v))*(math.log((n+1)/(freq[s]+1))+0.25) for s,v in t.items()}
        length=math.sqrt(sum(x*x for x in w.values())) or 1
        for s,v in w.items():
            if freq[s]<=max(32,n*.25):postings[s].append((sid,v/length))
    scores=Counter()
    for post in postings.values():
        for (a,u),(b,v) in combinations(post,2):scores[a,b]+=u*v
    _,vec=dense(docs)
    for (a,x),(b,y) in combinations(vec.items(),2):
        scores[a,b]=sum(i*j for i,j in zip(x,y,strict=True))
    edges=[];counts=Counter();parent={d['sid']:d['sid'] for d in docs}
    def root(x):
        while parent[x]!=x:
            parent[x]=parent[parent[x]];x=parent[x]
        return x
    for (a,b),score in scores.most_common():
        dense_pair=a in vec and b in vec
        if score < (.38 if dense_pair else .055) or max(counts[a],counts[b])>=5:continue
        counts.update((a,b))
        shared=sorted(terms[a].keys()&terms[b].keys(),key=lambda s:(freq[s],-min(terms[a][s],terms[b][s]),s))[:3]
        label=('语义近邻' if dense_pair else '正文相似')+(' · '+' / '.join(shared) if shared else '')
        edges.append(dict(source=a,target=b,kind='similar',score=round(min(1.,score),5),label=label))
        if score>=(.62 if dense_pair else .18):parent[root(a)]=root(b)
    groups=defaultdict(list)
    for sid in parent:groups[root(sid)].append(sid)
    clusters=[x for x in groups.values() if len(x)>1]
    return dict(edges=edges,groups=[dict(name='同读组 '+str(i+1),ids=x) for i,x in enumerate(clusters)],
                method='本机嵌入与词频' if vec else '正文词频 TF-IDF',embedded=len(vec),
                note='抽取代表页，按内容聚组。连接只供探索，未参与分类或审核。')
