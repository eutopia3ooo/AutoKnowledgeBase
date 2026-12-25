"""Idle multi-paper exploration over the materialized graph. No search, file delivery or task submission."""
from __future__ import annotations

from collections import deque
from contextlib import closing
from itertools import pairwise
from math import ceil
import sqlite3

from kbplus.ledger import unpack
from semantic import SPACES
from thread_paths import discover_paths
from thread_reasoning import synthesize
import thread_store as shelf

# Work limits, not a target number of papers or a depth cutoff.
NETWORK = 256
SEED_SLICE = 32
GROUP_CHARS = 11500
CHARS_PER_PAIR = 3800


def _neighborhood(engine,live,focus,step,stop):
    """Sample a changed + rotating slice, following only indexed outgoing edges across all axes."""
    with engine.connection() as db:
        if db is None or not engine._snapshot_ok(db,live):
            return None
        todo=deque()
        for sid in focus[:SEED_SLICE]:
            todo.extend(p[0] for p in db.execute(
                "select uid from unit where sid=? and lane='point' order by uid limit 3",(sid,)))
        size=db.execute("select count(*) from unit where lane='point'").fetchone()[0]
        if not size:return []
        todo.extend(p[0] for p in db.execute("""select uid from unit where lane='point' order by uid
                            limit ? offset ?""",(SEED_SLICE,(step*SEED_SLICE)%size)))
        known=set(todo)
        visited=set()
        edges=[]
        while todo and len(visited)<NETWORK:
            if stop():return []
            pid=todo.popleft()
            if pid in visited:continue
            visited.add(pid)
            for kind in SPACES:
                peers=db.execute("""select dst,score from neighbor where lane=? and src=? and score>=.46
                                order by score desc,dst limit 4""",(kind,pid))
                for other,score in peers:
                    if other not in known:
                        if len(known)>=NETWORK:continue
                        known.add(other)
                        todo.append(other)
                    edges.append(dict(source=pid,target=other,kind=kind,score=score))
        return edges


def _hints(hub,nodes,edges):
    """Reuse previously verified connections for navigation only. No generated text is evidence."""
    ids={v['ref']:k for k,v in nodes.items()}
    with hub.desk.ledger.transaction() as db:
        if db is not None:
            links=db.execute("""select i.id,i.blob,i.hash from items i where
                         (select h.state from history h where h.id=i.id order by h.rev desc limit 1)='keep'
                         order by i.rowid desc limit 96""")
            for row in links:
                item=unpack(row)
                if item.get('action')!='link' or item.get('catalog')!=hub.desk.release:continue
                ends=[]
                for pin in item.get('pins',[]):
                    key=ids.get(pin.get('ref'))
                    if key and pin.get('pin')==nodes[key]['pin'] and pin.get('ok') and pin.get('public'):
                        ends.append(key)
                for a,b in pairwise(ends):
                    edges.append(dict(source=a,target=b,score=.88,kind='kept'))
    for old in shelf.visible_threads(hub,limit=12):
        for part in old['steps']:
            for a,b in pairwise(part['ids']):
                if a in nodes and b in nodes:
                    edges.append(dict(source=a,target=b,score=.78,kind='thread'))


def discover(hub, *, stop=None, allowance=7*CHARS_PER_PAIR):
    """One group per idle pass. No model call on a hot intake path, a repeated group or an incomplete graph."""
    report=dict(created=0,calls=0,input_chars=0,scanned=0,candidates=0,skipped=0,status='off')
    if not hub.engine.chat or not hub.engine.four:return report
    initial=hub.read_settings()
    stamp=hub.engine.stamp
    def paused():
        return bool((stop and stop.is_set()) or getattr(hub,'model_busy',None)
                    or hub.engine.stamp!=stamp)
    def cancelled():
        return paused() or hub.read_settings()!=initial
    if paused():return dict(report,status='busy')
    live={d['sid']:d['publication'] for d in hub.lib.docs()}
    if len(live)<3:return dict(report,status='insufficient')
    step,focus=shelf.next_cycle(hub,live)
    edges=_neighborhood(hub.engine,live,focus,step,paused)
    if edges is None:return dict(report,status='indexing')
    if paused():return dict(report,status='busy')
    ids=list(dict.fromkeys(p for e in edges for p in (e['source'],e['target'])))
    with closing(hub.lib.viewer.db()) as db:
        db.execute("begin")
        nodes=shelf.sources(hub.lib.viewer,db,ids)
    if any(live.get(n['sid'])!=n['pin'] for n in nodes.values()):
        return dict(report,status='changed')
    report['scanned']=len(nodes)
    if nodes:_hints(hub,nodes,edges)
    group_budget=min(GROUP_CHARS,max(1200,(allowance-1800)//2))
    options=discover_paths(nodes,edges,step=step,focus=focus[:SEED_SLICE],
                           max_candidates=6,budget=group_budget,stop=paused)
    report.update(status='idle',candidates=len(options))
    if cancelled():return dict(report,status='busy')
    shelf.visited(hub,{sid:live[sid] for sid in focus[:SEED_SLICE]})
    for option in options:
        key=shelf.candidate_key(nodes,option,[stamp,initial.get('automation'),allowance])
        if shelf.remembered(hub,key,option['ids']):
            report['skipped']+=1
            continue
        if cancelled():return dict(report,status='busy')
        result=synthesize(hub,nodes,option,stop=cancelled,allowance=allowance)
        state=result['status']
        report.update(status=state,calls=result.get('calls',0),input_chars=result.get('input_chars',0))
        if cancelled():return dict(report,status='busy')
        try:
            if state=='reviewed':
                try:
                    ident=shelf.save(hub,nodes,option,result,stop=cancelled)
                except shelf.DuplicateThread:
                    state=report['status']='duplicate'
                else:
                    if not ident:return dict(report,status='changed')
                    report.update(created=1,steps=len(result['steps']),sources=len({
                        nodes[k]['sid'] for part in result['steps'] for k in part['ids']}))
            shelf.cooldown(hub,key,state)
        except (sqlite3.Error,ValueError,OSError,KeyError,RuntimeError):
            # A write failure cannot refund a model request that has already run.
            report['status']='unavailable'
        return report
    return report


def maintenance_pass(hub,limit,stop):
    """Charge long syntheses against the existing association allowance; never add a second loop."""
    from association import discover as pairs
    if not hub.engine.chat:
        return pairs(hub,limit=limit,stop=stop)
    try:
        result=discover(hub,stop=stop,allowance=max(1,limit-1)*CHARS_PER_PAIR)
    except (sqlite3.Error,ValueError,OSError,KeyError,RuntimeError):
        result=dict(status="unavailable",calls=0,input_chars=0,created=0)
    # One pair is a draft and a fresh review. Heavier calls reserve multiple pair slots.
    reserve=min(limit,max(int(bool(result['calls'])),ceil(result['input_chars']/CHARS_PER_PAIR)))
    if limit>1:reserve=min(reserve,limit-1)
    report=dict(ok=True,created=0,scanned=0,ids=[])
    if reserve<limit and not (stop and stop.is_set()) and not getattr(hub,"model_busy",None):
        report=pairs(hub,limit=limit-reserve,stop=stop)
    report.update(threads=result,thread_allowance=reserve)
    return report
