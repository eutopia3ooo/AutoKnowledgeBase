"""Token-saving projections preserve the evidence and escalate uncertain omissions."""
from copy import deepcopy
import unittest

from batch_review import review_core
from intake_budget import excerpts, gap_batches, wire
from test_batch_review import sample, authorize


class BudgetTests(unittest.TestCase):
    def test_projection_keeps_exact_blocks_and_does_not_mutate_cache(self):
        source='In this work we measured an electric current. '*33
        data=dict(text=source,blocks=[dict(page=1,text=source)],overview=[
            dict(page=1,text=source[:260]),dict(page=2,text='X'*380)])
        before=deepcopy(data)
        sent=wire('extract',data)
        self.assertEqual(data,before)
        self.assertEqual(sent['blocks'],data['blocks'])
        self.assertNotIn('text',sent)
        self.assertEqual(sent['overview'],[dict(page=2,text='X'*150)])
        sent=wire('extract',dict(data,text='additional',correction='clarify'))
        self.assertEqual(sent['text'],'additional')
        self.assertEqual(sent['overview'],before['overview'])
        self.assertEqual(wire('classify',data),data)
        p=dict(quote=source,claim='原文')
        sent=wire('review_batch',dict(proposals=[dict(p,id='p')],proposal=p))
        self.assertEqual(sent,dict(proposals=[dict(p,id='p')]))
        self.assertIn('proposal',wire('review_batch',dict(proposals=[dict(p,id='p')],proposal={})))

    def test_full_or_excerpts_every_id_once(self):
        long='Detailed supporting material. '*86
        blocks=[dict(id=f'g{i}',text=long,reason='一般背景',page=i+1,title='演示') for i in range(42)]
        blocks[0]['reason']='语境不清，需核对原页'
        blocks[1]['text']='A short caption.'
        blocks[2]['text']=long+' We show that there is a new mechanism.'
        for balanced in (True,False):
            batches=list(gap_batches(blocks,balanced=balanced))
            self.assertTrue(all(0<len(b)<=12 for b in batches))
            self.assertEqual([p['id'] for b in batches for p in b],[p['id'] for p in blocks])
            for original,item in zip(blocks,(e for b in batches for e in b),strict=True):
                if balanced and item['page']>3:
                    self.assertEqual(len(item['excerpts']),3)
                    self.assertTrue(all(x in original['text'] for x in item['excerpts']))
                    self.assertNotIn('text',item)
                else:
                    self.assertEqual(item['text'],original['text'])
                self.assertNotIn('reason',item)

    def test_hidden_condition_or_counterevidence_gets_full_text(self):
        def page(t):return 'Brief context. '*18+t+' Background information. '*50+' However, it is contextual.'+' Background information. '*61
        self.assertEqual(len(excerpts(page('Additional notes.'))),3)
        for sentence in ['Result applies only under a threshold.',
                         'Although training improved, error was 35%.',
                         'An ablation lowered the score by 14 pp.',
                         'No significant effect emerged.','移除控制后，准确率下跌 9 个百分点。','未观察到改善。','The new method relies on an additional assumption.']:
            self.assertEqual(excerpts(page(sentence)),[],sentence)

    def test_deferral_and_missing_verdict_do_not_become_approvals(self):
        rows,checks,coverage,pages=sample(1,3)
        for i in range(3):
            ctx=coverage[f't{i}']['context']
            pages[ctx['page']-1]=ctx['text']='这是一条常规背景资料。'*130
        def reply(task,_validate,**data):
            if task=='review_batch':return authorize(data['proposals'])
            blocks=data['blocks']
            if 'text' in blocks[0]:
                self.assertEqual(len(blocks),1)
                self.assertEqual(blocks[0]['text'],pages[3])
                return dict(items=[dict(id=blocks[0]['id'],verdict='defer',reason='完整段落仍有疑点')])
            self.assertTrue(all('excerpts' in b for b in blocks))
            return dict(items=[dict(id=blocks[0]['id'],verdict='defer',reason='需补全中段'),
                               dict(id=blocks[2]['id'],verdict='approve',reason='仅有背景')])
        result=review_core(rows,checks,coverage,pages,reply,gap_policy='balanced')
        self.assertEqual(len(result['approved']),1)
        self.assertEqual(set(result['gaps_pending']),{'t0','t1'})
        self.assertEqual(coverage['t0']['review_scope'],'full_after_excerpt')
        self.assertEqual(result['gaps_pending']['t0'],'完整段落仍有疑点')
        self.assertEqual(coverage['t2']['review_scope'],'excerpts')
        self.assertNotIn('confirmation',coverage['t1'])
