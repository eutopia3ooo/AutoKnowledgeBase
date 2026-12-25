"""End-to-end PDF coordinate checks. Work on synthetic documents only."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zlib

SOURCE = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(SOURCE))

try:
    import pymupdf
except ImportError:
    pymupdf = None

from collection import Catalog
from intake_lab.workbench import Workbench, digest
import pdfview
from region import run as replay


OP = dict(actor="测试", reason="人工合成文献")


def sample():
    with pymupdf.open() as doc:
        for angle in (0, 90, 180, 270):
            page = doc.new_page(width=620, height=800)
            for i in range(48):
                text = f"{i:02} A repeated field marker. A repeated field marker. A study in memory."
                page.insert_text((50, 60 + 14*i), text, fontsize=10)
            page.set_cropbox(pymupdf.Rect(25, 40, 592, 760))
            page.set_rotation(angle)
        return doc.tobytes()


@unittest.skipIf(pymupdf is None, "PDF support requires PyMuPDF")
class PDFCacheTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="akb-pdf-")
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve() / "workspace"
        self.w = w = Workbench(self.home)
        self.cat = Catalog(self.home, None)
        self.cache = self.home / pdfview._CACHE_DIR
        self.raw = sample()
        self.sid = sid = w.receive(self.raw, "test.pdf", metadata={"main_only": True})["sid"]
        w.inspect_pending(sid=sid)
        w.plan(sid, category="测试", **OP)
        w.archive_whole(sid, **OP)
        self.body = self.cat.read(sid, 1)["text"]
        self.start = self.body.index("marker")
        self.end = self.start + len("marker")

    def lookup(self, page=1):
        return pdfview.locate(self.cat, self.sid, page, self.start, self.end)

    def test_lazy_and_persistent_both_directions(self):
        pdfview.locate(self.cat, self.sid, 1)
        pdfview.render(self.cat, self.sid, 1, scale=.2)
        self.assertFalse(self.cache.exists())
        for page in range(1, 5):
            first = self.lookup(page)
            self.assertTrue(first["matched"])
            self.assertEqual("marker", first["text"])
            with patch.object(pdfview, "_glyphs", side_effect=AssertionError("cache missed")):
                self.assertEqual(first, self.lookup(page))
                other = self.body.rindex("marker")
                second = pdfview.locate(self.cat, self.sid, page, other, other+6)
                self.assertNotEqual(first["boxes"], second["boxes"])
                for match in (first, second):
                    reverse = pdfview.locate(self.cat, self.sid, page, box=match["boxes"][0])
                    self.assertEqual(match["reference"], reverse["reference"])
                    self.assertEqual("marker", replay(self.cat, reverse["reference"])["text"])
        # Another interpreter must get the same geometry without rerunning extraction.
        args = [sys.executable, "-B", "-X", "utf8", "-c", """
