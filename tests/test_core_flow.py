"""Run isolated end-to-end core ingestion through the same service and versioned web API."""
import json
import tempfile
import shutil
import unittest
import subprocess
from pathlib import Path
from unittest.mock import patch
from contextlib import closing
from collections import Counter
import threading
import sys
import http.client


class CoreIntegration(unittest.TestCase):
    def test_automation(self):
        source=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='core flow ') as d:
            root=Path(d)
            for name in json.loads((source/'manifest.json').read_bytes())['files']:
                (root/name).parent.mkdir(exist_ok=True,parents=True)
                shutil.copyfile(source/name,root/name)
            result=subprocess.run([sys.executable,'-B','-X','utf8',__file__,'--isolated'],
                                  cwd=root,capture_output=True,encoding='utf8',timeout=120)
            self.assertEqual(result.returncode,0,result.stderr or result.stdout)


def execute():
    sys.path.insert(0,str(Path.cwd()))
    from runtime import Hub
    from local_web import Web
    from intake_lab.workbench import parse
    import model_service as service
    from core_flow import approve_core
    import pipeline
    h=Hub()
    assert h.w.home.parent==Path.cwd()
    h.configure(dict(automation=dict(primary=dict(name='writer',port=60801),review=dict(name='judge',port=60802),after=0)))
    stop=threading.Event()
    counts=Counter()
    mode='hold'
    fail=False
    tests=[]
    def mock(model,port,messages):
        nonlocal fail
        q=json.loads(messages[1]['content'])
        task=q['task']
        counts[task]+=1
        assert len(messages)==2
        if task=='classify':
            return dict(category='地理',topics=['河道'],reason='观测记录')
        if task=='extract':
            b=q['blocks'][0]
            if mode in ('none','gap') and 'correction' not in q:
                return dict(claims=[],reason='本段仅报道测点信息')
            quote=b['text'].splitlines()[-1]
            return dict(claims=[dict(block=b['id'],claim='pendingprobe' if i==1 else '独立结论'+str(i),quote=quote)
                                for i in range(63 if mode=='many' else 2 if mode!='gap' else 1)])
        if task=='select_core':
            return dict(keep=[r['id'] for r in q['proposals']],reason='保留各个独立发现')
        if task=='review_batch':
            if fail:
                fail=False
                raise TimeoutError('simulate outage')
            assert model=='judge'
            return dict(items=[dict(id=p['id'],verdict='defer' if p['claim']=='pendingprobe' and mode=='hold' else 'approve',
                                    reason='缺少必要条件' if p['claim']=='pendingprobe' else '核对过原文') for p in q['proposals']])
        if task=='review_gap_batch':
            return dict(items=[dict(id=p['id'],verdict='defer' if mode=='gap' else 'approve',
                                    reason='重查独立发现' if mode=='gap' else '仅例行过程') for p in q['blocks']])
        if task=='reconsider':
            if mode=='edit':return dict(action='revise',proposal=dict(claim='重新核实的边界',quote=q['proposal']['quote']))
            return dict(action='keep')
        raise AssertionError(task)
    def call(*a,**kwargs):
        return json.dumps(mock(*a),ensure_ascii=False)
    def submit(i,whole=False):
        raw=f'观测记录 {i}\n\n独立编号 {i} 的河道，在风暴季节呈现特殊水位变化。春季汛期结束后，河道恢复原有水位。'.encode()
        sid=h.w.receive(raw,f'河道{i}.txt',metadata={'main_only':whole})['sid']
        h.w.inspect_pending(sid=sid)
        return sid
    def advance(sid,state):
        with service._db(h,True) as db:
            db.execute("update dispatch set due=0 where sid=?",(sid,))
        assert service._process(h,stop,h.read_settings())
        with service._db(h) as db:
            job=dict(db.execute("select * from dispatch where sid=?",(sid,)).fetchone())
        assert job['state']==state,(job,counts)
        assert h.w.verify()['passed']
        tests.append([sid[:8],state])
    def approve_via_web(sid):
        with Web(h,0) as server:
            t=threading.Thread(target=server.serve_forever,daemon=True)
            t.start()
            def request(method,path,obj=None,origin=None):
                c=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
                try:
                    headers={'Origin':origin or server.origin,'Content-Type':'application/json','X-AKB-Token':server.deposit_token}
                    c.request(method,path,headers=headers,body=json.dumps(obj) if obj else None)
                    r=c.getresponse()
                    return r.status,json.loads(r.read())
                finally:c.close()
            try:
                code,home=request('GET','/api/home')
                assert code==200,home
                task=next(row for row in home['automation']['tasks'] if row['sid']==sid)
                assert task['canApprove'] and task['readable'] and task['pending']==1 and task['approved']==1,task
                payload=dict(sid=sid,revision=task['revision'])
                url='/api/approve-core'
                assert request('POST',url,payload,'http://localhost:99')[0]==403
                assert request('POST',url,dict(payload,revision='0'*64))[0]==409
                assert request('POST',url,dict(payload,approved=True))[0]==409
                code,res=request('POST',url,payload)
                assert code==200 and res['approved']==1,(code,res)
                assert request('POST',url,payload)[0]==409
                assert h.lib.get_doc(sid)['points']==2
            finally:
                server.shutdown()
                t.join(3)
    with patch('kbplus.providers.local_chat',side_effect=call):
        sid=submit(1)
        fail=True
        advance(sid,'retry')
        assert h.lib.read(sid)['text'] and h.lib.get_doc(sid)['points']==0
        h=Hub()
        advance(sid,'pending')
        assert counts['extract']==1 and counts['classify']==1 and counts['select_core']==0,counts
        assert h.lib.get_doc(sid)['points']==1 and len(h.w.pending(sid))==1
        assert not h.lib.find('pendingprobe')['items']
        approve_via_web(sid)
        assert h.w.verify()['passed']
        sid=submit(2)
        advance(sid,'pending')
        advance(sid,'published')
        assert counts['reconsider']==1 and h.lib.get_doc(sid)['points']==1 and not h.w.pending(sid)
        h.configure(dict(gapReview='full'))
        mode='gap'
        sid=submit(3)
        advance(sid,'pending')
        assert h.lib.get_doc(sid)['points']==0
        advance(sid,'published')
        assert h.lib.get_doc(sid)['points']==1
        h.configure(dict(gapReview='core'))
        previous=counts['review_gap_batch']
        mode='none'
        sid=submit(4)
        advance(sid,'published')
        assert h.lib.get_doc(sid)['points']==0 and h.lib.read(sid)['text']
        assert counts['review_gap_batch']==previous
        mode='many'
        sid=submit(5)
        advance(sid,'published')
        assert h.lib.get_doc(sid)['points']==63
        sid=submit(6,True)
        before=counts['extract']
        advance(sid,'published')
        assert h.lib.get_doc(sid)['points']==0 and counts['extract']==before
        mode='hold'
        sid=submit(7)
        advance(sid,'pending')
        mode='allow'
        advance(sid,'published')
        assert h.lib.get_doc(sid)['points']==2
        sid=submit(8)
        mode='hold'
        advance(sid,'pending')
        mode='edit'
        advance(sid,'published')
        assert h.lib.find('重新核实的边界',kind='point')['total']==1
        assert not h.home()['automation']['tasks']
        # v1.0.2 automatic drafts are retained as history. Only the pre-enrolled untouched batch can re-enter.
        mode='allow'
        sid=submit(9)
        with closing(h.w.db()) as db:
            src=next(pipeline._eligible(db,allowed={sid}))
        pipeline._one(h.w,src,('writer',60801),None)
        with h.w.tx() as db:
            h.w._event(db,sid,'ai_pipeline',review_mode='same_model_fresh_context',drafts=2)
        with service._db(h,True) as db:
            service._collect(h,db,h.settings['automation'])
            db.execute("update dispatch set state='pending' where sid=?",(sid,))
        advance(sid,'published')
        with closing(h.w.db()) as db:
            assert db.execute("select count(*) from points where sid=? and state='retired'",(sid,)).fetchone()[0]==2
        assert h.lib.get_doc(sid)['points']==2
        assert not h.home()['automation']['tasks']
    print('OK',len(tests),counts)


if __name__=='__main__' and '--isolated' in sys.argv:
    execute()
