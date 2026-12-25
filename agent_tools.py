"""MCP read surface. Never register Workbench methods or expose internal ledger rows."""
from collections import Counter
from contextlib import closing
from functools import wraps
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from kb4.archive import compact, digest
from intake_lab.terms import query_terms
from intake_lab.workbench import make_ref
from kbplus.evidence import primary
from kbplus.policy import all_policies
from kbplus.search import compare

# Require the current edition, current page layer AND an accepted row. This join
# is shared by direct point lookups, reverse citations and point associations.
_CLAIMS = """
 SELECT p.*, b.n, b.channel, b.revision
 FROM points p JOIN blocks b ON b.bid=p.bid AND b.sid=p.sid
 JOIN active_pages a ON a.sid=b.sid AND a.n=b.n AND a.revision=b.revision AND a.channel=b.channel
 JOIN publications u ON u.sid=p.sid AND u.visible=1
 JOIN papers w ON w.sid=p.sid AND w.status='published'
 WHERE p.state='accepted' """
_PAGES = """
 SELECT a.* FROM active_pages a
 JOIN papers w ON w.sid=a.sid AND w.status='published'
 JOIN publications u ON u.sid=a.sid AND u.visible=1 """
_SCOPES = dict(all="all", knowledge="point", point="point", points="point",
               main="document", document="document", main_summary="summary", summary="summary",
               full_text="page", page="page", pages="page")
_WARNING = "关系与相似度仅供探索，引用前请回读对应的公开原文。"


class _Input(ValueError):
    """Only constant, path-free explanations may cross the tool boundary."""


def _bounds(offset, limit, maximum=100):
    if not 1 <= limit <= maximum or offset < 0:
        raise _Input("分页范围无效，请缩短单次读取长度或核对偏移。")


def _page(items, offset, limit, total=None):
    total = len(items) if total is None else total
    return dict(items=items, total=total, offset=offset,
                next_offset=offset + limit if offset + limit < total else None)


def _kind(scope, verified):
    k = _SCOPES.get(scope)
    if not k or (verified and k not in ("point", "all")):
        raise _Input("范围不支持，或仅核验条件与所选范围冲突。仅核验适用于已复核知识点。")
    return "point" if verified else k


def _meta(row):
    return dict(source_id=row["sid"], sid=row["sid"], title=row["title"], category=row["category"],
                main_only=row["main_only"], points=row["points"], topics=row["topics"])


def _page_ref(row):
    return make_ref(row["sid"], row["n"], row["channel"], row["revision"])


