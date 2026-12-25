# auto knowledge base

请按当前目录的 [AGENTS.md](AGENTS.md) 操作。没有本地终端时只提供执行步骤，明确说明尚未运行。预输入按 [预输入协议](预输入协议.md) 保留原件、任务和回执之间的联系。

**适配器固定任务**只执行任务原有的部署和状态检查两条命令，保留原参数。不要额外运行计划、配置模型或改选项。失败即停止并说明。成功后也要按下文转述尚未决定的问题，到此结束固定任务。

**普通部署**可先运行 `python -B deploy.py plan`，只查看硬件、推荐和授权状态，不创建实例。计划、部署和 `python -B deploy.py status` 的回包都有 `enhancement_offer`。若 `needs_confirmation` 为真，根据 `features` 说明混合检索、四空间关联、模型联想与复核、PDF 坐标缓存的推荐与限制，并将 `question` 问给用户。模型联想依赖四空间和已授权的聊天模型，可能将已发布原文片段（含旧资料）交给服务。若涉及外发，先确认资料范围及费用。未答复时新库保持基础版，已有库保留设置。

用户明确同意自动选配后执行 `python -B deploy.py --enhancements auto`，明确只用基础版则用 `python -B deploy.py --enhancements basic`。逐项选择时，只传获准的 `--hybrid`、`--four-spaces`、`--review-links`（各支持 `on/off/auto`）或 `--pdf-cache`（支持 `on/off`），不与整套选项混用。仅在授权后接入入库模型。部署后核实服务地址、监听、模型和选项的实际状态。
