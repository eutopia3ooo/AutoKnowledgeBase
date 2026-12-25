"""Derived, edition-bound retrieval index. SQLite holds vectors and offsets, never a second text archive."""
from __future__ import annotations

from array import array
from collections import Counter
from contextlib import closing, contextmanager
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


def _knn(rows, stop, k=12):
    """Exact cross-paper nearest neighbours by space. Never build an N by N matrix."""
    if len({r["sid"] for r in rows}) < 2:
        return
    try:
        import numpy as np
    except ImportError:
        import heapq
        for r in rows:
            if stop and stop.is_set():
                raise InterruptedError
            scores = _dot(rows,_vector(r["vec"]))
            for score,other in heapq.nlargest(k, ((s,a['uid']) for a,s in zip(rows,scores) if a['sid']!=r['sid'])):
                yield r['lane'],r['uid'],other,score
        return
    matrix = np.frombuffer(b''.join(r['vec'] for r in rows),dtype=np.float32).reshape(len(rows),-1)
    ids = {sid:i for i,sid in enumerate(sorted({r['sid'] for r in rows}))}
    owner = np.array([ids[r["sid"]] for r in rows])
    take = min(k,len(rows))
    for i in range(0,len(rows),64):
        if stop and stop.is_set():
            raise InterruptedError
        sims = matrix[i:i+64] @ matrix.T
        sims[owner[i:i+64,None] == owner[None,:]] = -np.inf
        for j,scores in enumerate(sims):
            r=rows[i+j]
            indices = np.argpartition(-scores,take-1)[:take]
            for x in indices:
                s = float(scores[x])
                if math.isfinite(s):
                    yield r['lane'],r["uid"],rows[x]["uid"],min(1.,s)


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
        options = cfg["enhancements"],cfg["automation"]
        with self.guard:
            if self._settings == options:
                return
            plan, hybrid, four, chat = select(cfg)
            if self._settings is not None and (self.plan.get("backend"), self.plan.get("fingerprint")) != (
                    plan.get("backend"),plan.get("fingerprint")):
                import embedding_backend
                embedding_backend.release(self.plan)
            self._settings = options
            self.plan,self.hybrid,self.four,self.chat = plan,hybrid,four,chat
            self.enabled = hybrid or four
            self.stamp = digest(compact(["m3-1",plan.get("fingerprint"),hybrid,four,
                                         cfg["automation"]["primary"] if chat else None]).encode())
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
            for p in db.execute("select * from active_pages where sid=? order by n",(sid,)):
                if not self.hybrid:
                    break
                n=p["n"]
                if not rows:
                    rows.append(("document","title",n,0,0,doc["title"]))
                body=viewer._read_page(db,sid,n,p["channel"],p["revision"])
                for a,b in _blocks(body):
                    rows.append(("page",f"{n}:{a}",n,a,b,body[a:b]))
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
                rows.append((kind,pid,proof["page"],point["lo"],point["hi"],desc))
                if self.four and kind=="point":
                    claims.append(dict(pid=pid,claim=proof['claim'],quote=proof['quote']))
        return rows,claims

    def _check(self,stamp,stop):
        if (stop and stop.is_set()) or stamp!=self.stamp:
            raise InterruptedError
        cfg=self.hub.read_settings()
        if (cfg["enhancements"],cfg["automation"])!=self._settings:
            raise InterruptedError

    def _build_one(self,doc,stamp,stop,dim):
        from embedding_backend import encode
        rows,claims=self._records(doc)
        if claims:
            from perspectives import extract
            for i in range(0,len(claims),8):
                self._check(stamp,stop)
                part=claims[i:i+8]
                facets=extract(self.hub,part,use_model=self.chat,stop=stop)
                for r in part:
                    for lane,text in facets.get(r["pid"],{}).items():
                        if lane in SPACES[1:] and text.strip():
                            rows.append((lane,r['pid'],0,0,0,text))
        output=[]
        n=max(1,min(self.plan["batch_size"],16))
        for i in range(0,len(rows),n):
            self._check(stamp,stop)
            batch=rows[i:i+n]
            vectors=encode(self.plan,[r[-1] for r in batch])
            for r,v in zip(batch,vectors,strict=True):
                if not v or (dim and dim!=len(v)):
                    raise ValueError("向量维数改变，请重新构建索引。")
                dim=len(v)
                output.append((doc['sid'],*r[:-1],array("f",v).tobytes()))
        self._check(stamp,stop)
        with self.connection(True) as db,db:
            db.execute("delete from ready")
            db.execute("delete from unit where sid=?",(doc['sid'],))
            db.executemany("insert into unit values (?,?,?,?,?,?,?)",output)
            db.execute("insert or replace into indexed values(?,?,?,?)",
                       (doc["sid"],doc["publication"],stamp,dim or 0))
        return dim

    def build(self, *, rebuild=False, stop=None):
        self.refresh()
        if not self.enabled:
            return dict(ok=True,active=False,reason=self.plan["reason"],refreshed=0)
        if not self.loading.acquire(blocking=False):
            return dict(ok=True,active=True,busy=True,refreshed=0)
        try:
            stamp=self.stamp
            docs=self.hub.lib.docs()
            live={d['sid']:d['publication'] for d in docs}
            with self.connection(True) as db,db:
                good=self._valid(db,live) if not rebuild else set()
                stale={r[0] for r in db.execute("select sid from indexed")}-good
                if stale or rebuild:
                    db.execute("delete from ready")
                    db.execute("delete from neighbor")
                    for table in ("unit","indexed"):
                        db.executemany("delete from "+table+" where sid=?",[(sid,) for sid in stale])
                dim=db.execute("select max(dim) from indexed where stamp=?",(stamp,)).fetchone()[0]
            count=0
            for doc in docs:
                if doc['sid'] not in good:
                    self._check(stamp,stop)
                    dim=self._build_one(doc,stamp,stop,dim)
                    count+=1
            self._check(stamp,stop)
            if self.four and live:
                self._materialize(live,stamp,stop)
            self.last=dict(ok=True,active=True,refreshed=count,documents=len(docs),dimensions=dim or 0)
            self.error=""
            return self.last
        except InterruptedError:
            return dict(ok=False,interrupted=True,error="服务停止或配置、版本已变化，请稍后重试。")
        except Exception as exc:
            self.error="向量索引更新失败（"+type(exc).__name__+"），已保留词法检索。"
            return dict(ok=False,error=self.error,active=True)
        finally:
            self.loading.release()

    def _materialize(self,live,stamp,stop):
        with self.connection() as db:
            if self._snapshot_ok(db,live):
                return
            if self._valid(db,live)!=set(live):
                raise InterruptedError
            pairs=[]
            for lane in SPACES:
                rows=[r for r in db.execute("select uid,sid,lane,vec from unit where lane=? order by uid",
                                            (lane,)) if r["sid"] in live]
                pairs.extend(_knn(rows,stop))
        self._check(stamp,stop)
        with self.connection(True) as db,db:
            db.execute("delete from neighbor")
            if self._valid(db,live)!=set(live):
                raise InterruptedError
            db.executemany("insert into neighbor values(?,?,?,?)",pairs)
            db.execute("insert or replace into ready values(1,?)",(self._snapshot(live),))

    def worker(self,stop):
        from embedding_backend import warmup
        token=None
        while not stop.is_set():
            try:
                self.refresh()
                if self.enabled:
                    with closing(self.hub.lib.viewer.db()) as db:
                        seq=db.execute("select max(seq) from events").fetchone()[0]
                    current=(seq,self.stamp)
                    if current!=token:
                        result=self.build(stop=stop)
                        if result.get("ok") and not result.get("busy"):
                            token=current
                            if result.get("documents") and self.hybrid:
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
        """Use full-corpus offline edges, interleaving axes to avoid a single popular topic."""
        if not self.four:
            return []
        live={d['sid']:d['publication'] for d in self.hub.lib.docs()}
        with self.connection() as db:
            if db is None or not self._snapshot_ok(db,live):
                return []
            pools=[]
            # Start on different axes per pass. The first pass favors mechanism,
            # function and structure over generic topical similarity.
            shift=1+step%4
            for lane in SPACES[shift:]+SPACES[:shift]:
                rows=db.execute("""select src,dst,score from neighbor where lane=? and score>=.46
                                   order by score desc,src,dst""",(lane,))
                pairs={}
                for src,dst,score in rows:
                    pairs.setdefault(tuple(sorted([src,dst])),score)
                pool=[(lane,a,b,s) for (a,b),s in pairs.items()]
                if pool:
                    at=(step*max(1,limit//8))%len(pool)
                    pools.append(pool[at:]+pool[:at])
            return [r for group in itertools.zip_longest(*pools) for r in group if r][:limit]


def _counts(db,valid):
    counts=Counter()
    for sid,lane,total in db.execute("select sid,lane,count(*) from unit group by sid,lane"):
        if sid in valid:
            counts[lane]+=total
    return counts
