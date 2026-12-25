"""Fixed workspace deployment task. Default preview and printable handoff require no client."""
from __future__ import annotations

import argparse
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

CODE = Path(__file__).resolve().parents[1]
# A packaged app/ owns the manifest and adapters. Its workspace owns the entry point and instructions.
ROOT = (CODE.parent if CODE.name == "app" and not (CODE / "AGENTS.md").exists()
        and not (CODE / "deploy.py").exists() else CODE)
CLIENTS = ("codex", "claude", "dsh", "gemini", "antigravity", "cursor", "opencode", "generic")
ALIASES = {"claude-code": "claude", "gemini-cli": "gemini"}
# No shell, session resume, model override, blanket approval or automatic tool grant.
OPTIONS = {
    "codex": ("exec", "--skip-git-repo-check", "--ephemeral", "--sandbox", "workspace-write", "-"),
    "claude": ("--print", "--input-format", "text", "--no-session-persistence",
               "--strict-mcp-config", "--permission-mode", "manual", "--tools", "Read,Bash"),
}


def _helper():
    p = CODE / "adapters" / "dsh" / "launch.py"
    if not p.is_file() or p.resolve() != p:
        raise ValueError("请保留完整的 adapters 目录。")
    spec = spec_from_file_location("local_dsh_launcher", p)
    helper = module_from_spec(spec)
    spec.loader.exec_module(helper)
    return helper


def _find(client, cli):
    if client not in OPTIONS:
        return None
    path = cli or shutil.which(client)
    if not path:
        return None
    p = Path(path).expanduser().absolute()
    allowed = {client + suffix for suffix in ("", ".cmd", ".exe", ".bat")}
    if p.name.casefold() not in allowed or not p.is_file() or not os.access(p, os.X_OK):
        return None
    if p.suffix.casefold() in (".bat", ".cmd") and any(c in str(p) for c in '%!^&|<>"\n\r'):
        return None
    if p.resolve().is_relative_to(ROOT):
        return None
    return p


def _healthy(state):
    health = state.get("health") or {}
    return bool(state.get("ok") and state.get("state") == "running" and state.get("instance")
                and health.get("instance") == state["instance"] and health.get("ready") and health.get("watching"))


def launch(client="generic", *, run=False, offline=False, cli=None):
    client = ALIASES.get(client, client)
    if client not in CLIENTS:
        raise ValueError("未识别的客户端，请使用 generic --print。")
    helper = _helper()
    if client == "dsh":
        return dict(helper.launch(run=run, dsh=cli, offline=offline), client=client)
    if cli and client not in OPTIONS:
        raise ValueError("该客户端使用工作区交接，请用 --print 获取任务。")
    path = _find(client, cli)
    task = helper.task(offline)
    direct = "python -B deploy.py" + (" --offline" if offline else "")
    missing = helper.missing_files()
    plan = dict(client=client, workspace=str(ROOT), task=task, direct=direct, missing=missing,
                ready=bool(path and not missing), command=str(path) if path else None,
                args=list(OPTIONS.get(client, ())), invoked=False, dry_run=not run)
    if client not in OPTIONS:
        return dict(plan, ok=not run, mode="handoff",
                    notice="此客户端使用工作区交接。打开完整解压目录，复制 --print 的任务交给 Agent。没有启动客户端。")
    if not run:
        return dict(plan, ok=True, mode="preview",
                    notice="仅预览。显式运行将调用客户端已配置的模型，可能联网及计费。--offline 只约束部署脚本。")
    if missing or not path:
        return dict(plan, ok=False, mode="unavailable",
                    notice="未找到完整程序或客户端。请检查工作区和 --cli 路径，也可复制 --print 的任务。")
    before = helper._status()
    if _healthy(before):
        return helper.with_offer(dict(ok=True, client=client, dry_run=False, invoked=False,
                                      reused=True, deployment=before))
    env = dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    result = subprocess.run([str(path), *OPTIONS[client]], input=task.encode("utf8"), cwd=ROOT, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False)
    after = helper._status()
    report = dict(client=client, ok=result.returncode == 0 and _healthy(after), dry_run=False,
                  invoked=True, client_exit=result.returncode, deployment=after)
    if not report["ok"]:
        report["notice"] = "客户端或服务核验未成功。请检查客户端权限，也可在解压根目录直接运行 " + direct
    return helper.with_offer(report)


def main():
    parser = argparse.ArgumentParser(description="知识库部署任务交接。默认只预览。")
    parser.add_argument("client", nargs="?", default="generic", choices=(*CLIENTS, *ALIASES))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--print", action="store_true", dest="print_only", help="只打印可交给工作区 Agent 的任务")
    mode.add_argument("--dry-run", action="store_true", help="预览参数和部署任务")
    mode.add_argument("--run", action="store_true", help="显式调用已支持的客户端")
    parser.add_argument("--cli", help="已安装的客户端可执行文件完整路径")
    parser.add_argument("--offline", action="store_true", help="部署脚本不下载依赖。Agent 本身可能联网")
    args = parser.parse_args()
    try:
        if args.print_only:
            print(_helper().task(args.offline))
            return 0
        result = launch(args.client, run=args.run, offline=args.offline, cli=args.cli)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        result = dict(ok=False, error=str(exc)[:450])
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")), flush=True)
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf8")
    raise SystemExit(main())
