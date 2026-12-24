# 原文查找方法

这份说明用于独立复现查找过程，也用于判断自动工具在哪里漏查。以下地址和字段来自原工具实现。它们是检索模板，服务变化、限流或凭据要求都可能使某一条路线不可用。按需选取步骤，遵循当前环境的联网权限。无网时只查已有文件和目录数据，保留待查项目。

## 1　建立身份记录

对每条请求保留原始引文、指定版本、检索标识和可接受的交付形式。分开存储三类信息。

- **研究记录**存题名、作者、公开发表年份与载体、正式 DOI、OpenAlex 工作号、预印本基础编号。不同来源给出的字段彼此补充，保留冲突值与来源。预印本返回空 DOI 时仍保留原请求 DOI。
- **版本记录**存具体版号、提交或出版日期、状态、版本自己的标识、落地页、与其它版本有何关联、来自哪条证据。区分预印本、作者接受稿、正式出版版和未确认稿。相似题名、会议扩展稿、勘误、撤稿通知和补充材料先分列。
- **文件记录**存候选来源、实际版本、读取方式、稳定来源地址、取得日期、文件名、字节数、SHA-256、页数与核验结果。一次下载成功只能证明有文件。相同内容可复用文件，保留每个有效来源。不要把登录参数、签名下载地址或会话数据写入公开记录。

### 从输入定位

原解析顺序为 `filePath` → `arxivId` → `doi` → `url` → `id`。只提交一个主入口，其他标识留作核对。已在本地的 PDF 直接读文件，借助首页确认 DOI 和题名。识别网址时依次判断 arXiv、新式纯编号、OpenAlex、DOI 和普通网页或 PDF 直链。网址中包含 DOI 时可能先进入 DOI 解析，需直接抓取该链接可用后面的网页工具。

- arXiv 接受新式年月加序号和旧式学科加斜杠编号。旧式纯编号宜明确传 `arxivId`。保存含 `vN` 的具体号，另去掉末尾版本号得到基础号。忽略网址查询参数与片段。
- OpenAlex 工作编号形如 `W` 加数字。可从工作页提取后转为大写。
- DOI 去掉解析器网址或 `doi:` 前缀、引用结尾标点。保留 DOI 内合法的成对括号。对异常标点或编码问题回查原链接。比较时可忽略大小写，显示时保留原值。
- 只有文字线索时先拆出原语言题名、作者、年份、刊物、卷页或引文片段。题名找不到就分别试短语、拼写、译名、旧标题和领域术语。用户要的是某一篇时，主题相近的替代读物单列。

### 从检索到候选

以下模板中花括号表示动态值。用 URL 构造器对参数值编码一次，保留协议、路径与查询分隔符。公开来源仅接收必要的公开检索词。

| 用途 | 请求模板 | 从结果取什么 |
| --- | --- | --- |
| OpenAlex 相关性检索 | `https://api.openalex.org/works?search={词}&per-page={数量}&sort=relevance_score:desc` | `results` 的题名、作者、刊年、主载体、DOI、工作号、开放位置、引用量。`abstract_inverted_index` 按词的每个位置还原摘要。 |
| arXiv 补查 | `https://export.arxiv.org/api/query?search_query=all:{词}&start=0&max_results={数量}` | Atom 的 `entry`，取编号、作者、题名、日期、DOI、摘要和 PDF。题名、作者、摘要可分别用 `ti:`、`au:`、`abs:`。 |
| Crossref 反查 | `https://api.crossref.org/works?query.bibliographic={引文}&rows={数量}` | `message.items` 的 DOI、题名、作者、刊物、日期、`URL` 和 `link` 的链接与类型。 |
| DOI 已知 | `https://doi.org/{DOI}` 和 `https://api.openalex.org/works/https://doi.org/{DOI}` | 出版商落地页及所有 `locations`。OpenAlex 编号已知也可请求 `https://api.openalex.org/works/{工作号}`。 |
| arXiv 已知 | `https://export.arxiv.org/api/query?id_list={具体编号}` | `id`、`published`、`updated`、`arxiv:doi`、`arxiv:journal_ref`、`arxiv:comment` 和作者等。 |