import sys, pdfview
from collection import Catalog
cat = Catalog(sys.argv[1], None)
pdfview._glyphs = None
print(pdfview.locate(cat, sys.argv[2], 4, int(sys.argv[3]), int(sys.argv[4]))['visual_reference'])
""", str(self.home), self.sid, str(self.start), str(self.end)]
        got = subprocess.check_output(args, cwd=SOURCE, timeout=30, text=True)
        self.assertEqual(first["visual_reference"], got.strip())
        self.assertEqual(self.raw, self.w.original(self.sid))
        self.assertTrue(self.w.verify()["passed"])

    def test_same_slot_different_pages_and_corruption(self):
        with patch.object(pdfview, "_SLOTS", 1):
            first = self.lookup()
            self.assertNotEqual(first["boxes"], self.lookup(2)["boxes"])
            self.assertEqual(first, self.lookup())
            names = list(self.cache.iterdir())
            self.assertEqual(len(names), 1)
            path = names[0]
            valid = path.read_bytes()
            for broken in (valid[:-1], valid[:16], b"x"*(pdfview._SLOT_BYTES+1)):
                path.write_bytes(broken)
                self.assertEqual(first, self.lookup())
                self.assertEqual(valid, path.read_bytes())
            with patch.object(pdfview, "_SLOT_BYTES", 100):
                self.assertTrue(self.lookup(2)["matched"])
                self.assertEqual(valid, path.read_bytes())

    def test_unwritable_directory_and_interrupted_replace(self):
        with patch.object(pdfview.os, "replace", side_effect=PermissionError("read-only")):
            first = self.lookup()
        self.assertFalse(list(self.cache.iterdir()))
        self.cache.rmdir()
        self.cache.write_bytes(b"unrelated")
        self.assertEqual(first, self.lookup())
        self.assertEqual(self.cache.read_bytes(), b"unrelated")

    def test_warm_cache_never_bypasses_integrity_checks(self):
        first = self.lookup()
        original = self.w.objects / self.sid[:2] / self.sid
        original.write_bytes(self.raw[:-1] + b"!")
        with self.assertRaises(ValueError):
            self.lookup()
        original.write_bytes(self.raw)
        self.assertEqual(first, self.lookup())
        self.w.withdraw(self.sid, **OP)
        with self.assertRaises(ValueError):
            self.lookup()

    def test_withdraw_during_extraction_discards_pending_cache(self):
        extract = pdfview._glyphs

        def extract_and_withdraw(*args):
            raw = extract(*args)
            self.w.withdraw(self.sid, **OP)
            return raw

        with patch.object(pdfview, "_glyphs", side_effect=extract_and_withdraw):
            with self.assertRaises(ValueError):
                self.lookup()
        self.assertFalse(self.cache.exists())

    def test_revision_change_cannot_reuse_prior_geometry(self):
        self.lookup()
        # Simulate an externally changed active layer, with a valid but different hash.
        value = ("Altered" + self.body[7:]).encode()
        revision = digest(value)
        with self.w.tx() as db:
            db.execute("insert into layers values (?,1,'native',?,?,?)",
                       (self.sid, revision, zlib.compress(value), "test"))
            db.execute("update active_pages set revision=? where sid=? and n=1",
                       (revision, self.sid))
        revised = self.lookup()
        self.assertFalse(revised["matched"])
        self.assertFalse(revised["boxes"])
        self.assertIn(revision, revised["reference"])
        self.assertIn("不一致", revised["notice"])

    def test_concurrent_lookups_extract_once(self):
        with patch.object(pdfview, "_glyphs", wraps=pdfview._glyphs) as extract:
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(self.lookup, [1]*8))
            self.assertTrue(all(x["matched"] and x == results[0] for x in results))
            self.assertEqual(extract.call_count, 1)

    def test_live_switch_bypasses_all_cache_access_when_disabled(self):
        self.cat.engine = SimpleNamespace(pdf_cache=False)
        with patch.object(pdfview, "_PageCache", side_effect=AssertionError("unexpected cache access")):
            first = self.lookup()
            self.assertTrue(first["matched"])
        self.assertFalse(self.cache.exists())

        self.cat.engine.pdf_cache = True
        self.assertEqual(first, self.lookup())
        self.assertTrue(list(self.cache.glob("*.bin")))
        self.cat.engine.pdf_cache = False
        with patch.object(pdfview, "_PageCache", side_effect=AssertionError("unexpected cache access")):
            self.assertEqual(first, self.lookup())
            reverse = pdfview.locate(self.cat, self.sid, 1, box=first["boxes"][0])
            self.assertEqual(first["reference"], reverse["reference"])
        self.cat.engine.pdf_cache = True
        with patch.object(pdfview, "_glyphs", side_effect=AssertionError("cache missed")):
            self.assertEqual(first, self.lookup())

    def test_disable_during_extraction_cancels_persistence(self):
        self.cat.engine = SimpleNamespace(pdf_cache=True)
        extract = pdfview._glyphs

        def disable(*args):
            self.cat.engine.pdf_cache = False
            return extract(*args)

        with patch.object(pdfview, "_glyphs", side_effect=disable):
            self.assertTrue(self.lookup()["matched"])
        self.assertFalse(self.cache.exists())


if __name__ == "__main__":
    unittest.main()
