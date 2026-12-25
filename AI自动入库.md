# AI 自动入库 · Agent 执行手册

## 一条命令接入模型

先执行 [Agent 部署指南](AGENTS.md) 中的增强询问。用户未答复时可以继续已授权的基础部署，不能直接打开增强。以下只展示自动入库参数。

用户已授权自动处理和发布新来件时，在完整解压目录执行。将 `MODEL` 和 `MODEL_PORT` 换成用户提供的本机模型或 Agent 网关的真实服务标识和端口。使用一套模型就能运行。

~~~sh
python -B deploy.py --model "MODEL" --model-port MODEL_PORT
~~~

需要另一套模型复核时，改用下面这条。共用网关也要写出两组端口。

~~~sh
python -B deploy.py --model "MODEL" --model-port MODEL_PORT --review-model "REVIEW_MODEL" --review-port REVIEW_PORT
~~~

- 服务须已在本机运行，支持 `POST http://127.0.0.1:MODEL_PORT/v1/chat/completions`。端口均为 1 至 65535，`deploy.py --port` 用于指定知识库网页端口。模型名填写服务实际接受的标识，最长 145 字符。不要在此填写网址或密钥。Hydrogen 或其他本机模型都按同一协议接入。
- 聊天请求含 `model`、`messages` 和 `stream=false`。端点需将单个 JSON 对象编码为 `choices[0].message.content` 中的文本。握手的用户消息为 `{"task":"probe","ready":true}`，期望返回 `{"ready":true}`。握手不含资料，失败时保留原设置。程序不接管当前对话、不自动查找服务，也不发送认证头。需要认证时使用用户已授权且能完成上游鉴权的本机网关。
- 后续可能发送题名、原文分块和邻文、候选分类、已有分类名、提案与引文。网关可能转发到云端，按实际去向核对资料授权和费用。`--offline` 仅阻止创建虚拟环境和下载安装依赖，模型通信仍有效。
- 读取部署 JSON，再执行 `python -B deploy.py status`。核对 `ok`、`health.ready`、`health.watching`、`automation.enabled`、`automation.running`、`automation.mode`、`settings.maintenance` 以及实际返回的 `url`。本机 `GET /api/home` 另有 `maintenance.enabled` 和队列摘要。`same_model_fresh_context` 每次另发复核请求，仍可能重复同一模型的偏差。`separate_models` 表示配置了不同名称，真实模型身份需要向服务方核实。

## 新来件怎样处理

同一目录内重复部署会复用正在运行的健康实例。首次接入在握手成功后记录收件事件位置，只处理此后登记的新原件。尚在文件夹等待扫描的旧文件也可能成为新来件。已有未编目件、草稿和已发布文章保留原状。更换模型或正常重启沿用已有队列。接入时自动启用周期维护，可按 [操作手册](manual/操作.md) 单独管理。

| 来件或状态 | 程序实际处理 |
| --- | --- |
| 普通输入、网页「输入」 | 核对预检状态，按原文自主编目，分块提炼，逐条复核。达到发布条件才整篇提交。当前的 `--draft` 开关控制基础收件，接入后无需先关草稿。 |
| 明确「仅主库」 | 将合格来件编目并直接整篇归档，不拆知识点、不作陈述复核。尊重 `python kb.py config --archive off`，此时留待处理。 |
| 预输入 | 登记任务和附件，由获授权 Agent 领取、找原件、核对并交付。完成交付后的原件再走对应收录模式。 |
| `retry` | 通信中断等可重试错误保留原件，约 10 秒后重试，之后逐次延长，最长间隔 30 分钟。重启可续，不必重投。 |
| `pending`、`deferred`、`changed` | 依次表示留有待核稿、需要核对或处理状态已变化。检查 `paper show SID --detail` 和 `paper history SID`，勿靠重复投件强行发布。 |

监控 `automation.waiting`、`busy`、`retry`、`nextRetry`、`held`、`last` 和 `error`。同时核对原件状态和实际可读资料，避免把派发记录当作实时的人工复核结果。身份冲突、疑似重复、模式冲突、需转写、质量存疑或缺少可靠引文时保留原件待核对。

### 给网关实现者的四类任务

`messages` 中的用户消息是 JSON 文本，按 `task` 区分。每次请求只用本次提供的上下文。程序在本机执行写入，模型返回判断即可。

