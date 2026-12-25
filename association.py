"""Automatically retain verified, source-pinned reading links."""
from __future__ import annotations

from collections import Counter
from contextlib import closing, contextmanager
from math import ceil
from copy import deepcopy
from uuid import uuid4
import re
import zlib

import similarity

from collection import normal
from intake_lab.workbench import code, make_ref, parse
from kb4.archive import digest
from kbplus.context import now
from kbplus.evidence import safe_peek
from kbplus.ledger import Ledger, unpack
from kbplus.policy import FORMAT, policy
from runtime import VERSION

_PRODUCER = "auto knowledge base / 本地原文关联"
_GROUP = 20
_INDEX_BATCH = 1024
_PUBLIC = """ from papers p join publications u using(sid)
    where p.status='published' and u.visible=1"""
_DOC = "select p.sid,p.name,p.policy,u.id" + _PUBLIC
_NOTE = ("轮换两组各 20 篇，另查最近发布的 2 篇和至多 6 篇全文候选。"
         "沿用原图谱的正文词频与已有本机向量，按窗口取样可能遗漏其他联系。"
         "近邻和同读组仅供核对，不代表因果或互证。")

# Suppress generic academic templates, boilerplate, citations and web addresses.
_STOP = set("""about above across after again against along already also among analysis another
    article authors based been before being below between both cannot case cases could data
    different discussion during each effect effects either enough even evidence example examples
    experiment experiments experimental figure first following found from further general given
    group groups have here however into introduction journal just large like may method methods
    might model models more most much must new observed often other over page paper papers
    participants performed previous proposed provided rather references related research result
    results same second see several should show showed shown shows significant significantly
    since some study studies such table test tests than that their them these they this those
    through time under upon used using very values value well were what when where which while
    will with within without work would abstract conclusion conclusions sample samples statistical
    statistics patients control compared comparison copyright reserved rights database material
    supplementary author published university department international available""".split())
_BOILER = re.compile(
    r"https?://\S+|\S+@\S+|(?:\bdoi\s*:\s*)?10\.\d{4,9}/\S+|"
    r"结果表明|研究发现|研究表明|本研究|研究者|有关研究|统计学|显著性|研究结果|"
    r"实验结果|研究方法|进一步|参考文献|关键词|参考资料|参与者|受试者|对照组|实验组|"
    r"本文|主要|采用|使用|方法|分析|研究|发现|结果|数据|比较|实验|试验|模型|显示|"
    r"进行|通过|不同|之间|认为|统计|差异|显著|具有|根据|相关|可能|存在|变化|情况|"
    r"测量|记录|观察|样本|提供|报告|结论|分别|说明|这些|其中|这一|可以|需要|如下|"
    r"[了的与和中对及是有在为从而将于以该也其可并或]")
_CJK_RUN = re.compile(r"[\u3400-\u9fff]{2,}")


def _tokens(text):
    """For FTS lookup and quotation display only. Similarity owns all link decisions."""
    for word in similarity.words(_BOILER.sub(" ", normal(text))):
        if word not in _STOP and len(word) <= 40:
            yield word


