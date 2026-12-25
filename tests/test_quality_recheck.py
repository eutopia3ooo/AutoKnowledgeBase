"""Isolated PDF checks. All model replies are synthetic and network access is mocked."""
from contextlib import closing
from functools import partial
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

try:
    import pymupdf as pdf
except ImportError:
    pdf = None

from intake_lab.workbench import Workbench, compact
from pipeline import _Stopped, _eligible
import quality_recheck as qr


def document(*pages, caption=True):
    with pdf.open() as doc:
        title = 'A pilot study of memory in urban settings'
        doc.set_metadata({'title': title})
        first = doc.new_page(width=370,height=470)
        first.insert_text((20,45), title, fontsize=17)
        if caption:
            first.insert_text((20,84), 'Figure 1. Geometry of the recording layout')
        for text, image in pages:
            page = doc.new_page(width=370,height=470)
            if text:
                page.insert_text((20,38), text, fontsize=25)
            if image:
                pix = pdf.Pixmap(pdf.csRGB, 50, 50, bytes(7500), False)
                page.insert_image(pdf.Rect(25,90,325,390), pixmap=pix)
        return doc.tobytes()


def visual(text, kind='figure', complete=True):
    return compact(dict(kind=kind, transcription=text, complete=complete, reason='已检查图表及行号'))


@unittest.skipIf(pdf is None, 'PDF support requires PyMuPDF')
class QualityRecheckTest(unittest.TestCase):
    def setUp(self):
        self.chat = self.enterContext(patch.object(qr.providers, 'local_chat',
                                                   side_effect=AssertionError('不应调用端点')))

    def prepare(self, *pages, caption=True):
        self.w = w = Workbench(self.enterContext(TemporaryDirectory()))
        self.data = document(*pages, caption=caption)
        self.sid = sid = w.receive(self.data, 'memory.pdf')['sid']
        self.assertEqual(w.inspect_pending()[0]['status'], 'quality_review')
        self.initial = w.describe(sid)
        self.run_check = partial(qr.recover, w, sid, ('main', 9211), ('review', 9230))

    def unchanged(self):
        self.assertEqual(self.w.describe(self.sid), self.initial)
        self.assertEqual(self.w.original(self.sid), self.data)

    def test_two_parsers_and_atomic_transition_preserve_diagnosis(self):
        self.prepare(('End of essay', False))
        with patch.object(qr, '_second_read', return_value={2:'End of essay'}):
            self.assertTrue(self.run_check())
            self.assertFalse(self.run_check())
        result = self.w.describe(self.sid)
        info = result['identity']
        self.assertEqual(result['status'], 'class_review')
        self.assertEqual(result['rev'], self.initial['rev']+1)
        self.assertEqual(info['status'], 'ok')
        self.assertFalse(info['needs_ocr'] or info['ocr_pages'] or info['page_quality'][1]['needs_ocr'])
        audit = info['quality_recheck']
        self.assertEqual(audit['original']['pages'][0], self.initial['identity']['page_quality'][1])
        self.assertEqual(audit['original']['ocr_pages'], [2])
        self.assertEqual(audit['pages'][0]['parsers'], ['pymupdf','pypdf'])
        self.assertEqual(self.w.original(self.sid), self.data)
        with closing(self.w.db()) as db:
            self.assertEqual(next(_eligible(db))['sid'], self.sid)
            self.assertEqual(db.execute('select count(*) from layers').fetchone()[0], 0)
            states = [x[0] for x in db.execute('select kind from events order by seq')]
            self.assertEqual(states[-3:], ['quality_review','quality_rechecked','class_review'])
        plan = self.w.plan(self.sid, category='test')
        self.assertEqual((plan['pages'], plan['ocr']), (2, 0))

    def test_image_agreement_between_parsers_still_needs_vision(self):
        self.prepare(('1207', True))
        with patch.object(qr, '_second_read', return_value={2:'1207'}):
            self.assertFalse(qr.recover(self.w, self.sid))
            self.chat.side_effect = ValueError('仅文字端点')
            self.assertFalse(self.run_check())
            self.unchanged()
            self.chat.side_effect = None
            for answer in ('{}', visual('1207', complete=False), visual('1207', kind='text'),
                           visual('1207', kind='uncertain'), visual('1207 additional paragraph'),
                           visual('1208'), visual('1207', complete=1)):
                self.chat.return_value = answer
                self.assertFalse(self.run_check())
                self.unchanged()
            self.chat.return_value = visual('1207')
            self.assertTrue(self.run_check())
        model, port, messages = self.chat.call_args.args
        self.assertEqual((model,port), ('review',9230))
        self.assertEqual(len(messages[1]['content']), 1)
        self.assertNotIn('1207', messages[0]['content'])
        payload = messages[1]['content'][0]['image_url']['url']
        self.assertTrue(payload.startswith('data:image/png;base64,'))
        report = self.w.describe(self.sid)['identity']['quality_recheck']['pages'][0]
        self.assertEqual(report['visual']['kind'], 'figure')
        self.assertNotIn('transcription', report['visual'])

    def test_no_parser_can_be_replaced_by_blind_comparison(self):
        self.prepare(('End of essay',False))
        self.chat.side_effect = [visual('End of essays', kind='text'), visual('End of essay', kind='text')]
        with patch.object(qr, '_second_read', return_value=None):
            self.assertFalse(self.run_check())
            self.unchanged()
            self.assertTrue(qr.recover(self.w, self.sid, primary=('main',9211)))
            self.assertEqual(self.chat.call_args.args[:2], ('main',9211))

    def test_rejects_partial_mismatched_and_missing_pages(self):
        self.prepare(('End of essay',False),('1207',True))
        for parsed in ({}, {2:'End of essay'}, {2:'End of essays',3:'1207'}):
            with patch.object(qr,'_second_read',return_value=parsed):
                self.assertFalse(self.run_check())
                self.unchanged()
        self.prepare(('',True))
        self.assertFalse(self.run_check())
        self.unchanged()

    def test_figure_needs_adjacent_caption_and_full_page_number(self):
        self.prepare(('1207',True), caption=False)
        self.chat.side_effect = [visual('1207')]
        self.assertFalse(self.run_check())
        self.unchanged()
        self.prepare(('393\nFigures: 394',True))
        self.chat.side_effect = [visual('Figures:\n393'), visual('Figures:\n393\n394')]
        self.assertFalse(self.run_check())
        self.unchanged()
        self.assertTrue(self.run_check())

    def test_cancellation_and_event_or_revision_change_cannot_overwrite(self):
        for change in ('stop','event','revision','conflict'):
            self.prepare(('End of essay',False))
            cancelled = False
            def progress(stage, done, total):
                nonlocal cancelled
                if done < total:
                    return
                with self.w.tx() as db:
                    if change == 'stop':
                        cancelled = True
                    elif change == 'event':
                        self.w._event(db, self.sid, 'another_reader')
                    elif change == 'revision':
                        db.execute('update papers set rev=rev+1')
                    else:
                        db.execute("insert into mode_conflicts values(?,'receipt','manual',0)",(self.sid,))
            with patch.object(qr,'_second_read',return_value={2:'End of essay'}):
                if change == 'stop':
                    with self.assertRaises(_Stopped):
                        self.run_check(stop=lambda:cancelled, progress=progress)
                else:
                    self.assertFalse(self.run_check(progress=progress))
            result = self.w.describe(self.sid)
            self.assertEqual(result['status'], 'quality_review')
            self.assertEqual(result['identity'], self.initial['identity'])


if __name__ == '__main__':
    unittest.main()
