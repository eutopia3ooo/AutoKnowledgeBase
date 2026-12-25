"""Fresh-package integration. No live credentials, model or personal documents."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCE=Path(__file__).resolve().parents[1]


class SystemTests(unittest.TestCase):
    def test_published_index_to_review(self):
        with tempfile.TemporaryDirectory() as folder:
            dest=Path(folder)
            files=json.loads((SOURCE/"manifest.json").read_bytes())["files"]
            for name in files:
                (dest/name).parent.mkdir(exist_ok=True,parents=True)
                shutil.copyfile(SOURCE/name,dest/name)
            result=subprocess.run([sys.executable,"-B","-X","utf8",str(Path(__file__).resolve()),"--demo"],
                                  cwd=dest,capture_output=True,encoding="utf-8",timeout=120)
            self.assertEqual(result.returncode,0,result.stderr or result.stdout)
            self.assertIn("OK",result.stdout)


def insert(h,title,body,claim=None,category='演示',whole=False):
    w=h.w
    src=(title+'\n\n'+body).encode('utf8')
    sid=w.receive(src,title+'.txt',metadata={'main_only':whole})['sid']
    w.inspect_pending(sid=sid)
    w.plan(sid,category=category,topics=['演示'],title=title,actor='本地演示',reason='可复现测试资料。')
    if whole:
        w.archive_whole(sid,actor='本地演示',reason='测试整篇阅读。')
    else:
        while ticket:=w.claim('packet',sid):
            pp=w.packet(ticket)
            req={k:pp[k] for k in ('job','work_rev','source_id')}
            req['blocks']=[]
            for b in pp['blocks']:
                at=b['text'].find(body)
                proposals=[]
                if at!=-1:
                    proposals.append(dict(kind='point',claim=claim or body,start=at,end=at+len(body),quote=body))
                req['blocks'].append(dict(bid=b['bid'],claims=proposals,reason='测试，只核对一条原句。'))
            w.submit(ticket,req,producer='本地演示')
        pending=w.pending(sid,limit=100)
        assert pending,'missing points'
        for r in pending:
            w.review(r['pid'],'accepted','本机演示','已验证引文。')
        w.publish(sid,actor='本机演示',reason='验证可追溯性。')
    return sid


def demo():
    sys.path.insert(0,str(Path.cwd()))
    import maintenance,semantic,knowledge_graph
    from runtime import Hub,ROOT
    from agent_tools import _Public
    assert ROOT==Path.cwd() and not (ROOT/'运行选项.json').exists()
    h=Hub()
    x=insert(h,"Alpha study","An automobile uses gasoline for travel.",whole=True,category="travel")
    a=insert(h,"调节乙","滤波器由三级电路组成，通过负反馈控制增益以降低噪声。","滤波器的工作路径。")
    b=insert(h,"调节丙","控制器由两级电路组成，通过负反馈调节振幅以消除干扰。","控制器的稳态过程。")
    q='汽车依靠燃油行驶'
    assert h.lib.find(q)["total"]==0 and not h.engine.build()["active"]
    asked=[]
    verdict="reject"
    def chat(model,port,messages,timeout):
        data=json.loads(messages[1]["content"])
        task=data["task"]
        asked.append(task)
        if task=="perspectives":
            result=[]
            for r in data["records"]:
                body=r["quote"]
                result.append(dict(key=r["key"],mechanism=dict(text="negative feedback",quote="负反馈"),
                                   structure=dict(text="linked circuits",quote="电路"),
                                   function=dict(text="suppress disturbance",quote=body[-5:-1])))
            return json.dumps(dict(items=result))
        assert len(data["sources"])==2
        quotes=[r['text'][:12] for r in data["sources"]]
        if task=="reflect":
            assert model=='think'
            return json.dumps(dict(text="两个例子都用反馈，但目标与约束不同。",kind="comparison",quotes=quotes))
        assert task=="review_reflection" and model=="check" and "quotes" not in data['proposal']
        return json.dumps(dict(verdict=verdict,reason="都有反馈，不足以证明因果等价。",quotes=quotes))

    def encode(plan,texts,wait=True):
        return [[0.,1.] if ('automobile' in t or q==t) else [1.,0.] for t in texts]

    opts=dict(h.settings['enhancements'],decision="custom",backend="service",model="stub",port=30001,
              hybrid="on",four_spaces="on",review_links="on")
    cfg=dict(primary=dict(name="think",port=30002),review=dict(name="check",port=30003),after=0)
    h.configure(dict(enhancements=opts,automation=cfg))
    api=_Public(h)
    with patch("embedding_backend.encode",encode),patch("kbplus.providers.local_chat",chat):
        res=h.engine.build()
        assert res.get("refreshed")==3,res
        assert h.engine.build()['refreshed']==0
        assert asked==["perspectives","perspectives"],asked
        state=h.engine.status()
        assert state["neighbors"]==8,state
        assert h.lib.find(q,lexical=True)["total"]==0
        doc=h.lib.find(q,mode="main_only")["items"][0]
        assert doc["sid"]==x and doc["retrieval"]=="semantic"
        assert h.lib.find(q,mode="full")["total"]==0
        assert h.lib.find(q,category="演示")["total"]==0
        assert h.lib.find(q,allowed={a,b})["total"]==0
        assert not api.find(q,"all",5,0,None,None,None,True,"")["items"]
        assert api.read(doc["match_reference"],0,100)["text"].endswith("travel.")
        p=api.find('滤波器','point',1,0,a,None,None,True,'')['items'][0]
        assert p["retrieval"]=="hybrid" and p["audit"]=="accepted",p
        for axis in semantic.SPACES:
            found=api.associate(p["point_id"],axis,3,True,0)
            assert found['method']=='cosine' and found['items'][0]['source_id']==b,found
        with patch("embedding_backend.encode",side_effect=TimeoutError()):
            assert h.lib.find("automobile")["items"][0]['sid']==x
        def kept():
            return [e for e in knowledge_graph.view(h)["edges"] if e["kind"]=="kept"]
        first=maintenance.run(h,limit=1)
        assert first["requests"]["count"]==0 and not kept(),first
        assert first["report"]["discovery"]["model_review"]["rejected"]==1
        verdict='approve'
        res=maintenance.run(h,limit=1)
        assert res["requests"]["count"]==1 and not kept(),res
        item=res["requests"]["items"][0]
        assert item["review"] and item["space"] in semantic.SPACES and len(item["sources"])==2,item
        assert item["review_mode"]=="separate_models" and asked[-2:]==["reflect","review_reflection"]
        h.desk.review(item["id"],'keep','演示','已回读原句',expected_rev=0)
        assert len(kept())==1
        assert not maintenance.run(h,limit=1)["requests"]["count"]
        h.w.withdraw(b,'测试','换版')
        assert not kept() and api.associate(p["point_id"],"function",5,True,0)["items"]==[]
        h.w.withdraw(x,'测试','换版')
        assert not h.lib.find(q)["items"]
        assert h.engine.build()["refreshed"]==0 and not h.engine.status()['neighbors']
        h.configure(dict(enhancements=dict(opts,hybrid='off',four_spaces='off')))
        assert not h.engine.hybrid and not h.engine.four
        assert h.lib.find("滤波器")["items"][0]['sid']==a
    print("OK")


if __name__=="__main__":
    if sys.argv[1:]==['--demo']:
        demo()
    else:
        unittest.main()
