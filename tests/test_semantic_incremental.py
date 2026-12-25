"""Isolated publication transitions with synthetic evidence and fake model/embedding backends."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from contextlib import ExitStack, nullcontext
import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest

from collection import Catalog
from core_flow import _snapshot
from enhancements import DEFAULT
from intake_lab.workbench import Workbench
import pipeline
import semantic


class Fixture:
    def __init__(self,stack,engine=semantic.Engine):
        folder=Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="index-test-"))).resolve()
        w=Workbench(folder/"入库工作台")
        settings=dict(enhancements=dict(DEFAULT,decision="custom",backend="service",model="fake",port=60501,
                                         hybrid="on",four_spaces="on",review_links="on"),
                      automation=dict(primary=dict(name="chat",port=60502),review=None,after=0))
        self.h=SimpleNamespace(w=w,inbox=SimpleNamespace(_path=lambda name:folder/name),lib=Catalog(w.home,"offline"),
                               model_busy=None,settings=settings,read_settings=lambda:settings)
        self.engine=engine(self.h)
        self.calls=[]
        self.batches=[]
        self.hook=None
        self.omit=False
        stack.enter_context(patch("kbplus.providers.local_chat",side_effect=self.answer))
        stack.enter_context(patch("embedding_backend.encode",side_effect=self.encode))

    def encode(self,plan,texts,**kwargs):
        self.batches.append(len(texts))
        if self.hook:
            operation=self.hook
            self.hook=None
            operation()
        result=[]
        for text in texts:
            bucket=hashlib.sha256(text.encode()).digest()[0]%3
            result.append([1. if i==bucket else 0. for i in range(3)])
        return result

    def answer(self,model,port,messages,**kwargs):
        payload=json.loads(messages[1]["content"])
        task=payload["task"]
        if task=="perspectives":
            self.calls.append(len(payload["records"]))
            items=[]
            for item in payload["records"]:
                q=item["quote"][:4]
                axes={} if self.omit else {axis:dict(text="test "+axis,quote=q) for axis in semantic.SPACES[1:]}
                items.append(dict(key=item["key"],**axes))
            return json.dumps(dict(items=items))
        if task=="classify":
            return json.dumps(dict(category="演示",topics=["测试"],reason="独立样例"))
        if task=="extract":
            if self.mode=="initial":
                raise TimeoutError
            block=payload["blocks"][0]
            return json.dumps(dict(claims=[dict(block=block["id"],quote=block["text"].splitlines()[-1],
                                                claim=f"结论 {i}") for i in range(self.count)]))
        if task=="select_core":
            return json.dumps(dict(keep=[c["id"] for c in payload["proposals"]],reason="各自独立"))
        if task=="review_batch":
            return json.dumps(dict(items=[dict(id=p["id"],reason="独立核实",verdict=(
                "defer" if self.mode=="pending" and p["claim"]=="结论 0" else "approve"))
                for p in payload["proposals"]]))
        if task=="reconsider":
            return '{"action":"keep"}'
        raise AssertionError(task)

    def advance(self,mode,sid=None,count=4,title="水位观测",body="记录浮标在河口测得的水位及其随潮汐变化的规律。"):
        self.mode,self.count=mode,count
        if sid is None:
            w=self.h.w
            sid=w.receive((title+"\n\n"+body).encode(),title+".txt")["sid"]
            w.inspect_pending(sid=sid)
        result=pipeline.auto_one(self.h,("chat",60502),allowed={sid},recheck=mode=="recheck")
        assert result["status"]==dict(initial="retry",pending="pending",publish="published",recheck="published")[mode],result
        return sid

    def repin(self,sid):
        with self.h.w.tx() as db:
            _snapshot(self.h.w,db,sid,"测试","独立复查，不改变原文和结论",{})

    def index(self,**kwargs):
        self.calls.clear()
        self.batches.clear()
        result=self.engine.build(**kwargs)
        assert result["ok"],result
        return result

    def edges(self):
        with self.engine.connection() as db:
            return [tuple(r) for r in db.execute("select * from neighbor order by lane,src,dst")]

    def numbers(self):
        return sum(self.batches),len(self.batches),sum(self.calls),len(self.calls)


def measure(f):
    values={}
    sid=f.advance("initial")
    f.index()
    values["original"]=f.numbers()
    f.advance("pending",sid)
    f.index()
    values["three"]=f.numbers()
    f.advance("recheck",sid)
    f.index()
    values["four"]=f.numbers()
    f.repin(sid)
    f.index()
    values["new_publication"]=f.numbers()
    f.h.w.withdraw(sid,"测试","旧版下线")
    f.index()
    values["withdraw"]=f.numbers()
    f.advance("publish",title="水文测绘修订",body="换用新的水文测站与标尺，重新计算南岸的水位高度。")
    f.index()
    values["changed_file"]=f.numbers()
    return values


class IncrementalTests(unittest.TestCase):
    def setUp(self):
        stack=ExitStack()
        self.addCleanup(stack.close)
        self.f=Fixture(stack)

    def candidate_db(self):
        engine=self.f.engine
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript(semantic.SCHEMA)
        live={"A":"first","B":"second","C":"third"}
        self.f.h.lib=SimpleNamespace(docs=lambda:[dict(sid=k,publication=v) for k,v in live.items()])
        engine.connection=lambda:nullcontext(db)
        db.execute("insert into ready values(1,?)",(engine._snapshot(live),))
        return db

    def test_candidate_rotation_ignores_missing_and_same_source_ends(self):
        engine=self.f.engine
        self.assertEqual(engine.candidates(0,8),[])
        db=self.candidate_db()
        self.assertEqual(engine.candidates(5,8),[])
        db.executemany("insert into unit values(?,'point',?,1,0,1,x'01')",
                       [("A","a"),("A","other"),("B","b"),("C","c"),("withdrawn","old")])
        db.executemany("insert into neighbor values('point',?,?,?)",
                       [("a","other",1.),("a","missing",.99),("a","old",.98),("a","a",.97),
                        ("a","b",.82),("b","a",.92),("c","a",.50),("b","c",.46),("b","other",.45)])
        expected=[("point","a","b",.92),("point","a","c",.50),("point","b","c",.46)]
        self.assertEqual(engine.candidates(0,8),expected)
        self.assertEqual(engine.candidates(1,8),expected[1:]+expected[:1])
        self.assertEqual(engine.candidates(3,8),expected)
        self.assertEqual(engine.candidates(3,0),[])
        db.execute("delete from ready")
        self.assertEqual(engine.candidates(1,8),[])

    def test_large_candidate_windows_have_bounded_reads_and_reach_past_the_head(self):
        db=self.candidate_db()
        count,limit=4096,16
        keys=sorted(hashlib.sha256(str(i).encode()).hexdigest() for i in range(count))
        for lane in semantic.SPACES:
            db.executemany("insert into unit values(?,?,?,1,0,1,x'01')",
                           (("AB"[i%2],lane,key) for i,key in enumerate(keys)))
            db.executemany("insert into neighbor values(?,?,?,.8)",
                           ((lane,key,keys[(i+1)%count]) for i,key in enumerate(keys)))

        def checked(step):
            # Detect full SQL scans/sorts as well as over-fetching into Python.
            ticks=reads=0
            def progress():
                nonlocal ticks
                ticks+=1
                return ticks>250
            def read(cursor,row):
                nonlocal reads
                reads+=1
                return row
            db.row_factory=read
            db.set_progress_handler(progress,100)
            try:
                result=self.f.engine.candidates(step,limit)
            finally:
                db.set_progress_handler(None,0)
                db.row_factory=None
            self.assertLessEqual(reads,1+(limit if step==0 else 4*2*(2*limit+1)))
            self.assertEqual(len(result),limit)
            self.assertEqual(len(set(result)),limit)
            self.assertEqual(set(r[0] for r in result[:4]),set(semantic.SPACES))
            return result

        self.assertEqual(checked(0)[0][0],"mechanism")
        later=checked(1)
        self.assertEqual(later[0][0],"function")
        self.assertTrue(any(a>keys[200] for _,a,b,s in later))
        self.assertEqual(later,checked(1))
        self.assertNotEqual(later,checked(10**12))
        db.execute("update neighbor set score=.1 where src>?",(keys[32],))
        self.assertTrue(all(score>=.46 for *_,score in checked(2)))

    def test_original_then_incremental_promotion(self):
        values=measure(self.f)
        self.assertEqual(values,dict(original=(2,1,0,0),three=(12,2,3,1),four=(4,1,1,1),
                                     new_publication=(0,0,0,0),withdraw=(0,0,0,0),changed_file=(18,3,4,1)))
        self.assertEqual(self.f.index()["refreshed"],0)
        self.assertEqual(self.f.numbers(),(0,0,0,0))
        self.f.index(rebuild=True)
        self.assertEqual(self.f.numbers(),(18,3,4,1))

    def test_append_equal_to_rebuild_even_with_ties_and_withdrawal(self):
        f=self.f
        a=f.advance("publish",count=15)
        f.index()
        b=f.advance("pending",count=17,title="航行记录",body="风速增强时，航船在外港抛锚，并放下船帆。")
        f.index()
        self.assertTrue(f.engine.candidates(0,10))
        f.advance("recheck",b)
        self.assertFalse(f.engine.candidates(0,10))
        out=f.index()
        self.assertEqual(set(out["neighbor_updates"].values()),{"append"})
        self.assertEqual(out["reused"],66)
        self.assertEqual(f.numbers(),(4,1,1,1))
        partial=f.edges()
        self.assertEqual(len(partial),4*12*32)
        f.index(rebuild=True)
        self.assertEqual(partial,f.edges())
        f.h.w.withdraw(a,"测试","原文撤回")
        self.assertFalse(f.engine.candidates(0,10))
        self.assertEqual(f.engine.status()["indexed"],1)
        f.index()
        self.assertEqual(f.edges(),[])
        self.assertEqual(f.numbers(),(0,0,0,0))

    def test_settings_change_reencodes_even_when_evidence_same(self):
        f=self.f
        f.advance("publish")
        f.index()
        cfg=f.h.settings
        cfg["enhancements"]["model"]="different-backend"
        f.engine.refresh()
        self.assertEqual(f.engine.status()["indexed"],0)
        f.index()
        self.assertEqual(f.numbers(),(18,3,4,1))

    def test_corrupt_binding_or_missing_axis_cannot_be_reused(self):
        f=self.f
        sid=f.advance("publish")
        f.index()
        with f.engine.connection(True) as db,db:
            db.execute("update unit set vec=zeroblob(length(vec)) where lane='page'")
            db.execute("delete from unit where lane='structure' and uid=(select min(uid) from unit where lane='point')")
        f.repin(sid)
        out=f.index()
        self.assertEqual(out["reused"],13)
        self.assertEqual(f.numbers(),(5,1,1,1))
        self.assertEqual(f.engine.status()["units"]["structure"],4)

    def test_busy_worker_and_edition_race(self):
        f=self.f
        sid=f.advance("publish")
        f.h.model_busy=sid
        self.assertTrue(f.engine.build(stop=threading.Event()).get("interrupted"))
        self.assertEqual(f.numbers(),(0,0,0,0))
        f.h.model_busy=None
        f.hook=lambda:f.h.w.withdraw(sid,"测试","模拟编码时撤回")
        self.assertTrue(f.engine.build().get("interrupted"))
        self.assertEqual(f.engine.status()["indexed"],0)
        self.assertFalse(f.engine.candidates(0,2))

    def test_edited_evidence_cannot_inherit_a_valid_publication(self):
        f=self.f
        sid=f.advance("publish")
        f.index()
        f.repin(sid)
        with f.h.w.tx() as db:
            db.execute("update points set claim='unverified text' where sid=?",(sid,))
        f.calls.clear()
        f.batches.clear()
        self.assertFalse(f.engine.build()["ok"])
        self.assertEqual(f.numbers(),(0,0,0,0))
        self.assertEqual(f.engine.status()["indexed"],0)
        self.assertFalse(f.engine.candidates(0,10))

    def test_missing_perspectives_remain_absent(self):
        f=self.f
        f.omit=True
        sid=f.advance("publish")
        f.index()
        self.assertEqual(f.numbers(),(6,1,4,1))
        f.repin(sid)
        out=f.index()
        self.assertEqual(out["neighbor_updates"],{})
        self.assertEqual(f.numbers(),(0,0,0,0))
        self.assertNotIn("function",f.engine.status()["units"])


if __name__=="__main__":
    unittest.main()
