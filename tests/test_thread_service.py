"""Offline from intake to graph, current source pins, deduplication, passive gap and withdrawal."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

SOURCE=Path(__file__).resolve().parents[1]


class ThreadSystem(unittest.TestCase):
    def test_maintenance_lifecycle(self):
        with tempfile.TemporaryDirectory() as folder:
            dest=Path(folder)
            for name in json.loads((SOURCE/"manifest.json").read_bytes())["files"]:
                (dest/name).parent.mkdir(exist_ok=True,parents=True)
                shutil.copyfile(SOURCE/name,dest/name)
            cmd=[sys.executable,"-B","-X","utf8",str(Path(__file__).resolve()),"--demo"]
            run=subprocess.run(cmd,cwd=dest,capture_output=True,encoding="utf-8",timeout=90)
            self.assertEqual(run.returncode,0,run.stderr or run.stdout)
            self.assertIn("OK",run.stdout)


def demo():
    sys.path.insert(0,str(Path.cwd()))
    from test_enhanced import insert
    from runtime import Hub,ROOT
    import maintenance,knowledge_graph,preinput,thread_service as svc,thread_store as shelf
    assert ROOT==Path.cwd() and not (ROOT/'运行选项.json').exists()
    h=Hub()
    ids=[insert(h,f"响应研究 {c}",f"电路 {c} 通过负反馈抑制过载，持续冲击时仍有风险。") for c in 'ABC']
    assert svc.discover(h)['status']=='off'
    opts=dict(h.settings['enhancements'],decision="custom",backend="service",model="stub",port=30001,
              hybrid="off",four_spaces="on",review_links="on")
    cfg=dict(primary=dict(name="think",port=30002),review=dict(name="check",port=30003),after=0)
    h.configure(dict(enhancements=opts,automation=cfg))
    assert h.read_settings()['gapReview']=='balanced'
    h.configure(dict(gapReview='full'))
    assert h.read_settings()['gapReview']=='full'
    asked=[]
    switch=[False]
    def chat(model,port,messages,timeout):
        data=json.loads(messages[1]['content'])
        task=data['task']
        asked.append(task)
        if task=="perspectives":
            return json.dumps(dict(items=[dict(key=r["key"],mechanism=dict(text="negative feedback",quote="负反馈"),
                    structure=dict(text="circuit",quote="电路"),function=dict(text="protect",quote="抑制过载"))
                    for r in data["records"]]))
        if task=="reflect":return json.dumps(dict(defer=True,reason="已有专门的三方比较。"))
        sources=data["sources"]
        assert len(sources)==3 and len({r['doc'] for r in sources})==3
        if task=="synthesize_thread":
            assert model=="think" and data['links'] and data['signals']
            return json.dumps(dict(title='反馈的边界',summary='三组在持续冲击时均提示风险。',
                steps=[dict(kind='synthesis',text='存在共同的风险条件。',
                            evidence={r['key']:r['text'] for r in sources})],
                questions=['不同负载下的边界是否一致？']))
        assert task=="review_thread" and model=="check"
        if switch[0]:
            h.w.withdraw(ids[0],'测试','模型复核过程原文撤回')
        return json.dumps(dict(verdict='approve',reason='三处均有依据。',
                    items=[dict(id='S1',verdict='approve',reason='有共同的条件。',
                        evidence={r['key']:'持续冲击时仍有风险' for r in sources})]))
    def graph():
        return [n for n in knowledge_graph.view(h)['nodes'] if n['kind']=='thread']
    with patch("embedding_backend.encode",lambda plan,texts,wait=True:[[1.,0.] for t in texts]), \
            patch("kbplus.providers.local_chat",chat):
        assert h.engine.build()['refreshed']==3
        asked.clear()
        h.model_busy='intake'
        assert svc.discover(h)['status']=='busy'
        h.model_busy=None
        stop=threading.Event()
        stop.set()
        assert svc.discover(h,stop=stop)['calls']==0 and not asked
        result=maintenance.run(h,limit=1)
        report=result['report']['discovery']
        assert report['threads']['created']==1 and report['thread_allowance']==1,report
        assert asked==['synthesize_thread','review_thread'],asked
        assert result['requests']['count']==0
        key=shelf.visible_threads(h)[0]['id']
        assert len(graph())==1 and graph()[0]['id']=='r'+key
        request=preinput.thread_request(h,key,0)
        assert request['execute'] is False and request['enqueued'] is False
        assert request['payload']['request']=='不同负载下的边界是否一致？'
        assert len(request['payload']['origin']['evidence'])==3
        repeat=svc.discover(h)
        assert repeat['calls']==0 and repeat['skipped'] and len(asked)==2,repeat
        import association
        stop.clear()
        assert preinput.parse(json.dumps(request["payload"]))['ok']
        # Same automatic pair, same evidence. An unsuccessful comparison should not run on every tick.
        first=association.discover(h,limit=8,stop=stop)['model_review']
        assert first['attempted']>0 and first['attempted']==first['deferred'],first
        again=association.discover(h,limit=8,stop=stop)['model_review']
        assert again.get('cooled') and not again['attempted'],again
        # Even sources beyond the rotating focus slice must be revalidated on edition changes.
        with shelf.store(h,True) as db:
            db.execute("delete from watermarks where sid=?",(ids[2],))
        live={d['sid']:d['publication'] for d in h.lib.docs()}
        shelf.next_cycle(h,dict(live,**{ids[2]:'different'}))
        assert not graph()
        with shelf.store(h,True) as db:
            db.execute('update threads set active=1')
        assert len(graph())==1
        # Simulate local damage. A modified record cannot appear on the graph or supply a question.
        with shelf.store(h,True) as db:
            db.execute("update threads set body='{}' where id=?",(key,))
        assert not graph()
        with shelf.store(h,True) as db:
            db.execute('delete from attempt')
            db.execute('update threads set active=0')
        # Simulate a publication disappearing during the model's second call.
        switch[0]=True
        interrupted=svc.discover(h)
        assert interrupted['created']==0 and not graph() and asked.count('review_thread')==2,interrupted
        try:preinput.thread_request(h,key,0)
        except ValueError:pass
        else:raise AssertionError('A stale thread must not create a pre-input request')
        assert not shelf.visible_threads(h)
    print("OK")


if __name__=="__main__":
    if sys.argv[1:]==['--demo']:demo()
    else:unittest.main()
