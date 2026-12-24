# Auto Knowledge Base

面向论文阅读和 AI Agent 的本地知识库。放入一篇论文，可以按标题、知识点或全文找到它，再从一段引文回到原页，单独取出一张图或一张表。

## 交给 Agent 部署并接入模型（推荐）

[下载 v1.0.1 完整包](https://github.com/eutopia3ooo/AutoKnowledgeBase/releases/download/v1.0.1/auto-knowledge-base-v1.0.1.zip)，把 ZIP 和下面这段话一起发给能在你电脑上操作文件、运行命令的 AI 助手（Agent）。

> 请按 `AGENTS.md` 部署知识库，接入我授权的模型，开启文件夹监听、自动分类入库和定期巡检。缺少模型信息时请问我。完成后请核对运行状态，把工作台地址发给我。

模型连接由 Agent 配置，你无需手动输入命令。如果只有聊天账号，暂时没有可供后台调用的模型接口，也可以先让 Agent 启动工作台。

**建议先接好模型，再放入论文。** 自动分类只处理首次接入后新收到的资料。模型会收到原文片段和分类信息。若使用云端模型，请先确认资料可以外发。

请保留解压后的文件夹，资料、索引和设置都保存在这里。下次可以直接让 Agent 启动知识库。

[版本说明](https://github.com/eutopia3ooo/AutoKnowledgeBase/releases/tag/v1.0.1) · [Agent 部署指南](AGENTS.md) · [操作与备份](manual/操作.md)

## 放入资料

在工作台选择「上传资料」，也可以把文件放进对应目录。服务运行期间会自动检查新文件。

| 方式 | 什么时候用 | 处理结果 |
| --- | --- | --- |
| 输入 | 已有论文原件 | 保存原件。接入模型后，自动分类、提炼知识点、核对引文并发布通过复核的内容。 |
| 预输入 | 只有题名、链接，或想让助手先核对版本 | 登记待办。由 Agent 领取、查找并核验原文，再交给入库流程。 |
| 仅主库 | 希望保存整篇，跳过知识点拆分 | 可与上面两种方式搭配。整篇仍可分类、检索和阅读。 |

对应目录为 `输入/` 与 `预输入/`，两者都含 `仅主库/` 子目录。未接入模型的新库仍能收件、检索和阅读，普通来件会生成待审草稿。

## 检索、阅读与关联

- **资料库**　搜索标题、知识点或全文。阅读时按 `/` 查找，按 `Esc` 清除高亮。在 PDF 的「文本」和「原页」间切换，可对照原文、框选图表并保存。复杂表格和扫描页以原件为准。
- **进度**　查看收件、处理结果和待核对项。巡检发现候选关系时会显示「新关联建议」，可以打开双方原文核实。
- **图谱**　从知识点定位出处，拖动或缩放后可一键还原。候选关系经审核保留后才会成为正式连接。共同用词只作为线索。

## 手动配置（可选）

<details>
<summary>自行部署、接入模型和检查运行状态</summary>

准备带 SQLite FTS5 的 Python 3.11 或更高版本。把完整包解压到独立、可写的目录，或克隆本仓库。以下命令都在包含 `deploy.py` 的目录中运行。

**部署并接入模型**

把 `MODEL` 和 `PORT` 换成已授权的模型名称和本机服务端口。已启动的实例也可以用这条命令接入模型，无需重新部署。

~~~sh
python -B deploy.py --model "MODEL" --model-port PORT
~~~

本机模型或网关需支持 `POST http://127.0.0.1:PORT/v1/chat/completions`，并以非流式文本返回 JSON。默认用同一模型另发一次请求复核，也可以[另配复核模型](AI自动入库.md)。

**仅启动工作台**

新库暂时没有模型时，运行 `python -B deploy.py` 即可收件、检索和阅读。已有实例会沿用保存的模型设置。首次启动会检查依赖，缺少时尝试在项目内安装。加 `--offline` 可跳过下载安装，已配置的模型仍可调用。PDF 阅读需要 PyMuPDF，MCP 接入需要 mcp。

**查看状态与停止服务**

运行 `python -B deploy.py status`，打开输出中 `url` 对应的本机网址。接入模型后，确认 `health.watching`、`automation.enabled`、`automation.running` 和 `settings.maintenance` 均为 `true`。停止服务用 `python -B deploy.py stop`。

</details>

## 开发与维护

| 目录或入口 | 用途 |
| --- | --- |
| [deploy.py](deploy.py) · [kb.py](kb.py) | 部署、运行状态和命令行操作 |
| [intake_lab/](intake_lab/) · [pipeline.py](pipeline.py) | 收件预检、分类、提炼和复核 |
| [kb4/](kb4/) · [kbplus/](kbplus/) | 原件存储、检索、证据定位与维护 |
| [ui/](ui/) · [local_web.py](local_web.py) | 本机阅读工作台和接口 |
| [适配器](adapters/README.md) · [DSH](adapters/dsh/README.md) | 常用 Agent 的接入方式 |
| [预输入协议](预输入协议.md) · [论文检索技能](skills/paper-retrieval/SKILL.md) | 任务交接、查找原文和版本核验 |

<details>
<summary>运行测试与构建发布包</summary>

以下命令依次检查分发文件、运行隔离测试、从清单生成空库发布包。测试仅使用临时目录中的虚构文本。

~~~sh
python -B kb.py doctor
python -B -m unittest discover -s tests -v
python -B tools/build_release.py
~~~

修改受校验的文件后，先审核改动，再运行 `python -B tools/build_release.py --refresh` 更新源码清单。新增运行文件需要显式加入 `manifest.json`。构建工具只打包清单内的文件，发布包使用独立的简明说明。

</details>
