"""Derived, edition-bound retrieval index. SQLite holds vectors and offsets, never a second text archive."""
from __future__ import annotations

from array import array
from collections import Counter
from contextlib import closing, contextmanager
from copy import deepcopy
import itertools
import math
import sqlite3
import threading

from kb4.archive import compact, digest
from intake_lab.workbench import make_ref
from enhancements import select

SPACES = ("point", "mechanism", "function", "structure")
TITLES = dict(zip(SPACES,("知识点","机制","功能","结构")))
FILE = "入库工作台/语义索引.sqlite"
SCHEMA = """
CREATE TABLE IF NOT EXISTS indexed(sid TEXT PRIMARY KEY, pub TEXT, stamp TEXT, dim INTEGER);
CREATE TABLE IF NOT EXISTS unit(sid TEXT, lane TEXT, uid TEXT, n INTEGER, lo INTEGER, hi INTEGER,
                                vec BLOB NOT NULL, PRIMARY KEY(sid,lane,uid)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS by_lane ON unit(lane,uid);
CREATE TABLE IF NOT EXISTS neighbor(lane TEXT, src TEXT, dst TEXT, score REAL,
                                    PRIMARY KEY(lane,src,dst)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS best ON neighbor(lane,score DESC);
CREATE TABLE IF NOT EXISTS ready(id INTEGER PRIMARY KEY, snapshot TEXT);
CREATE TABLE IF NOT EXISTS input_seal(sid TEXT,lane TEXT,uid TEXT,seal TEXT NOT NULL,
                                   PRIMARY KEY(sid,lane,uid)) WITHOUT ROWID;
"""


def _vector(raw):
    v = array("f")
    v.frombytes(raw)
    return v