原 `paper_read.search` 先 OpenAlex 后 arXiv，默认 8 条，范围 1–20。将 DOI、去版本号的 arXiv 编号、首尾去空白并转小写的题名作为三个独立去重键，任一重复便跳过，最后按数量截取。返回最多前六名作者和摘要前 400 个字符。此行为会漏掉同名论文、后加入的预印本及新标识。核对作者或找不到新稿时单独再查 arXiv 和 Crossref，不要把检索列表当完整书目。

原 `web_collect` 的 `type="papers"` 在没有指定域名和引擎时走 Crossref、arXiv，可补上第一条路线的缺口。随包引擎已知 DOI 而 OpenAlex 请求失败时，另取 `https://api.crossref.org/works/{DOI}` 中的 `message` 补充题录。若仍提示 `metadataIncomplete`，可沿 DOI 查找开放版本，文件身份另核。开放搜索也可用 DOI、带引号的题名、姓氏与年份组合核对。命中太杂时按来源、语言或地区分开查。

## 2　追踪版本

1. DOI 或 OpenAlex 入手，读取 `primary_location`、`open_access.oa_url`、`best_oa_location.pdf_url` 和每个 `locations[].landing_page_url / pdf_url / is_oa / version / source`。沿 arXiv 落地页或 PDF 网址提取编号再查 arXiv。原代码主要识别新式号，旧式链接需人工识别。
2. arXiv 入手，读取作者、标题和关联 DOI。若有 DOI，回查 OpenAlex 的刊物、工作号和引用量。想找出版版还应单独以 DOI 查全部位置。没有回链时按题名、作者和研究内容反查出版商与机构库。
3. 请求 `https://arxiv.org/abs/{基础编号}`，读取提交历史各 `[vN]` 及日期。把每个版号单独记录。指定版本的元数据返回该版本号，不能据此断定它是最新稿。历史为空时记录“未取到版本历史”。查到 DOI 时核实它对应哪种作品及版次，预印本也可能有 DOI。
4. 以出版商、仓储页版本声明、作者回链和原文内容核实版本。保留起始 DOI 和独立的具体预印本编号。同一研究不同版本可共用研究记录，正文、页码和引文定位分别保存。关联尚不明确时记录为候选关系。

## 3　生成全文候选

原 `findFreePaperVersions` 按下列顺序加入，只接受 HTTP 或 HTTPS 的 PDF 候选地址，按去除首尾空白后的完整 URL 去重，保留首次出现的顺序。手动复现时可另记同一地址的其他来源证据。排序用于决定先试哪里，版本标签仍需复核。

1. 已知 arXiv 先加入 `https://arxiv.org/pdf/{具体编号}.pdf`，源码为 `https://arxiv.org/e-print/{具体编号}`。再加入元数据给出的 PDF 直链。原逻辑对主链接要求以 `.pdf` 结尾或后接查询、片段，普通直链输入可例外。落地页另行查 PDF 按钮。
2. 对 OpenAlex 中有 `pdf_url` 的位置排序。先开放位置，再其它位置。各组内顺序为 `publishedVersion`、`acceptedVersion`、其余。未标为开放的位置只在具备合法访问条件时取用。来源未明确版本的保留“未确认”。
3. 有 DOI 时并发探查下表三路，按表的行序合入，单路失败继续其他路线。原实现每路超时约 12 秒，部分异常会变成空列表。建议另记不可用、限流、无结果三种情况。

| 顺序 | 请求及字段 | 生成候选的方式 |
| --- | --- | --- |
| 1　Unpaywall | `https://api.unpaywall.org/v2/{DOI}?email={已配置的联系邮箱}` | 先 `best_oa_location` 后 `oa_locations[]`。提取 `url_for_pdf`、`version`、仓储机构与证据。沿用 OpenAlex 的三档顺序判断版本线索。只用已获许可的联系配置，未配置便跳过此路。 |
| 2　Semantic Scholar | `https://api.semanticscholar.org/graph/v1/paper/DOI:{DOI}?fields=title,openAccessPdf,externalIds` | 先取 `openAccessPdf.url`，再由 `externalIds.ArXiv` 构建 PDF 和源码，由 `externalIds.PubMedCentral` 生成 PMC 路线。原逻辑将 GREEN 初标接受稿、其余初标出版版，将 PMC 初标接受稿。 |
| 3　Europe PMC | `https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=DOI:"{DOI}"&format=json&resultType=core` | 对 `resultList.result[]` 中每项取 `pmcid`，并收集 `fullTextUrlList.fullTextUrl[]` 中 `availabilityCode=OA`、`documentStyle` 含 pdf 且有地址的条目。原逻辑把 `isOpenAccess=Y` 或 OA 直链初标出版版，其他 PMCID 初标接受稿。 |

