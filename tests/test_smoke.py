"""Offline CLI tests. Each test runs in a fresh copy of the distribution."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1]


class KnowledgeBaseTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="akb-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.manifest = json.loads((SOURCE / "manifest.json").read_bytes())
        for name in ["manifest.json", *self.manifest["files"]]:
            original = SOURCE / name
            self.assertTrue(original.resolve().is_relative_to(SOURCE), name)
            copy = self.root / name
            self.assertTrue(copy.resolve().is_relative_to(self.root), name)
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, copy)

    def python(self, *args, exit_code=0):
        result = subprocess.run(
            [sys.executable, "-B", "-E", "-S", "-X", "utf8", *args],
            cwd=self.root, capture_output=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, exit_code, result.stderr or result.stdout)
        return json.loads(result.stdout or result.stderr)

    def kb(self, *args, exit_code=0):
        return self.python("kb.py", *args, exit_code=exit_code)

    def kept_edges(self):
        graph = self.python("-c", (
            "import json, knowledge_graph; from runtime import Hub; "
            "print(json.dumps(knowledge_graph.view(Hub())))"
        ))
        return [e for e in graph["edges"] if e["kind"] == "kept"]

    def test_read_only_doctor_detects_changes(self):
        report = self.kb("doctor")
        self.assertTrue(report["package"]["passed"])
        self.assertEqual(report["package"]["checked"], len(self.manifest["files"]))
        self.assertFalse((self.root / "运行选项.json").exists())
        page = self.root / "ui" / "index.html"
        page.write_bytes(b"!" + page.read_bytes()[1:])
        self.assertIn("ui/index.html", self.kb("doctor", exit_code=2)["error"])

    def test_preinput_requires_explicit_submission(self):
        request = dict(protocol="akb.preinput/1", request="核对原文",
                       mode="main_only", access="local_only")
        args = ["preinput", "--text", json.dumps(request)]
        parsed = self.kb(*args)
        self.assertEqual(parsed["payload"], request)
        self.assertFalse(parsed["execute"])
        self.assertFalse((self.root / "入库工作台").exists())
        self.assertTrue(self.kb(*args, "--submit")["ok"])
        job = self.kb("claim", "--actor", "测试")
        self.assertTrue(job["main_only"])
        self.assertEqual(job["envelope"]["access"], "local_only")

    def test_invalid_requests_do_not_enter_the_queue(self):
        for text in (
            '{"mode":"invalid","request":"核对"}',
            '{"protocol":"akb.preinput/1","request":"核对","mode":"full","mode":"main_only"}',
            '{"request":"核对","main_only":true,"mode":"full"}',
        ):
            with self.subTest(text=text):
                error = self.kb("preinput", "--text", text, "--submit", exit_code=2)
                self.assertFalse(error["ok"])
                self.assertTrue(error["issues"])
        self.assertEqual(self.kb("queue")["items"], [])

    def test_whole_document_search_and_readback(self):
        self.assertFalse(any(self.kb("init")["counts"].values()))
        raw = "北岸巡查手记\n\n清晨风向偏南，木帆船停靠在青石码头。午后水位回落，栈桥重新开放。".encode()
        (self.root / "输入" / "仅主库" / "北岸.txt").write_bytes(raw)
        self.kb("scan")
        hits = self.kb("search", "青石码头", "--mode", "main_only")
        self.assertEqual(hits["total"], 1, hits)
        hit = hits["items"][0]
        self.assertEqual(hit["sid"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(hit["points"], 0)
        self.assertIn("青石码头", self.kb("read", hit["reference"])["text"])
        self.assertEqual(self.kb("search", "青石码头", "--mode", "full")["total"], 0)
        self.assertTrue(self.kb("verify")["library"]["passed"])

    def test_only_reviewed_relationships_are_kept(self):
        self.kb("init")
        folder = self.root / "输入" / "仅主库"
        texts = {
            "航道标记": "北岸巡查队沿青石码头检查蓝色浮标与航道标灯。清晨发现两枚浮标偏离航道，已派船复位。",
            "码头清单": "傍晚巡查队沿青石码头检查航道标灯与蓝色浮标。浮标全部归位，已更换两块反光板。",
        }
        for title, body in texts.items():
            (folder / (title + ".txt")).write_text(title + "\n\n" + body, encoding="utf-8")
        self.kb("scan")
        requests = self.kb("maintain", "--run")["requests"]
        self.assertEqual(requests["count"], 1, requests)
        item = requests["items"][0]
        self.assertEqual(len({r["sid"] for r in item["sources"]}), 2)
        self.assertEqual(self.kept_edges(), [])
        self.kb("assist", "review", item["id"], "keep", "--actor", "测试",
                "--reason", "两条手记都提到青石码头与蓝色浮标", "--rev", "0")
        self.assertEqual(self.kb("maintain")["requests"]["count"], 0)
        self.assertEqual(len(self.kept_edges()), 1)


if __name__ == "__main__":
    unittest.main()
