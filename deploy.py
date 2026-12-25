"""Start, inspect and stop the local workspace from any current directory."""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import sqlite3
import stat
import subprocess
import sys
import threading
import time

sys.dont_write_bytecode = True
ROOT = Path(os.path.abspath(__file__)).parent
PACKAGED = (ROOT / "app" / "manifest.json").is_file() and not (ROOT / "manifest.json").exists()
APP = ROOT / "app" if PACKAGED else ROOT
DATA = ROOT / "data" if PACKAGED else ROOT
RUN = DATA / ".deploy"
STATE = RUN / "state.json"
VENV = APP / ".venv"
LOCAL = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
NONCE = re.compile("[a-f0-9]{32}")
FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def _regular(p, directory=False, optional=False):
    """Never traverse linked state, application or database files."""
    if optional and not os.path.lexists(p):
        return
    info = p.lstat()
    if (p.resolve() != p or stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1)):
        raise ValueError(f"需要独立的本地文件或目录，请检查 {p.name}")


def _verify():
    if sys.version_info < (3, 11):
        raise ValueError("需要含 SQLite FTS5 的 Python 3.11 或更高版本。")
    with closing(sqlite3.connect(":memory:")) as db:
        try:
            db.execute("create virtual table test using fts5(text)")
        except sqlite3.Error as exc:
            raise ValueError("当前 Python 缺少 SQLite FTS5，请换用支持全文索引的解释器。") from exc
    _regular(ROOT, True)
    _regular(APP, True)
    meta = APP / "manifest.json"
    _regular(meta)
    data = json.loads(meta.read_text("utf-8-sig"))
    files = data.get("files")
    prefix = "app/" if PACKAGED else ""
    required = {"deploy.py","AGENTS.md","README.md"} | {prefix+name for name in (
        "requirements.txt","kb.py","runtime.py","local_web.py","kb4/archive.py","ui/index.html",
        "semantic.py","embedding_backend.py","enhancements.py","reflection.py","perspectives.py")}
    if not isinstance(files, dict) or not required.issubset(files):
        raise ValueError("分发清单不完整，请重新解压完整程序。")
    # Validate paths and check shipped modules before importing the application's own manifest checker.
    for name, record in files.items():
        rel = PurePosixPath(name)
        if (not name or "\\" in name or ":" in name or rel.is_absolute() or ".." in rel.parts
                or name != rel.as_posix() or not isinstance(record, dict)):
            raise ValueError("分发清单包含无效路径或记录。")
        path = ROOT.joinpath(*rel.parts)
        _regular(path)
        with path.open("rb") as f:
            if path.stat().st_size != record.get("bytes") or hashlib.file_digest(f, "sha256").hexdigest() != record.get("sha256"):
                raise ValueError("缺失或有改动 " + name)
    sys.path.insert(0, str(APP))
    from kb import manifest
    return manifest()


def _paths():
    _regular(DATA, True, True)
    _regular(VENV, True, True)
    for name in ("输入","预输入","输入/仅主库","预输入/仅主库"):
        _regular(ROOT / name, True, True)
    for name in (".deploy","入库工作台","入库工作台/objects","入库工作台/输入","AI协作记录","tomb","fail"):
        _regular(DATA / name, True, True)
    _regular(DATA / "运行选项.json", optional=True)
    for db in ("work.sqlite", "收件记录.sqlite", "收件互斥.sqlite", "模型处理.sqlite", "维护记录.sqlite", "语义索引.sqlite"):
        for side in ("", "-wal", "-shm", "-journal"):
            _regular(DATA / "入库工作台" / (db + side), optional=True)


def _environment():
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PIP_", "PYTHONPATH", "PYTHONHOME"))}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", PIP_CONFIG_FILE=os.devnull,
               TMP=str(RUN), TEMP=str(RUN), TMPDIR=str(RUN))
    return env


def _python(executable):
    args = [str(executable), "-B", "-X", "utf8"]
    if sys.flags.no_site and Path(sys.executable) == Path(executable):
        args.append("-S")
    return args