PMCID 先规范为只有一个 `PMC` 前缀的编号。尝试 `https://europepmc.org/backend/ptpmcrender.fcgi?accid={PMCID}&blobtype=pdf`，也可访问 `https://pmc.ncbi.nlm.nih.gov/articles/{PMCID}/` 查正文及 PDF。PMID 和 PMCID 不可互换。仓储位置、开放状态和颜色标签都不能单独确认版本。

### DOI 漏掉预印本时

当元数据及已有候选均无 arXiv 编号、允许预印本且题名去首尾空白后不少于 8 个字符时，原工具增加一次题名匹配。

1. 将题名中的英文双引号、括号、冒号换为空格，合并空白。用 arXiv `search_query=ti:"{清理后题名}"`，`start=0`，`max_results=5`。
2. 两边题名转小写，将英文字母、数字、基本汉字以外的连续字符换成空格，去首尾空白。非空且相同计 1。否则以空格分词，丢掉长度为 1 的词并去重。任一词集为空计 0，其余取 Jaccard 相似度，即交集词数除以并集词数。
3. 原作者与候选作者分别取姓名最后一个空白分词，转小写，只留英文字母和基本汉字，再去空去重。相似度低于 0.88 则跳过。有原作者姓氏可比却没有重叠时要求至少 0.96。若没有可用原姓氏，仍用 0.88。通过者保留 arXiv 具体编号、PDF、源码和匹配分，分数显示到三位小数。
4. 这些阈值复现原有自动候选筛选。对于中文无空格题名、姓名顺序、重音符号、缩写和投稿改题，Agent 可独立追查被漏掉的候选。用作者组合、摘要、实验对象、方法、图表和回链核对，记录关联依据，不凭分数合并。

### 版本和中断陷阱

原工具发现已知 arXiv 时可能最先取到预印本。原版的 `includePreprintFallback=false` 会关闭题名补查，并在无已知 arXiv 时跳过预印本下载，仍可能列出或下载已知 arXiv。直接由 DOI 读正文也可能先读取关联的 arXiv，引用前检查 `sourceFormat` 及具体版本。

随包实现对 DOI 和 OpenAlex 输入加强了上述选项。只接受正式出版版时，优先以 DOI 请求 `versions` 和 `download`，两次都加上 `"includePreprintFallback":false`，再核实正文和出版标识。此选项排除已识别的预印本，仍可能返回接受稿或未确认稿。显式请求 arXiv 时，下载目标仍是 arXiv 本身。传入本地文件只做本地读取，联网扩查时另传确认过的公开标识。Unpaywall 只在运行环境已配置 `UNPAYWALL_EMAIL` 时使用。

## 4　逐个获取并核验

原 `download` 逐一试候选，每个约 45 秒、64 MiB 上限。缓冲区至少 16 字节且前 64 字节含 `%PDF-` 即进入保存路径并计算 SHA-256，首个通过者返回。`candidatesChecked` 可查已试地址和失败原因。返回 `paywall_or_no_oa_pdf` 只代表这些路线未取得通过检查的文件。格式选 `latex` 时用已知或候选的 arXiv 号，无编号返回 `no_latex_source`。压缩头和文件后缀都需进一步检查。

