# 用 DeepSeek Harness 部署本地知识库

## 在当前 DSH 工作区接入模型

已获授权且有可用的本机模型或 Agent 网关时，直接让当前 DSH 在完整解压根目录执行以下命令。用实际标识和端口替换占位符。默认以同一模型的新请求复核，另选复核模型时在第一条命令末尾加 `--review-model "REVIEW_MODEL" --review-port REVIEW_PORT`。

~~~sh
python -B deploy.py --model "MODEL" --model-port MODEL_PORT
python -B deploy.py status
~~~

端点须支持 `POST http://127.0.0.1:MODEL_PORT/v1/chat/completions` 的非流式请求，先用无资料握手验证。运行后会发送相应原文，网关转发到云端应符合资料授权。DSH 能聊天或执行 headless 命令，并不保证提供这样的端点。不要从客户端提取凭据。核对 `automation.enabled`、`automation.running` 和 `settings.maintenance`，已有健康实例可直接接入。停用常驻模型用 `python -B deploy.py --disconnect-model`。完整行为见 [AI 自动入库](../../AI自动入库.md)。

## 通过适配器发起基础部署

此入口只提供一项任务，按根目录的 AGENTS.md 启动同目录的知识库。需要本机已有 DeepSeek Harness，且其 headless 命令可以使用你选定的模型和工作区权限。适配器无需安装额外 DSH 插件，不会为你设置账户、模型或权限。

## 先预览

在解压目录执行。也可以从其他目录提供脚本绝对路径。

```powershell
python -B adapters/dsh/launch.py
```

无参数等同于 `--dry-run`。只检查可执行文件和程序目录并显示固定任务，不调用 DSH。返回值中的 `ready` 表示文件已找到，无法据此判断登录状态或模型能否回答。

## 显式调用

```powershell
python -B adapters/dsh/launch.py --run
```

如果系统找不到命令，可用 `--dsh` 指定本机已安装的 dsh.cmd、dsh.exe 或 dsh 完整路径。Windows 桌面版也会按当前用户的应用安装目录查找。

脚本会把工作目录设为解压根目录，先通过 `deploy.py status` 校验程序状态。已有健康服务时直接复用。否则运行 `dsh headless --permission-mode workspace-write -`，通过标准输入传递固定的 UTF-8 任务。任务要求只查看根目录 AGENTS.md 部署段落，执行 `python -B deploy.py` 和 `python -B deploy.py status`，保留原设置，不增加模型参数。适配器带 `--offline` 时只在部署命令上追加同名参数。结束后脚本会独立核对实际健康接口中的实例编号和收件监听状态。请以返回的 `deployment.url` 和 `deployment.health` 为准。

**调用 DSH 可能产生模型费用，可能将任务及工作区上下文交给所配置的服务。** 适配器不读取 DSH 的配置、凭证或对话，不会调低审批策略。工作区权限由 DSH 执行。固定任务文本不能代替权限隔离，建议先在新解压的空库使用。

## 不使用 DSH 或插件

新库只需阅读、上传和自动收件时可以直接用下列前两条命令。`--offline` 跳过环境创建与依赖下载，已有库仍可能使用已配置的模型。最后一条仅在需要停止本目录服务时执行。

```powershell
python -B deploy.py --offline
python -B deploy.py status
python -B deploy.py stop
```

适配器的 `--run --offline` 仅要求部署脚本不下载依赖，DSH 本身仍可能联网。没有可用模型、当前版本缺少 headless、审批被拒或工作区限制启动后台服务时，直接使用上述本地命令。允许安装可选依赖时，可去掉部署脚本的 `--offline`。

## 兼容范围

本机已按 DeepSeek Harness 0.2.2-rc.5 的公开命令帮助和 headless 配置结构检查入口。其他版本可运行 `dsh headless --help` 确认是否支持从标准输入读取任务及 `workspace-write` 权限。适配器不依赖 TUI，也不要求安装任何工作区扩展。
