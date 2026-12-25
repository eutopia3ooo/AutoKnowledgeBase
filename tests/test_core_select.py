"""Synthetic, offline checks of the handoff from extraction to evidence review."""
from copy import deepcopy
from json import JSONDecodeError
import unittest
from unittest.mock import patch

from batch_review import review_core
from core_select import select_core


def fixture(*groups):
    rows, checks, pages = {}, [], []
    for i, phrases in enumerate(groups, 1):
        bid = 'block' + str(i)
        text = ' '.join(phrases)
        pages.append(text)
        ctx = dict(page=i, text=text, page_start=0, title='Synthetic')
        claims = []
        for phrase in phrases:
            lo = text.index(phrase)
            item = dict(kind='point', claim=phrase, quote=phrase,
                        start=lo, end=lo + len(phrase))
            claims.append(item)
            checks.append((ctx, bid, item))
        rows[bid] = dict(bid=bid, claims=claims)
    return rows, checks, {}, pages, 'Synthetic'


class DocumentSelection(unittest.TestCase):
    def test_selection_preserves_order_and_routes_new_gaps_to_review(self):
        args = fixture(['Main result', 'Supporting data'], ['Another example'], ['Key exception'])
        rows, checks, coverage, pages, title = args
        first, _, gap, last = checks
        before = deepcopy(checks)
        def ask(task, *, _validate, **data):
            self.assertEqual(task, 'select_core')
            self.assertTrue(data['overview'])
            self.assertEqual(data['title'], title)
            for i, p in enumerate(data['proposals']):
                self.assertEqual(p, dict(id=f's{i+1}', page=before[i][0]['page'], claim=before[i][2]['claim']))
            reply = dict(keep=['s4', 's1'], reason='只保留结论与关键反例')
            _validate(reply)
            return reply
        removed = select_core(*args, ask)
        self.assertEqual([x['id'] for x in removed], ['s2', 's3'])
        self.assertEqual(removed[1]['bid'], 'block2')
        self.assertEqual(removed[1]['claim'], 'Another example')
        self.assertNotIn('quote', removed[1])
        self.assertEqual(checks, [before[0], before[3]])
        self.assertIs(checks[0], first)
        self.assertIs(checks[1], last)
        self.assertEqual(rows['block1']['claims'], [first[2]])
        self.assertNotIn('reason', rows['block1'])
        self.assertEqual(rows['block2']['claims'], [])
        self.assertEqual(set(coverage), {'block2'})
        entry = coverage['block2']
        self.assertEqual(entry['decision'], 'no_claim')
        self.assertNotIn('confirmation', entry)
        self.assertIs(entry['context'], gap[0])
        self.assertEqual(entry['reason'], rows['block2']['reason'])
        def review(task, *, _validate, **data):
            batch = data['blocks'] if task == 'review_gap_batch' else data['proposals']
            reply = dict(items=[dict(id=x['id'], verdict='approve', reason='已对照原文') for x in batch])
            _validate(reply)
            return reply
        result = review_core(rows, checks, coverage, pages, review)
        self.assertEqual(len(result['approved']), 2)
        self.assertEqual(entry['confirmation'], '已对照原文')

    def test_invalid_selection_only_falls_back_never_rewrites(self):
        for answer in (None, {}, {'keep': ['s1']}, {'keep': ['s1'], 'reason': ' '},
                       {'keep': ['s1', 's1'], 'reason': '重复编号'},
                       {'keep': ['s1', 's0'], 'reason': '未知编号'},
                       {'keep': [True], 'reason': '编号类型错误'},
                       {'keep': 's1', 'reason': '类型错误'},
                       {'keep': [], 'reason': '暂缓', 'defer': True},
                       {'keep': [], 'reason': '试图改写', 'quote': 'false'}):
            with self.subTest(answer=answer):
                args = fixture(['A', 'B'])
                before = deepcopy(args)
                self.assertEqual(select_core(*args, lambda *a, **k: answer), [])
                self.assertEqual(args, before)

    def test_all_or_none_and_unfinished_extraction(self):
        args = fixture(['A'], ['B'])
        rows, checks, coverage, _, _ = args
        held = dict(decision='no_claim', extraction_pending='待重提')
        coverage.update(old=held, refs=dict(decision='skip_references'))
        rows['old'] = dict(bid='old', claims=[], reason='待重提')
        self.assertEqual(len(select_core(*args, lambda *a, **k: dict(keep=[], reason='均属例子'))), 2)
        self.assertEqual(checks, [])
        self.assertIs(coverage['old'], held)
        self.assertEqual(coverage['refs']['decision'], 'skip_references')
        self.assertEqual(select_core(*args, self.fail), [])

    def test_input_windows_keep_cross_page_context_and_all_distinct_claims(self):
        args = fixture(*[[str(i) + ' independent finding ' + 'x' * 125] for i in range(182)])
        events, seen = [], []
        def keep(task, *, _validate, **data):
            seen.append(data)
            reply = dict(keep=[p['id'] for p in data['proposals']], reason='各为独立结论')
            _validate(reply)
            return reply
        self.assertEqual(select_core(*args, keep, lambda *e: events.append(e)), [])
        self.assertGreater(len(seen), 1)
        self.assertTrue(seen[0]['later_topics'])
        self.assertTrue(seen[-1]['earlier_kept'])
        self.assertEqual([p['id'] for d in seen for p in d['proposals']], [f's{i+1}' for i in range(182)])
        self.assertEqual(len(args[1]), 182)
        self.assertEqual(events[-1], ('select', len(seen), len(seen)))

    @patch('core_select._PROPOSAL_CHARS', 1)
    def test_network_and_revision_errors_propagate_without_partial_mutation(self):
        for error in (TimeoutError(), RuntimeError('HTTP 503'), ValueError('资料已变化')):
            with self.subTest(error=error):
                args = fixture(['A'], ['B'])
                before = deepcopy(args)
                def ask(task, **data):
                    if data['proposals'][0]['id'] == 's2':
                        raise error
                    return dict(keep=[], reason='背景')
                with self.assertRaises(type(error)):
                    select_core(*args, ask)
                self.assertEqual(args, before)

    def test_provider_validator_and_bad_json_fall_back(self):
        for error in (JSONDecodeError('invalid', '...', 0), ValueError('回复被模型服务截断'), None):
            def ask(task, *, _validate, **data):
                if error:
                    raise error
                _validate(dict(keep=['s3'], reason='超出候选'))
            args = fixture(['A'], ['B'])
            before = deepcopy(args)
            self.assertEqual(select_core(*args, ask), [])
            self.assertEqual(args, before)
