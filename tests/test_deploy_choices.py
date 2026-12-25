"""Run the public deploy CLI against isolated, manifest-only, offline distributions."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1]
FEATURES = ("hybrid", "four_spaces", "review_links", "pdf_cache")
SERVICE = ("--embedding-model", "fixture-embeddings", "--embedding-port", "65534")
OFF = dict.fromkeys(FEATURES, "off")


class DeployChoicesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="akb-choices-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.settings = self.root / "运行选项.json"
        manifest = json.loads((SOURCE / "manifest.json").read_bytes())
        # Test the working tree without modifying its tracked checksums.
        for name in manifest["files"]:
            source = SOURCE / name
            target = self.root / name
            self.assertTrue(source.resolve().is_relative_to(SOURCE), name)
            self.assertTrue(target.resolve().is_relative_to(self.root), name)
            data = source.read_bytes()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            manifest["files"][name] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        (self.root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    def cli(self, *args, error=False):
        env = dict(os.environ, KB4_BGE=str(self.root / "absent"), CUDA_VISIBLE_DEVICES="-1")
        proc = subprocess.run(
            [sys.executable, "-B", "-E", "-S", "-X", "utf8", "deploy.py", "--offline", *args],
            cwd=self.root, env=env, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
            timeout=45)
        self.assertEqual(proc.returncode, 2 if error else 0, proc.stderr or proc.stdout)
        report = json.loads(proc.stdout)
        self.assertIs(report["ok"], not error, report)
        return report

    def prepare(self, *args):
        report = self.cli("--prepare-only", *args)
        self.assertEqual(report["state"], "prepared")
        self.assertIsNone(report["url"])
        self.assertFalse((self.root / ".venv").exists())
        self.assertTrue(report["package"]["passed"])
        return report

    def assert_choices(self, report, decision, requested, active=()):
        offer = report["enhancement_offer"]
        self.assertEqual(offer["decision"], decision)
        self.assertEqual(offer["needs_confirmation"], decision == "pending")
        self.assertEqual(bool(offer["question"]), decision == "pending")
        self.assertEqual({f["key"]: f["requested"] for f in offer["features"]}, requested)
        self.assertEqual({f["flag"] for f in offer["features"]}, {"--" + k.replace("_", "-") for k in FEATURES})
        if report["state"] == "plan":
            return
        saved = json.loads(self.settings.read_bytes())["enhancements"]
        self.assertEqual(saved["decision"], decision)
        self.assertEqual({k: saved[k] for k in FEATURES}, requested)
        self.assertEqual(report["enhancements"]["requested"], requested)
        self.assertEqual({k for k in FEATURES if report["enhancements"][k]}, set(active))

    def test_read_only_plan_never_initializes_or_accepts_choices(self):
        before = {p.relative_to(self.root) for p in self.root.rglob("*")}
        report = self.cli("plan")
        self.assertEqual(report["state"], "plan")
        self.assert_choices(report, "pending", OFF)
        self.assertIn("hardware", report["enhancement_offer"])
        preview = self.cli("plan", *SERVICE)
        self.assert_choices(preview, "pending", OFF)
        self.assertEqual(preview["enhancement_offer"]["recommended_backend"], "service")
        self.cli("plan", "--enhancements", "auto", error=True)
        self.cli("plan", "--pdf-cache", "on", error=True)
        self.assertEqual({p.relative_to(self.root) for p in self.root.rglob("*")}, before)

    def test_no_answer_or_backend_alone_does_not_consent(self):
        self.assert_choices(self.prepare(), "pending", OFF)
        self.assert_choices(self.prepare(*SERVICE), "pending", OFF)
        self.assert_choices(self.prepare(), "pending", OFF)
        self.assertFalse((self.root / "入库工作台" / "语义索引.sqlite").exists())

    def test_auto_tracks_available_backends_and_basic_stays_off(self):
        automatic = dict.fromkeys(FEATURES, "auto")
        automatic["pdf_cache"] = "on"
        self.assert_choices(self.prepare("--enhancements", "auto"), "auto", automatic, ["pdf_cache"])
        active = ("hybrid", "four_spaces", "pdf_cache")
        self.assert_choices(self.prepare(*SERVICE), "auto", automatic, active)
        self.assert_choices(self.prepare(), "auto", automatic, active)
        self.assert_choices(self.prepare("--enhancements", "basic"), "basic", OFF)
        self.assert_choices(self.prepare(), "basic", OFF)
        before = self.settings.read_bytes()
        self.cli("--prepare-only", "--enhancements", "auto", "--hybrid", "off", error=True)
        self.assertEqual(self.settings.read_bytes(), before)

    def legacy_fixture(self):
        cfg = dict(version="1.0.1", id="e" * 32, autoArchive=False, autoDraft=False, interval=17,
                   maintenance=True, maintenanceHours=37,
                   automation=dict(primary=dict(name="test-primary", port=65530),
                                   review=dict(name="test-review", port=65531), after=23))
        self.settings.write_text(json.dumps(cfg), encoding="utf-8")
        return cfg

    def test_legacy_intake_authorization_does_not_cover_associations(self):
        legacy = self.legacy_fixture()
        before = self.settings.read_bytes()
        self.assert_choices(self.cli("plan"), "pending", OFF)
        self.assertEqual(self.settings.read_bytes(), before)
        report = self.prepare()
        self.assert_choices(report, "pending", OFF)
        upgraded = json.loads(self.settings.read_bytes())
        self.assertEqual(upgraded["version"], report["version"])
        self.assertNotEqual(upgraded["version"], legacy["version"])
        for k in legacy.keys() - {"version"}:
            self.assertEqual(upgraded[k], legacy[k], k)
        self.assertTrue(report["automation"]["enabled"])
        self.assertFalse(report["automation"]["running"])
        self.assert_choices(self.prepare(*SERVICE), "pending", OFF)
        self.assert_choices(self.prepare("--four-spaces", "on"), "custom",
                            dict(OFF, four_spaces="on"), ["four_spaces"])

    def test_individual_choices_and_dependencies_persist_across_processes(self):
        self.legacy_fixture()
        req = dict(OFF, hybrid="on")
        self.assert_choices(self.prepare(*SERVICE, "--hybrid", "on"), "custom", req, ["hybrid"])
        req.update(hybrid="off", pdf_cache="on")
        self.assert_choices(self.prepare("--hybrid", "off", "--pdf-cache", "on"), "custom", req, ["pdf_cache"])
        req.update(pdf_cache="off", four_spaces="on")
        self.assert_choices(self.prepare("--pdf-cache", "off", "--four-spaces", "on"), "custom", req, ["four_spaces"])
        req.update(review_links="on")
        both = ("four_spaces", "review_links")
        self.assert_choices(self.prepare("--review-links", "on"), "custom", req, both)
        self.assert_choices(self.prepare(), "custom", req, both)
        req.update(review_links="off")
        self.assert_choices(self.prepare("--review-links", "off"), "custom", req, ["four_spaces"])
        self.assert_choices(self.prepare(), "custom", req, ["four_spaces"])


if __name__ == "__main__":
    unittest.main()
