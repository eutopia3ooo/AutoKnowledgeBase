"""No external network, model files or optional ML dependencies required."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import embedding_backend as be


def hardware(cores=12, ram=10000, gpu=4096):
    return {"cpus": cores, "available_mib": ram, "gpu_free_mib": gpu}


class EmbeddingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        meta = {"model_type": "xlm-roberta", "hidden_size": 1024, "num_hidden_layers": 24,
                "num_attention_heads": 16, "intermediate_size": 4096, "vocab_size": 250002}
        (self.folder / "config.json").write_text(json.dumps(meta), encoding="utf-8")
        (self.folder / "pytorch_model.bin").write_bytes(b"fixture")
        (self.folder / "tokenizer.json").write_bytes(b"{}")
        self.hw = self.enterContext(patch.object(be, "_hardware", return_value=hardware()))
        self.deps = self.enterContext(patch.object(be, "_dependencies", return_value=(True, "")))
        self.enterContext(patch.object(be, "_slot", None))
        self.enterContext(patch.object(be, "_failure", None))
        self.enterContext(patch.object(be, "_gate", threading.Lock()))

    def config(self, mode="auto"):
        return be.plan(mode, model_path=self.folder)

    def test_no_probe_when_disabled_or_loopback(self):
        disabled = self.config("off")
        self.assertFalse(disabled["enabled"])
        with self.assertRaises(be.BackendUnavailable):
            be.encode(disabled, ["query"])
        explicit = be.plan("auto", model="example", port=8001)
        self.assertEqual(explicit["backend"], "service")
        self.assertTrue(explicit["four_spaces"])
        self.hw.assert_not_called()
        self.deps.assert_not_called()
        for port in (False, 0, 65536, None, "8080"):
            with self.assertRaises(ValueError):
                be.plan("service", model="example", port=port)

    def test_auto_unavailable_keeps_recommendation(self):
        missing = be.plan(model_path=self.folder / "absent")
        self.assertFalse(missing["enabled"])
        self.assertEqual(missing["recommended"], "cuda")
        self.assertEqual(missing["hardware"], hardware())
        self.deps.assert_not_called()
        self.hw.return_value = hardware(gpu=800)
        self.deps.return_value = (False, "缺少依赖")
        incomplete = self.config()
        self.assertFalse(incomplete["enabled"])
        self.assertEqual(incomplete["recommended"], "cpu")
        self.assertEqual(incomplete["reason"], "缺少依赖")

    def test_hardware_matrix_and_stable_index_key(self):
        fingerprint = self.config()["fingerprint"]
        for hw, mode, device, four in (
            (hardware(cores=2, ram=4096, gpu=3072), "auto", "cuda", True),
            (hardware(gpu=3071), "auto", "cpu", True),
            (hardware(cores=4, ram=5120, gpu=0), "auto", "cpu", False),
            (hardware(cores=2, ram=16384, gpu=0), "auto", "off", False),
            (hardware(ram=2048), "auto", "off", False),
            (hardware(), "cpu", "cpu", True),
            (hardware(gpu=0), "cuda", "off", False),
        ):
            with self.subTest(hardware=hw, mode=mode):
                self.hw.return_value = hw
                p = json.loads(json.dumps(self.config(mode)))
                self.assertEqual((p["backend"], p["four_spaces"]), (device, four))
                if p["enabled"]:
                    self.assertEqual(p["fingerprint"], fingerprint)
        self.hw.return_value = hardware()
        self.deps.return_value = (False, "")
        self.assertEqual(self.config()["backend"], "cpu")
        (self.folder / "pytorch_model.bin").write_bytes(b"new weights")
        self.assertNotEqual(self.config()["fingerprint"], fingerprint)

    def test_local_config_only(self):
        for location in ("https://example.invalid/x", "//server/share"):
            self.assertFalse(be.plan(model_path=location)["enabled"])
        path = self.folder / "config.json"
        meta = json.loads(path.read_bytes())
        meta["auto_map"] = {"AutoModel": "thirdparty.Model"}
        path.write_text(json.dumps(meta), encoding="utf-8")
        self.assertFalse(self.config()["enabled"])

    def test_loopback_shape_normalization_and_order(self):
        p = be.plan("service", model="my-model", port=8080)
        with patch.object(be.http.client, "HTTPConnection") as connect:
            client = connect.return_value
            response = client.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"data":[{"index":1,"embedding":[0,2]},{"index":0,"embedding":[3,4]}]}'
            self.assertEqual(be.encode(p, ["a", "b"]), [[.6, .8], [0., 1.]])
            self.assertEqual(connect.call_args.args, ("127.0.0.1", 8080))
            method, route, data = client.request.call_args.args[:3]
            self.assertEqual((method, route), ("POST", "/v1/embeddings"))
            self.assertEqual(json.loads(data), {"model": "my-model", "input": ["a", "b"]})
            response.read.return_value = b'{"data":[{"index":0,"embedding":[1]},{"index":0,"embedding":[2]}]}'
            with self.assertRaises(be.BackendUnavailable):
                be.encode(p, ["a", "b"])
            for vectors in ([[1, 0]], [[0, 0], [1, 1]], [[1], [1, 0]], [[True], [1]],
                            [[float("inf")], [1]], [[float("nan")], [1]]):
                response.read.return_value = json.dumps({"data": [{"embedding": v} for v in vectors]}).encode()
                with self.assertRaises(be.BackendUnavailable):
                    be.encode(p, ["a", "b"])
            response.status = 302
            with self.assertRaises(be.BackendUnavailable):
                be.encode(p, "a", wait=False)

    def test_legacy_service_with_scalar_input_only(self):
        p = be.plan("service", model="legacy", port=8080)
        with patch.object(be.http.client, "HTTPConnection") as connect:
            client = connect.return_value
            def make_response(status, body=b""):
                from unittest.mock import Mock
                res = Mock(status=status)
                res.read.return_value = body
                return res
            client.getresponse.side_effect = [
                make_response(422),
                make_response(200, b'{"data":[{"embedding":[0,1]}]}'),
                make_response(200, b'{"data":[{"embedding":[1,0]}]}'),
            ]
            self.assertEqual(be.encode(p, ["a", "b"]), [[0., 1.], [1., 0.]])
            self.assertEqual([json.loads(call.args[2])["input"] for call in client.request.call_args_list],
                             [["a", "b"], "a", "b"])

    def test_cold_query_and_busy_query_fall_back_then_share_one_model(self):
        p = self.config()
        started = threading.Event()
        release = threading.Event()

        def load(_):
            started.set()
            release.wait(timeout=3)
            return lambda group: [[1., 0.] for _ in group]

        with patch.object(be, "_load", side_effect=load) as loader:
            try:
                with self.assertRaises(be.BackendUnavailable):
                    be.encode(p, ["a"], wait=False)
                self.assertTrue(started.wait(timeout=2))
                self.assertFalse(be.ready(p))
                with self.assertRaises(be.BackendUnavailable):
                    be.encode(p, ["b"], wait=False)
            finally:
                release.set()
            self.assertEqual(len(be.encode(p, ["a"] * 7)), 7)
            self.assertTrue(be.ready(p))
            self.assertEqual(be.encode(p, "b", wait=False), [[1., 0.]])
            with be._gate, self.assertRaises(be.BackendUnavailable):
                be.encode(p, "c", wait=False)
            loader.assert_called_once()

    def test_failure_does_not_repeat_cold_load_for_each_search(self):
        p = self.config()
        with patch.object(be, "_load", side_effect=RuntimeError("private-path")) as load:
            for _ in range(3):
                with self.assertRaises(be.BackendUnavailable) as raised:
                    be.encode(p, ["query"])
                self.assertNotIn("private-path", str(raised.exception))
                self.assertFalse(be.warmup(p))
            load.assert_called_once()

    def test_disable_while_encoding_finishes_current_batch_then_unloads(self):
        p = self.config()
        started = threading.Event()
        finish = threading.Event()
        result = []

        def batch(group):
            started.set()
            finish.wait(timeout=5)
            return [[1., 0.] for _ in group]

        with patch.object(be, "_load", return_value=batch):
            query = threading.Thread(target=lambda: result.extend(be.encode(p, "a")))
            query.start()
            try:
                self.assertTrue(started.wait(timeout=3))
                waiter = be.release(p)
                self.assertTrue(waiter.is_alive())
                self.assertTrue(be.ready(p))
            finally:
                finish.set()
                query.join(timeout=3)
            waiter.join(timeout=3)
            self.assertFalse(waiter.is_alive())
            self.assertEqual(result, [[1., 0.]])
            self.assertFalse(be.ready(p))


if __name__ == "__main__":
    unittest.main()