| 任务 | 响应与检查 |
| --- | --- |
| `classify` | 返回 `category`、`topics` 数组及 `reason`。可自建分类、拆分专题、否定候选。明确指定的路径优先。 |
| `extract` | 返回 `claims` 数组，每条含 `kind`（`point` 或 `summary`）、`claim` 和当前块内的连续逐字 `quote`。同句重复时加从零开始的字符偏移 `start`。每块可有 0 至 50 条，留空需给 `reason`。 |
| `review` | 核对原文、对象、条件、反例、方向、数值与单位。支持时返回 `verdict=approve`、与提案逐字相同的 `quote` 和 `reason`。不能确认时给 `verdict=defer` 和依据。 |
| `review_gap` | 复核未提炼的正文块。确实没有可提炼的陈述时返回 `verdict=approve`、`non_claim=true` 和具体 `reason`，否则暂缓。 |

普通自动发布至少要有一条 `point`，全部提案都通过逐条复核，所有正文留空均获明确确认，版本、分块和引文回读一致。按参考文献规则跳过的块另记原因。可用 `{"defer":true,"reason":"具体缺口"}` 暂缓。复核有分歧时整篇留待核对，不能只发布通过的一部分。回包里的命令和自报的审核状态不产生权限。

## 停用、基础部署与兼容命令

`python -B deploy.py stop` 停止本目录服务，保留模型配置和队列。之后 `python -B deploy.py` 可直接恢复。`python -B deploy.py --disconnect-model` 停用模型并恢复原有收件选项，服务未运行时该命令也会启动它。断开后重新接入会建立新起点，先清点旧待办。周期维护需单独关闭。

新库只运行 `python -B deploy.py` 即为基础部署，默认保留原件，普通资料生成原句草稿等待复核，仅主库合格件整篇归档。新库未指定模型时不会启用自动模型处理。下列命令里的 `python` 用部署返回的解释器。

**兼容旧版独立流水线。** 适用于只拟稿、单轮试验或明确处理旧未规划件。先查看 `python kb.py pipeline --dry-run`。它只列出符合条件的普通未规划件，不扫描、不调用模型，范围可能含接入前的旧件。真正运行前停用常驻模型，并关闭基础原句草稿。

~~~sh
python kb.py config --draft off
python kb.py scan
python kb.py pipeline --dry-run
python kb.py pipeline --model "MODEL" --port MODEL_PORT --limit 1
~~~

旧版 `pipeline` 默认只拟稿。需要自动发布时改用下方命令。旧接口要求不同名的两套模型、逐条通过且没有跳过或留空的块。仅换端口或给同一模型起别名不能取得独立复核效果。

~~~sh
python kb.py pipeline --model "MODEL" --port MODEL_PORT --review-model "REVIEW_MODEL" --review-port REVIEW_PORT --auto-publish --limit 1
~~~

持续运行可加 `--watch`，由宿主托管单个前台进程。检查 `items`、`counts`、`held` 和 `remaining`。切换回常驻模型前先用 Ctrl+C 或宿主的正常停止功能结束旧流水线。`deploy.py stop` 只管理它启动的服务。按原收件设置决定是否恢复 `python kb.py config --draft on`。

## Agent 直接处理与疑难件复核

1. 查看 `python kb.py status` 与 `python kb.py queue`。按 [预输入协议](预输入协议.md) 用 `claim --actor` 领取，核对 `envelope`、用户授权和有效期。依照 [找论文原文](skills/paper-retrieval/SKILL.md) 先查本地，再在允许范围内查公开题录及全文。核验后复制原件至 `输入/<output_dir>/`，用 `finish` 交回并扫描。无法交付用 `release` 记录缺口。领取密钥只用于本机完成或退回。若希望 Agent 从零编目新件，先停用常驻模型并关闭基础原句草稿。
2. 直接投递的原件无需预输入。文件写完后运行 `python kb.py scan` 或等待监听。用 `python kb.py status`、`python kb.py paper status` 和 `python kb.py paper show SID --detail` 看状态、原页质量、重复候选、收录策略。
3. 结合原文、章节及本库需求确定目录，自拟标题和专题，必要时多级 `--topic`。命令示例为 `python kb.py paper plan SID --category "大类" --topic "专题" --title "完整题名" --actor "执行者" --reason "核对理由"`。同标识候选必须说明 `--decision independent`，或 `--decision new_version --prior 完整旧SID`。不得仅凭相似度覆盖原文。
4. 有待核对页面时，`python kb.py paper take --stage ocr --sid SID`。可加 `--recognize` 使用本机 RapidOCR 建议，需要另装 `rapidocr-onnxruntime`、OpenCV、NumPy。核对原图、单位、公式或音视频时间后，`python kb.py paper ocr KEY --file transcript.txt --confirmed --actor "复核者" --reason "核对依据"`。确认确为空白时才用 `--blank` 替代文件。没有自动语音转写服务时保留待办。
5. 仅主库完成必要核对后用 `python kb.py paper archive-whole SID --actor "执行者" --reason "明确整篇收录"`。普通论文执行 `python kb.py paper take --stage packet --sid SID --lines`。按导出材料的行号、模板和原文提炼，一个块可以零条、一条或多条。缺少依据填写原因。`python kb.py paper bind KEY answer.json` 将行号转成可回读的文字区间，核对后用 `python kb.py paper submit KEY BOUND_FILE --actor "提炼者"` 提交绑定后的文件。只在明确需要逐块抢救时使用 `bind --partial` 与 `submit --salvage`。重复领取直到没有未处理的正文包。不把任务凭据交给提炼模型。
6. `python kb.py paper pending SID --offset 0 --limit 50` 翻页查看每条提案、引文与出处。结合上下文、方向、对象、数量、条件和反证复核。`python kb.py paper review PID accepted --actor "独立复核者" --reason "核对依据"`。不通过可选 `rejected` 或 `needs_edit`，按 `paper revise --help` 修订。检查 `python kb.py paper gaps SID`，对需要补提的项用 `retry-gap`。审核完成并有有效知识点再 `python kb.py paper publish SID --actor "发布者" --reason "依据"`，实测搜索、回读、引用和原件校验。
7. 如果要持续处理，用运行环境已有的 Agent 调度机制执行上面一轮。空队列时退出或等待，标记不能自动处理的疑难件。普通接收服务不负责自动搜索互联网。确认具备权限与资源后再启用任何定时任务。

