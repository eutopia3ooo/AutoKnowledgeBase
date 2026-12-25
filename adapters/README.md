# 把部署交给已在使用的 Agent

普通部署适用于当前 Agent。若收到适配器生成的固定任务，直接按下方固定任务说明执行，不加任何命令。

## 先确认可选功能

普通部署先运行 `python -B deploy.py plan`，只查看本机条件、推荐项和授权状态，不创建实例。计划、部署和 `status` 都会返回 `enhancement_offer`。若 `needs_confirmation` 为真，依据 `features` 说明推荐项、资源占用和资料范围，再把 `question` 问给用户。尚未答复时，新库可先执行 `python -B deploy.py` 启动基础服务，不保存用户决定。已有库沿用原设置。已做过选择时不再询问，除非用户要求更改。

| 用户的选择 | 对应命令 |
| --- | --- |
| 同意按本机条件自动选配 | `python -B deploy.py --enhancements auto` |
| 明确只用基础版 | `python -B deploy.py --enhancements basic` |
| 自选功能（示例） | `python -B deploy.py --hybrid auto --four-spaces auto --review-links off --pdf-cache on` |

逐项选择时只传用户选定的参数，不与 `--enhancements` 混用。混合检索 `--hybrid`、四空间关联 `--four-spaces`、模型联想与复核 `--review-links` 均支持 `on`、`off`、`auto`。PDF 坐标缓存 `--pdf-cache` 支持 `on`、`off`。四空间分别按知识点、机制、功能、结构寻找近邻。缓存关闭后仍可定位 PDF 原文。

自动选配会在条件具备时启用相应功能。混合检索需要对已发布资料和查询编码。**模型联想与复核依赖四空间和已授权的聊天模型，会把已发布原文片段（含旧资料）交给模型。** 如果接口会转发到云端，先确认外发范围和可能的费用。仅获准处理新来件时，勿代为授权历史资料。建议仍须审核才能进入图谱。

## 已授权自动入库时

让当前 Agent 打开完整解压目录，阅读 [部署说明](../AGENTS.md) 并直接使用用户提供的模型名和端口。该方式适用于支持本机文件与终端的任何 Agent，无需再启动一个客户端。

~~~sh
python -B deploy.py --model "MODEL" --model-port MODEL_PORT
python -B deploy.py status
~~~

默认以同一模型的新请求复核。需要另一套模型时，在第一条命令末尾追加 `--review-model "REVIEW_MODEL" --review-port REVIEW_PORT`。实际端点必须支持 `POST http://127.0.0.1:MODEL_PORT/v1/chat/completions` 的非流式请求。部署先做不含资料的 JSON 握手，随后会向该端点发送新来件的相关原文。若网关向外转发，先核对授权。客户端已登录、可以对话或支持 MCP，均不能据此推定已提供本机推理接口。不要提取凭据或更改客户端配置。

已确认的增强选项可一起加在部署命令中。核对 `automation.enabled`、`automation.running`、`settings.maintenance` 和实际 `url`。同目录的健康服务可以直接接入，无需重新解压或再开监听。`python -B deploy.py --disconnect-model` 单独停用常驻模型。仅执行基础部署时保留原配置。详见 [AI 自动入库](../AI自动入库.md)。

## 适配器的固定任务只部署基础服务

以下适配器仅交接基础部署和状态检查两条命令，保留原参数，不追加计划、模型接入或增强选项。成功后仍需向用户转述待确认的推荐与问题。固定任务在报告结果后结束，后续配置由用户另行授权。新库默认生成待审原句草稿，合格的仅主库来件整篇归档。已有实例可沿用当前模型设置。

## 交给它哪些文件

请把整个压缩包解压到独立、可写的目录。以能同时看到 `AGENTS.md`、`deploy.py`、`kb.py`、`manifest.json` 和 `ui/` 的这一层作为工作区。保留所有子目录，清单校验需要原始文件。Claude Code 和 Gemini 可以先从根目录的 `CLAUDE.md` 或 `GEMINI.md` 找到共用说明。

首次部署建议使用空库。无需附上论文原件、个人对话、密钥、模型配置、旧工作台或整个磁盘。若客户端只能接收一段话，就先在本机打开解压目录，再把下面的任务粘贴给具备该目录访问权的 Agent。只有聊天能力的客户端可给出说明，无法替你启动本机进程。

> 请在当前工作区完成一次本地知识库部署。只阅读根目录 AGENTS.md 的部署段落，不要读取用户资料、对话、凭证或配置文件。不要更改设置、安装插件、配置模型或执行其他知识库任务。只在当前根目录执行 python -B deploy.py，然后执行 python -B deploy.py status。不要自行增加参数或换到其他工作区。如果命令被拒绝或失败，请停止并说明原因。请根据运行结果简要报告是否启动成功、服务地址、自动收件状态和可选依赖缺口。若 enhancement_offer.needs_confirmation 为 true，依据 features 说明混合检索、四空间关联、模型联想与复核、PDF 坐标缓存的推荐与限制，向用户转述 question。模型联想需要四空间和获授权的聊天模型，会发送已发布原文片段，含旧资料。未答复时新库保持基础版，已有库保留设置。固定任务到此结束，不替用户选择或追加配置命令。

