"""Offline core extraction checks. Only synthetic material enters the fake provider."""
import threading
import unittest

from core_extract import EXTRACT_INSTRUCTIONS, _quote, extract_core
from intake_lab.workbench import Workbench
from pipeline import _Changed, _Defer


def source(pages):
    return dict(sid='a'*64, name='fixture.pdf',
                identity=dict(title='Synthetic', page_count=len(pages),
                              page_quality=[{'quality': 'native'} for _ in pages]))


class Fixture:
    """Mimic the production cache's validator before returning an answer."""
    def __init__(self, respond):
        self.respond = respond
        self.calls = []

    def __call__(self, task, *, _validate, **data):
        assert task == 'extract'
        self.calls.append(data)
        reply = self.respond(data)
        _validate(reply)
        return reply


def run(pages, ask, **kw):
    return extract_core(Workbench, source(pages), pages, {'category': '测试', 'topics': []}, ask, **kw)


class CoreExtraction(unittest.TestCase):
    def test_adjacent_pages_keep_original_coordinates_and_gap_reasons(self):
        pages = ['The intervention changed', 'the total cost.\nCost decreased by 8%.', 'Administrative details.']
        ask = Fixture(lambda data: dict(
            claims=[dict(block='b2', claim='Cost decreased by 8%.', lines=[2, 2])],
            reason='非独立结论',
            empty=[dict(block='b3', reason='登记细节，非核心发现')]))
        rows, checks, gaps, coverage = run(pages, ask)
        self.assertEqual(len(ask.calls), 1)
        self.assertEqual((len(rows), len(checks), gaps, len(coverage)), (3, 1, 2, 2))
        self.assertEqual(set(c['reason'] for c in coverage.values()), {'非独立结论', '登记细节，非核心发现'})
        self.assertTrue(all(c['decision'] == 'no_claim' and not c.get('confirmation') for c in coverage.values()))
        (ctx, bid, x), = checks
        self.assertEqual(ctx['page'], 2)
        self.assertIn(pages[0], ctx['before'])
        self.assertIn(pages[2], ctx['after'])
        self.assertEqual(ctx['text'], pages[1])
        self.assertEqual(rows[bid]['claims'], [x])
        self.assertEqual(x['kind'], 'point')
        self.assertEqual(x['quote'], pages[1][ctx['page_start'] + x['start']:ctx['page_start'] + x['end']])
        self.assertEqual(x['quote'], 'Cost decreased by 8%.')

    def test_no_minimum_or_count_ceiling(self):
        self.assertIn('核心', EXTRACT_INSTRUCTIONS)
        blank = Fixture(lambda _: dict(claims=[], reason='常规采集说明，无新结论'))
        rows, checks, gaps, coverage = run(['Calibration notes.', 'Standard materials.'], blank)
        self.assertEqual((len(rows), checks, gaps, len(coverage)), (2, [], 2, 2))
        self.assertTrue(all(not r['claims'] for r in rows.values()))

        lines = [f'Property {idx} holds.' for idx in range(73)]
        many = Fixture(lambda _: dict(claims=[dict(claim=x, quote=x) for x in lines]))
        rows, checks, gaps, coverage = run(['\n'.join(lines)], many)
        self.assertEqual((len(rows), len(checks), gaps, coverage), (1, len(lines), 0, {}))
        self.assertEqual([x['claim'] for _, _, x in checks], lines)

    def test_wrong_or_ambiguous_evidence_never_commits(self):
        for invalid in (
            dict(quote='fabrication'), dict(quote='Twice'), dict(quote='Twice', start=1),
            dict(lines=[1, 2], quote='Twice'), dict(lines=[1, 3]), dict(lines=[0, 1]),
            dict(lines=[False, True]), dict(quote='Twice', start=0, kind='summary'),
            dict(block='injected', quote='Twice', start=0), dict(quote='Twice', start=0, end=2)):
            with self.subTest(invalid=invalid):
                ask = Fixture(lambda _: dict(claims=[dict(claim='result', **invalid)]))
                with self.assertRaises(_Defer):
                    run(['Twice\nTwice'], ask)
                self.assertEqual(len(ask.calls), 2)
                self.assertIn('correction', ask.calls[-1])

    def test_naive_skip_and_conflicting_decisions_fail_closed(self):
        for bad in (dict(claims=[]), dict(claims=[], reason=' '),
                    dict(claims=[], empty=[dict(block='b9', reason='bad block')]),
                    dict(claims=[dict(claim='X', quote='X')], empty=[dict(block='b1', reason='skip')])):
            with self.subTest(bad=bad):
                with self.assertRaises(_Defer):
                    run(['X'], Fixture(lambda _: bad))

    def test_exact_repeats_only(self):
        reply = lambda d: dict(claims=[dict(block=b['id'], quote=b['text'], claim='Same finding.')
                                       for b in d['blocks']])
        rows, checks, gaps, coverage = run(['A', 'A', 'B'], Fixture(reply))
        self.assertEqual([x['quote'] for _, _, x in checks], ['A', 'B'])
        self.assertEqual(gaps, 1)
        self.assertEqual(next(iter(coverage.values()))['page'], 2)
        self.assertEqual(len(rows), 3)

    def test_parallel_independent_excerpts_stable_source_order(self):
        pages = ['one ' * 17, 'two ' * 17, 'three ' * 17, 'four ' * 17]
        gate = threading.Barrier(2)
        def answer(d):
            gate.wait(timeout=5)
            return dict(claims=[dict(quote=d['text'], claim='Corresponding result.')])
        ask = Fixture(answer)
        events = []
        rows, checks, gaps, _ = run(pages, ask, workers=2, window_chars=100,
                                    progress=lambda *args, **kw: events.append((args, kw)))
        self.assertEqual([ctx['page'] for ctx, _, _ in checks], [1, 2, 3, 4])
        self.assertEqual((len(rows), gaps), (4, 0))
        self.assertTrue(all(d['overview'] and d['overview'] == ask.calls[0]['overview'] for d in ask.calls))
        self.assertEqual(events[-1], (('extract', 4, 4), {'points': 4}))

    def test_repair_only_invalid_block_keeps_good_neighbors(self):
        def answer(d):
            return dict(claims=[
                {'block': b['id'], 'claim': b['text'],
                 'quote': 'invented' if b['id'] == 'b2' and 'correction' not in d else b['text']}
                for b in d['blocks']])
        ask = Fixture(answer)
        pages = ['First', 'Second', 'Third']
        rows, checks, gaps, _ = run(pages, ask)
        self.assertEqual([x['quote'] for _, _, x in checks], pages)
        self.assertEqual((len(rows), gaps), (3, 0))
        self.assertEqual([[b['id'] for b in d['blocks']] for d in ask.calls],
                         [['b1', 'b2', 'b3'], ['b2']])

    def test_cross_page_text_is_context_not_evidence(self):
        ask = Fixture(lambda _: dict(claims=[dict(block='b1', claim='bad', quote='end\nbegin')]))
        with self.assertRaises(_Defer):
            run(['end', 'begin'], ask, window_chars=3)
        self.assertTrue(all('begin' in d['after'] for d in ask.calls))

    def test_server_failures_and_explicit_deferral_do_not_fan_out(self):
        def unavailable(_):
            raise ValueError('服务忙')
        for answer, error in ((unavailable, ValueError), (lambda _: dict(defer=True, reason='疑点'), _Defer)):
            ask = Fixture(answer)
            with self.assertRaises(error):
                run(['A', 'B', 'C'], ask)
            self.assertEqual(len(ask.calls), 1)

    def test_multiple_blocks_one_page_have_page_relative_coordinates(self):
        text = 'A' * 2400 + 'B' * 200
        ask = Fixture(lambda _: dict(claims=[dict(block='b2', claim='B', quote='B', start=12)],
                                     reason='与本研究主张无关'))
        _, checks, _, _ = run([text], ask)
        (ctx, _, x), = checks
        self.assertEqual(ctx['page_start'], 2400)
        self.assertEqual(x['start'], 12)
        self.assertEqual(text[ctx['page_start']+x['start']:ctx['page_start']+x['end']], 'B')

    def test_reference_skip_remains_distinct_from_noncore(self):
        class Marked:
            @staticmethod
            def _layer(*args):
                layer = Workbench._layer(*args)
                if args[1] == 2:
                    layer['blocks'] = [(*block[:-1], 'skip_references') for block in layer['blocks']]
                return layer
        pages = ['X', 'References', 'Y']
        ask = Fixture(lambda d: dict(claims=[dict(claim='X', quote='X')], reason='routine'))
        rows, checks, gaps, coverage = extract_core(Marked, source(pages), pages,
                                                     {'category': '测试', 'topics': []}, ask)
        self.assertEqual((len(rows), len(checks), gaps), (2, 1, 2))
        self.assertEqual({item['decision'] for item in coverage.values()}, {'skip_references', 'no_claim'})
        self.assertEqual([b['page'] for b in ask.calls[0]['blocks']], [1, 3])

    def test_no_inference_on_changed_or_unreadable_page(self):
        ask = Fixture(lambda _: self.fail('invalid input cannot be submitted'))
        with self.assertRaises(_Changed):
            extract_core(Workbench, source(['a']), [], {}, ask)
        with self.assertRaises(_Defer):
            run([''], ask)
        self.assertEqual(ask.calls, [])

    def test_whitespace_restores_raw_offsets_without_mutating_the_answer(self):
        original = '  试验 A\r\n \twas\u00a0successful.\n下一条。'
        raw = 'A\r\n \twas\u00a0successful.'
        item = dict(claim='试验成功。', quote='A was successful.')
        x = _quote(original, item)
        self.assertEqual((x['quote'], x['start'], x['end']), (raw, 5, 5 + len(raw)))
        self.assertEqual(item['quote'], 'A was successful.')
        self.assertNotIn('start', item)
        self.assertEqual(x, _quote(original, dict(item, start=x['start'], end=x['end'])))

    def test_fold_never_repairs_words_ambiguity_or_wrong_explicit_locations(self):
        cases = [
            ('a\nb', {'quote': 'a b', 'start': 1}),
            ('a\n b', {'quote': 'a b', 'end': 3}),
            ('a\nb', {'quote': 'a b', 'start': False}),
            ('a\nb', {'lines': [1, 2], 'start': False}),
            ('a\nb a\tb', {'quote': 'a b'}),
            ('a\na\na', {'quote': 'a a'}),  # overlapping matches count
            ('dispro-\nportionate', {'quote': 'disproportionate'}),
            ('foo\nbar', {'quote': 'foobar'}),
            ('foo\nbar', {'quote': 'foo Bar'}),
            ('foo\nbar', {'quote': 'foo baz'}),
            ('foo\nbar', {'quote': 'foo bar.'}),
        ]
        for original, item in cases:
            with self.subTest(item=item), self.assertRaises(ValueError):
                _quote(original, dict(item, claim='candidate'))

    def test_requeue_only_failed_block_preserving_verified_hints_in_the_reason(self):
        def answer(data):
            claims = []
            for b in data['blocks']:
                if b['id'] == 'b2':
                    claims.extend([dict(block='b2', quote='real', claim='已有证据'),
                                   dict(block='b2', quote='missing', claim='虚构内容')])
                else:
                    claims.append(dict(block=b['id'], quote=b['text'], claim=b['text']))
            return dict(claims=claims)
        ask = Fixture(answer)
        rows, checks, gaps, coverage = run(['First', 'A real result.', 'Third'], ask, auto_requeue=True)
        self.assertEqual([x['quote'] for _, _, x in checks], ['First', 'Third'])
        self.assertEqual(len(ask.calls), 2)
        self.assertEqual([b['id'] for b in ask.calls[-1]['blocks']], ['b2'])
        self.assertEqual(gaps, 1)
        (bid, item), = coverage.items()
        self.assertEqual(rows[bid]['claims'], [])
        self.assertEqual(item['decision'], 'no_claim')
        self.assertEqual(item['extraction_pending'], rows[bid]['reason'])
        self.assertIn('逐字定位', item['reason'])
        self.assertIn('[2,6) 已有证据', item['reason'])
        self.assertNotIn('虚构内容', item['reason'])
        self.assertNotIn('confirmation', item)

    def test_partial_repair_keeps_valid_candidates_even_when_only_the_fix_is_returned(self):
        def answer(data):
            if 'correction' in data:
                return dict(claims=[dict(claim='B', quote='second')])
            return dict(claims=[dict(claim='A', quote='first'), dict(claim='B', quote='missing')])
        rows, checks, gaps, coverage = run(['first and second'], Fixture(answer), auto_requeue=True)
        self.assertEqual([x['quote'] for _, _, x in checks], ['first', 'second'])
        self.assertEqual((len(rows), gaps, coverage), (1, 0, {}))

    def test_local_deferrals_do_not_turn_into_approved_blanks_or_retry_neighbors(self):
        reply = dict(claims=[dict(block='b1', claim='A', quote='First'),
                             dict(block='b2', defer=True, reason='数值冲突')],
                     empty=[dict(block='b3', defer=True, reason='跨页上下文不足')],
                     reason='余为例举')
        ask = Fixture(lambda _: reply)
        rows, checks, gaps, coverage = run(['First', 'Second', 'Third', 'Fourth'], ask, auto_requeue=True)
        self.assertEqual((len(ask.calls), len(rows), len(checks), gaps), (1, 4, 1, 3))
        blank = {c['page']: c for c in coverage.values()}
        self.assertIn('数值冲突', blank[2]['extraction_pending'])
        self.assertIn('跨页上下文不足', blank[3]['extraction_pending'])
        self.assertNotIn('extraction_pending', blank[4])
        self.assertEqual(blank[4]['reason'], '余为例举')

    def test_group_deferral_preserves_other_windows_in_parallel(self):
        def answer(data):
            if data['page'] == 1:
                return dict(defer=True, reason='上下文不清')
            return dict(claims=[dict(claim='C', quote='ccc')])
        ask = Fixture(answer)
        rows, checks, gaps, coverage = run(['aaa', 'bbb', 'ccc'], ask, window_chars=6,
                                          workers=2, auto_requeue=True)
        self.assertEqual((len(ask.calls), len(rows), gaps), (2, 3, 2))
        self.assertEqual([x['quote'] for _, _, x in checks], ['ccc'])
        self.assertEqual([c['page'] for c in coverage.values()], [1, 2])
        self.assertTrue(all('上下文不清' in c['extraction_pending'] for c in coverage.values()))

    def test_requeue_does_not_swallow_transport_or_revision_failures(self):
        for error in (ValueError('服务忙'), _Changed('来源已变')):
            def fail(_):
                raise error
            ask = Fixture(fail)
            with self.assertRaises(type(error)) as cm:
                run(['A', 'B'], ask, auto_requeue=True)
            self.assertIs(cm.exception, error)
            self.assertEqual(len(ask.calls), 1)

    def test_unusable_group_answer_gets_one_retry_then_one_issue_per_block(self):
        ask = Fixture(lambda _: dict(claims='not a list'))
        rows, checks, gaps, coverage = run(['A', 'B', 'C'], ask, auto_requeue=True)
        self.assertEqual((len(ask.calls), len(rows), len(checks), gaps), (2, 3, 0, 3))
        self.assertTrue(all('核心知识列表' in v['extraction_pending'] for v in coverage.values()))


if __name__ == '__main__':
    unittest.main()
