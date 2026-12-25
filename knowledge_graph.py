"""A bounded, read-only projection for readers. No vector rebuild or raw task data."""
from __future__ import annotations
from collections import Counter, defaultdict
from contextlib import closing
from itertools import combinations
from urllib.parse import parse_qs, urlsplit
import re
from collection import normal
from intake_lab.workbench import parse, make_ref, stamp_id

DOCUMENTS, POINTS = 36, 72
THREADS = 8
_STEP_KINDS = {'fact', 'synthesis', 'analogy', 'hypothesis'}
# Graph coordinates always refer to the published page, never an old extraction.
_POINT = """from points x join blocks b on b.bid=x.bid and b.sid=x.sid
    join active_pages a on a.sid=b.sid and a.n=b.n and a.channel=b.channel and a.revision=b.revision
    where x.sid=? and x.kind='point' and x.state='accepted'
    and b.lo<=x.lo and x.lo<x.hi and x.hi<=b.hi"""
_IGNORED = {'未分类', '待整理', '待分类', '暂未分类', '仅主库', '其他', '其它'}
_STOP = set('研究 结果 发现 表明 通过 数据 使用 不同 进行 以及 提出 可以 如果 这些 这种 之间 相关 可能 存在 分析 证明 反复 发现 研究者 本文 得到 判断 包括 '
            'these those their there about which where could would using after study results result show showed found '
            'compared shows however based between during across under other different participants'.split())


def _terms(text):
    """Literal overlaps only. Never manufacture a topic, fact or relation from a score."""
    for word in re.findall(r'[\u3400-\u9fff]+|[a-z][a-z-]{3,}',normal(text[:480])):
        if word[0].isascii():
            if word not in _STOP:
                yield word
        else:
            for size in (2, 3, 4, 5):
                for i in range(len(word)-size+1):
                    term=word[i:i+size]
                    if term not in _STOP and not set('的了和与是这在对有于中为').intersection(term):
                        yield term