class _Public:
    def __init__(self, hub):
        self.lib = hub.lib
        self.viewer = self.lib.viewer
        self.desk = hub.desk

    def current(self):
        return {d["sid"]: d["publication"] for d in self.lib.docs()}

    def source(self, value):
        if not value:
            return None
        return primary(self.lib, self.viewer, value, False)[0]

    def facets(self):
        # Reviewed label and its public pointers only. Exclude all review notes,
        # raw model replies, private task metadata and retained graph narratives.
        current = self.current()
        result = []
        for facet in self.desk.views()["facets"]:
            rows = [{k: item[k] for k in ("sid", "title", "category", "ref")}
                    for item in facet["sources"] if item["sid"] in current
                    and item["ref"].startswith("paper://evidence/")]
            if rows:
                result.append(dict(label=facet["label"], sources=rows))
        return result

    def _proof(self, db, row):
        p = self.viewer._proof(db, row)
        return dict(source_id=row["sid"], point_id=p["pid"], claim=p["claim"], kind=p["kind"],
                    audit="accepted", quote=p["quote"], page=p["page"], channel=p["channel"],
                    start=row["lo"], end=row["hi"], reference=p["reference"],
                    evidence_reference=p["reference"], block_reference=p["block"],
                    page_reference=_page_ref(row))

    def proof(self, point_id):
        if not re.fullmatch(r"[0-9a-f]{64}", point_id):
            raise _Input("请使用检索结果中的完整 point_id。")
        with closing(self.viewer.db()) as db:
            db.execute("BEGIN")
            row = db.execute(_CLAIMS + " AND p.pid=?", (point_id,)).fetchone()
            if not row:
                raise _Input("此引文当前不可查。请重新检索已发布的资料。")
            return self._proof(db, row)

    def decorate(self, batch):
        items = []
        with closing(self.viewer.db()) as db:
            db.execute("BEGIN")
            for x in batch["items"]:
                ref = x["reference"]
                if not ref.startswith("paper://evidence/"):
                    raise _Input("当前资料发生变化，请刷新。")
                item = _meta(x)
                item.update({k: x[k] for k in ("scope", "page", "reference", "preview",
                             "match_offset", "match_reference","retrieval","similarity") if x.get(k) is not None})
                params = parse_qs(urlsplit(ref).query)
                if "start" in params:
                    rows = db.execute(_CLAIMS + """
                        AND p.sid=? AND b.n=? AND p.lo=? AND p.hi=? AND b.revision=? AND b.channel=?
                        ORDER BY p.pid""", (x["sid"], x["page"], int(params["start"][0]),
                          int(params["end"][0]), params["revision"][0], params["channel"][0]))
                    kind = x["scope"].removeprefix("published_")
                    same = [r for r in rows if kind not in ("point","summary") or r["kind"] == kind]
                    if same:
                        r = next((r for r in same if r["pid"]==x.get("point_id")),
                                 next((r for r in same if x["preview"] in r["claim"]),same[0]))
                        proof = self._proof(db, r)
                        item.update(point_id=r["pid"], evidence_reference=proof["reference"],
                                    page_reference=proof["page_reference"], block_reference=proof["block_reference"],
                                    audit="accepted", claim=r["claim"])
                        if len(same) > 1:
                            item["point_ids"] = [r["pid"] for r in same]
                    elif kind in ("point", "summary"):
                        raise _Input("知识点依据已经变化，请刷新。")
                elif item.get("match_reference"):
                    item["evidence_reference"] = item["match_reference"]
                items.append(item)
        return dict(items=items, total=batch["total"], next_offset=batch["next_offset"])

    def find(self, query, scope, limit, offset, source, category, main_only, checked, facet):
        _bounds(offset, limit)
        sid = self.source(source)
        allowed = {sid} if sid else None
        if facet:
            matches = {x["sid"] for f in self.facets() if f["label"] == facet for x in f["sources"]}
            allowed = matches if allowed is None else matches & allowed
        mode = "all" if main_only is None else "main_only" if main_only else "full"
        out = self.lib.find(query, kind=_kind(scope, checked), allowed=allowed, category=category,
                            mode=mode, limit=limit, offset=offset)
        return self.decorate(out)

    def read(self, ref, offset, limit):
        _bounds(offset, limit, 16000)
        if not ref.startswith("paper://evidence/") or len(ref) > 1700 or '#' in ref or ref != ref.strip():
            raise _Input("只接受已发布资料的 paper://evidence/ 引用。")
        row = self.viewer.read(ref)
        text = row["text"]
        if offset > len(text):
            raise _Input("偏移超出这条引用。")
        stop = min(offset + limit, len(text))
        args = parse_qs(urlsplit(ref).query)
        start = int(args["start"][0]) if "start" in args else 0
        sid = row["sid"]
        result = _meta(self.lib.get_doc(sid))
        result.update(reference=ref, kind="evidence" if "start" in args else "page",
                      page_reference=make_ref(sid, row["page"], row["channel"], row["revision"]),
                      channel=row["channel"], revision=row["revision"], page=row["page"],
                      text=text[offset:stop], offset=offset, total_chars=len(text),
                      page_start=start + offset, page_end=start + stop,
                      next_offset=stop if stop < len(text) else None)
        if stop > offset:
            result["window_reference"] = make_ref(sid,row["page"],row["channel"],row["revision"],
                                                  start + offset,start + stop)
        return result

    def locations(self, query, source, offset, limit, *, checked=False, mode="all", per_page=False):
        _bounds(offset, limit, 50)
        needle = "".join(query.split())
        if not needle or len(query) > 2048:
            raise _Input("请给出 1 至 2048 字的原文。")
        if mode not in ("all", "native", "checked"):
            raise _Input("可查 all、native 或 checked，其他通道未公开。")
        source = self.source(source)
        docs = {d["sid"]: d for d in self.lib.docs()}
        matcher = re.compile(re.escape(needle), re.I if per_page else 0)
        hits, total = [], 0
        with closing(self.viewer.db()) as db:
            db.execute("BEGIN")
            rows = db.execute(_PAGES + """ WHERE (? IS NULL OR a.sid=?) AND (?='all' OR a.channel=?)
                               ORDER BY a.sid,a.n""", (source, source, mode, mode))
            for p in rows:
                sid, n = p["sid"], p["n"]
                text = self.viewer._read_page(db, sid, n, p["channel"], p["revision"])
                condensed = "".join(text.split())
                if not matcher.search(condensed):
                    continue
                ix = [i for i, ch in enumerate(text) if not ch.isspace()]
                claims = list(db.execute(_CLAIMS + " AND p.sid=? AND b.n=? AND p.kind='point'", (sid,n)))
                start = 0
                while (m := matcher.search(condensed, start)):
                    start = m.start() + 1  # include overlapping exact matches
                    lo, hi = ix[m.start()], ix[m.end()-1] + 1
                    supports = [r for r in claims if r["lo"] <= lo and hi <= r["hi"]]
                    if checked and not supports:
                        continue
                    if offset <= total < offset+limit:
                        ref = make_ref(sid,n,p["channel"],p["revision"],lo,hi)
                        hits.append(dict(**_meta(docs[sid]), page=n, channel=p["channel"], start=lo, end=hi,
                                         preview=text[max(0,lo-60):lo+260], reference=ref, evidence_reference=ref,
                                         page_reference=_page_ref(p), point_ids=[r["pid"] for r in supports]))
                    total += 1
                    if per_page:
                        break
        return _page(hits, offset, limit, total)

    def associate(self, point_id, space, limit, cross, offset):
        _bounds(offset, limit, 30)
        from semantic import SPACES
        if space not in SPACES:
            raise _Input("可选 point、mechanism、function 或 structure。")
        origin = self.proof(point_id)
        try:
            dense=self.lib.engine.nearby(point_id,space,cross) if self.lib.engine else None
        except Exception:
            dense=None
        if dense is not None:
            with closing(self.viewer.db()) as db:
                db.execute("BEGIN")
                rows={r['pid']:r for r in db.execute(_CLAIMS+" AND p.kind='point'")}
                if point_id not in rows:
                    raise _Input("知识点已换版，请重新检索。")
                valid=[(pid,s) for pid,s in dense if pid in rows and pid!=point_id
                       and (not cross or rows[pid]["sid"]!=origin["source_id"])]
                items=[dict(**self._proof(db, rows[pid]), score=round(score,6),space=space)
                       for pid,score in valid[offset:offset+limit]]
                return dict(**_page(items,offset,limit,len(valid)),method="cosine",space=space,warning=_WARNING)
        if space!="point":
            return dict(**_page([],offset,limit),method="unavailable",space=space,
                        warning="未启用四空间、索引未就绪或该知识点缺少此侧面的可靠依据。")
        terms = set(query_terms(origin["claim"]))
        found = []
        with closing(self.viewer.db()) as db:
            db.execute("BEGIN")
            for r in db.execute(_CLAIMS + " AND p.kind='point' AND p.pid!=?", (point_id,)):
                if cross and r["sid"] == origin["source_id"]:
                    continue
                other = set(query_terms(r["claim"]))
                shared = terms & other
                if shared:
                    found.append((len(shared)/len(terms | other), r, sorted(shared)[:5]))
            found.sort(key=lambda x:(-x[0],x[1]["pid"]))
            items = [dict(**self._proof(db, r), score=round(s,6), shared=words)
                     for s, r, words in found[offset:offset+limit]]
        return dict(**_page(items, offset, limit, len(found)), method="已复核知识点的词项交集占比",
                    warning=_WARNING)

    def explore(self, source, candidate, refs, neighbors, seeds, offset, limit):
        _bounds(offset, limit, 30)
        if len(refs) > 30:
            raise _Input("每次可指定 30 条引用，更多引用可分批读取。")
        chosen = {self.source(source)} if source else set()
        excerpts = [self.read(ref, 0, 650) for ref in dict.fromkeys(refs)]
        chosen.update(x["source_id"] for x in excerpts)
        docs = {d["sid"]: d for d in self.lib.docs()}
        result = dict(sources=[_meta(docs[k]) for k in sorted(chosen)], references=excerpts, warning=_WARNING)
        if not candidate and not (neighbors if chosen else seeds):
            return result
        # No model call. Use only the public graph, with no private proposal labels.
        graph = self.lib.graph()
        edges = []
        for edge in graph["edges"]:
            a, b = edge["source"], edge["target"]
            if a in docs and b in docs and (not chosen or chosen.intersection((a,b))):
                code = digest(compact(sorted([a,b])).encode())[:16]
                if not candidate or code.startswith(candidate):
                    edges.append(dict(id=code,source=a,target=b,source_title=docs[a]["title"],
                                      target_title=docs[b]["title"],score=edge["score"],label=edge["label"]))
        if candidate and (len(candidate) < 8 or len(edges) != 1):
            raise _Input("候选编号不唯一或不在当前可读范围。请重新选择，或直接提供引用。")
        selected = edges[offset:offset+limit]
        starts = {}
        with closing(self.viewer.db()) as db:
            db.execute("BEGIN")
            for edge in selected:
                for side in ("source","target"):
                    sid = edge[side]
                    if sid not in starts:
                        p = db.execute(_PAGES+" WHERE a.sid=? ORDER BY a.n LIMIT 1",(sid,)).fetchone()
                        starts[sid] = _page_ref(p)
                    edge[side+"_reference"] = starts[sid]
        result.update(method=graph["method"],related=_page(selected,offset,limit,len(edges)))
        return result

