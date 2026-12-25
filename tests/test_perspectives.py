"""Descriptor tests with isolated synthetic excerpts, no user model, files or network."""
import json
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import perspectives


CN = dict(pid="private-id-1", claim="调节增益的滤波器", quote="滤波器由三级电路组成，通过负反馈控制增益以降低噪声。")
EN = dict(pid="private-id-2", claim="A regulator",
          quote="The device consists of a sensor, a controller and a valve. It works by controlling pressure to reduce noise.")
EXPECTED = {
    CN["pid"]: dict(structure="三级电路", mechanism="负反馈控制增益", function="降低噪声"),
    EN["pid"]: dict(structure="a sensor, a controller and a valve",
                   mechanism="controlling pressure", function="reduce noise"),
}


class PerspectiveTests(unittest.TestCase):
    def setUp(self):
        self.settings = dict(automation=dict(primary=dict(name="demo", port=1000), review=None, after=0))
        self.hub = SimpleNamespace(read_settings=lambda: self.settings)

    def test_exact_clauses_without_a_model(self):
        with patch("perspectives._chat", side_effect=AssertionError):
            values = perspectives.extract(None, [CN, EN])
        self.assertEqual(values, EXPECTED)
        for record in CN, EN:
            for phrase in values[record["pid"]].values():
                self.assertIn(phrase, record["quote"])

    def test_keep_scope_and_leave_unreliable_roles_empty(self):
        samples = [
            ("触发电路由三个元件串联而成。", {"structure": "三个元件串联"}),
            ("激光刺激引起光电响应。", {"mechanism": "激光刺激引起光电响应"}),
            ("Na channels activate during depolarization.", {}),
            ("Acetylcholine triggers ion transport.", {"mechanism": "Acetylcholine triggers ion transport"}),
            ("This is not designed to detect signals.", {}),
            ("该方法并不用于抑制信号。", {}),
            ("这是否可以用于调节电压？", {}),
            ("设备通过测试，效果良好。", {}),
            ("I sent queries by propagating signals through multiple layers.",
             {"mechanism": "propagating signals through multiple layers"}),
            ("没有原理描述。", {}),
            ("", {}),
        ]
        for quote, expected in samples:
            with self.subTest(quote=quote):
                actual = perspectives.extract(None, [dict(CN, quote=quote)])
                self.assertEqual(actual[CN["pid"]], expected)

    def test_model_one_call_per_batch_and_local_evidence_only(self):
        answer = dict(items=[
            dict(key="R2", function=dict(text="抑制噪声", quote="reduce noise"),
                 structure=dict(text="捏造的结构", quote="三级电路")),
            dict(key="R1", mechanism=dict(text="负反馈调节", quote="负反馈控制增益"),
                 function=dict(text="不采纳", quote="伪造"), point="额外字段没有权限"),
        ])
        records = [dict(CN, private="secret"), EN]
        with patch("reflection.providers.local_chat", return_value=json.dumps(answer)) as chat:
            actual = perspectives.extract(self.hub, records, use_model=True)
        self.assertEqual(actual, {CN["pid"]: {"mechanism": "负反馈调节"}, EN["pid"]: {"function": "抑制噪声"}})
        self.assertEqual(chat.call_count, 1)
        name, port, messages = chat.call_args.args
        self.assertEqual((name, port), ("demo", 1000))
        body = json.loads(messages[1]["content"])
        self.assertEqual(body["task"], "perspectives")
        self.assertEqual(body["records"], [
            {"key": "R1", "claim": CN["claim"], "quote": CN["quote"]},
            {"key": "R2", "claim": EN["claim"], "quote": EN["quote"]},
        ])
        self.assertNotIn("secret", str(messages))
        self.assertNotIn("private-id", str(messages))

    def test_no_duplicating_the_point_or_other_spaces(self):
        data = dict(items=[dict(key="R1", mechanism=dict(text="机制：" + CN["claim"], quote="增益"),
                                function=dict(text="消除噪声", quote="降低噪声"),
                                structure=dict(text="结构：消除噪声", quote="降低噪声"))])
        with patch("perspectives._chat", return_value=data):
            results = perspectives.extract(self.hub, [CN], use_model=True)
        self.assertEqual(results[CN["pid"]], {"function": "消除噪声"})

    def test_missing_service_or_broken_reply_falls_back_to_literal_clauses(self):
        for response in [TimeoutError(), {"items": "wrong"},
                         {"items": [dict(key="R2"), dict(key="R2")]},
                         {"items": [dict(key="foreign", mechanism="unknown")]}]:
            with patch("perspectives._chat", side_effect=[response]):
                self.assertEqual(perspectives.extract(self.hub, [CN, EN], use_model=True), EXPECTED)
        for k in ("review_links", "four_spaces", "backend"):
            self.settings["enhancements"] = {k: "off"}
            with patch("perspectives._chat") as chat:
                self.assertEqual(perspectives.extract(self.hub, [CN, EN], use_model=True), EXPECTED)
                chat.assert_not_called()
        self.settings = dict(automation=None)
        with patch("perspectives._chat") as chat:
            self.assertEqual(perspectives.extract(self.hub, [CN, EN], use_model=True), EXPECTED)
            chat.assert_not_called()

    def test_explicit_model_abstention_and_cancellation(self):
        for reply in (dict(defer=True), dict(items=[]), dict(items=[dict(key="R1")])):
            with patch("perspectives._chat", return_value=reply):
                self.assertEqual(perspectives.extract(self.hub, [CN], use_model=True), {CN["pid"]: {}})
        stop = threading.Event()
        def disconnect(*args):
            self.settings["automation"] = None
            return dict(items=[])
        with patch("perspectives._chat", side_effect=disconnect):
            self.assertEqual(perspectives.extract(self.hub, [CN], use_model=True, stop=stop), {})
        stop.set()
        self.assertEqual(perspectives.extract(self.hub, [CN], stop=stop), {})

    def test_batch_bound_and_unique_ids(self):
        with self.assertRaises(ValueError):
            perspectives.extract(self.hub, [CN, CN], use_model=True)
        with self.assertRaises(ValueError):
            perspectives.extract(self.hub, [dict(CN, pid=str(i)) for i in range(9)], use_model=True)
        with patch("perspectives._chat") as chat:
            self.assertEqual(perspectives.extract(self.hub, [], use_model=True), {})
            chat.assert_not_called()


if __name__ == "__main__":
    unittest.main()
