"""Optional DeepSeek Harness entry point. Preview by default, no persistent DSH configuration."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

CODE = Path(__file__).resolve().parents[2]
# A packaged app/ owns the manifest and adapters. Its workspace owns the entry point and instructions.
ROOT = (CODE.parent if CODE.name == "app" and not (CODE / "AGENTS.md").exists()
        and not (CODE / "deploy.py").exists() else CODE)
HEADLESS = ["headless", "--permission-mode", "workspace-write", "-"]


def missing_files():
    required = (ROOT / "AGENTS.md", ROOT / "deploy.py", CODE / "manifest.json")
    return [p.relative_to(ROOT).as_posix() for p in required if not p.is_file() or p.resolve() != p]


def discover(explicit=None):
    """Use an operator selection, the executable search path, or a desktop installation."""
    if explicit:
        choices = [Path(explicit).expanduser().absolute()]
    else:
        choices = []
        found = shutil.which("dsh")
        if found:
            choices.append(Path(found).absolute())
        if os.name == "nt":
            local = os.environ.get("LOCALAPPDATA")
            bases = [Path(local) / "Programs"] if local else []
            bases.append(Path.home() / "AppData" / "Local" / "Programs")
            bases += [Path(os.environ[k]) for k in ("ProgramFiles", "ProgramFiles(x86)") if os.environ.get(k)]
            choices += [base / "DeepSeek Harness" / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd" for base in bases]
        elif sys.platform == "darwin":
            choices.append(Path("/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"))
    for p in choices:
        if p.name.casefold() not in ("dsh", "dsh.exe", "dsh.cmd", "dsh.bat"):
            continue
        if p.suffix.casefold() in (".cmd", ".bat") and any(c in str(p) for c in '%!^&|<>"\n\r'):
            continue
        if p.is_file() and os.access(p, os.X_OK) and not p.resolve().is_relative_to(ROOT):
            return p
    return None


def task(offline):
    command = "python -B deploy.py" + (" --offline" if offline else "")
    return (
        "请在当前工作区完成一次本地知识库部署。只阅读根目录 AGENTS.md 的部署段落，"
        "不要读取用户资料、对话、凭证或配置文件。不要更改设置、安装插件、配置模型或执行其他知识库任务。"
        f"只在当前根目录执行 {command}，然后执行 python -B deploy.py status。"
        "不要自行增加参数或换到其他工作区。如果命令被拒绝或失败，请停止并说明原因。"
        "请根据运行结果简要报告是否启动成功、服务地址、自动收件状态和可选依赖缺口。"
        "若 enhancement_offer.needs_confirmation 为 true，依据 features 说明混合检索、四空间关联、"
        "模型联想与复核、PDF 坐标缓存的推荐与限制，向用户转述 question。"
        "模型联想需要四空间和获授权的聊天模型，会发送已发布原文片段，含旧资料。"
        "未答复时新库保持基础版，已有库保留设置。固定任务到此结束，不替用户选择或追加配置命令。"
    )


def _status():
    result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(ROOT / "deploy.py"), "status"],
                            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, shell=False, timeout=80)
    data = json.loads(result.stdout.decode("utf-8-sig"))
    if not isinstance(data, dict) or result.returncode or not data.get("ok"):
        raise ValueError("部署检查未通过，请在包内直接运行 python -B deploy.py status 查看原因。")
    return data


def with_offer(report):
    """Surface the verified local offer even when headless output is suppressed or a service is reused."""
    offer = report["deployment"].get("enhancement_offer")
    if report["ok"] and isinstance(offer, dict):
        report["enhancement_offer"] = offer
        if offer.get("needs_confirmation") is True:
            report["notice"] = offer.get("question") or "要按推荐自动选配、逐项选择，还是保持基础版？"
    return report


def launch(*, run=False, dsh=None, offline=False):
    cli = discover(dsh)
    prompt = task(offline)
    missing = missing_files()
    direct = "python -B deploy.py" + (" --offline" if offline else "")
    if not run:
        return dict(ok=True, dry_run=True, ready=bool(cli and not missing), workspace=str(ROOT),
                    dsh=str(cli) if cli else None, args=HEADLESS, missing=missing, task=prompt, direct=direct,
                    notice="仅预览，未启动 DSH。显式执行会使用 DSH 自身的模型与权限设置。离线参数只约束部署脚本。")
    if missing:
        raise ValueError("需要完整的已解压程序目录，缺少 " + "、".join(missing))
    if not cli:
        raise ValueError("未找到 DeepSeek Harness 命令，可用 --dsh 指定本机 dsh 路径，或直接运行 " + direct)
    before = _status()
    if before.get("state") == "running":
        live = before.get("health") or {}
        if not (before.get("instance") and live.get("instance") == before["instance"]
                and live.get("ready") and live.get("watching")):
            raise ValueError("已有实例未通过健康核验，请检查服务地址、实例编号和监听状态。")
        return with_offer(dict(ok=True, dry_run=False, invoked=False, reused=True, deployment=before))
    # The task travels as UTF-8 bytes over stdin. No user text, file name, credential or profile is added to the command.
    env = dict(os.environ)
    env.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    result = subprocess.run([str(cli), *HEADLESS], input=prompt.encode("utf8"), cwd=ROOT, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False)
    after = _status()
    live = after.get("health") or {}
    verified = (after.get("state") == "running" and after.get("instance") and
                live.get("instance") == after["instance"] and live.get("ready") and live.get("watching"))
    report = dict(ok=bool(not result.returncode and verified), dry_run=False, invoked=True,
                  dsh_exit=result.returncode, deployment=after)
    if not report["ok"]:
        report["notice"] = "DSH 未完成或未核实部署。请检查可用模型与工作区权限，也可直接运行 " + direct
    return with_offer(report)


def main():
    parser = argparse.ArgumentParser(description="DeepSeek Harness 单次部署。无参数只预览任务。")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只显示计划，不调用 DSH")
    mode.add_argument("--run", action="store_true", help="显式允许 DSH 执行固定的部署任务")
    parser.add_argument("--dsh", help="本机已安装的 dsh 可执行文件或 dsh.cmd 完整路径")
    parser.add_argument("--offline", action="store_true", help="让 deploy.py 禁止下载和安装依赖，DSH 自身仍可能联网")
    args = parser.parse_args()
    try:
        report = launch(run=args.run, dsh=args.dsh, offline=args.offline)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        report = dict(ok=False, error=str(exc)[:450])
    print(json.dumps(report, ensure_ascii=False, separators=(",", ":")), flush=True)
    return 0 if report["ok"] else 2


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf8")
    raise SystemExit(main())
