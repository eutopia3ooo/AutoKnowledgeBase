"""Optional BGE-M3 / loopback embeddings. Planning never imports torch or downloads models."""
from __future__ import annotations

import hashlib
import http.client
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent
_TOKENS = 1024
_GPU_MIB = 3072
_MIB = 1 << 20


class BackendUnavailable(RuntimeError):
    """Recoverable. The caller can use lexical search without guessing vectors."""


def _cpu_count():
    count = (getattr(os, "process_cpu_count", os.cpu_count)() or 1)
    if hasattr(os, "sched_getaffinity"):
        try:
            count = min(count, len(os.sched_getaffinity(0)))
        except OSError:
            pass
    if sys.platform.startswith("linux"):
        try:
            quota, period = Path("/sys/fs/cgroup/cpu.max").read_text().split()
            count = min(count, max(1, int(quota) // int(period)))
        except (OSError, ValueError, ZeroDivisionError):
            pass
    return count


def _available_mib():
    try:
        if sys.platform == "win32":
            import ctypes
            class Memory(ctypes.Structure):
                _fields_ = [("size", ctypes.c_uint32), ("load", ctypes.c_uint32),
                            ("total", ctypes.c_uint64), ("free", ctypes.c_uint64),
                            ("remaining", ctypes.c_uint64 * 5)]
            info = Memory(size=ctypes.sizeof(Memory))
            return info.free // _MIB if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info)) else 0
        if sys.platform.startswith("linux"):
            free = int(next(x.split()[1] for x in Path("/proc/meminfo").read_text().splitlines()
                            if x.startswith("MemAvailable:"))) // 1024
            try:
                group = Path("/sys/fs/cgroup")
                left = int((group / "memory.max").read_text()) - int((group / "memory.current").read_text())
                free = min(free, max(0, left // _MIB))
            except (OSError, ValueError):
                pass
            return free
        import psutil
        return int(psutil.virtual_memory().available // _MIB)
    except (OSError, ValueError, ImportError, StopIteration, AttributeError):
        return 0


@lru_cache(maxsize=2)
def _gpu_mib(visible, time_bucket):
    # Only consider the first CUDA-visible card. Recheck via torch before allocating.
    if not re.fullmatch(r"[0-9]+|GPU-[A-Fa-f0-9-]+", visible):
        return 0
    if sys.platform == "win32":
        exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "nvidia-smi.exe"
    else:
        found = shutil.which("nvidia-smi")
        if not found:
            return 0
        exe = Path(found)
    if not exe.is_absolute() or not exe.is_file():
        return 0
    try:
        result = subprocess.run(
            [str(exe), "-i", visible, "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            capture_output=True, check=True, timeout=2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return max(0, int(result.stdout.strip()))
    except (subprocess.SubprocessError, OSError, ValueError):
        return 0


def _hardware(gpu):
    visible = os.environ.get("CUDA_VISIBLE_DEVICES", "0").split(",")[0].strip()
    free = _gpu_mib(visible, int(time.monotonic() // 20)) if gpu else 0
    return dict(cpus=_cpu_count(), available_mib=_available_mib(), gpu_free_mib=free)


def _device(hw, mode, can_cuda=True):
    cpus, ram = hw["cpus"], hw["available_mib"]
    if mode != "cpu" and can_cuda and hw["gpu_free_mib"] >= _GPU_MIB and cpus >= 2 and ram >= 4096:
        return "cuda"
    if mode != "cuda" and ram >= 5120 and cpus >= 4:
        return "cpu"
    return "off"


def _folder(path):
    raw = os.fspath(path or os.environ.get("KB4_BGE") or ROOT / ".models" / "bge-m3")
    if raw.startswith(("//", "\\\\")) or "://" in raw:
        raise ValueError("仅支持本机模型目录。")
    return (ROOT / Path(raw).expanduser()).resolve()


def _files(folder):
    weights = "model.safetensors" if (folder / "model.safetensors").is_file() else "pytorch_model.bin"
    files = [folder / name for name in ("config.json", "tokenizer.json", weights)]
    if not all(p.is_file() and p.stat().st_size > 0 for p in files):
        raise ValueError("未找到完整的本地 BGE-M3 权重和分词器。")
    if (folder / "adapter_config.json").exists():
        raise ValueError("需要独立的 BGE-M3 模型目录。")
    return files


def _config(folder):
    path = folder / "config.json"
    if path.stat().st_size > 1_000_000:
        raise ValueError("模型配置过大。")
    cfg = json.loads(path.read_bytes())
    expected = {"model_type": "xlm-roberta", "hidden_size": 1024, "num_hidden_layers": 24,
                "num_attention_heads": 16, "intermediate_size": 4096, "vocab_size": 250002}
    if (not isinstance(cfg, dict) or any(cfg.get(k) != v for k, v in expected.items())
            or "auto_map" in cfg or "quantization_config" in cfg):
        raise ValueError("本地目录不符合 BGE-M3 标准模型配置。")
    return cfg


@lru_cache(maxsize=8)
def _identity(folder, stamps):
    # Cache invalidation key, not an authenticity check. Do not read 2 GiB on each deployment.
    _config(folder)
    h = hashlib.sha256(f"bge-m3:cls:l2:{_TOKENS}:v1".encode())
    for name, size, stamp in stamps:
        h.update(f"{name}:{size}:{stamp}".encode())
        with (folder / name).open("rb") as stream:
            for pos in sorted({0, max(0, size // 2 - 32768), max(0, size - 65536)}):
                stream.seek(pos)
                h.update(stream.read(65536))
    return h.hexdigest()


def _fingerprint(folder):
    return _identity(folder, tuple((p.name, st.st_size, st.st_mtime_ns)
                                    for p in _files(folder) for st in [p.stat()]))


def _dependencies(folder):
    from importlib.metadata import PackageNotFoundError, version
    needed = ["torch", "transformers", "tokenizers"]
    if (folder / "model.safetensors").is_file():
        needed.append("safetensors")
    missing = [name for name in needed if importlib.util.find_spec(name) is None]
    if missing:
        return False, "缺少可选依赖 " + ", ".join(missing)
    try:
        installed = version("torch")
        if tuple(map(int, installed.split(".")[:2])) < (2, 6):
            return False, "本机编码需要 torch 2.6 或更高版本。"
        if tuple(map(int, version("transformers").split(".")[:2])) < (4, 50):
            return False, "本机编码需要 transformers 4.50 或更高版本。"
    except (ValueError, PackageNotFoundError):
        return False, "无法核对本机 torch 版本。"
    return "+cpu" not in installed, ""


def plan(mode="auto", *, model_path=None, model=None, port=None):
    """Return a JSON-safe deployment decision. No network probes or downloads."""
    if mode not in ("off", "auto", "cpu", "cuda", "service"):
        raise ValueError("嵌入模式应为 auto、off、cpu、cuda 或 service。")
    result = dict(enabled=False, backend="off", recommended="off", mode=mode, model="", model_path="", port=None,
                  batch_size=0, fingerprint="", four_spaces=False, hardware={}, reason="已关闭向量模块。")
    if mode == "off":
        return result
    if mode == "service" or model is not None or port is not None:
        if (mode not in ("auto", "service") or not isinstance(model, str) or not model.strip()
                or len(model) > 256 or type(port) is not int or not 1 <= port <= 65535):
            raise ValueError("本机嵌入服务需要配对的模型名和端口。")
        model = model.strip()
        signature = hashlib.sha256(f"local:embeddings:v1:{port}:{model}".encode()).hexdigest()
        return dict(result, enabled=True, backend="service", recommended="service", model=model, port=port, batch_size=8,
                    fingerprint=signature, four_spaces=True, reason="采用指定的本机嵌入服务。")
    hw = _hardware(mode != "cpu")
    result.update(hardware=hw, recommended=_device(hw, mode))
    try:
        folder = _folder(model_path)
        result["model_path"] = str(folder)
        fingerprint = _fingerprint(folder)
        can_cuda, error = _dependencies(folder)
        if error:
            return dict(result, reason=error)
    except (ValueError, OSError, RuntimeError) as exc:
        return dict(result, reason=str(exc) if type(exc) is ValueError else "本地 BGE-M3 配置不可用。")
    device = _device(hw, mode, can_cuda)
    if device == "off":
        return dict(result, reason="未达到本机编码的可用内存、处理器或显存要求，使用词法检索。")
    four = device == "cuda" or (hw["cpus"] >= 8 and hw["available_mib"] >= 8192)
    return dict(result, enabled=True, backend=device, model="BAAI/bge-m3",
                batch_size=4 if device == "cuda" else 2, fingerprint=fingerprint,
                four_spaces=four, reason=f"本地 BGE-M3 使用 {device.upper()} 编码。")


def _unit(v):
    if (type(v) is not list or not 1 <= len(v) <= 32768
            or any(type(x) not in (int, float) or not math.isfinite(x) for x in v)):
        raise BackendUnavailable("嵌入返回了无效数值。")
    size = math.sqrt(sum(x * x for x in v))
    if not math.isfinite(size) or size < 1e-12:
        raise BackendUnavailable("嵌入向量为空或无法归一化。")
    return [x / size for x in v]


def _service(p, texts, wait):
    """Single queries use a string for compatibility with older local gateways."""
    conn = http.client.HTTPConnection("127.0.0.1", p["port"], timeout=30 if wait else .65)
    try:
        payload = {"model": p["model"], "input": texts if len(texts) > 1 else texts[0]}
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        conn.request("POST", "/v1/embeddings", data, {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status in (400, 413, 422) and len(texts) > 1 and wait:
            conn.close()
            return [_service(p, [t], wait)[0] for t in texts]
        if response.status != 200:
            raise BackendUnavailable(f"本机嵌入服务返回 HTTP {response.status}。")
        rows = json.loads(response.read(8 * _MIB))["data"]
        if not isinstance(rows, list) or len(rows) != len(texts):
            raise BackendUnavailable("本机嵌入服务结果数不一致。")
        if any("index" in item for item in rows):
            if any(type(item.get("index")) is not int for item in rows):
                raise BackendUnavailable("本机嵌入服务返回的序号无效。")
            rows.sort(key=lambda item: item["index"])
            if [item["index"] for item in rows] != list(range(len(texts))):
                raise BackendUnavailable("本机嵌入服务返回的序号不完整。")
        return [_unit(row["embedding"]) for row in rows]
    finally:
        conn.close()


def _load(p):
    folder = Path(p["model_path"])
    if _fingerprint(folder) != p["fingerprint"]:
        raise BackendUnavailable("本机模型发生变化，请重新部署并重建向量索引。")
    import torch
    import transformers
    from transformers import XLMRobertaConfig, XLMRobertaModel
    from tokenizers import Tokenizer

    device = p["backend"]
    if device == "cuda" and (not torch.cuda.is_available() or torch.cuda.mem_get_info(0)[0] < _GPU_MIB * _MIB):
        if p["mode"] != "auto" or _available_mib() < 5120 or _cpu_count() < 4:
            raise BackendUnavailable("可用显存不足或 CUDA 不可用。")
        device = "cpu"
    if device == "cpu":
        torch.set_num_threads(min(4, torch.get_num_threads()))
    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=_TOKENS)
    tokenizer.enable_padding(pad_id=1, pad_token="<pad>")
    # Instantiate only this known architecture. Never run model-directory Python code.
    config = XLMRobertaConfig.from_dict(_config(folder))
    dtype_key = "dtype" if int(transformers.__version__.split(".")[0]) >= 5 else "torch_dtype"
    model, info = XLMRobertaModel.from_pretrained(
        str(folder), config=config, local_files_only=True, weights_only=True,
        use_safetensors=(folder / "model.safetensors").is_file(), output_loading_info=True,
        **{dtype_key: torch.float16 if device == "cuda" else torch.float32})
    if (any(not name.startswith("pooler.") for name in info.get("missing_keys", ()))
            or info.get("mismatched_keys") or info.get("error_msgs")):
        raise BackendUnavailable("本地 BGE-M3 权重不完整，跳过向量检索。")
    model.to(device).eval()

    def batch(texts):
        items = tokenizer.encode_batch(texts)
        with torch.inference_mode():
            ids = torch.tensor([i.ids for i in items], device=device)
            mask = torch.tensor([i.attention_mask for i in items], device=device)
            cls = model(input_ids=ids, attention_mask=mask).last_hidden_state[:, 0, :]
            return [_unit(v) for v in cls.float().cpu().tolist()]
    return batch


# One process-wide model, never two concurrent loads. Never hold a database lock while calling.
_gate = threading.Lock()
_slot = None
_failure = None


def _key(p):
    return p["backend"], p["fingerprint"], p["model_path"]


def ready(p):
    """For an explicitly configured service no local model warmup is necessary."""
    slot = _slot
    return bool(p["enabled"] and (p["backend"] == "service" or slot and slot[0] == _key(p)))


def _drop():
    """Only called under the encoding lock, after any active batch has finished."""
    import gc
    global _slot
    if not _slot:
        return
    gpu = _slot[0][0] == "cuda"
    _slot = None
    gc.collect()
    torch = sys.modules.get("torch")
    if gpu and torch is not None:
        try:
            if torch.cuda.is_initialized():
                torch.cuda.empty_cache()
        except (AttributeError, RuntimeError):
            pass


def release(previous_plan):
    """Allow a hot disable or switch without blocking on a load or GPU batch."""
    if previous_plan.get("backend") not in ("cpu", "cuda"):
        return
    key = _key(previous_plan)

    def retire():
        global _failure
        with _gate:
            if _slot and _slot[0] == key:
                _drop()
            if _failure and _failure[0] == key:
                _failure = None

    worker = threading.Thread(target=retire, name="akb-embedding-unload", daemon=True)
    worker.start()
    return worker


def _ensure(p):
    global _slot, _failure
    key = _key(p)
    if _slot and _slot[0] == key:
        return _slot[1]
    if _failure and _failure[0] == key and time.monotonic() < _failure[1]:
        raise BackendUnavailable(_failure[2])
    _drop()
    try:
        _slot = (key, _load(p))
        _failure = None
        return _slot[1]
    except Exception as exc:
        message = str(exc) if isinstance(exc, BackendUnavailable) else "本地 BGE-M3 加载失败，请检查依赖和可用内存。"
        _failure = key, time.monotonic() + 60, message
        raise BackendUnavailable(message) from exc


def warmup(p):
    """Schedule local initialization. Return True only if immediately ready."""
    if not p["enabled"] or ready(p):
        return ready(p)
    failure = _failure
    if failure and failure[0] == _key(p) and time.monotonic() < failure[1]:
        return False
    if not _gate.acquire(blocking=False):
        return False

    def run():
        try:
            _ensure(p)
        except BackendUnavailable:
            pass
        finally:
            _gate.release()

    try:
        threading.Thread(target=run, name="akb-embedding-warmup", daemon=True).start()
    except RuntimeError:
        _gate.release()
    return False


def encode(p, texts, *, wait=True):
    """Normalized vectors, preserving input order. For interactive lookup use wait=False."""
    if not p["enabled"]:
        raise BackendUnavailable(p["reason"])
    if isinstance(texts, str):
        texts = [texts]
    texts = list(texts)
    if not texts:
        return []
    if any(not isinstance(t, str) or not t.strip() for t in texts):
        raise ValueError("嵌入输入须为非空文本。")
    size = p["batch_size"]
    output = []
    try:
        for pos in range(0, len(texts), size):
            group = [t[:16384] for t in texts[pos:pos + size]]
            if p["backend"] == "service":
                vectors = _service(p, group, wait)
            else:
                if not wait and not ready(p):
                    warmup(p)
                    raise BackendUnavailable("本机嵌入正在准备，暂用词法检索。")
                if not _gate.acquire(blocking=wait):
                    raise BackendUnavailable("本机嵌入正在处理其他请求，暂用词法检索。")
                try:
                    if not wait and not ready(p):
                        raise BackendUnavailable("本机嵌入配置已切换，暂用词法检索。")
                    vectors = _ensure(p)(group)
                finally:
                    _gate.release()
            if len(vectors) != len(group):
                raise BackendUnavailable("向量数量不匹配。")
            output.extend(vectors)
        if any(len(v) != len(output[0]) for v in output):
            raise BackendUnavailable("同一批次的向量维度不一致。")
        return output
    except BackendUnavailable:
        raise
    except Exception as exc:
        raise BackendUnavailable("嵌入后端暂不可用，请检查模型或本机服务。") from exc