- 读回实际保存文件。检查响应状态、MIME、文件头、可解析性、页数和首尾内容。有 `pdfinfo` 时运行 `pdfinfo "<原件>"`，可配合 `pdftotext -f 1 -l 1 "<原件>" -`，也可用本机 PDF 阅读能力。核题名、作者、DOI、正文类型、页码范围和印本声明。标题字段缺失或泛化时查看首页图。扫描文献查看页图，OCR 文字另标。哈希只用于比对文件。
- 若得到 HTML、下载被截断、内容为附件、版本不合要求或关键信息矛盾，保持待核验并继续其余 `freeVersions`。使用明确 PDF 直链逐个请求，避免重新调用同一 DOI 总落到第一份文件。不要覆盖已验文件。无权限或挑战页换合法来源，限流按提示退避，其他来源和其他篇可继续。
- 自动路线用尽时，依次查看 DOI 落地页的 PDF 下载入口与 `citation_pdf_url`、公开全文页、Crossref 附链、学会站、机构仓储、作者主页和实验室出版物列表。按学科扩展至适用的预印本库。只有公开 HTML 全文时可以提供该版本链接和章节定位，说明未取得 PDF。保留成功渠道和访问日期。
- 原工具库可按需要读 `tool/web_collect` 的 `query` 或 `url` 参数，使用 `alternateQuery`、`alternateUrl`、`alternateLanguage` 或 `frame` 换路。`tool/web_read` 可用 `url` 或 `pageId` 读正文，PDF 用 `pageStart` 和 `pageCount`，截断后把 `nextPage` 和 `nextOffset` 分别传回 `pageStart` 与 `offset`。`tool/web_download` 可传 `url` 或 `pageId` 加 `ref`。已有明确账号授权且确实需要登录时，按环境使用 `tool/web_session` 的 `login`、`tool/web_open` 和下载能力，交互登录由用户处理。无此能力就记录所需的合法访问条件。

## 5　需要读内容时

按任务和目标版本选择格式。原 `preferSource="auto"` 优先 arXiv HTML，再取 LaTeX 源码，再用 PDF。可指定 `html`、`latex` 或 `pdf`。随包 HTML 提取需要可用的 `linkedom`。缺少时改读 LaTeX 或 PDF，这两条路线独立运行。结构化读取没有自动尝试所有版本，失败时回到候选表，先下载核准再以 `filePath` 阅读。

- **HTML**　取 `https://arxiv.org/html/{具体编号}`。识别文章、摘要、顶层章节和附录，避免重复嵌套。数学式优先取 MathML 中的 TeX 注释，再取 `alttext` 或可读文字。保留行内与独立公式、编号、表格单元、图注、原图绝对地址。参考文献保留标签、原文、DOI、arXiv 和链接。只有线性文字时标注需核对复杂公式。
- **LaTeX**　只读解析单份 TeX 或受限解包的源码。选择同时有文档类和正文起点的最长主文件，在包内有界展开 `\input` 与 `\include`，原实现深度阈值为 4。分摘要和章节保留公式及表格源码，提取图注、`\bibitem` 和 `.bbl`。不执行宏、脚本或外部命令。
- **PDF**　`sections` 查目录和页数，`read` 分页。指定 `startPage` 和 `endPage`，从 1 起。原工具读取截断时用 `nextItem` 作为下次 `startPage`，`nextOffset` 作为 `offset`，直到超过目标页或没有后续。文字稀少、扫描件、多栏、图表或公式需查看对应页图。`figures` 可传 `pages`，原工具每次最多 12 页，默认宽 1440。没有渲染器时注明仅完成文本读取。
- **续读与引证**　结构化阅读可按 `sectionIndex` 或 `sectionQuery` 选章，以 `nextOffset` 续同段。原 `read` 默认 16,000 字符，范围 500–50,000。游标属于当前解析结果，不能移作另一版本、PDF 原页或知识库的字符坐标。`references` 可用 `query`、`offset` 与 `limit`，结构化来源默认每批 30 条，上限 100。仅元数据时可能只给出最多前 100 个 OpenAlex 工作号，需回原版文末补核。引用须落到实际读过的章节、原页或图表。

## 6　交接

核验完成后按篇返回研究身份、所需版、实得版、版本证据、来源、结果与缺口。原件已通过核验且任务要求入库时，按当地规则传递原件和出处。旧工具库中 `kb_import_file` 对应保存原件，`kb_write` 或 `kb_tasks` 对应维护衍生整理稿，`kb_relation` 对应有证据的引用、支持、反驳或衍生关系，`kb_language` 对应原文与译文分开保存。没有这些工具就交给当地等价接口。保留实验条件、限制、公式、版本差异及可追溯引用。资料间相似性只能提出待核实的关联。


### 随包 PDF 续读

独立引擎的 PDF 桥接器以 PyMuPDF 提取，固定 `startPage` 和 `endPage`，以 `nextOffset` 作为下次 `offset`，直至返回空游标。正文位于 `content`。图像渲染结果位于 `pages`，每次最多 20 页。原工具的 `nextItem` 和 `items` 不用于这个入口。HTML 错误页不作为 LaTeX 或 PDF。可用 `python kb.py check-paper 文件.pdf` 对候选文件做二次验证。