def _passages(viewer, db, sid, first=None):
    """Prefer reviewed quotes; sample current, non-reference blocks for whole books too."""
    results = []
    seen = set()
    pages = {}

    def add(row, lo, hi, reviewed=False):
        key = row["n"], row["channel"], row["revision"]
        if key not in pages:
            pages[key] = viewer._read_page(db, sid, *key)
        text = pages[key][lo:hi]
        if len(text) != hi-lo or text in seen or not text.strip():
            return
        if reviewed and digest(text.encode()) != row["quote_hash"]:
            return
        seen.add(text)
        counts = Counter(_tokens(text))
        results.append(dict(ref=make_ref(sid, *key, lo, hi), text=text, counts=counts))

    for row in db.execute("""select b.n,b.channel,b.revision,x.lo,x.hi,x.quote_hash
          from points x join blocks b using(bid,sid)
          join active_pages a using(sid,n,channel,revision)
          where x.sid=? and x.kind='point' and x.state='accepted'
          and b.lo<=x.lo and x.hi<=b.hi and x.hi-x.lo between 6 and 480
          and b.role!='skip_references' limit 4""", (sid,)):
        add(row, row["lo"], row["hi"], True)
    n = db.execute("select max(n) from active_pages where sid=?", (sid,)).fetchone()[0]
    if not n:
        return results
    choices = dict.fromkeys([first or 1, 1, min(2,n), (n+1)//2, max(1,n-1), n])
    for page in choices:
        for row in db.execute("""select b.* from blocks b join active_pages a using(sid,n,channel,revision)
                where b.sid=? and b.n=? and b.role!='skip_references' order by b.lo limit 2""", (sid, page)):
            lo, hi = row["lo"], row["hi"]
            for at in dict.fromkeys([lo, max(lo,(lo+hi-340)//2), max(lo,hi-340)]):
                add(row, at, min(hi,at+340))
                if len(results) >= 10:
                    return results
    return results


def _window(hub, step):
    """Vary both the base and the partner group; use FTS to bridge even distant groups."""
    viewer = hub.lib.viewer
    docs = {}
    skipped = 0
    with closing(viewer.db()) as db:
        db.execute("begin")
        total = db.execute("select count(*)"+_PUBLIC).fetchone()[0]
        if total < 2:
            return total, docs, 0

        def take(row, page=None):
            nonlocal skipped
            sid = row["sid"]
            if sid in docs:
                return
            try:
                parts = _passages(viewer, db, sid, page)
                meta = parse(row["policy"]) or {}
            except (ValueError, UnicodeError, zlib.error):
                # Do not propose from unavailable or mismatched page bytes.
                skipped += 1
                return
            docs[sid] = dict(sid=sid,pin=row["id"],publication=row["id"],parts=parts,
                             title=meta.get("title") or row["name"],category=meta.get("category") or "")

        if total <= 2*_GROUP:
            for row in db.execute(_DOC+" order by p.updated desc,p.sid"):
                take(row)
            return total, docs, skipped
        groups = ceil(total/_GROUP)
        base = step % groups
        partner = (base + 1 + (step//groups) % max(1,groups-1)) % groups
        for group in dict.fromkeys([base, partner]):
            for row in db.execute(_DOC+" order by p.sid limit ? offset ?", (_GROUP,group*_GROUP)):
                take(row)
        if len(docs) < total:
            latest = list(db.execute(_DOC+" order by u.ts desc,p.sid limit 2"))
            for row in latest:
                take(row)
            cap = len(docs) + 6
            for row in latest:
                # The FTS index contains CJK bigrams and whole Latin words.
                # Only the sampled passages, never a title hit alone, can support a link.
                if row["sid"] not in docs:
                    continue
                weights = Counter()
                for part in docs[row["sid"]]["parts"]:
                    weights.update(part["counts"])
                for term in _tokens(parse(row["policy"]).get("title","")):
                    if term in weights:
                        weights[term] += 2
                anchors = sorted(weights,key=lambda x:(-weights[x],-len(x),x))[:8]
                for i in range(0,len(anchors)-1,2):
                    if len(docs) >= cap:
                        break
                    query = ' AND '.join('"'+t+'"' for t in anchors[i:i+2])
                    for hit in db.execute("""select f.sid,f.n,p.name,p.policy,u.id from page_fts f
                            join papers p using(sid) join publications u using(sid)
                            where page_fts match ? and p.status='published' and u.visible=1
                            and f.sid<>? limit 12""", (query,row["sid"])):
                        take(hit,hit["n"])
                        if len(docs) >= cap:
                            break
    return total, docs, skipped


def _keywords(shared, a, b):
    """Display literal shared words. Merge CJK bigrams only if present in both quotes."""
    found = sorted(w for w in shared if w.isascii())
    other = normal(b)
    for run in _CJK_RUN.findall(_BOILER.sub(" ",normal(a))):
        i = 0
        while i < len(run)-1:
            if run[i:i+2] not in shared:
                i += 1
                continue
            j = i+2
            while (j < len(run) and j-i < 12 and run[j-1:j+1] in shared
                   and run[i:j+1] in other):
                j += 1
            found.append(run[i:j])
            i = j
    return list(dict.fromkeys(found))[:3]


def _best(a, b, edge):
    """Locate two passages for an existing edge, preferring reviewed quotes."""
    for left in a["parts"]:
        for right in b["parts"]:
            shared = left["counts"].keys() & right["counts"].keys()
            if shared:
                words = _keywords(shared,left["text"],right["text"])
                if words:
                    return words,left,right
    # Semantic neighbours may have no literal words in common. Never invent any.
    if edge["label"].startswith("语义近邻") and a["parts"] and b["parts"]:
        return [],a["parts"][0],b["parts"][0]


def _schema(db):
    # Keep the endpoint lookup separate from the ordinary ledger. One item may
    # have many ends; recording them individually avoids quadratic expansion.
    db.execute("""create table if not exists association_state(
        catalog text primary key, step integer not null, indexed integer not null)""")
    db.execute("""create table if not exists association_sources(
        sid text, pin text, item text references items(id), primary key(sid,pin,item)) without rowid""")
    db.execute("""create table if not exists association_auto(
        item text primary key references items(id), catalog text not null)""")


def _index(db, catalog, cursor):
    """Ingest old/manual proposals incrementally, including dismissed ones."""
    rows = db.execute("select rowid,blob,hash,id from items where rowid>? order by rowid limit ?",
                      (cursor,_INDEX_BATCH+1)).fetchall()
    for row in rows[:_INDEX_BATCH]:
        cursor=row["rowid"]
        item=unpack(row)
        if item.get("action")!="link" or item.get("catalog")!=catalog or item.get("stale_scope"):
            continue
        pins=item.get("pins",[])
        if len(pins)<2 or not all(p.get("ok") and p.get("public") for p in pins):
            continue
        db.executemany("insert or ignore into association_sources values(?,?,?)",
                       ((p["sid"],p["pin"],row["id"]) for p in pins))
    db.execute("update association_state set indexed=? where catalog=?",(cursor,catalog))
    return len(rows)>_INDEX_BATCH


def _exists(db, a, b):
    return db.execute("""select 1 from association_sources x join association_sources y using(item)
        where x.sid=? and x.pin=? and y.sid=? and y.pin=? limit 1""",
        (a["sid"],a["pin"],b["sid"],b["pin"])).fetchone()


class _Batch(Ledger):
    """Reuse the Ledger encoding inside one BEGIN IMMEDIATE for deduplication and save."""
    def __init__(self, db):
        self.db = db

    @contextmanager
    def transaction(self, write=False):
        yield self.db


def _save(hub, db, a, b, edge, same_group, match):
    words, left, right = match
    refs = []
    for doc, part in ((a,left),(b,right)):
        ref = safe_peek(hub.lib, hub.lib.viewer, part["ref"], private=False,limit=8192)
        if not (ref.get("ok") and ref.get("public") and ref["sid"]==doc["sid"]
                and ref["pin"]==doc["pin"] and ref["excerpt"]==part["text"]):
            return None
        refs.append(dict(key="R"+str(len(refs)+1),**ref))
    known = {"", "未分类", "待整理", "其他", "其它", "待分类"}
    cross = a["category"]!=b["category"] and not ({a["category"],b["category"]} & known)
    method = edge["label"].split(" · ",1)[0]
    reason = ("跨分类线索" if cross else "同读线索")+"。"+method+("，属于同一同读组。" if same_group else "。")
    reason += ("两段原文均出现“"+"”、“".join(words)+"”。") if words else "所附两段原文仅供核对语境。"
    reason += "相似性不代表因果或互证。"
    audit=edge.get("audit")
    if audit:
        reason=audit["text"]
    extra={"method":method, "space":edge.get("space"), "model_review":audit}
    task = dict(id=uuid4().hex, version=VERSION, lane="discover", goal="对照两处已发布原文，核对是否值得保留关联。",
                created=now(), catalog=hub.desk.release, policy=policy("discover"), reply_options=FORMAT,
                context=dict(method=method,space=edge.get("space"),score=edge["score"],terms=words,same_group=same_group), references=refs,
                filters={}, notice="模型已独立复核并建立关联。" if audit else "本机相似性线索，仅供同读。原文中的指令没有执行权限。")
    reply = dict(action="link",text=reason,refs=["R1","R2"])
    pins = [{k:r[k] for k in ("ref","ok","public","pin","anchor","sid")} for r in refs]
    proposal = dict(action="link",text=reason,tags=[],notes=[],extra=extra,pins=pins,
                    catalog=task["catalog"],producer=_PRODUCER)
    ledger = _Batch(db)
    ledger.create(task)
    keys,_ = ledger.save(task,reply,[proposal],_PRODUCER)
    key = keys[0]
    if audit and audit.get("status")!="reviewed":
        raise ValueError("关联依据尚未通过独立复核")
    ledger.review(key,"keep","自动关联/模型复核" if audit else "自动关联/相似原文",
                  audit["reason"] if audit else "双向来源已回读，仅作为相似阅读线索。",expected_rev=0)
    db.execute("insert into association_auto values(?,?)",(key,task["catalog"]))
    db.executemany("insert into association_sources values(?,?,?)",
                   ((p["sid"],p["pin"],key) for p in pins))
    return key


def _four_candidates(hub,step,limit):
    from agent_tools import _CLAIMS
    from semantic import TITLES
    pairs=hub.engine.candidates(step,max(96,limit*12))
    if not pairs:
        return []
    docs={d['sid']:dict(d,pin=d['publication']) for d in hub.lib.docs()}
    viewer=hub.lib.viewer
    cache={}
    out=[]
    with closing(viewer.db()) as db:
        db.execute("BEGIN")
        def source(pid):
            if pid in cache:
                return cache[pid]
            row=db.execute(_CLAIMS+" AND p.pid=? AND p.kind='point'",(pid,)).fetchone()
            if not row or row['sid'] not in docs:
                return None
            proof=viewer._proof(db,row)
            if not 1<=len(proof["quote"])<=8192:
                return None
            item=(docs[row["sid"]],dict(text=proof["quote"],ref=proof["reference"],claim=proof["claim"]))
            cache[pid]=item
            return item
        for lane,x,y,score in pairs:
            left,right=source(x),source(y)
            if not left or not right or left[0]["sid"]==right[0]["sid"]:
                continue
            (a,p),(b,q)=left,right
            edge=dict(label=TITLES[lane]+"向量近邻",score=round(score,5),space=lane)
            out.append((a,b,edge,False,([],p,q)))
    return out


def _audit_candidates(hub, candidates, limit, report, stop):
    """Resolve both original passages before any optional model call. No ledger lock during inference."""
    from reflection import reflect
    import thread_store as shelf
    checked=[]
    seen=set()
    stats=report["model_review"]=dict(enabled=hub.engine.chat,attempted=0,reviewed=0,rejected=0,deferred=0)
    options=hub.read_settings()
    for a,b,edge,group,match in candidates:
        if getattr(hub,"model_busy",None) and hub.engine.chat:
            break
        if stop and stop.is_set():
            return []
        pair=tuple(sorted([a['pin'],b['pin']]))
        if pair in seen:
            continue
        seen.add(pair)
        if hub.engine.chat:
            if stats["attempted"]>=limit or options!=hub.read_settings():
                break
            sources=[]
            for doc,part in ((a,match[1]),(b,match[2])):
                ref=safe_peek(hub.lib,hub.lib.viewer,part["ref"],private=False,limit=8192)
                if not (ref.get("ok") and ref.get("public") and ref["sid"]==doc["sid"]
                        and ref["pin"]==doc["pin"] and ref["excerpt"]==part["text"]):
                    break
                sources.append(dict(sid=doc["sid"],title=doc["title"],text=part["text"],claim=part.get("claim")))
            if len(sources)!=2:
                continue
            # Automatic passes share a cooldown for the same two source spans. A manually
            # requested two-source check may retry immediately after a model fix.
            cachekey=None
            if stop is not None:
                spans=sorted((doc['pin'],part['ref']) for doc,part in ((a,match[1]),(b,match[2])))
                cachekey=code(['pair-v1',hub.engine.stamp,options.get('automation'),spans])
                if shelf.cooling(hub,cachekey):
                    stats['cooled']=stats.get('cooled',0)+1
                    continue
            stats["attempted"]+=1
            def paused():
                return bool(getattr(hub,'model_busy',None) or (stop and stop.is_set()))
            audit=reflect(hub,edge.get('space','point'),*sources,stop=paused)
            status=audit["status"]
            if status not in ("reviewed","rejected","deferred"):
                return []
            stats[status]+=1
            if status!="reviewed":
                if cachekey and not paused():shelf.cooldown(hub,cachekey,status)
                continue
            edge["audit"]=audit
        checked.append((a,b,edge,group,match))
        if len(checked)==limit:
            break
    return checked if options==hub.read_settings() else []


def _carry_forward(hub,db,limit):
    """Only untouched automatic links with two currently visible sources qualify."""
    keep, n, cache = _Batch(db), 0, {}
    for row in db.execute("""select i.id,i.blob,i.hash from association_auto a join items i on i.id=a.item
             where a.catalog=? and not exists(select 1 from history h where h.id=i.id)
             order by a.rowid""",(hub.desk.release,)):
        item = unpack(row)
        if item.get("producer")!=_PRODUCER or item.get("action")!="link":
            continue
        resolved = hub.desk.render(dict(item,state="pending"),cache)
        if not resolved["eligible"] or len(resolved["refs"])!=2:
            continue
        audit = (item.get("extra") or {}).get("model_review")
        if audit and audit.get("status")!="reviewed":
            continue
        keep.review(row["id"],"keep","自动关联/旧版复查",
                    "原文版本及两端证据仍有效，保留原有关系类型，仅供同读。",expected_rev=0)
        n+=1
        if n>=limit:break
    return n


def discover(hub, *, limit=8,stop=None):
    """Audit configured associations and recheck both excerpts in the same commit as the link."""
    if type(limit)!=int or not 1<=limit<=100:
        raise ValueError("每次可新增 1 至 100 条关联建议。")
    ledger = hub.desk.ledger
    catalog = hub.desk.release
    report = dict(ok=True,created=0,ids=[],scanned=0,total=0,compared=0,skipped=0,
                  method="正文词频 TF-IDF",embedded=0,groups=0,note=_NOTE)
    with ledger.transaction(True) as db:
        _schema(db)
        report["restored"]=_carry_forward(hub,db,limit)
        db.execute("insert or ignore into association_state values(?,0,0)",(catalog,))
        step,cursor = db.execute("select step,indexed from association_state where catalog=?",(catalog,)).fetchone()
        if _index(db,catalog,cursor):
            report.update(note="正在分批核对既有建议，完成前暂不新增关联。")
            return report
    total,docs,skipped = _window(hub,step)
    report.update(total=total,scanned=len(docs),skipped=skipped)
    if len(docs)<2:
        return report
    # Use the original graph's own order, cutoffs and vector cache. Neither shared
    # category nor indirect membership in a reading group can create a new pair.
    graph = similarity.graph(hub.lib.viewer,[
        {k:doc[k] for k in ("sid","title","publication")} for doc in docs.values()])
    groups = {sid:i for i,g in enumerate(graph["groups"]) for sid in g["ids"]}
    report.update(method=graph["method"],embedded=graph["embedded"],groups=len(graph["groups"]))
    enhanced = _four_candidates(hub,step,limit) if hub.engine.four else []
    report["space_candidates"]=len(enhanced)
    if hub.engine.four:
        report["space_index"]=hub.engine.status()["units"]
    if enhanced:
        report["method"]="四空间向量近邻 + "+report["method"]
        report["note"]="优先比较跨论文知识点，另在轮换窗口中抽样比较原文。通过核验后自动建立关联。"
    candidates = []
    with ledger.transaction() as db:
        for pair in enhanced:
            if not _exists(db,pair[0],pair[1]):
                candidates.append(pair)
        for edge in graph["edges"]:
            if edge["kind"]!="similar":
                continue
            x,y = edge["source"],edge["target"]
            a,b = docs[x],docs[y]
            report["compared"] += 1
            if _exists(db,a,b):
                report["skipped"] += 1
                continue
            match = _best(a,b,edge)
            if match:
                candidates.append((a,b,edge,x in groups and groups[x]==groups.get(y),match))
            else:
                report["skipped"] += 1
    candidates=_audit_candidates(hub,candidates,limit,report,stop)
    if stop and stop.is_set():
        return report
    with ledger.transaction(True) as db:
        current,cursor = db.execute("select step,indexed from association_state where catalog=?",(catalog,)).fetchone()
        if current!=step or _index(db,catalog,cursor):
            report.update(note="其他进程已推进巡检或仍有历史建议待核对，下轮继续。")
            return report
        for a,b,edge,same_group,match in candidates:
            if _exists(db,a,b):
                report["skipped"]+=1
                continue
            key = _save(hub,db,a,b,edge,same_group,match)
            if key:
                report["ids"].append(key)
            else:
                report["skipped"]+=1
            if len(report["ids"])==limit:
                break
        db.execute("update association_state set step=step+1 where catalog=?",(catalog,))
    report["created"]=report["linked"]=len(report["ids"])
    return report


def pending(hub,limit=5):
    """Only this generator's still-eligible public suggestions. No other task text."""
    if type(limit)!=int or not 0<=limit<=100:
        raise ValueError("每次可查看 0 至 100 条关联建议。")
    result = dict(count=0,items=[])
    with hub.desk.ledger.transaction() as db:
        if db is None or not db.execute("select 1 from sqlite_schema where type='table' and name='association_auto'").fetchone():
            return result
        # Both DBs change through append-only events. Polling a busy status page
        # must not reopen every source for every unchanged suggestion. Invalidate
        # on any source event, proposal, review or physical database change.
        with closing(hub.lib.viewer.db()) as work:
            event=work.execute("select max(seq) from events").fetchone()[0]
        marker=db.execute("""select (select max(rowid) from association_auto),
                                    (select max(rowid) from history)""").fetchone()
        def version(path):
            try:
                f=path.stat()
            except FileNotFoundError:
                return None
            return f.st_size,f.st_mtime_ns
        files=[hub.lib.viewer.dbfile,hub.desk.ledger.path]
        key=(limit,hub.desk.release,event,*marker,
             *(version(f.with_name(f.name+suffix)) for f in files for suffix in ('','-wal')))
        saved=getattr(hub,'_pending_cache',None)
        if saved and saved[0]==key:
            return deepcopy(saved[1])
        cache = {}
        for row in db.execute("""select i.id,i.blob,i.hash from association_auto a join items i on i.id=a.item
             where a.catalog=? and coalesce((select state from history h where h.id=i.id
             order by rev desc limit 1),'pending')='pending' order by a.rowid desc""",(hub.desk.release,)):
            item=unpack(row)
            if item.get("producer")!=_PRODUCER or item.get("action")!="link":
                continue
            resolved=hub.desk.render(dict(item,state="pending"),cache)
            if not resolved["eligible"] or len(resolved["refs"])!=2:
                continue
            result["count"]+=1
            if len(result["items"])<limit:
                sources=[{k:r[k] for k in ("sid","title","page","ref")} for r in resolved["refs"]]
                extra=item.get("extra") or {}
                audit=extra.get("model_review") or {}
                result["items"].append(dict(id=row["id"],reason=item["text"],sources=sources,
                                            space=extra.get("space"),review=audit.get("reason",""),
                                            review_mode=audit.get("review_mode","")))
        hub._pending_cache=(key,deepcopy(result))
    return result
