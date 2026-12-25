"""Bounded graph proposals for multi-source reading. No inference, I/O or implicit links."""
from __future__ import annotations

from collections import Counter, defaultdict
import heapq
import json
import math
import re

_SPACES = {"point": "知识点", "mechanism": "机制", "function": "功能", "structure": "结构"}
_KINDS = frozenset(_SPACES) | {"similar", "kept", "thread"}
# Limits on maintenance work per pass, independent of paper count and path length.
_EDGE_WINDOW = 16384
_WALK_WORK = 100000
_CONTRAST = re.compile(
    r"反例|相反|差异|不一致|不支持|例外|无效|未发现|仅当|"
    r"\b(?:contradict\w*|inconsistent|unlike|except|whereas|however|failed to|only if)\b", re.I)


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"))) + 1


def _graph(nodes, edges, step, budget, stopped):
    """Retain a single actual edge per undirected pair and perspective."""
    costs, pairs = {}, {}
    start = (step * (_EDGE_WINDOW // 2)) % len(edges) if len(edges) > _EDGE_WINDOW else 0
    for i in range(min(len(edges), _EDGE_WINDOW)):
        if not i % 128 and stopped():
            return {}, {}
        raw = edges[(start + i) % len(edges)]
        if not isinstance(raw, dict):
            continue
        a, b, kind, score = (raw.get(k) for k in ("source", "target", "kind", "score"))
        if (not all(isinstance(v, str) and v for v in (a,b,kind)) or kind not in _KINDS or
                a == b or type(score) not in (float,int) or not 0 < score <= 1.001):
            continue
        if a not in nodes or b not in nodes or nodes[a].get("sid") == nodes[b].get("sid"):
            continue
        # Match the existing lexical and four-space producers' admission floors.
        # Source-checked links use their own evidence policy, not a cosine cutoff.
        if kind == "similar" and score < .055 or kind in _SPACES and score < .46:
            continue
        for pid in (a,b):
            if pid not in costs:
                n = nodes[pid]
                text = n.get("quote")
                if not n.get("sid") or not isinstance(text,str) or len(text) > budget or not text.strip():
                    costs[pid] = budget + 1
                    continue
                parts = {k:n.get(k,"") for k in ("title","category","claim","quote","page")}
                costs[pid] = _size(dict(parts, id=pid))
        if costs[a] + costs[b] > budget:
            continue
        key = (*sorted((a,b)), kind)
        old = pairs.get(key)
        if not old or score > old["score"] or (score == old["score"] and a < old["source"]):
            pairs[key] = dict(source=a,target=b,kind=kind,score=score)
    graph = defaultdict(dict)
    for (a,b,_), edge in sorted(pairs.items()):
        bundle = graph[a].setdefault(b, [])
        bundle.append(edge)
        graph[b][a] = bundle
    return graph, costs


def _weight(edge):
    # Lexical overlap and cosine similarity have different numeric scales.
    s = edge["score"]
    return math.sqrt(s) if edge["kind"]=="similar" else s


def _cohesive(graph, stopped):
    """Edges with a shared neighbour form local groups even across catalog boundaries.

    Intersect bounded neighbourhoods to avoid enumerating all triples in a hub.
    The unpruned graph remains available for chains, bridges and stars.
    """
    near = {}
    for i, (pid, peers) in enumerate(graph.items()):
        if not i % 128 and stopped():
            return {}
        near[pid] = set(heapq.nlargest(24,peers,key=lambda p:max(map(_weight,peers[p]))))
    groups = defaultdict(dict)
    for a, peers in graph.items():
        for b, links in peers.items():
            if b > a and not near[a].isdisjoint(near[b]):
                groups[a][b] = groups[b][a] = links
    return groups


def _questions(nodes, ids, links, cluster):
    """Questions, never evidence. The model can reject the whole group."""
    kinds = {e["kind"] for e in links}
    lanes = [label for k,label in _SPACES.items() if k in kinds]
    pairs = {tuple(sorted((e["source"],e["target"]))) for e in links}
    degree = Counter(p for edge in pairs for p in edge)
    cats = {nodes[p].get("category") for p in ids} - {None,"","待整理","未分类","其他"}
    cues = ["局部密集组，检查是否围绕同一问题" if cluster else "多跳探索，逐段核对，勿推定传递性"]
    if len(lanes)>1:
        cues.append("跨空间比较"+"、".join(lanes)+"，核对转换依据")
    if len(cats)>1:
        cues.append("跨分类桥接，检查概念和适用范围")
    if max(degree.values()) >= 3 or "function" in kinds:
        cues.append("比较各分支是否回答同一问题，是否存在竞争解释")
    if len(pairs) >= len(ids):
        cues.append("存在回路，排除循环论证和重复来源")
    if any(_CONTRAST.search(str(nodes[p].get("claim",""))[:3500]) for p in ids):
        cues.append("检查限制、反例或测量条件差异，勿预设矛盾")
    if "thread" in kinds:
        cues.append("对照已有脉络，核实新材料能否补充或修正")
    return cues


def safe_questions(nodes, candidate):
    """Only locally generated questions may cross the model boundary, never free-form notes."""
    selected = set(candidate['ids'])
    links = [e for e in candidate.get('edges', ()) if e.get('source') in selected and
             e.get('target') in selected and e.get('kind') in _KINDS]
    if not links:
        return []
    # The two possible seed types differ only in their first hint.
    allowed = set(_questions(nodes, selected, links, False))
    allowed.add(_questions(nodes, selected, links, True)[0])
    return [q for q in candidate.get('signals', ()) if isinstance(q, str) and q in allowed][:6]


def discover_paths(nodes, edges, *, step=0, focus=(), max_candidates=4, budget=14000, stop=None):
    """Grow connected evidence sets from actual cross-paper edges, never a Cartesian product.

    focus accepts point IDs or source IDs. budget accounts for the compact source
    records, retained edges and questions, in characters. The caller checks the
    final request including its own prompts. A rotating pass is deterministic.
    """
    if any(type(x) is not int or x<0 for x in (step,max_candidates,budget)):
        raise ValueError("轮次、候选数量和字符预算应为非负整数")
    stopped = (lambda:False) if stop is None else stop if callable(stop) else stop.is_set
    if not max_candidates or not budget or not edges or stopped():
        return []
    focus = {focus} if isinstance(focus,str) else set(focus)
    graph, costs = _graph(nodes,edges,step,budget,stopped)
    if not graph or stopped():
        return []
    groups = _cohesive(graph,stopped)
    if stopped():
        return []
    hot = {p for p in graph if p in focus or nodes[p]["sid"] in focus}
    kinds = {p:{e["kind"] for bundle in peers.values() for e in bundle} for p,peers in graph.items()}
    order = sorted(graph)
    rank = {pid:(i-step)%len(order) for i,pid in enumerate(order)}
    # Alternate a high-information seed with a rotating one so disconnected
    # components and long evidence chains get turns in later passes.
    seeds = sorted(graph,key=lambda p:(p not in hot,
                   0 if step%2 else -len(kinds[p]),
                   0 if step%2 else -min(6,len(graph[p])),rank[p]))
    work = 0

    def grow(seed, neighborhood, cluster):
        nonlocal work
        picked, used, lanes = set(), set(), set()
        frontier, extra, links, ids = [], [], [], []
        left = budget - 140  # Room for the short questions, checked again below.
        current, edge = seed, None
        while current is not None:
            if stopped() or work >= _WALK_WORK:
                break
            picked.add(current)
            ids.append(current)
            used.add(nodes[current]["sid"])
            left -= costs[current]
            if edge is not None:
                links.append(edge)
                left -= _size(edge)
                lanes.add(edge["kind"])
            for other,bundle in neighborhood[current].items():
                work += 1
                if work >= _WALK_WORK or (not work % 128 and stopped()):
                    break
                if other in picked:
                    extra.extend(e for e in bundle if e is not edge)
                    continue
                if costs[other] > left:
                    continue
                best = max(bundle,key=lambda e:_weight(e)+.12*(e["kind"] not in lanes))
                score = (_weight(best) + .18*(best["kind"] not in lanes)
                         + .25*(nodes[other]["sid"] not in used) + .38*(other in hot)
                         + .08*(nodes[current].get("category") != nodes[other].get("category"))
                         - .30*costs[other]/budget)
                heapq.heappush(frontier,(-score,rank[other],other,current,best))
            current = None
            while frontier:
                _,_,pid,_,link = heapq.heappop(frontier)
                if pid not in picked and costs[pid]+_size(link)<=left:
                    current,edge = pid,link
                    break
        if len(used)<3 or stopped():
            return None
        # Preserve loops and alternate perspectives when affordable. A dense
        # clique never needs quadratic context just to demonstrate cohesion.
        for e in sorted(extra,key=lambda e:(e["kind"] in lanes,-_weight(e))):
            if len(links)>=2*len(ids):
                break
            cost = _size(e)
            if cost <= left:
                links.append(e)
                left -= cost
        cues = _questions(nodes,ids,links,cluster)
        if _size(cues) > left+140:
            cues = cues[:1]
        return dict(ids=ids,edges=links,signals=cues)

    offers, seen = [], set()
    covered = {False:set(), True:set()}
    for seed in seeds:
        if stopped():
            return []
        for cluster,neighborhood in ((True,groups),(False,graph)):
            if seed not in neighborhood or seed in covered[cluster]:
                continue
            group = grow(seed,neighborhood,cluster)
            if not group:
                continue
            ids = frozenset(group["ids"])
            covered[cluster].update(ids)
            if ids in seen:
                continue
            seen.add(ids)
            sources = frozenset(nodes[p]["sid"] for p in ids)
            variety = len({e["kind"] for e in group["edges"]})
            strength = sum(_weight(e) for e in group["edges"])/len(group["edges"])
            score = (2*bool(ids & hot) + .12*variety + strength + .1*math.log(len(sources))
                     + .12*cluster + (.14 if step%2 else 0)/(1+rank[seed]))
            offers.append((score,sources,ids,group))
        if work>=_WALK_WORK or len(offers)>=max(12,6*max_candidates):
            break
    # Reject nearly identical proposals, and prefer new sources before extra
    # angles on the same set. No IDs or excerpts are generated by this module.
    result, previous, used = [], [], set()
    while offers and len(result)<max_candidates:
        if stopped():
            return []
        index = max(range(len(offers)),key=lambda i:offers[i][0]-.45*len(offers[i][1]&used)/len(offers[i][1]))
        _,sources,ids,group = offers.pop(index)
        if any(sources==prior or len(ids&other)>=.8*len(ids|other) for prior,other in previous):
            continue
        previous.append((sources,ids))
        used.update(sources)
        result.append(group)
    return [] if stopped() else result