也可以让脚本输出同等用途的固定任务。此命令只打印文字，不会调用任何客户端。

```powershell
python -B adapters/launch.py generic --print
```

## 可以从命令行交接的客户端

以下命令只预览。检查 JSON 中的 `workspace`、`command` 或 `dsh`、`args` 和 `task`。预览的 `ready` 只确认文件与程序入口已找到。它无法判断账户、额度和模型是否可用。

```powershell
python -B adapters/launch.py codex
python -B adapters/launch.py claude
python -B adapters/launch.py dsh
```

如需实际调用，选择已安装并信任的一个客户端，在对应命令后加 `--run`。下方以 Codex 为例。

```powershell
python -B adapters/launch.py codex --run
```

脚本先用本机部署状态检查已有实例。服务健康时直接复用，否则在解压根目录用 UTF-8 标准输入发送固定任务。完成后会另行核验本机服务。请看 `deployment.url`、`deployment.health.ready`、`deployment.health.watching` 及 `deployment.instance`。客户端退出码不能代替这些检查。

首次启动和复用健康实例时，脚本都会把核验结果中的 `enhancement_offer` 转到顶层。若 `needs_confirmation` 为真，`notice` 也会显示待询问的问题。在无交互模式下，由发起交接的 Agent 把推荐内容和问题转给用户，不读取或执行客户端自由生成的命令。

| 客户端 | 交接方式 | 需要留意 |
| --- | --- | --- |
| Codex CLI | `codex exec`，工作区写权限，临时任务，允许在非 Git 目录运行 | 未使用自动批准或取消沙箱的参数。工作区策略可能阻止下载或长期保留后台进程 |
| Claude Code | `claude --print`，文本输入，限定 Read、Bash 工具，手动权限模式，停用会话持久化和默认 MCP 加载 | 非交互模式会跳过工作区信任对话，只在可信目录使用。若执行需要另外批准，请切换到交互工作区 |
| DeepSeek Harness | 直接委托 [DSH 适配器](dsh/README.md) 使用 headless 模式 | 使用已配置的工作区权限。无需额外安装本包插件 |

可加 `--cli` 指定已安装在工作区外的客户端完整路径。Windows 优先选择实际的 .exe 或 .cmd 命令。客户端未安装、版本不同、登录不可用或工作区策略不允许执行时，可切换到下述工作区方式或直接在本机终端部署。

## 在项目工作区交接

以下入口只提供可复制的任务。不会猜测客户端的启动参数，给这些入口加 `--run` 会提示改用工作区交接。

| 客户端 | 在客户端中操作 | 生成待粘贴的文字 |
| --- | --- | --- |
| Gemini CLI 或工作区 | 在解压根目录进入已配置的交互会话，指定阅读 `GEMINI.md` 和 `AGENTS.md` 的部署段落，核对终端所在目录 | `python -B adapters/launch.py gemini --print` |
| Antigravity | 把解压根目录作为当前项目，给项目 Agent 指定 `AGENTS.md`，要求用该项目的本机终端执行部署 | `python -B adapters/launch.py antigravity --print` |
| Cursor | 在解压根目录打开文件夹，把 `AGENTS.md` 加入 Agent 对话上下文，允许它在该目录执行本次部署和状态检查 | `python -B adapters/launch.py cursor --print` |
| OpenCode | 从解压目录打开现有交互工作区，指定根目录 `AGENTS.md` 为任务来源，核对工具的当前工作目录和命令 | `python -B adapters/launch.py opencode --print` |
| 其他支持本地文件和终端的 Agent | 打开完整工作区，粘贴任务，核实它操作的是你将使用的同一台电脑 | `python -B adapters/launch.py generic --print` |

客户端在远程容器运行时，返回的回环地址也只在该容器内可用。要在自己的电脑阅读和持续收件，请在本机终端运行。

## 离线与权限

`--run` 使用相应客户端已有的模型、费用和权限设置，可能联网并发送任务与工作区上下文。固定任务说明不能代替客户端自身的权限管理。加 `--offline` 只要求部署程序不下载或安装依赖。全新空库无需调用客户端时，直接在解压根目录运行下列命令即可跳过依赖下载。已有库重启时会继续使用已配置模型，`--offline` 本身不会关闭模型或限制网关转发。

```powershell
python -B deploy.py --offline
python -B deploy.py status
```

需要停止此目录的服务时运行 `python -B deploy.py stop`。若要在已有对话中继续检索或录入，请再按根目录对应说明选择操作。这个交接入口只发起部署。

## 验证范围

本版在本机检查了 Codex、Claude Code 和 DeepSeek Harness 的命令帮助，使用模拟客户端验证固定任务、参数和状态核验，未运行真实模型。Gemini CLI、Antigravity、Cursor 与 OpenCode 仅提供工作区交接说明，未进行对应客户端的实机执行验证。
