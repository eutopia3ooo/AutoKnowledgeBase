"""Synthetic public projections. No checkout-specific files, inference or HTTP calls."""
import json
import sqlite3
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import knowledge_graph as graph
from intake_lab.workbench import make_ref


class ThreadProjection(unittest.TestCase):
    def setUp(self):
        self.sources = []
        self.visible = set()
        for i in range(5):
            sid = f'{i+10:064x}'
            self.visible.add(sid)
            self.sources.append(dict(id=f'k{i}',sid=sid,title='Article '+str(i),page=i+1,
                ref=make_ref(sid,i+1,'native','a'*64,10,30),quote='Evidence '+str(i),
                category='Class '+str(i),claim='Claim '+str(i),pin='pin'+str(i),private='secret'))
        self.thread = dict(id='example',title='A shared boundary',summary='Observed in three studies.',
            steps=[dict(kind='fact',text='A result',ids=['k0'],log='secret'),
                   dict(kind='synthesis',text='A pattern',ids=['k0','k1','k2']),
                   dict(kind='analogy',text='An analogy',ids=['k2','k3']),
                   dict(kind='hypothesis',text='An open possibility',ids=['k3','k4'])],
            questions=['Which constraints matter?'],sources=self.sources,note='secret')
        self.store = Mock(return_value=[self.thread])
        mod = patch.dict(sys.modules,thread_store=SimpleNamespace(visible_threads=self.store))
        mod.start()
        self.addCleanup(mod.stop)
        library = SimpleNamespace(viewer=SimpleNamespace(db=self.database))
        self.hub = SimpleNamespace(lib=library,desk=SimpleNamespace(views=lambda:dict(links=[])))

    def database(self):
        db = sqlite3.connect(':memory:')
        db.row_factory = sqlite3.Row
        db.executescript("""
            create table papers(sid,policy,name,status,updated);
            create table publications(sid,id,visible);
            create table points(pid,sid,claim,kind,state,bid,lo,hi);
            create table blocks(bid,sid,n,revision,channel,lo,hi);
            create table active_pages(sid,n,channel,revision);
        """)
        for s in self.sources:
            sid = s['sid']
            db.execute("insert into papers values(?,?,?,'published',?)",
                       (sid,json.dumps({'title':s['title'],'category':s['category']}),s['title'],s['page']))
            db.execute('insert into publications values(?,?,?)',(sid,'pin'+str(s['page']-1),int(sid in self.visible)))
        db.commit()
        return db

    def branches(self,**kw):
        return [n for n in graph.view(self.hub,**kw)['nodes'] if n['kind']=='thread']

    def test_one_node_and_one_edge_per_paper(self):
        payload = graph.view(self.hub)
        self.store.assert_called_once_with(self.hub,limit=24,sid=None)
        branches = [n for n in payload['nodes'] if n['kind']=='thread']
        self.assertEqual(len(branches),1)
        thread = branches[0]
        self.assertEqual([s['kind'] for s in thread['steps']],['fact','synthesis','analogy','hypothesis'])
        self.assertEqual(thread['questions'],self.thread['questions'])
        self.assertEqual([s['reference'] for s in thread['sources']],[s['ref'] for s in self.sources])
        self.assertNotIn('secret',json.dumps(thread))
        self.assertNotIn('pin0',json.dumps(thread))
        self.assertEqual(len(payload['edges']),5)
        self.assertTrue(all(e['kind']=='thread' and e['a']==thread['id'] for e in payload['edges']))

    def test_filter_preserves_all_citations_without_adding_unmatched_documents(self):
        out = graph.view(self.hub,q='Article 0')
        self.assertEqual(out['total'],1)
        self.assertEqual(len(out['edges']),1)
        self.assertEqual(len(self.branches(q='Article 0')[0]['sources']),5)
        self.store.reset_mock()
        self.assertEqual(self.branches(q='no results'),[])
        self.store.assert_not_called()
        sid = self.sources[1]['sid']
        self.assertEqual(len(self.branches(sid=sid)),1)
        self.store.assert_called_once_with(self.hub,limit=24,sid=sid)

    def test_offscreen_source_replaced_or_withdrawn(self):
        self.sources[3]['pin']='old'
        self.assertFalse(self.branches(q='Article 1'))
        self.sources[3]['pin']='pin3'
        self.visible.remove(self.sources[3]['sid'])
        self.assertFalse(self.branches(q='Article 1'))

    def test_invalid_ids_or_incomplete_chain_hidden(self):
        self.thread['steps'][0]['ids'].append('missing')
        self.assertFalse(self.branches())
        self.thread['steps']=[dict(kind='synthesis',ids=['k1','k2'],text='too few papers')]
        self.assertFalse(self.branches())

    def test_overview_bounded_while_reference_target_is_exact(self):
        self.sources[0]['quote']='word '*250
        self.store.return_value=[dict(self.thread,id=str(i)) for i in range(23)]
        branches=self.branches()
        self.assertEqual(len(branches),graph.THREADS)
        src=branches[0]['sources'][0]
        self.assertTrue(src['clipped'])
        self.assertTrue(self.sources[0]['quote'].startswith(src['quote']))
        self.assertEqual(src['reference'],self.sources[0]['ref'])


if __name__=='__main__':
    unittest.main()