def _shared(points):
    # Limit postings for frequent expressions and cap per-node degree.
    index=defaultdict(list)
    for node in points:
        for term in set(_terms(node['label'])):
            index[term].append(node['id'])
    pairs=defaultdict(list)
    for term,ids in index.items():
        if 2<=len(ids)<=min(10,max(3,len(points)//4)):
            for a,b in combinations(ids,2):
                pairs[a,b].append(term)
    candidates=[]
    for (a,b),terms in pairs.items():
        best=[]
        for t in sorted(terms,key=lambda t:(len(index[t]),-len(t),t)):
            if not any(t in other or other in t or
                       (not t.isascii() and len(set(t)&set(other))>=2) for other in best):
                best.append(t)
            if len(best)==3:break
        if len(best)>=2 and any(len(t)>=(5 if t.isascii() else 3) for t in best):
            candidates.append((-len(best),-sum(map(len,best)),a,b,best))
    degree=Counter()
    for _,__,a,b,terms in sorted(candidates):
        if max(degree[a],degree[b])<2:
            degree.update([a,b])
            yield a,b,terms


def _address(ref):
    parts=parse_qs(urlsplit(ref).query)
    return tuple(parts.get(k,[''])[0] for k in ('page','revision','channel','start','end'))


def _threads(hub, db, primary, sid):
    """Collapse each public thread to one node. Its evidence can span graph pages."""
    if not primary:
        return
    from thread_store import visible_threads
    pins = dict(primary)
    for thread in visible_threads(hub, limit=24, sid=sid or None):
        # The ledger and the library are separate. Reject a whole stale chain,
        # including an off-screen branch, instead of implying weaker evidence.
        sources = {s['id']:s for s in thread['sources']}
        used = {key for step in thread['steps'] for key in step['ids']}
        if (not used <= sources.keys() or not all(step['ids'] and step['kind'] in _STEP_KINDS
                                                  for step in thread['steps'])):
            continue
        refs = [s for key,s in sources.items() if key in used]
        papers = {s['sid'] for s in refs}
        if len(papers)<3 or papers.isdisjoint(primary):
            continue
        for source in refs:
            ident = source['sid']
            if ident not in pins:
                row = db.execute("""select u.id from publications u join papers p using(sid)
                                    where p.sid=? and u.visible=1 and p.status='published'""",(ident,)).fetchone()
                pins[ident] = row[0] if row else None
            if not pins[ident] or source['pin'] != pins[ident]:
                break
        else:
            # Never expose model prompts, audit comments, internal state or draft data.
            evidence = [dict(id=s['id'],sid=s['sid'],title=s['title'],page=s['page'],reference=s['ref'],
                             quote=s['quote'][:440],clipped=len(s['quote'])>440) for s in refs]
            steps = [dict(kind=step['kind'],text=step['text'],ids=list(dict.fromkeys(step['ids'])))
                     for step in thread['steps']]
            yield dict(id='r'+thread['id'],kind='thread',label=thread['title'],summary=thread['summary'],
                       steps=steps,sources=evidence,questions=list(thread['questions']))


def view(hub,q='',offset=0,sid=''):
    if not 0<=offset<=2147483647 or len(q)>160 or '\0' in q:
        raise ValueError('图谱检索最多 160 字，请检查翻页位置。')
    if sid:stamp_id(sid)
    key=normal(q)
    # Desk checks the publication pin and the status of every reference. Its private
    # task texts, proposal titles and commentary are deliberately not returned.
    kept=[link['refs'] for link in hub.desk.views()['links'] if link['visible'] and
          all(r.get('ok') and r.get('public') for r in link['refs'])]
    nodes=[];edges=[];seen=set()
    def edge(a,b,kind,label):
        pair=tuple(sorted((a,b)))
        if a==b or pair in seen:return
        seen.add(pair);edges.append(dict(a=a,b=b,kind=kind,label=label))

    docs={};pins={};by_ref={};groups=defaultdict(set)
    point_nodes=[]
    with closing(hub.lib.viewer.db()) as db:
        db.execute('begin')
        visible=""" from papers p join publications u using(sid) where p.status='published' and u.visible=1"""
        base="select p.sid,p.policy,p.name,u.id"+visible
        order=" order by p.updated desc,p.sid"
        restrict=' and matches_text(x.claim)'
        if key:
            db.create_function('matches_text',1,lambda s:int(key in normal(s)),deterministic=True)
        if sid:
            rows=db.execute(base+" and p.sid=?",(sid,))
        elif key:
            rows=db.execute(base+order)
        else:
            # Never parse the whole catalogue or load any document body for an overview.
            rows=db.execute(base+order+" limit ? offset ?",(DOCUMENTS,offset))
        def describe(r,search=False):
            info=(parse(r['policy']) or {}) if r['policy'] else {}
            title=info.get('title') or r['name']
            cat=info.get('category') or ''
            topics=info.get('topic_path') or []
            only_matches=bool(search and key not in normal(' '.join([title,cat,*topics])))
            if only_matches and (info.get('main_only') or not db.execute(
                    'select 1 '+_POINT+restrict+' limit 1',(r['sid'],)).fetchone()):return None
            return r['sid'],r['id'],title,cat,topics,bool(info.get('main_only')),only_matches
        selected=[];total=0
        for row in rows:
            info=describe(row,bool(key))
            if info is None:continue
            if not key or sid or offset<=total<offset+DOCUMENTS:selected.append(info)
            total+=1
        if not key and not sid:
            total=db.execute("select count(*)"+visible).fetchone()[0]
        # Keep explicit links traversable across batches. Only pull in immediate public
        # neighbours of this batch, never neighbours of neighbours or private labels.
        primary={item[0]:item[1] for item in selected}
        included=set(primary)
        if not sid and not key:
            for refs in kept:
                if not any(primary.get(r['sid'])==r['pin'] for r in refs):continue
                for r in refs:
                    if len(included)>=len(primary)+8:break
                    if r['sid'] in included:continue
                    other=db.execute(base+" and p.sid=? and u.id=?",(r['sid'],r['pin'])).fetchone()
                    if other:
                        selected.append(describe(other));included.add(r['sid'])
        for ident,pin,title,cat,topics,whole,restricted in selected:
            query=_POINT+(restrict if restricted else '')
            count=0 if whole else db.execute('select count(*) '+query,(ident,)).fetchone()[0]
            node=dict(id='d'+ident,kind='document',sid=ident,label=title,category=cat,
                      topics=topics,points=count,main_only=whole)
            if ident not in primary:node['neighbor']=True
            nodes.append(node);docs[ident]=node;pins[ident]=pin
            for name in [cat,*topics]:
                if name.strip() and name.strip() not in _IGNORED:
                    groups[name.strip()].add(node['id'])

        # Fair round-robin quotas prevent one large monograph hiding every other source.
        quota=Counter()
        for _ in range(POINTS):
            pending=[d for d in docs.values() if d['points']>quota[d['sid']]]
            if not pending or sum(quota.values())==POINTS:break
            for d in pending[:POINTS-sum(quota.values())]:quota[d['sid']]+=1
        for ident,_,_,_,_,_,restricted in selected:
            d=docs[ident]
            d['shown']=0
            if not quota[ident]:continue
            sql=("select x.pid,x.claim,x.lo,x.hi,b.n,b.revision,b.channel "+_POINT+
                 (restrict if restricted else '')+" order by b.n,x.lo,x.hi,x.pid limit ? offset ?")
            for x in db.execute(sql,(ident,quota[ident],offset if sid else 0)):
                ref=make_ref(ident,x['n'],x['channel'],x['revision'],x['lo'],x['hi'])
                p=dict(id='p'+x['pid'],kind='point',sid=ident,label=x['claim'],page=x['n'],reference=ref)
                point_nodes.append(p);nodes.append(p)
                by_ref[ident,_address(ref)]=p['id']
                edge(p['id'],d['id'],'source','原文出处')
                d['shown']+=1
        # This is a projection of the current page, never a new search or a model call.
        for count,thread in enumerate(_threads(hub,db,primary,sid),1):
            nodes.append(thread)
            sources = dict.fromkeys(s['sid'] for s in thread['sources'])
            for ident in sources:
                if ident in docs:
                    edge(thread['id'],docs[ident]['id'],'thread','研究脉络')
            if count>=THREADS:break

    for refs in kept:
        ends=[]
        for r in refs:
            if r['sid'] not in docs or pins[r['sid']]!=r['pin']:continue
            end=by_ref.get((r['sid'],_address(r['ref'])),docs[r['sid']]['id'])
            if end not in ends:ends.append(end)
        # A multi-source note is one shared lead, not a complete graph of claims.
        if len(ends)==len(refs)==2:edge(*ends,'kept','已保留的关联')
        elif len(ends)>=2 and sum(n['kind']=='link' for n in nodes)<12:
            count=str(len(ends)) if len(ends)==len(refs) else str(len(ends))+' / '+str(len(refs))
            node=dict(id='l'+str(len(nodes)),kind='link',label='关联资料 · '+count+' 处')
            nodes.append(node)
            for end in ends:edge(node['id'],end,'kept','已保留的关联')

    # Keep the most specific shared branch once. Hide single-use paths and internal states.
    signatures=set()
    for label,ids in sorted(groups.items(),key=lambda pair:(-len(pair[1]),-len(pair[0]),pair[0])):
        signature=frozenset(ids)
        if len(ids)<2 or signature in signatures:continue
        signatures.add(signature)
        node=dict(id='t'+str(len(signatures)),kind='topic',label=label)
        nodes.append(node)
        for dest in sorted(ids):edge(node['id'],dest,'topic','共同分类或主题')
        if len(signatures)>=24:break
    for a,b,terms in _shared(point_nodes):
        edge(a,b,'words','共同用词 · '+'、'.join(terms))
    if sid:total=sum(d['points'] for d in docs.values())
    step=POINTS if sid else DOCUMENTS
    return dict(nodes=nodes,edges=edges,total=total,offset=offset,step=step,
                next_offset=offset+step if offset+step<total else None,
                previous_offset=max(0,offset-step) if offset else None)