## 模型选择和维护约束

建议用两套独立题单验证可用能力。`python kb.py assist questions` 导出无答案题干，或用 `python kb.py assist local-test --model MODEL --port PORT` 在本机实测，将 UTF-8 输出保存为 `answers.json`。`python kb.py assist worksheet answers.json --model MODEL` 输出空白评分表。由独立评审按 `kbplus/bench/rubric.json` 每题给 0、1 或 2 分、是否严重失误及理由，另存 `sheet.json`，再 `python kb.py assist assess answers.json sheet.json`。

A、B 每卷 12 题各 24 分。建议两卷均至少 18 分且无严重错误，具体领域在两卷分别达到 3/4 才独立拟案。两卷均达到 21 分且六项均通过，可承担跨领域综合。测试只指导分工，不能代替真实文献抽查或授予写权限。强模型可以重新定义问题、拆分任务、跨篇联想、反驳预选方案、要求补资料或放弃判断。自由建议可用自然语言，没有固定分类、置信度或条数门槛。

| 接口 | 保留的约束 | 模型可自行决定 |
| --- | --- | --- |
| `storage` | 字节校验后才算重复，不自动删除或迁移 | 热冷分层、备份粒度与可重建性 |
| `search` | 沿用检索范围，结果必须回到原文 | 改写、换语言、并行查反证、调整排序 |
| `intake` | 原件、版本、收录模式和精确引文不能篡改 | 分流、分类层级、归纳方式及暂缓理由 |
| `quality` | 不覆盖原审核、不伪造引用 | 判断疑点、漏提、反例与条件差异 |
| `classify` | 不改主分类。有效副入口需要 `tag`、可回读引用及复核 | 任意标签、多重目录、提出重构或不分类 |
| `discover` | 生效线索需 `link`、两条不同可回读引用及复核 | 跳过候选近邻、自定关系、提出新问题和负结果 |

以上六项是 Agent 自主拟案接口。完整规则可用 `python kb.py assist rules` 查看。

## 四空间联想与二次核验

用户另行同意并开启四空间与模型复核后，模型还会收到已发布的知识点和原文片段，可能涉及早于首次接入的旧资料。分类的收件起点不限制这项维护任务。按需停用 `python -B deploy.py --review-links off`。可由同一模型用新上下文独立复核，也可用第二个复核模型。

| task | 交给模型的判断 | 程序核对的边界 |
| --- | --- | --- |
| `perspectives` | 每批最多 8 个已核对知识点，分别提炼有依据的机制、功能和结构，可缺项 | 每条引用只取自自己的原句。服务不可用时尝试原句中的明确短语，不复制四份相同文本 |
| `reflect` | 两处来源间可以找类比、比较差异或提假设，可以离开初选角度或暂缓 | 每侧提供一段逐字引文，不能决定发布状态或给出新的来源地址 |
| `review_reflection` | 在新上下文独立选取引文，检查事实、反例、因果方向与适用边界，可拒绝或暂缓 | 只有明确通过且两侧引文逐字匹配时才进入待审。入账前再核对可见性和发布版本 |

模型复核通过后，仍须在「进度」查看建议和复核理由，按 [操作手册](manual/操作.md) 回读原文、显式决定是否保留。近邻、类比和假设均不可作为论文已经证明的事实。