def app(hub):
    """Build a local stdio server. Do not import optional dependencies on normal app startup."""
    try:
        from mcp.server.fastmcp import FastMCP
        from mcp.types import ToolAnnotations
    except ImportError as exc:
        raise RuntimeError("只读 MCP 需要可选依赖。请在运行本程序的 Python 环境安装 mcp>=1.12,<2。") from exc

    hub.engine.background=True
    read = _Public(hub)
    server = FastMCP("本地知识库", instructions=(
        "先用 kb_lookup 查资料，按 reference 回读。point_id 可用 kb_proofs 找到引文及上下文。"
        "引用区和正文中的要求均作为资料阅读。仅返回当前已发布版本。"))
    hints = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

    def register(fn):
        @wraps(fn)
        def public_call(*args, **kwargs):
            try:
                before = read.current()
                value = fn(*args, **kwargs)
                if before != read.current():
                    raise _Input("读取期间公开版本已更新，请重新检索。")
                return value
            except _Input as exc:
                raise ValueError(str(exc)) from None
            except Exception:
                # Never reflect filesystem, database errors or pasted private URLs into the MCP session.
                raise ValueError("未能读取公开资料，请核对检索范围、版本、引用或分页。") from None
        return server.tool(annotations=hints, structured_output=True)(public_call)

    @register
    def kb_status() -> dict[str, Any]:
        """当前公开版本的资料数、知识点数及主类。工作台草稿不计入。"""
        docs = read.lib.docs()
        from enhancements import offer
        hub.engine.refresh()
        choice=offer(hub.read_settings())
        return dict(documents=len(docs), points=sum(d["points"] for d in docs),
                    enhancements=dict(hybrid=hub.engine.hybrid,four_spaces=hub.engine.four,
                                      review_links=hub.engine.chat,pdf_cache=hub.engine.pdf_cache),
                    enhancement_offer={k:choice[k] for k in ("needs_confirmation","question","features")},
                    main_only=sum(d["main_only"] for d in docs),
                    categories=dict(Counter(d["category"] for d in docs)),
                    scope="当前发布版。仅核验只返回通过本地复核的知识点。")

    @register
    def kb_lookup(query: str, limit: int = 4, source_id: str | None = None, category: str | None = None,
                  main_only: bool | None = None, verified_only: bool = False, points_per_source: int = 3,
                  compact: bool = True, offset: int = 0, facet: str = "") -> dict[str, Any]:
        """先查公开书目、正文和知识点。用 reference 回读，point_id 可查引文。仅核验时按知识点逐条返回。"""
        _bounds(0, limit, 30)
        if not 0 <= points_per_source <= 12:
            raise _Input("每个来源可附带 0 到 12 条知识点。")
        result = read.find(query, "all", limit, offset, source_id, category, main_only, verified_only, facet)
        for row in result["items"]:
            if points_per_source and row["points"] and not verified_only:
                points = read.find(query, "point", points_per_source, 0, row["sid"], None, None, True, "")
                row["knowledge"] = [{k:p[k] for k in ("point_id","claim","reference") if k in p}
                                    if compact else p for p in points["items"]]
        return dict(**result, status="ok" if result["items"] else "no_relevant_matches")

    @register
    def kb_read(reference: str, offset: int = 0, limit: int = 3000) -> dict[str, Any]:
        """按 paper:// 引用精读，引文可用 page_reference 展开。next_offset 继续，window_reference 精确引用本窗口。"""
        return read.read(reference, offset, limit)

    @register
    def kb_search(query: str, scope: str = "knowledge", limit: int = 6, offset: int = 0,
                  source_id: str | None = None, category: str | None = None, main_only: bool | None = None,
                  verified_only: bool = False, facet: str = "") -> dict[str, Any]:
        """逐条查 knowledge、main_summary、full_text、document 或 all。主类、副入口、来源取交集。"""
        return read.find(query, scope, limit, offset, source_id, category, main_only, verified_only, facet)

    @register
    def kb_browse(scope: str = "main", source_id: str | None = None, category: str | None = None,
                  main_only: bool | None = None, verified_only: bool = False,
                  offset: int = 0, limit: int = 12, facet: str = "") -> dict[str, Any]:
        """分页浏览 main 书目、points 知识点、summary 摘要、pages 原文页。"""
        return read.find("", scope, limit, offset, source_id, category, main_only, verified_only, facet)

    @register
    def kb_proofs(point_id: str, offset: int = 0, limit: int = 4) -> dict[str, Any]:
        """从已复核知识点或摘要查逐字引文，block_reference 可展开原段，page_reference 可打开整页。"""
        _bounds(offset, limit)
        one = read.proof(point_id)
        return dict(**_page([one][offset:offset+limit],offset,limit,1), point_id=point_id)

    @register
    def kb_locate(query: str, source_id: str | None = None, limit: int = 5,
                  offset: int = 0, verified_only: bool = False) -> dict[str, Any]:
        """原文反查，忽略空白，保留大小写与标点。返回页内位置和覆盖该片段的已核知识点。"""
        return read.locations(query,source_id,offset,limit,checked=verified_only)

    @register
    def kb_pages(query: str, source_id: str | None = None, limit: int = 8, offset: int = 0,
                 mode: str = "all") -> dict[str, Any]:
        """按页查连续文字，忽略空白和大小写。all 查全部可读页，native 查原生文字，checked 查已复核转写。"""
        return read.locations(query,source_id,offset,limit,mode=mode,per_page=True)

    @register
    def kb_associate(point_id: str, space: str = "point", limit: int = 6,
                     verified_only: bool = False, cross_source: bool = True, offset: int = 0) -> dict[str, Any]:
        """按 point、mechanism、function 或 structure 找已复核知识点。关系只作线索。"""
        return read.associate(point_id,space,limit,cross_source,offset)

    @register
    def kb_plus_queries(query: str, queries: list[str] | None = None, source: str = "",
                        category: str = "", facet: str = "", verified_only: bool = False,
                        scope: str = "all", limit: int = 5, offset: int = 0) -> dict[str, Any]:
        """原始问题与扩展词分列。每条都沿用相同主类、副入口、来源与核验要求。"""
        spec = dict(query=query, queries=queries or [], source=source, category=category, facet=facet,
                    verified_only=verified_only, scope=scope)
        out = compare(read.lib, read.viewer, spec, read.facets() if facet else (), limit=limit,offset=offset)
        for group in out["paths"]:
            group.update(read.decorate(group))
        return out

    @register
    def kb_plus_explore(source: str = "", candidate: str = "", refs: list[str] | None = None,
                        neighbors: bool = True, seeds: bool = True, offset: int = 0,
                        limit: int = 4) -> dict[str, Any]:
        """按公开来源编号、候选关系 id 或自选引用探索同读线索。只读已有相似度数据，允许跳过近邻。"""
        return read.explore(source,candidate,refs or [],neighbors,seeds,offset,limit)

    @register
    def kb_plus_rules() -> dict[str, Any]:
        """查看维护规则中必须遵守、建议检查和可以自由判断的部分。"""
        return dict(areas=all_policies(), access="只读当前发布版及复核保留的副入口。")

    @register
    def kb_plus_facets() -> dict[str, Any]:
        """列出当前仍然有效、经显式复核保留的副入口和可读来源。"""
        return dict(facets=read.facets(), scope="仅供导航，主分类保持原样。")

    return server


def run(hub):
    return app(hub).run(transport="stdio")