def _probe():
    from importlib.metadata import version
    result = dict(python=sys.version.split()[0], fts5=False, pdf=False, mcp=False, versions={})
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("create virtual table test using fts5(body)")
        result["fts5"] = True
    for package, key, lower, upper in (("PyMuPDF","pdf",(1,24,10),3), ("mcp","mcp",(1,12,0),2)):
        try:
            value = version(package)
            result["versions"][package] = value
            match = re.fullmatch(r"(\d+)\.(\d+)(?:\.(\d+))?(?:\.post\d+|\+[\w.-]+)?", value)
            if not match:
                continue
            nums = tuple(int(n or 0) for n in match.groups())
            if nums < lower or nums[0] >= upper:
                continue
            if key == "pdf":
                import pymupdf
                if not hasattr(pymupdf, "open"):
                    continue
            else:
                from mcp.server.fastmcp import FastMCP
            result[key] = True
        except Exception:
            pass
    return result


def _run(cmd, timeout):
    return subprocess.run(cmd, cwd=ROOT, env=_environment(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, creationflags=FLAGS, timeout=timeout, check=True)


def _local_probe():
    _regular(LOCAL.parent, True)
    _regular(LOCAL)
    _regular(VENV / "pyvenv.cfg")
    result = _run(_python(LOCAL) + [str(ROOT / "deploy.py"), "--_probe"], 40)
    info = json.loads(result.stdout)
    if not info["fts5"]:
        raise ValueError("本地虚拟环境缺少 SQLite FTS5。")
    return info


def _install():
    requirement = APP / "requirements.txt"
    if requirement.read_text("utf-8-sig").split() != ["PyMuPDF>=1.24.10,<3", "mcp>=1.12,<2"]:
        raise ValueError("请还原分发包附带的依赖清单。")
    if not VENV.exists():
        _run([sys.executable, "-B", "-I", "-m", "venv", "--copies", str(VENV)], 100)
    _regular(VENV, True)
    _regular(LOCAL.parent, True)
    _regular(LOCAL)
    _regular(VENV / "pyvenv.cfg")
    # Never let pip fall back to another environment if a copied virtual environment is broken.
    check = "import sys,pathlib;sys.exit(0 if sys.prefix!=sys.base_prefix and pathlib.Path(sys.prefix).resolve()==pathlib.Path(sys.argv[1]).resolve() else 1)"
    _run([str(LOCAL), "-B", "-I", "-c", check, str(VENV)], 15)
    _run([str(LOCAL), "-B", "-I", "-m", "pip", "--isolated", "--disable-pip-version-check",
          "--no-input", "--no-cache-dir", "--timeout", "10", "--retries", "1", "install",
          "--only-binary=:all:", "--no-compile", "--no-user", "-r", str(requirement)], 240)


def _choose(offline):
    best = (Path(sys.executable), _probe())
    warnings = []

    def score(info):
        return int(info["pdf"]) * 2 + int(info["mcp"])

    if score(best[1]) < 3 and LOCAL.exists():
        try:
            probe = _local_probe()
            if score(probe) > score(best[1]):
                best = LOCAL, probe
        except (ValueError, OSError, subprocess.SubprocessError):
            warnings.append("包内虚拟环境不可用，请核对其解释器及目录。")
    if score(best[1]) < 3 and not offline:
        try:
            _install()
            probe = _local_probe()
            if score(probe) > score(best[1]):
                best = LOCAL, probe
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            warnings.append("包内依赖安装未完成（" + type(exc).__name__ + "）。请检查网络、虚拟环境及可写空间。")
    if score(best[1]) < 3:
        missing = [name for flag, name in (("pdf", "PDF 解析及裁图"), ("mcp", "MCP")) if not best[1][flag]]
        warnings.append("当前缺少兼容的" + "、".join(missing) + "。基础收件、文本与检索可用。联网后先停止本实例，再运行 python -B deploy.py。")
    return dict(python=str(best[0]), dependencies=best[1], warnings=warnings, degraded=score(best[1]) < 3)


@contextmanager
def _gate(name, timeout=0):
    """OS releases this lock even after a crash. No PID lookup or process termination is used."""
    path = RUN / name
    _regular(path, optional=True)
    with path.open("a+b") as f:
        if f.tell() == 0:
            f.write(b"0")
            f.flush()
        deadline = time.monotonic() + timeout
        while True:
            try:
                f.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    yield False
                    return
                time.sleep(.1)
        yield True


def _busy():
    if not (RUN / "service.lock").exists():
        return False
    with _gate("service.lock") as acquired:
        return not acquired


def _save(value):
    from kb4.archive import save
    _regular(STATE, optional=True)
    save(STATE, value)


def _state():
    _regular(STATE, optional=True)
    if not STATE.exists():
        return None
    row = json.loads(STATE.read_text("utf8"))
    if (not isinstance(row, dict) or row.get("root") != str(ROOT)
            or not NONCE.fullmatch(str(row.get("instance", "")))
            or type(row.get("port")) != int or not 0 <= row["port"] <= 65535):
        raise ValueError("实例记录与当前目录不匹配，请核对是否移动了运行中的目录。")
    return row


def _signal(nonce):
    if not NONCE.fullmatch(nonce):
        raise ValueError("实例编号无效。")
    return RUN / ("stop-" + nonce)


def _get(port, route, maximum):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", route)
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("本机状态接口未就绪。")
        data = response.read(maximum + 1)
        if len(data) > maximum:
            raise ValueError("状态回复过长。")
        return json.loads(data)
    finally:
        conn.close()


def _live(row, package, *, reused):
    if not row or not row["port"] or row["state"] != "running":
        return None
    try:
        health = _get(row["port"], "/api/health", 16384)
        if (not isinstance(health, dict) or health.get("instance") != row["instance"]
                or health.get("version") != package["version"] or health.get("ready") is not True):
            return None
    except (ValueError, OSError, http.client.HTTPException):
        return None
    state = dict(row, package=package, url="http://127.0.0.1:" + str(row["port"]) + "/",
                 state="running", health=health, reused=reused, ok=bool(health.get("watching") and not health.get("scanError")))
    try:
        home = _get(row["port"], "/api/home", 8 * 1024**2)
        state["counts"] = home["counts"]
        state["enhancements"] = home["enhancements"]
        state["settings"] = {key:home[key] for key in ("autoArchive", "autoDraft", "interval")}
        if "maintenance" in home:
            m=home["maintenance"]
            state["settings"].update(maintenance=m["enabled"],maintenanceHours=m["hours"])
            state["automation"]=home["automation"]
            state["maintenance"]={k:m[k] for k in ("ok","lastRun","nextRun","error")}
            state["maintenance"]["pendingLinks"]=m["requests"]["count"]
    except (KeyError, ValueError, OSError, TypeError, http.client.HTTPException):
        state.update(ok=False, error="页面可达，工作台概况暂不可用。")
    if health.get("scanError"):
        state["error"] = "本机页面正常，收件扫描遇到错误，请检查输入目录。"
    return state

def _serve(nonce):
    from local_web import Web
    from runtime import Hub
    with _gate("service.lock", 3) as own:
        if not own:
            raise ValueError("同目录已有一个运行实例。")
        row = _state()
        if not row or row["state"] != "starting" or row["instance"] != nonce:
            raise ValueError("此启动请求已经失效。")
        path = _signal(nonce)
        stop = threading.Event()
        worker = None
        try:
            hub = Hub()
            with Web(hub, row["port"], instance=nonce) as web:
                web.timeout = .2
                row.update(pid=os.getpid(), state="running", port=web.server_port, python=sys.executable)
                worker = threading.Thread(target=hub.watch, args=(stop,), name="local-inbox", daemon=False)
                worker.start()
                _save(row)
                while not stop.is_set():
                    if path.exists():
                        _regular(path)
                        if path.read_text("ascii") == nonce:
                            break
                    web.handle_request()
            stop.set()
            _save(dict(row, state="stopping"))
            worker.join()
            _save(dict(row, state="stopped", port=0))
            path.unlink(missing_ok=True)
        except Exception as exc:
            stop.set()
            if worker and worker.is_alive():
                worker.join()
            _save(dict(row, state="error", error=str(exc)[:500], port=0))
            raise


def _spawn(row):
    command = _python(row["python"]) + [str(ROOT / "deploy.py"), "--_serve", row["instance"]]
    return subprocess.Popen(command, cwd=ROOT, env=_environment(), stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                            creationflags=FLAGS | (subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0),
                            start_new_session=os.name != "nt")


def _stopped(package, row=None):
    data = dict(ok=True, state="stopped", version=package["version"], package=package, root=str(ROOT),
                url=None, health=None, instance=None, python=sys.executable)
    if row and row.get("state") in ("prepared", "stopped"):
        data.update({k: row[k] for k in ("python", "dependencies", "warnings", "degraded") if k in row})
        if row["state"] == "prepared":
            data["state"] = "prepared"
    if "dependencies" not in data:
        data["dependencies"] = _probe()
    return data


def _apply(hub, args):
    from enhancements import validate
    from model_service import attach
    if args.modules:
        values = dict(hub.settings["enhancements"], **args.modules)
        validate(values)
    if args.model or args.disconnect_model:
        attach(hub, args)
    elif args.budget:
        hub.configure(args.budget)
    if args.modules:
        hub.configure(dict(enhancements=values))


def _control(args, package):
    row = _state()
    if _busy():
        live = _live(row, package, reused=True)
        if not live:
            return dict(ok=False, state="stopping" if row and row["state"] == "stopping" else "unverified",
                        error="此目录有活动实例，但健康检查暂未确认。未尝试重复启动或按进程号停止。")
        if args.action != "stop":
            if args.model or args.disconnect_model or args.modules or args.budget:
                from runtime import Hub
                _apply(Hub(),args)
                live=_live(row,package,reused=True)
                if not live or ((args.model or args.disconnect_model) and live.get("automation",{}).get("enabled")!=bool(args.model)):
                    raise ValueError("配置已保存，尚未确认运行实例接入。请看 deploy.py status。")
            if args.port and args.port != row["port"]:
                live["notice"] = "此目录已启动，复用现有地址。如需换端口，请先停止该实例。"
            return live
        path = _signal(row["instance"])
        _regular(path, optional=True)
        if not path.exists():
            with path.open("x", encoding="ascii") as f:
                f.write(row["instance"])
                f.flush()
                os.fsync(f.fileno())
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if not _busy():
                return dict(_stopped(package, row), stopped_instance=row["instance"], state="stopped")
            time.sleep(.1)
        return dict(live, ok=False, state="stopping", url=None, notice="停止信号已发出，正在等待本轮收件安全结束。")
    if args.action != "start":
        return _stopped(package, row)
    selected = _choose(args.offline)
    from runtime import Hub
    hub = Hub()
    _apply(hub,args)
    summary = hub.home()
    row = dict(**selected, root=str(ROOT), instance=secrets.token_hex(16), version=package["version"],
               settings=dict(autoDraft=summary["autoDraft"], autoArchive=summary["autoArchive"], interval=summary["interval"],
                             maintenance=summary["maintenance"]["enabled"],
                             maintenanceHours=summary["maintenance"]["hours"]),
               counts=summary["counts"], enhancements=summary["enhancements"], state="prepared" if args.prepare_only else "starting",
               port=0 if args.prepare_only else args.port)
    _save(row)
    if args.prepare_only:
        return dict(row, ok=True, package=package, url=None, health=None,automation=summary["automation"])
    child = _spawn(row)
    deadline = time.monotonic() + 35
    while time.monotonic() < deadline:
        current = _state()
        if not current or current["instance"] != row["instance"]:
            raise ValueError("实例记录已改变，未能确认本次启动。")
        if current["state"] == "error":
            raise RuntimeError(current.get("error") or "本机服务未能启动。")
        if child.poll() is not None:
            raise RuntimeError("本机服务已退出，请检查可写目录和运行环境。")
        live = _live(current, package, reused=False)
        if live and live["health"].get("watching"):
            return live
        time.sleep(.1)
    raise RuntimeError("实例仍在初始化，稍后请用 python -B deploy.py status 核实。")


def main():
    p = argparse.ArgumentParser(description="校验、初始化并启动本机知识库。")
    p.add_argument("action", nargs="?", choices=("start", "status", "stop","plan"), default="start")
    p.add_argument("--port", type=int, default=0, help="默认由本机选择空闲端口")
    p.add_argument("--offline", action="store_true", help="不创建虚拟环境，不下载或安装依赖")
    p.add_argument("--prepare-only", action="store_true", help="仅初始化，不启动服务")
    p.add_argument("--model-window",type=int,help="单批正文字符预算，4000 至 96000")
    p.add_argument("--model-workers",type=int,choices=(0,1,2),help="0 自动，1 串行，2 双路")
    p.add_argument("--gap-review",choices=("core","balanced","full"),help="留空段复核方式")
    p.add_argument("--perspectives",choices=("auto","local"),help="四空间侧写，可单独选本地规则")
    p.add_argument("--model",help="接入已授权的本机模型，自动分类、提炼、复核和发布新来件")
    p.add_argument("--model-port",type=int,help="本机聊天接口端口")
    p.add_argument("--review-model",help="可选的复核模型，默认使用同一模型的新上下文")
    p.add_argument("--review-port",type=int,help="复核模型的本机端口")
    p.add_argument("--disconnect-model",action="store_true",help="停用常驻模型，恢复原先的收件设置")
    p.add_argument("--_serve", help=argparse.SUPPRESS)
    p.add_argument("--_probe", action="store_true", help=argparse.SUPPRESS)
    # Do not import any project helper before the distribution has been checked.
    for flag in ("hybrid","four-spaces","review-links"):
        p.add_argument("--"+flag,choices=("auto","on","off"))
    p.add_argument("--enhancements",choices=("auto","basic"),help="仅在用户确认后自动选配或保持基础版")
    p.add_argument("--pdf-cache", choices=("on","off"))
    p.add_argument("--embedding-backend", choices=("auto","cpu","cuda","service","off"),dest="backend")
    p.add_argument("--bge-path",type=Path,dest="model_path")
    p.add_argument("--embedding-model")
    p.add_argument("--embedding-port",type=int)
    args = p.parse_args()
    args.budget={k:v for k,v in dict(modelWindow=args.model_window,modelWorkers=args.model_workers,
                                        gapReview=args.gap_review,perspectives=args.perspectives).items() if v is not None}
    if args.budget and (args.action!="start" or args.disconnect_model):
        raise ValueError("用量设置只用于启动或更新实例。")
    if args.model_window is not None and not 4000<=args.model_window<=96000:
        raise ValueError("模型窗口需在 4000 至 96000 字符之间。")
    supplied=any(x is not None for x in (args.model,args.model_port,args.review_model,args.review_port))
    if (supplied or args.disconnect_model) and args.action!="start":
        raise ValueError("模型设置只用于启动和更新运行实例。")
    if supplied and (not args.model or args.model_port is None or args.disconnect_model
            or ((args.review_model is None)!=(args.review_port is None)) or args.review_model==""):
        raise ValueError("请成对提供 --model 和 --model-port，可再指定 --review-model 与 --review-port。停用请单用 --disconnect-model。")
    if not 0 <= args.port <= 65535:
        raise ValueError("端口应在 0 至 65535 之间。")
    if args.action != "start" and (args.prepare_only or args.port):
        raise ValueError("指定端口和仅初始化只用于启动命令。")
    package = _verify()
    from enhancements import controls
    args.modules=controls(args)
    if args.modules and args.action not in ("start","plan"):
        raise ValueError("可选模块配置只用于启动或更新实例。")
    if args._probe:
        return _probe()
    _paths()
    from enhancements import preview
    if args.action=="plan":
        if "decision" in args.modules:
            raise ValueError("plan 只预览硬件和后端，不确认或更改选项。")
        return dict(ok=True,state="plan",version=package["version"],enhancement_offer=preview(args.modules))
    if args._serve:
        return _serve(args._serve)
    if args.action != "start" and not RUN.exists():
        return dict(_stopped(package),enhancement_offer=preview({}))
    DATA.mkdir(mode=0o700, exist_ok=True)
    RUN.mkdir(mode=0o700, exist_ok=True)
    _regular(RUN, True)
    with _gate("control.lock", 60) as acquired:
        if not acquired:
            raise RuntimeError("另一次部署仍在处理，请稍后查看状态。")
        report=_control(args, package)
        if args.model:
            from kbplus.providers import usage_snapshot
            report['probeUsage']=usage_snapshot().get('probe',{})
        if args.action!="stop" and report.get("ok"):
            report["enhancement_offer"]=preview({})
        return report


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf8")
    try:
        report = main()
    except Exception as exc:
        report = dict(ok=False, state="error", error=str(exc)[:700], type=type(exc).__name__)
    if report is not None:
        print(json.dumps(report, ensure_ascii=False, separators=(",", ":")), flush=True)
        if report.get("ok") is False:
            sys.exit(2)