def _blocks(text):
    """Overlapping passages; retain exact character offsets for PDF/reader citations."""
    start = 0
    while start < len(text):
        section = text[start:start+440]
        size = 440 if sum(ord(c)>0x2fff for c in section)>90 else 1050
        end = min(start+size,len(text))
        if end < len(text):
            boundary = max(text.rfind(x,start+size//2,end) for x in ("\n","。",". ","！","？"))
            if boundary >= 0:
                end = boundary+1
        if text[start:end].strip():
            yield start,end
        if end == len(text):
            return
        start = end-64


def _dot(rows, vector):
    """NumPy is already provided by local BGE. An HTTP-only setup also works without it."""
    try:
        import numpy as np
    except ImportError:
        return [sum(a*b for a,b in zip(_vector(row["vec"]),vector,strict=True)) for row in rows]
    matrix = np.frombuffer(b''.join(r['vec'] for r in rows),dtype=np.float32).reshape(len(rows),len(vector))
    return np.einsum('ij,j->i',matrix,np.asarray(vector,dtype=np.float32)).tolist()


def _knn(rows, stop, k=12, *, queries=None):
    """Exact cross-paper neighbours. A separate query set scores only a changed rectangle."""
    if not rows or queries is None and len({r["sid"] for r in rows}) < 2:
        return
    wanted = rows if queries is None else queries
    try:
        import numpy as np
    except ImportError:
        import heapq
        for r in wanted:
            if stop and stop.is_set():
                raise InterruptedError
            scores = _dot(rows,_vector(r["vec"]))
            eligible=((min(s,1.),a["uid"]) for a,s in zip(rows,scores) if a["sid"]!=r["sid"] and math.isfinite(s))
            for score,other in heapq.nlargest(k,eligible):
                yield r["lane"],r["uid"],other,score
        return
    matrix = np.frombuffer(b''.join(r['vec'] for r in rows),dtype=np.float32).reshape(len(rows),-1)
    ids = {sid:i for i,sid in enumerate(sorted({r['sid'] for r in rows}))}
    owner = np.array([ids[r["sid"]] for r in rows])
    take = min(k,len(rows))
    for i in range(0,len(wanted),64):
        if stop and stop.is_set():
            raise InterruptedError
        part = wanted[i:i+64]
        if wanted is rows:
            q, mine = matrix[i:i+64], owner[i:i+64]
        else:
            q = np.frombuffer(b''.join(r['vec'] for r in part),dtype=np.float32).reshape(len(part),-1)
            mine = np.array([ids.get(r["sid"],-1) for r in part])
        sims = q @ matrix.T
        sims[mine[:,None] == owner[None,:]] = -np.inf
        np.minimum(sims,1.,out=sims)
        for r,scores in zip(part,sims):
            # Rows are ordered by uid. Prefer larger uid on ties, as in the scalar path
            # and the incremental SQL merge, including exact duplicate embeddings.
            cutoff = np.partition(scores,len(scores)-take)[-take]
            above = np.flatnonzero(scores>cutoff)
            tied = np.flatnonzero(scores==cutoff)[-(take-len(above)):]
            for x in itertools.chain(above,tied):
                s = float(scores[x])
                if math.isfinite(s):
                    yield r['lane'],r["uid"],rows[x]["uid"],s


def _seal(pub, fingerprint, rows):
    """Bind the entire stored bundle, including intentionally absent axes, to one input."""
    hashes = sorted((*r[1:6],digest(r[6])) for r in rows)
    return digest(compact([pub,fingerprint,hashes]).encode())


def _current(db, version):
    if db.execute("pragma data_version").fetchone()[0] != version:
        raise InterruptedError


class Engine:
    def __init__(self,hub):
        self.hub = hub
        self.guard = threading.Lock()
        self.loading = threading.Lock()
        self.background = False
        self.error = ''
        self.search_error = ''
        self.last = {}
        self._settings = None
        self.configure(hub.settings)

    def configure(self,cfg):
        options = cfg["enhancements"],cfg["automation"],cfg.get("perspectives","auto")
        with self.guard:
            if self._settings == options:
                return
            plan, hybrid, four, chat = select(cfg)
            if self._settings is not None and (self.plan.get("backend"), self.plan.get("fingerprint")) != (
                    plan.get("backend"),plan.get("fingerprint")):
                import embedding_backend
                embedding_backend.release(self.plan)
            self._settings = deepcopy(options)
            self.plan,self.hybrid,self.four,self.chat = plan,hybrid,four,chat
            self.model_axes = chat and options[2]!="local"
            self.enabled = hybrid or four
            self.stamp = digest(compact(["m3-2",plan.get("fingerprint"),hybrid,four,
                                         cfg["automation"]["primary"] if self.model_axes else None]).encode())
            self.error=self.search_error=''
            self.last={}

    def refresh(self):
        self.configure(self.hub.read_settings())

    @property
    def pdf_cache(self):
        return self.hub.read_settings()["enhancements"]["pdf_cache"]=="on"

    @contextmanager
    def connection(self, write=False):
        path=self.hub.inbox._path(FILE)
        if not write and not path.is_file():
            yield None
            return
        for suffix in ('-wal','-shm','-journal'):
            self.hub.inbox._path(FILE+suffix)
        uri=path.as_uri()+("?mode=rwc" if write else "?mode=ro")
        with closing(sqlite3.connect(uri,uri=True,timeout=2 if write else .2)) as db:
            db.row_factory=sqlite3.Row
            db.execute("pragma trusted_schema=off")
            if write:
                db.execute("pragma journal_mode=WAL")
                db.executescript(SCHEMA)
            else:
                db.execute("pragma query_only=on")
                db.execute("begin")
            yield db

    def status(self):
        import embedding_backend
        settings=self._settings[0]
        row=dict(backend=self.plan["backend"],recommended=self.plan.get("recommended",self.plan["backend"]),
                 hardware=self.plan.get('hardware',{}),reason=self.plan["reason"],
                 hybrid=self.hybrid,four_spaces=self.four,review_links=self.chat,pdf_cache=settings["pdf_cache"]=="on",
                 requested={k:settings[k] for k in ("hybrid","four_spaces","review_links","pdf_cache")},
                 busy=self.loading.locked(),error=self.error,search_error=self.search_error,
                 ready=bool(self.enabled and embedding_backend.ready(self.plan)),
                 indexed=0,units={},neighbors=0)
        if self.enabled:
            try:
                with self.connection() as db:
                    if db is not None:
                        live = {d["sid"]:d["publication"] for d in self.hub.lib.docs()}
                        valid = self._valid(db,live)
                        row["indexed"]=len(valid)
                        row["units"]=dict(_counts(db,valid))
                        if self._snapshot_ok(db,live):
                            row["neighbors"]=db.execute("select count(*) from neighbor").fetchone()[0]
            except (OSError,ValueError,sqlite3.Error):
                row["error"]="索引暂不可读，使用词法检索。"
        return row

    def _valid(self,db,live):
        return {sid for sid,pub in db.execute("select sid,pub from indexed where stamp=?",(self.stamp,))
                if live.get(sid)==pub}

    def _snapshot(self,live):
        return digest(compact([self.stamp,sorted(live.items())]).encode())

    def _snapshot_ok(self,db,live):
        return bool(db.execute("select 1 from ready where id=1 and snapshot=?",(self._snapshot(live),)).fetchone())

    def complete(self):
        live={d['sid']:d['publication'] for d in self.hub.lib.docs()}
        with self.connection() as db:
            return not live or bool(db and self._snapshot_ok(db,live))

    def _records(self,doc):
        viewer=self.hub.lib.viewer
        sid=doc['sid']
        rows=[]
        claims=[]
        with closing(viewer.db()) as db:
            db.execute('begin')
            if not db.execute("""select 1 from publications u join papers w using(sid)
                    where u.sid=? and u.visible=1 and u.id=? and w.status='published'""",
                    (sid,doc['publication'])).fetchone():
                raise InterruptedError
            viewer._check_publication(db,sid)
            for p in db.execute("select * from active_pages where sid=? order by n",(sid,)):
                if not self.hybrid:
                    break
                n=p["n"]
                if not rows:
                    rows.append(("document","title",n,0,0,doc["title"],sid))
                body=viewer._read_page(db,sid,n,p["channel"],p["revision"])
                for a,b in _blocks(body):
                    rows.append(("page",f"{n}:{a}",n,a,b,body[a:b],(p["channel"],p["revision"])))
            for point in db.execute("""select p.* from points p join blocks b using(sid,bid)
                   join active_pages a using(sid,n,channel,revision)
                   where p.sid=? and p.state='accepted' order by p.pid""",(sid,)):
                proof=viewer._proof(db,point)
                pid,kind=proof["pid"],proof["kind"]
                if kind!='point' and not self.hybrid:
                    continue
                desc=proof["claim"]
                if proof["quote"] != desc:
                    desc = desc[:650]+"\n"+proof["quote"][:550]
                rows.append((kind,pid,proof["page"],point["lo"],point["hi"],desc,(proof["reference"],point["quote_hash"])))
                if self.four and kind=="point":
                    claims.append(dict(pid=pid,claim=proof['claim'],quote=proof['quote']))
        return rows,claims

    def _check(self,stamp,stop):
        if (stop and (stop.is_set() or getattr(self.hub,"model_busy",None))) or stamp!=self.stamp:
            raise InterruptedError
        cfg=self.hub.read_settings()
        if (cfg["enhancements"],cfg["automation"],cfg.get("perspectives","auto"))!=self._settings:
            raise InterruptedError

    def _build_one(self,db,doc,stamp,stop,dim,version,delta,stats):
        from embedding_backend import encode
        sid,pub=doc["sid"],doc["publication"]
        rows,claims=self._records(doc)
        claims={r["pid"]:r for r in claims}
        old=db.execute("select pub,dim from indexed where sid=? and stamp=?",(sid,stamp)).fetchone()
        previous={(r[0],r[1]) for r in db.execute("select lane,uid from unit where sid=?",(sid,))}
        seals,retained,keys,output=[],set(),{},[]
        fresh=[]
        for lane,uid,n,lo,hi,text,proof in rows:
            # Bind the full proof as well as truncated embedding text and the source revision.
            item=(lane,uid,n,lo,hi,text)
            key=digest(compact([stamp,sid,item,proof,claims.get(uid)]).encode())
            keys[lane,uid]=key
            if old and old["dim"] and old["dim"]==dim:
                expected=db.execute("select seal from input_seal where sid=? and lane=? and uid=?",
                                    (sid,lane,uid)).fetchone()
                if expected:
                    # Match the (sid,lane,uid) primary key directly, even in long books.
                    axes=SPACES if lane=="point" else (lane,)
                    marks=",".join("?" for _ in axes)
                    bundle=list(db.execute(f"""select sid,lane,uid,n,lo,hi,vec from unit
                                            where sid=? and lane in ({marks}) and uid=?""",(sid,*axes,uid)))
                    if (any(r["lane"]==lane for r in bundle) and all(len(r["vec"])==4*dim for r in bundle)
                            and expected[0]==_seal(old["pub"],key,bundle)):
                        retained.update((r["lane"],uid) for r in bundle)
                        seals.append((sid,lane,uid,_seal(pub,key,bundle)))
                        continue
                    # Missing or damaged vectors may still appear in the previous top-k.
                    # An incremental merge is not safe for these spaces.
                    for axis in axes:
                        if axis in SPACES:
                            delta[axis]=None
            fresh.append(item)
        needed=[claims[uid] for lane,uid,*_ in fresh if lane=="point" and uid in claims]
        if needed:
            from perspectives import extract
            for i in range(0,len(needed),8):
                self._check(stamp,stop)
                part=needed[i:i+8]
                if stop and self.model_axes:
                    from model_service import intake_due
                    if intake_due(self.hub):raise InterruptedError
                facets=extract(self.hub,part,use_model=self.model_axes,stop=stop)
                for r in part:
                    for lane,text in facets.get(r["pid"],{}).items():
                        if lane in SPACES[1:] and text.strip():
                            fresh.append((lane,r['pid'],0,0,0,text))
        n=max(1,min(self.plan["batch_size"],16))
        bundles={}
        for i in range(0,len(fresh),n):
            self._check(stamp,stop)
            batch=fresh[i:i+n]
            vectors=encode(self.plan,[r[-1] for r in batch])
            for r,v in zip(batch,vectors,strict=True):
                if not v or (dim and dim!=len(v)) or not all(math.isfinite(x) for x in v):
                    raise ValueError("向量无效或维数改变，请重新构建索引。")
                dim=len(v)
                unit=(sid,*r[:-1],array("f",v).tobytes())
                output.append(unit)
                lane,uid=r[:2]
                bundles.setdefault(("point" if lane in SPACES else lane,uid),[]).append(unit)
                if delta.get(lane) is not None:
                    delta[lane].add(uid)
        for (lane,uid),bundle in bundles.items():
            seals.append((sid,lane,uid,_seal(pub,keys[lane,uid],bundle)))
        removed=previous-retained
        for lane,_ in removed:
            if lane in SPACES:
                delta[lane]=None  # A replacement can displace an old top-k result.
        self._check(stamp,stop)
        with db:
            db.execute("begin immediate")
            _current(db,version)
            with closing(self.hub.lib.viewer.db()) as reader:
                if not reader.execute("""select 1 from publications u join papers p using(sid)
                              where u.sid=? and u.id=? and u.visible=1 and p.status='published'""",(sid,pub)).fetchone():
                    raise InterruptedError
            db.execute("delete from ready")
            db.executemany("delete from unit where sid=? and lane=? and uid=?",((sid,*r) for r in removed))
            db.executemany("insert into unit values (?,?,?,?,?,?,?)",output)
            db.execute("delete from input_seal where sid=?",(sid,))
            db.executemany("insert into input_seal values(?,?,?,?)",seals)
            db.execute("insert or replace into indexed values(?,?,?,?)",(sid,pub,stamp,dim or 0))
        stats["reused"]+=len(retained)
        stats["encoded"]+=len(output)
        stats["perspective_points"]+=len(needed)
        return dim

    def build(self, *, rebuild=False, stop=None):
        self.refresh()
        if not self.enabled:
            return dict(ok=True,active=False,reason=self.plan["reason"],refreshed=0)
        if not self.loading.acquire(blocking=False):
            return dict(ok=True,active=True,busy=True,refreshed=0)
        try:
            stamp=self.stamp
            self._check(stamp,stop)
            docs=self.hub.lib.docs()
            live={d["sid"]:d["publication"] for d in docs}
            stats=dict(reused=0,encoded=0,perspective_points=0,neighbor_updates={})
            count=0
            with self.connection(True) as db:
                version=db.execute("pragma data_version").fetchone()[0]
                prior={sid:pub for sid,pub in db.execute("select sid,pub from indexed where stamp=?",(stamp,))}
                good=self._valid(db,live) if not rebuild else set()
                obsolete={r[0] for r in db.execute("select sid from indexed")}
                if not rebuild:
                    obsolete-=prior.keys() & live.keys()
                # A previous incomplete build cannot supply a safe neighbour baseline.
                incremental=not rebuild and not obsolete and self._snapshot_ok(db,prior)
                delta={lane:set() if incremental else None for lane in SPACES}
                if obsolete or rebuild:
                    with db:
                        db.execute("begin immediate")
                        _current(db,version)
                        db.execute("delete from ready")
                        db.execute("delete from neighbor")
                        for table in ("unit","input_seal","indexed"):
                            if rebuild:
                                db.execute("delete from "+table)
                            else:
                                db.executemany("delete from "+table+" where sid=?",((sid,) for sid in obsolete))
                dim=db.execute("select max(dim) from indexed where stamp=?",(stamp,)).fetchone()[0]
                for doc in docs:
                    if doc["sid"] not in good:
                        self._check(stamp,stop)
                        dim=self._build_one(db,doc,stamp,stop,dim,version,delta,stats)
                        count+=1
                self._check(stamp,stop)
                if self.four and live:
                    self._materialize(db,live,stamp,stop,version,delta,stats)
            self.last=dict(ok=True,active=True,refreshed=count,documents=len(docs),dimensions=dim or 0,**stats)
            self.error=""
            return self.last
        except InterruptedError:
            return dict(ok=False,interrupted=True,error="服务停止、入库优先或配置和版本已变化，请稍后重试。")
        except Exception as exc:
            self.error="向量索引更新失败（"+type(exc).__name__+"），已保留词法检索。"
            return dict(ok=False,error=self.error,active=True)
        finally:
            self.loading.release()

    def _materialize(self,db,live,stamp,stop,version,delta,stats):
        if self._snapshot_ok(db,live):
            return
        if self._valid(db,live)!=set(live):
            raise InterruptedError
        # Keep the existing top-k for unchanged sources. Only score added rows
        # against the corpus and old rows against additions. Streaming staging
        # bounds Python memory to one space plus a matrix tile, not all edges.
        db.execute("create temp table candidates(lane text,src text,dst text,score real)")
        put="insert into candidates values(?,?,?,?)"
        for lane,added in delta.items():
            self._check(stamp,stop)
            if added is not None and not added:
                continue
            rows=db.execute("select uid,sid,lane,vec from unit where lane=? order by uid",(lane,)).fetchall()
            if added is None or len(added)*2>=len(rows):
                stats["neighbor_updates"][lane]="full"
                db.executemany(put,_knn(rows,stop))
            else:
                stats["neighbor_updates"][lane]="append"
                old=[r for r in rows if r["uid"] not in added]
                new=[r for r in rows if r["uid"] in added]
                db.execute("insert into candidates select * from neighbor where lane=?",(lane,))
                db.executemany(put,_knn(rows,stop,queries=new))
                db.executemany(put,_knn(new,stop,queries=old))
                del old,new
            del rows
            db.commit()  # Only temporary results exist here; ready is still absent.
        self._check(stamp,stop)
        with db:
            db.execute("begin immediate")
            _current(db,version)
            if (self._valid(db,live)!=set(live) or
                    {d["sid"]:d["publication"] for d in self.hub.lib.docs()}!=live):
                raise InterruptedError
            for lane,mode in stats["neighbor_updates"].items():
                db.execute("delete from neighbor where lane=?",(lane,))
                if mode=="append":
                    db.execute("""insert into neighbor select lane,src,dst,score from
                               (select *,row_number() over(partition by src order by score desc,dst desc) as pos
                                from candidates where lane=?) where pos<=12""",(lane,))
                else:
                    db.execute("insert into neighbor select * from candidates where lane=?",(lane,))
            db.execute("insert or replace into ready values(1,?)",(self._snapshot(live),))

    def worker(self,stop):
        from embedding_backend import warmup
        from model_service import intake_due
        token=None
        while not stop.is_set():
            try:
                self.refresh()
                if self.enabled and not intake_due(self.hub):
                    with closing(self.hub.lib.viewer.db()) as db:
                        seq=db.execute("select max(seq) from events").fetchone()[0]
                    current=(seq,self.stamp)
                    if current!=token:
                        result=self.build(stop=stop)
                        if result.get("ok") and not result.get("busy"):
                            token=current
                            if result.get("documents") and self.hybrid and not getattr(self.hub,"model_busy",None):
                                warmup(self.plan)
                else:
                    token=None
            except Exception as exc:
                self.error=f"后台索引暂不可用（{type(exc).__name__}），收件与词法检索继续。"
            stop.wait(45 if self.error else 5)


    def search(self,q,docs,kind):
        """Return only a bounded set of candidates, rehydrated from current, published originals."""
        import embedding_backend
        self.refresh()
        if not self.hybrid or not q or not docs:
            return []
        stamp=self.stamp
        live={sid:d['publication'] for sid,d in docs.items()}
        lanes=("document","page","summary","point") if kind=="all" else (kind,)
        try:
            with self.connection() as db:
                valid=self._valid(db,live) if db else set()
            if not valid:
                return []
            vector=embedding_backend.encode(self.plan,[q],wait=not self.background)[0]
            best={}
            with self.connection() as db:
                if db is None:
                    return []
                valid=self._valid(db,live)
                for lane in lanes:
                    cur=db.execute("select * from unit where lane=? order by sid,uid",(lane,))
                    while batch:=cur.fetchmany(384):
                        rows=[r for r in batch if r['sid'] in valid and len(r['vec'])==4*len(vector)]
                        if not rows:
                            continue
                        for r,score in zip(rows,_dot(rows,vector)):
                            if not math.isfinite(score) or not .44<=score<=1.001:
                                continue
                            key=r['sid'] if kind=="all" else (r['sid'],r['n'] if kind=="page" else r['uid'])
                            if key not in best or score>best[key][0]:
                                best[key]=score,{k:r[k] for k in r.keys() if k!='vec'}
            self._check(stamp,None)
            top=sorted(best.values(),key=lambda pair:(-pair[0],pair[1]['sid'],pair[1]['uid']))[:80]
            self.search_error=''
            return self._resolve(docs,top)
        except Exception as exc:
            self.search_error=f"本次使用词法检索（{type(exc).__name__}）。"
            return []

    def _resolve(self,docs,top):
        viewer=self.hub.lib.viewer
        hits=[]
        with closing(viewer.db()) as db:
            db.execute("begin")
            for score,r in top:
                sid,n,lane=r["sid"],r["n"],r["lane"]
                d=docs[sid]
                p=db.execute("""select a.* from active_pages a join publications u using(sid)
                      join papers w using(sid) where w.status='published' and u.visible=1 and u.id=?
                      and a.sid=? and a.n=?""",(d["publication"],sid,n)).fetchone()
                if not p:
                    continue
                ref=make_ref(sid,n,p["channel"],p["revision"])
                extra={}
                if lane in ("point","summary"):
                    row=db.execute("""select p.* from points p join blocks b using(bid,sid)
                            join active_pages a using(sid,n,channel,revision)
                            where p.state='accepted' and p.pid=? and p.sid=? and b.n=? and p.kind=?""",
                            (r["uid"],sid,n,lane)).fetchone()
                    if not row:
                        continue
                    proof=viewer._proof(db,row)
                    ref,preview=proof["reference"],proof["claim"]
                    extra["point_id"]=row["pid"]
                elif lane=="page":
                    text=viewer._read_page(db,sid,n,p['channel'],p['revision'])
                    a,b=r['lo'],r['hi']
                    if not 0<=a<b<=len(text):
                        continue
                    preview=text[a:b]
                    extra.update(match_offset=a,match_reference=make_ref(sid,n,p['channel'],p['revision'],a,b))
                else:
                    preview=d["title"]
                hits.append(dict(d,preview=preview[:450],reference=ref,page=n,scope="published_"+lane,
                                 similarity=round(min(score,1.),5),retrieval='semantic',**extra))
        return hits

    def nearby(self,pid,space,cross=True):
        """Missing axes return no hits. Never substitute a different space."""
        self.refresh()
        if not self.four or space not in SPACES:
            return None
        live={d['sid']:d['publication'] for d in self.hub.lib.docs()}
        with self.connection() as db:
            if db is None:
                return None
            valid=self._valid(db,live)
            origin=db.execute("select * from unit where lane=? and uid=?",(space,pid)).fetchone()
            if not origin or origin['sid'] not in valid:
                return None
            v=_vector(origin['vec'])
            found=[]
            cur=db.execute("select uid,sid,vec from unit where lane=? and uid!=?",(space,pid))
            while batch:=cur.fetchmany(512):
                rows=[r for r in batch if r['sid'] in valid and (not cross or r['sid']!=origin['sid'])]
                if rows:
                    found.extend((r["uid"],min(1.,s)) for r,s in zip(rows,_dot(rows,v)) if math.isfinite(s))
            return sorted(found,key=lambda x:(-x[1],x[0]))

    def candidates(self,step,limit):
        """Interleave bounded windows of cross-paper edges from a current snapshot."""
        if not self.four or limit<=0:
            return []
        live={d['sid']:d['publication'] for d in self.hub.lib.docs()}
        if len(live)<2:
            return []
        with self.connection() as db:
            if db is None or not self._snapshot_ok(db,live):
                return []
            # Start on different axes per pass. The first pass favors mechanism,
            # function and structure over generic topical similarity.
            shift=1+step%len(SPACES)
            pools=(_pair_window(db,lane,live,step,limit) for lane in SPACES[shift:]+SPACES[:shift])
            merged=(row for group in itertools.zip_longest(*pools) for row in group if row)
            return list(itertools.islice(merged,limit))


def _pair_window(db,lane,live,step,limit):
    # A pair can occur in both directions. LEFT JOIN keeps invalid rows inside
    # the read bound even if an endpoint has disappeared from a damaged index.
    cap=max(16,2*limit+1)
    sql="""select n.src,n.dst,n.score,a.sid,b.sid from neighbor n
           left join unit a on a.lane=n.lane and a.uid=n.src
           left join unit b on b.lane=n.lane and b.uid=n.dst
           where n.lane=? and """
    seen=set()
    def distinct(rows):
        for src,dst,score,a,b in rows:
            if a==b or a not in live or b not in live or src==dst:
                continue
            if not isinstance(score,(int,float)) or not .46<=score<=1.001:
                continue
            key=tuple(sorted((src,dst)))
            if key not in seen:
                seen.add(key)
                yield lane,*key,score

    strongest=db.execute(sql+"n.score>=.46 order by n.score desc,n.src,n.dst limit ?",(lane,cap))
    if not step:
        yield from distinct(strongest)
        return
    head=list(strongest)
    ranked=list(distinct(head))
    if ranked:
        at=(step*max(1,limit//8))%len(ranked)
        ranked=ranked[at:]+ranked[:at]
    # A complete small pool rotates exactly as before. In a large pool,
    # seek directly into the uniformly hashed point IDs. Never walk OFFSET
    # rows or scan a whole sparse lane to satisfy the similarity threshold.
    extra=[]
    if len(head)==cap:
        pivot=digest(compact([lane,step]).encode())
        rows=list(db.execute(sql+"n.src>=? order by n.src,n.dst limit ?",(lane,pivot,cap)))
        if len(rows)<cap:
            rows.extend(db.execute(sql+"n.src<? order by n.src,n.dst limit ?",(lane,pivot,cap-len(rows))))
        rows.sort(key=lambda r:r[2] if isinstance(r[2],(int,float)) else -1,reverse=True)
        extra=distinct(rows)
    for group in itertools.zip_longest(ranked,extra):
        yield from (row for row in group if row)


def _counts(db,valid):
    counts=Counter()
    for sid,lane,total in db.execute("select sid,lane,count(*) from unit group by sid,lane"):
        if sid in valid:
            counts[lane]+=total
    return counts
