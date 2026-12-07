# 劳动合同争议助手（MVP）

当前业务范围：劳动合同解除与终止、未签订书面劳动合同、试用期争议、工资拖欠、加班工资争议、调岗降薪。暂不覆盖工伤、社会保险待遇、劳务派遣等复杂争议。经济补偿 MCP 试算仍为专项能力，不用于欠薪、加班费或未签合同二倍工资计算。知识库尚需扩充，当前覆盖情况、官方补充来源及分阶段实施方案见[领域解耦审计报告](docs/DOMAIN_DECOUPLING_AUDIT.md)。

Vue 3 页面输入案情，FastAPI通过异步LangGraph执行事实整理、法条检索、初步分析。法规 PDF、DOCX、TXT 经同一个法条解析器按条存入 Docker Milvus Standalone（Dense + 内置 BM25 + RRF，可选模型 Rerank）。HTTP 分析和只读 MCP 工具使用同一知识库。RAG 检索超长条文的段落块，MCP 返回完整条文；模型输出的非检索引用 ID 会被丢弃。每条案件消息以 `case_id` 为 LangGraph `thread_id` 执行，案情、分析、引用和消息由 SQLite checkpointer 保存；案件标题与更新时间存在同一 SQLite 文件的 `cases` 表。

## 环境

- Python 3.11+、[uv](https://docs.astral.sh/uv/)、Node.js 20.19+ 和 npm。
- Windows Docker Desktop（WSL 2 / Linux containers），Milvus Standalone 2.6.24；PyMilvus固定2.6.17。
- 法规文件支持 `.pdf`、`.docx`、`.txt`。PDF 由 `pypdf` 逐页提取；扫描件需先 OCR。DOCX 读取正文段落；TXT 依次尝试 UTF-8（含 BOM）和 GB18030。
- 入库和分析均需要阿里云百炼 API Key。不要把 `.env` 提交到 Git。

在仓库根目录的 Windows PowerShell 中安装：

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
$env:UV_CACHE_DIR = "$PWD\.uv-cache"
uv sync --extra dev --locked
npm --prefix frontend install
```

编辑 `.env`，填入 `DASHSCOPE_API_KEY`。聊天使用 `BAILIAN_BASE_URL`；嵌入沿用 `BailianEmbeddings / DashScopeEmbedding`，当前 `text-embedding-v3` 实测1024维。修改嵌入模型或维度时必须换用新集合并重新入库；集合description记录模型/维度，查询和写入也校验实际向量。运行时只连接Milvus，不读取旧Chroma目录，也没有Chroma回退。

Rerank的 `RERANK_MODEL`、完整 `RERANK_URL`、`RERANK_TIMEOUT` 独立配置。本机账户使用千问AI平台官方端点 `https://maas.qianwenaiapi.com/compatible-api/v1/reranks`，模型 `qwen3-rerank`，不是Chat接口派生地址；其他地域/平台应按各自官方文档填写。API、CLI和只读MCP读取同一套Settings。

外部请求超时（秒）统一读取 Settings / `.env`：`CHAT_TIMEOUT=60`、`EMBEDDING_TIMEOUT=30`、`MILVUS_TIMEOUT=30`、`RERANK_TIMEOUT=10`、`SHEBAO_MCP_TIMEOUT=30`。聊天超时传给 ChatOpenAI 的底层客户端；Embedding 经 LlamaIndex 批处理转给 DashScope SDK 的 `request_timeout`，同步线程中的请求也有网络超时。Milvus 的 RPC（含初始化、全文查询迭代）显式带超时。Rerank 超时保留本轮 RRF 顺序；MCP 复用现有 HTTP、SDK 读取及整体超时。聊天 SDK 既有重试保持不变，单次请求超时不是整轮总时限。修改配置后重启后端。实测、调用链与隔离网页复现命令见 [超时验证报告](docs/EXTERNAL_TIMEOUTS.md)。

先启动本项目独立的Milvus服务（不会接管其他项目的同名容器/数据卷；本地19530和9091端口须空闲）：

```powershell
# 执行目录 D:\work\labor_dispute_agent；先在桌面启动Docker Desktop
docker compose -f deploy/milvus/compose.yaml up -d
docker compose -f deploy/milvus/compose.yaml ps
```

Compose使用固定镜像、仅绑定127.0.0.1，命名卷位于Docker Linux文件系统内。`docker compose -f deploy/milvus/compose.yaml stop` 停服并保留数据；不要用删除卷操作代替重启。完整配置、实测命令及评测见[迁移验证报告](evaluation/REPORT.md)。

## 入库、启动

把文件分别放入 `data/pdfs`、`data/docxs`、`data/txts`。也可把文件路径作为参数传给入口；入口会按扩展名复制到对应目录。文件名（不含扩展名）作为法规名称。重复导入同名文件使用稳定SHA256主键upsert；全部解析、嵌入、写入成功后才删除不再存在的旧块。嵌入失败保留原数据。多批写入不是跨批事务，失败时可能留下新旧混合块，可重导完成清理；同文件并发入库不受分布式锁保护。单个文件失败会报告原因，其他文件仍继续导入；有失败时命令以非零状态退出。

```powershell
New-Item -ItemType Directory -Force -Path data\pdfs,data\docxs,data\txts | Out-Null
$env:UV_CACHE_DIR = "$PWD\.uv-cache"
uv run python -m backend.ingest
```

若某份 PDF 仍无法提取文字，命令会报告该文件失败，但会继续入库其他文件。若暂时只导入 DOCX 和 TXT：

```powershell
$files = (Get-ChildItem -Path data\docxs\*.docx, data\txts\*.txt).FullName
uv run python -m backend.ingest @files
```

分别打开两个 PowerShell 终端，在仓库根目录执行：

```powershell
$env:UV_CACHE_DIR = "$PWD\.uv-cache"
uv run uvicorn backend.app.main:app --reload --host 127.0.0.1 --port 8000
```

```powershell
npm --prefix frontend run dev
```

打开 <http://127.0.0.1:5173>。后端健康检查：<http://127.0.0.1:8000/api/health>。

## 多轮案件与目录

点击“开始新案件”先显示空白会话，首次发送才创建案件。每轮可补充事实、纠正事实或提出新问题；明确更正覆盖旧值，未涉及事实沿用。最多两条建议仅提示可补充内容，点击后聚焦原输入框，用户自行填写实际回答，也可跳过。侧栏按最近更新时间排列，刷新后仍可继续。`POST /api/analyze` 保留为不存档的单次分析入口。

| 接口 | 用途 |
| --- | --- |
| `POST /api/case-turns` | 正文为 `{"message": "...", "case_id": "可省略", "request_id": "可省略"}`；首次调用等待分析，成功保留原字段并增加turn_id/request_id/status；重复请求复用轮次或保存的结果 |
| `POST /api/case-turns/stream` | 同一请求模型；SSE发送start/node_start/node_end/text_delta/result/error/done，正文增量为内存预览，result保存后发布；断线不取消后台轮次；Vue默认使用此入口 |
| `GET /api/turns/{turn_id}` | 查询pending/running/succeeded/failed、最后阶段、已提交checkpoint_id、facts_version及成功响应 |
| `GET /api/cases` | 按最近更新时间列出案件 |
| `GET /api/cases/{case_id}` | 读取已提交Checkpoint对应的事实、分析和引用；失败用户消息保留，未发布的助手草稿不展示 |
| `GET /api/documents/{filename}` | 根据扩展名从对应法规目录读取原文；PDF 可定位页码，TXT 可在线查看，DOCX 下载 |

接口错误统一返回 `{"detail": "简短提示"}`：请求参数无效为 422，案件、轮次或文件不存在为 404，同一request_id用于不同内容为409，模型服务失败为 502，模型服务超时为 504，Milvus失败或集合不匹配为503（正常零命中仍返回空列表），数据库或程序内部错误为 500。执行失败响应通过X-Turn-ID提供轮次查询入口。错误日志只包含请求方法、路由模板、异常类型及堆栈位置，不记录案情、密钥或原始异常文本。

案件库默认位于 `data/cases.sqlite3`，可用 `CASE_DB_PATH` 调整。SQLAlchemy管理`cases`元数据、`case_turns`轮次、`case_commits`已发布指针及`turn_events`进度事件；LangGraph管理`checkpoints`、`writes`。启动以create_all增量创建缺少的业务表，不删表、不修改已有cases或依赖内部表结构；启动时将中断的pending/running轮次标记failed/interrupted，不自动重放。旧messages表在此前显式备份后删除，其他数据库的旧表不会自动清理。State.messages及旧格式Checkpoint兼容保留。本版本使用单worker，尚无账户和案件访问隔离。

```text
backend/app/
├── main.py             FastAPI 应用入口
├── config.py           环境配置
├── dependencies.py     应用层服务依赖
├── database.py         SQLAlchemy Engine、Session 与业务表初始化
├── model/case.py       案件 ORM 模型及内部数据模型
├── schema/analysis.py  单次分析 HTTP 请求模型
├── schema/case.py      案件及分析 HTTP 响应模型
├── api/routes.py       HTTP 路由
└── service/
    ├── workflow.py     LangGraph 工作流及内部状态（原 app/workflow.py）
    ├── tools.py        复用知识库的精确查条工具、注入案件事实的补偿工具
    ├── mcp_client.py   官方SDK远程MCP连接、发现、校验和调用
    ├── knowledge.py    Milvus入库、Dense/BM25/RRF检索及条文查询
    ├── rerank.py       独立配置的模型排序、索引校验和回退原因
    └── cases.py        ORM 案件仓储与轮次业务；会话内容在 LangGraph checkpoint
```

## MCP 工具

MCP 服务通过 stdio 启动，无写入工具：

```powershell
$env:UV_CACHE_DIR = "$PWD\.uv-cache"
uv run python -m backend.mcp_server
```

客户端可调用 `get_law_article(law_name, article_number)`；例如 `law_name="中华人民共和国劳动合同法_20121228"`、`article_number="第三十九条"`。返回完整条文和来源文件；PDF 另返回从 1 开始的起止页码。运行环境须使用与入库时相同的 `.env` 和工作目录。

## 验证

```powershell
$env:UV_CACHE_DIR = "$PWD\.uv-cache"
uv run pytest -q
npm --prefix frontend run build
```

普通回归使用假的聊天及嵌入响应，不调用真实模型API；带 `milvus` 标记的测试连接真实Docker Milvus并使用随机独立集合。可用 `uv run pytest -q -m "not milvus"` 单独运行离线测试；自动生成两页中文 PDF、超长 DOCX 和 GB18030 TXT，覆盖跨页拼接、附加条号、重复入库、MCP stdio 查询、三种原文访问和 FastAPI 请求；不把测试条文当作真实法规。测试还检查不存在的原文、非法路径、不支持的格式、无法解码、无法识别条文和无法提取正文的错误，以及多轮纠正、案件隔离和 checkpoint 重启恢复。真实百炼调用需使用有效 API Key 在实际环境中联调。

网页复现：输入“我被辞退了，能拿多少钱？”后查看输入框旁建议；跳过建议输入“公司说我不胜任，我在这家公司工作了三年”，再输入“平均工资一万元”；输入“工龄说错了，其实是两年半”；点击“开始新案件”创建第二案，再从侧栏切回第一案并刷新页面。旧案件的轮次、当前事实、分析和引用应恢复。

## Milvus迁移与检索策略（2026-12-05）

`KnowledgeBase.search(query, limit=5)` 签名及返回字段不变，两个编译图经 `_retrieve()` 仍取6块。默认 `hybrid_rerank`：Dense和数据库内置中文BM25各20候选，Milvus `hybrid_search` + `RRFRanker(k=60)` 融合最多40块，再将法规名、条号和正文交模型排序，按返回index映射原记录，最后取limit。`dense` 和 `hybrid` 可独立配置。Rerank未配置、超时、HTTP失败或索引不合法时按RRF原序返回，并记录明确回退原因；Milvus失败不会伪装零命中。

法名和条号规范化、来源歧义、全文优先full_text/缺失按part拼接、跨页与非PDF空页码均保留。Milvus主键标识块，`source_file::article_label`仍标识引用。Chroma依赖、初始化和VECTOR_DIR配置已移除；旧目录只保留为迁移前资料。

固定六份原始法规276块、12个人工标注查询，先按引用ID折叠再取Top5：

| 路径 | Recall@5 | MRR@5 | 平均检索耗时 |
| --- | ---: | ---: | ---: |
| Chroma Dense（切换前基线） | 1.0000 | 0.9375 | 200.81 ms |
| Milvus Dense | 1.0000 | 0.9375 | 191.36 ms |
| Milvus Hybrid（RRF） | 1.0000 | 0.9167 | 178.48 ms |
| Milvus Hybrid + Rerank | 1.0000 | 1.0000 | 582.43 ms |

这是本机单次小样本检索评测，含真实Embedding和模型排序的网络耗时，不能视作并发性能或法律语义质量保证。默认建议hybrid_rerank；对延迟更敏感时选hybrid。完整候选、主键、分数、实际策略和回退原因在[三组评测数据](evaluation/milvus_results.json)，基线另存[Chroma Dense](evaluation/chroma_baseline.json)。

```powershell
# 执行目录 D:\work\labor_dispute_agent；需Milvus及有效模型配置
uv run python -m backend.evaluate_retrieval
```

## 第1步：异步分析链路（2026-12-05）

两个分析入口均为异步路由：`await Analyzer.run/run_turn → graph/conversation_graph.ainvoke`。七节点拓扑、响应字段、工具与引用规则保持原样；千问结构化输出和工具选择使用`ainvoke`，详情使用`aget_state`。FastAPI lifespan在接收请求前统一创建资源，退出关闭，不再由首个请求懒初始化。

同一个CASE_DB_PATH使用`AsyncSqliteSaver`；原有消息、分析、工具历史及旧字典Checkpoint可读并可续聊。Rerank复用异步HTTP客户端，Milvus向量召回使用原生AsyncMilvusClient。补偿工具直接await官方MCP SDK，移除Blocking Portal。

现有DashScope适配器的异步方法内部仍同步，暂用有界线程执行；Milvus元数据query_iterator、同步ORM整操作及资源初始化/同步关闭也由有界线程池执行。`BLOCKING_IO_WORKERS`默认8。Session在一次线程调用内创建、使用和关闭；请求取消后，运行中的同步任务完成前不释放名额，停服前排空。原文同步路由由FastAPI线程池处理，CLI/评测保留原同步入口。

原93项回归全部通过，新增14项后107项通过：92项离线、15项真实Milvus（模型mock）。可控慢模型/慢工具等待期间，两个入口的health、列表和详情都可响应。真实模型分析耗时约8.8秒，同时health/list分别约7/10ms返回；7案恢复相同，旧案续聊与原生异步MCP27000→22500元通过。真实Rerank超时及未配置均保留RRF回退，服务实例退出时异步客户端/Saver/线程池实际关闭。

阻塞点核查、锁定版本能力、修改文件、剩余线程调用与完整复现命令见[异步化第1步报告](docs/ASYNC_STEP1.md)，实测数据见[async_live_validation.json](evaluation/async_live_validation.json)。无需重新入库或迁移SQLite文件。

```powershell
# 以下每条命令的执行目录：D:\work\labor_dispute_agent
uv sync --extra dev --locked
uv run pytest -q -m "not milvus" -p no:cacheprovider --basetemp .uv-cache/pytest-async-offline-final
uv run pytest -q -m milvus -p no:cacheprovider --basetemp .uv-cache/pytest-async-milvus-final
uv run uvicorn backend.app.main:app --host 127.0.0.1 --port 8000
```

## 第2步：案件级并发（2026-12-05）

CaseService已按`case_id`加单进程案件锁：同案从存在性检查、元数据短写、图读取/执行/保存到最终详情与响应组装均串行，不同案件可同时等待模型并完成分析。锁计数包含持有者与等待者，正常、异常或取消后归零回收；短ORM写入取消时等待该次提交结束再释放锁。Session仍只覆盖一次线程调用内的短读写。

可控Event验收通过：A停在模型时B能进入并先完成；同案第二轮等待第一轮保存，并实际读到更新后的事实；第一轮失败后排队下一轮仍成功。取消与锁回收一并覆盖。新增8项后完整回归**115项通过（70.17秒）**，其中100项离线、15项真实Milvus及mock模型。第1步7案恢复、真实MCP27000→22500及浏览器检查结果已核对并直接沿用，本轮未重复远程联调。

详见[第2步报告](docs/CASE_CONCURRENCY_STEP2.md)。不提供跨进程协调，使用单worker；列表和独立详情不拿案件锁。

```powershell
# 执行目录：D:\work\labor_dispute_agent；案件锁8项不依赖Milvus/真实模型
uv run pytest -q tests/test_case_concurrency.py -p no:cacheprovider --basetemp .uv-cache/pytest-case-concurrency
# 完整115项需Milvus运行
uv run pytest -q -p no:cacheprovider --basetemp .uv-cache/pytest-case-concurrency-all --tb=short
```

## 持久化轮次与请求去重（2026-12-05）

新增`case_turns`保存turn_id/request_id/case_id、pending/running/succeeded/failed、最后阶段、成功Checkpoint/事实版本与完整响应；`case_commits`指向案件可见的已提交结果。数据库唯一约束保证先去重再创建新案件，同ID同请求只执行一次图；pending/running重复提交返回202轮次，成功后重发返回原结果，不同输入返回409。旧客户端省略request_id仍可调用；需要重试保证的调用方应在首次请求前保存自己的ID。

图中更新先作为草稿。完整分析通过Pydantic响应校验后，才用一个短事务保存成功轮次并更新可见指针；生成、响应校验或发布失败时，详情继续展示上一轮已提交事实及分析，失败用户消息保留。`GET /api/turns/{turn_id}`可查状态；启动将中断轮次标记failed/interrupted，不自动重放。

完整回归**126项通过（75.80秒）**，包含原115项和新增11项，核对实际图执行次数与消息数。实际库备份后仅新增两表，原7案、162条Checkpoint、376条writes全部行/BLOB、表结构及索引未变，7案HTTP详情一致；8000后端已重启加载新代码。详见[轮次持久化报告](docs/TURN_PERSISTENCE.md)和[实际数据库记录](evaluation/turn_persistence_validation.json)。

```powershell
# 执行目录：D:\work\labor_dispute_agent；11项不需要外部服务
uv run pytest -q tests/test_turns.py -p no:cacheprovider --basetemp .uv-cache/pytest-turns
```

## 第4步：流式进度与断线恢复（2026-12-06）

Vue原输入框使用Fetch读取SSE，检索/工具期间显示一行状态；analyze节点从同一次百炼JSON mode生成中增量解析analysis，通过text_delta更新当前案件的助手气泡。完整JSON通过Pydantic校验、引用装配及提交后发送result，原气泡替换为最终正文并显示引用、追问和试算卡片；失败清除临时正文。retrieve节点显示“检索与重排”。后台任务由服务持有，浏览器断开不取消轮次。已知turn_id时查询轮次；未收到ID时使用localStorage中的原request_id、原case_id与消息重连。切案后正文、进度、错误、结果只更新原案件。正文预览不写数据库或Checkpoint，不保证断线回放；一次性分析仍返回原结构。

正文流式验证：后端160项通过，前端4项字节解析测试和构建通过。真实qwen3.8-flash浏览器首个text_delta比result早3.898秒，DOM在result前显示文字；同轮只有一个助手气泡。断线、切案、部分输出失败均已验收。MCP公网本轮不稳定；成功卡片另用已有捕获响应配合真实百炼验证，未添加生产回退。具体边界与命令见[正文流式报告](docs/ANALYSIS_TEXT_STREAM.md)。

后续预览解析已改用锁定pydantic-core的`from_json(..., allow_partial="trailing-strings")`，配合追加/冻结保护和标准库重复根字段检查；类体91→43行，不新增依赖。本次完整回归174项通过，前端4项测试及构建通过。重复字段检测时机与累计重解析开销的差异见[简化说明](docs/ANALYSIS_TEXT_STREAM.md#后续使用pydantic-core简化预览解析)。

第4步初版历史记录：后端完整136项通过（78.57秒），保留原126项、新增10项流式验收；前端3项字节解析测试和构建通过。当时真实Uvicorn/Vue验证进度早于结果约5.4秒，握手前两次POST仅执行一轮、两条消息；切案无串消息，真实MCP27000元及引用卡片正常。详见[第4步报告](docs/STREAMING_STEP4.md)和[实测记录](evaluation/stream_live_validation.json)。当前正文流式结果以本节上方160项及新报告为准。

```powershell
# 执行目录：D:\work\labor_dispute_agent
uv run pytest -q tests/test_stream.py -p no:cacheprovider --basetemp .uv-cache/pytest-stream-unit
npm --prefix frontend test
npm --prefix frontend run build
```

## 工具接入与分阶段验证（2026-12-04）

现有千问客户端依次执行事实整理、`bind_tools()` 工具选择、结构化分析。2026-12-07 起按本轮 `request_severance` 限制补偿工具候选，并在执行前检查返回的工具名；普通工资等咨询不提供补偿工具。LangGraph 检查返回的 `AIMessage.tool_calls`，有调用才进入 `ToolNode`；本轮所有调用在同一批执行，成功后把原始 AI 消息和按 `tool_call_id` 匹配的 `ToolMessage` 交回模型；计算缺项、超范围或异常直接生成提示，不再进入工具选择节点。普通案情可直接进入分析。工具消息独立保存在本轮 `tool_messages` 中，不增加页面对话轮次；下一轮清空并重新选择工具。

分析格式保留原有字段，新增 `result.tool_results`：每项含 `name`、`tool_call_id`、`result`。HTTP schema 按工具名与状态校验结构。一次性分析、多轮案件、checkpoint 恢复及只读 MCP 入口均保留。

### 第一阶段：法条精确查询

`lookup_law_article(law_name, article_number, source_file?)` 复用 Analyzer 的 KnowledgeBase 及 `get_article()`。元数据查询不调用嵌入服务，复用条号规范化并支持中英文数字、书名号、法规常见简称和文件名中的日期后缀；不同来源不自动择一。成功返回 `ok`、全文、文件名及已有页码；未入库返回 `not_found`；多来源返回 `ambiguous` 和候选文件。成功条文加入本轮允许引用列表，最终仍通过 `citation_ids` 校验并使用原有引用卡片。

阶段完成时 **30 项自动测试通过**，含跨页全文、名称及条号规范化、来源歧义及指定来源、不存在条文、向量检索为空仍执行工具、同批多调用、消息匹配、伪造引用过滤及下一轮状态重置。真实网页使用现有 `.env` 的 `qwen-flash`，完成以下三场景：

1. 新案件输入“请精确查询《劳动合同法》第47条，显示完整条文和来源。”页面展示第四十七条全文，来源为 `中华人民共和国劳动合同法_20121228.docx`。后端 checkpoint 保存实际 `lookup_law_article` 调用，`law_name=劳动合同法`、`article_number=47`，调用 ID 为 `call_8cc11be03f3e47e89ce0392b`，返回 `ok`。
2. 新案件输入“请精确查询《劳动合同法》第999条的完整条文和来源。”后端收到调用 ID `call_bf5ba413db254d749f576a3a`，结果 `not_found`；页面显示未找到，无该条引用卡片。未找到只代表知识库无结果。
3. 新案件输入“公司以不能胜任工作为由辞退我，没有培训也没有调岗，请分析解除是否合法。”页面显示案情分析、第四十条全文与来源。首次请求出现上游结构化输出校验错误（502），重新提交成功；后续增强了事实对象格式提示。

### 第二阶段（已替换）：china-shebao-mcp 远程试算

2026-12-05 已删除原本地计算模块及其规则、金额/工龄解析函数和纯算法测试。只保留历史结果的只读响应类型和“历史本地试算”卡片，未注册旧工具，没有本地回退。当前两个图工具是 `lookup_law_article` 和 `calculate_severance_pay`。

#### 配置与连接

使用官方 Python MCP SDK 1.30.x（约束 `<2`），通过 Streamable HTTP 连接 [官方服务](https://www.shebao.org/mcp)。[官方仓库](https://github.com/DDTer/china-shebao-mcp) 的 stdio 脚本是转发器，本项目直接连接远程。`.env.example` 与实际 `.env` 已包含：

```dotenv
SHEBAO_MCP_URL=https://www.shebao.org/mcp
SHEBAO_MCP_TIMEOUT=30
```

[mcp_client.py](backend/app/service/mcp_client.py) 每次计算独立建立 HTTP/MCP Session，执行 initialize、tools/list、tools/call，按现场发现的输入/输出 JSON Schema 校验。不会在启动、健康检查或读取历史时连接第三方。总超时覆盖连接、发现和调用；超时、网络故障、工具报错或结构变更返回 `service_error`，不泄露原始异常文本。

当前ToolNode中的补偿工具直接await官方MCP SDK，已移除Blocking Portal和同步calculate入口；每次HTTP/MCP Session在异步上下文中关闭。多轮状态由lifespan创建的AsyncSqliteSaver管理，没有手写MCP通信协议。

#### 现场 Schema 与必要参数

现场发现服务 `china-shebao` 1.0.0，协商协议 `2025-11-25`。[工具定义与13个固定测试探针](tests/fixtures/shebao_contract.json) 是实际 SDK 返回的数据，不是根据 README 猜出的接口。

| 参数 | 线上 Schema | 项目处理 |
| --- | --- | --- |
| monthlySalary | 必填 number | 平均应得月工资；不足12个月用实际工作月数平均，不用实发或底薪代替 |
| avgWage | 必填正数 | 用户提供的适用年度补偿社平月工资，不从社保缴费上限推算 |
| taxFreeLimit | 必填非负数 | 单独提供的当地税务公告免税额度，不从avgWage或城市名推算 |
| workMonths / workYears | 整数月数 / 年数；月数优先 | 项目只传明确总整月数workMonths：3年=36，2年5个月=29；不传折算后的N |
| type | N、N+1、2N、N+2；服务默认N+1 | 项目要求明确选择，不采用默认方案；试算不等于法律性质认定 |
| city | 可选，仅标注 | 用户提供才发送，不据城市生成标准 |
| noticeSalary | 可选，服务默认monthlySalary | N+1/N+2必须另行提供上月工资，项目禁止使用该默认值 |

`TurnUnderstanding.severance_inputs` 是 Pydantic 验证的每轮完整最新快照，缺失/撤回为null；上一轮参数作为理解上下文，更正后重建快照。`InjectedState` 把快照交给工具，不接受模型自行传递的金额。只向 MCP 投影发送上表实际参数；完整案情、聊天记录、最低工资、标准来源说明均不发送。

本地只核对可适用范围：还要求用户提供适用最低月工资及标准地区/年度或明确的固定测试说明。低于最低工资时停止，绝不在本地补足或展示不受保护金额。余天、零整月、历史分段/特殊工龄、高工资且超过12年的2N停止自动试算；相互冲突的地方标准及上月工资为零的额外月份口径也需人工核定。N+2只作为明确选择的协商方案，不作为法定普遍权利。

#### 结果与异常

线上输出 Schema 必填 `grossSeverance`、`netSeverance`、`tax`、`taxFreeLimit`、`canonicalUrl`。实际 structuredContent 还含折算N、适用月份、工资基数、基础/额外月份金额、封顶标志；text content 提供过程与来源。响应新增工具名 `calculate_severance_pay`，其 result 状态为 `ok / needs_input / unsupported / service_error`。卡片直接展示结构化数字、实际参数、返回原文及链接，不重造过程或法律依据。

缺项、超范围及服务异常由代码直接给提示，不调用分析模型补写金额；本轮工具结果与历史成功结果分别保存。成功时将匹配 ToolMessage 交回千问作定性解释，继续原法条引用校验；金额摘要只取远程结构化字段，代码过滤模型额外推演的数字或中文金额。历史远程结果读取时也应用该展示约束，不改写原 Checkpoint。没有成功远程结果时，提示词禁止给出补偿金额；本轮要求计算却未返回计算 tool_call 时显式报模型输出错误。

#### 实际规则检查与限制

13个真实 SDK 探针使用固定测试标准（补偿社平10000、免税额360000，不代表地区公告）：

| 场景 | 远程应发结果/应用处理 |
| --- | --- |
| 9000元、36个月、N | 27000元 |
| 更正为29个月、N | 22500元 |
| 5个月 / 6个月；29个月 / 30个月 | 4500 / 9000；22500 / 27000元 |
| 40000元、180个月、N | 基数30000、12个月、360000元 |
| 恰好30000元、180个月、N | 不封顶年限，450000元 |
| 40000元、36个月、N+1，上月50000元 | 应发140000元，额外部分50000元，不套补偿社平封顶 |
| 9000元、36个月、2N | 应发54000元 |
| 9000元、36个月、N+2，上月11000元 | 应发49000元 |
| 工资低于已确认最低工资 | 远程原工具不保护最低工资；应用unsupported，不展示其金额 |
| 高工资且超过12年的2N | 原工具也套12年上限，口径未确认，应用阻止输出 |

税额和到手值只展示服务返回值，受用户公告免税额度和服务能力限制，不代表税务核定。项目不实现第三方已有的税额、月份或金额算法。

离线回归：**82项通过**，包括32项原有查询/数据库/会话测试、24项SDK边界/响应回放、26项参数注入/缺项/阻断/异常与重启测试；前端构建通过。网络探针与mock测试分开记录，不把回放称作真实调用。

网页复现：新案件明确选择N、三年整、暂不提供工资与标准，应提示缺项；同案提供固定测试工资9000、最低2500、补偿社平10000、单独给定公告免税额度360000和测试说明，得到27000元；再把工龄改为两年五个月，得到22500元。N+1还需另给上月工资；撤回免税额度必须补充，不能以城市名自动补出。旧版22500.00元只作为历史结果读取，不填充新一轮结果。

真实网页案件 `bf9e0a9f-3868-47e0-a985-18dcb5db1e2a` 使用现有千问配置，已验证缺项→补参27000→工龄更正22500→N+1（上月工资11000）33500→撤回免税额度仅提示缺项。Checkpoint 保存真实 `calculate_severance_pay` tool_calls（如纠正工龄的 `call_54f30a6787ff43e19676b820`）；后端重启及浏览器刷新后历史金额、远程来源与缺项仍恢复。另以真实SDK连接不可达端口及极短超时验证 `service_error`，不返回金额；离线测试分别覆盖 unavailable、timeout、结构变化及错误返回。

同案重新明确提供固定免税额度并选择2N，真实调用 `call_65dea8f593034508b189c273` 返回45000元，未发送本方案无需的上月工资。前端的适用N月数直接展示服务字段，不把它误标为2N方案的总赔偿月数。

```powershell
uv sync --extra dev --locked
uv run pytest -q -p no:cacheprovider --basetemp .uv-cache/pytest-mcp
npm --prefix frontend run build
```


## 数据库与冗余清理记录（2026-12-05）

以下是数据库清理当时的快照；同日稍后的远程MCP联调会新建标注为固定测试数据的案件，不属于本节清理操作。

清理前逐表核对源码依赖、外键、索引和全部72条 Checkpoint、156条中间写入。`cases` 与 Checkpoint 的线程ID一一对应，共6个案件。旧 `messages` 表没有任何记录，其他表/触发器/视图没有对它的有效依赖，不存在待迁移的旧表历史数据。

| 表 | 实际用途 | 清理前行数 | 清理后行数 |
| --- | --- | ---: | ---: |
| `cases` | SQLAlchemy 管理案件元数据；id、title、created_at、updated_at | 6 | 6 |
| `checkpoints` | SqliteSaver 管理版本化状态及元信息 | 72 | 72 |
| `writes` | SqliteSaver 管理中间任务写入 | 156 | 156 |
| `messages` | 旧版本独立消息业务表，当前源码无读写 | 0 | 已删除 |
| `sqlite_sequence` | SQLite 的 AUTOINCREMENT 系统表，不是废弃业务表 | 0 | 0，保留 |

删除 `messages` 时，其专属索引 `ix_messages_case_id` 随表删除；`ix_cases_updated_at`、核心表主键索引、列、约束及 LangGraph 内部结构不变。没有重建或删除整个数据库文件，也没有修改/清理任何案件、Checkpoint、失败轮次或向量库。

先短暂停止本地后端，通过 Python `sqlite3.Connection.backup()` 备份（包含已提交 WAL 内容），并验证备份完整性和全部表指纹，再在一次显式维护事务中确认旧表仍为空并删除。清理前备份：[cases-before-messages-cleanup-20261205T050832Z.sqlite3](data/backups/cases-before-messages-cleanup-20261205T050832Z.sqlite3)。备份 SHA256 为 `519a006df7d20911cb54635080695552eb8fee85a9937bcf6f19c56af7def174`。备份目录已加入 Git 忽略；不要直接覆盖正在运行或带 WAL 的数据库进行恢复，应停服后使用 SQLite 备份接口恢复并校验。

代码只移除了以下确认无生产依赖的内容：

- [workflow.py](backend/app/service/workflow.py)：`Analyzer.run` 的旧 `previous_messages` 可选参数及人工拼接历史分支。生产调用只有 `/api/analyze → run(case)`；多轮继续走 `run_turn` 和持久化 State。
- [workflow.py](backend/app/service/workflow.py)、[knowledge.py](backend/app/service/knowledge.py)：两处不再被读取的 `self.settings` 属性；现有配置字段和模型客户端保持不变。
- 原来只服务于上述旧参数的测试，改为验证单次分析只读本次输入且不存档。新增空旧表维护后恢复和新库表清单测试。

没有发现可删除的旧消息 ORM、消息 SQL 方法或闲置后端导入；`CaseMessage` 是仍在使用的内部 dataclass，不能按名称误删。HTTP 请求/响应 Schema、路由及返回的兼容外层字段不变。

必须保留的兼容逻辑：当前1个案件的最新状态仍含4条旧字典消息；全部历史中有4条 Checkpoint 使用字典消息，`writes` 中另有6个字典消息值。因此保留 `service/cases.py` 的 `_case_message` 转换函数、工作流 `_message_role/_message_content/_message_result`、`add_messages` 和旧事实键归一化。State 的 `messages` 与已经删除的同名数据表无关；旧结果缺省 `suggestions/tool_results` 的兼容也保留。

验证结果：清理前 **54 passed**；清理后 **56 passed in 20.97s**；前端完整构建通过。测试覆盖新建案件、多轮纠正、列表/详情、后端重启恢复、旧字典 Checkpoint、查法条、工具执行、引用校验和 MCP。新库只创建 `cases/checkpoints/writes`；正常初始化遇到有未迁移消息的旧表仍原样保留，不执行 DROP。

本地后端重启后，对比全部6案的列表、详情和 OpenAPI，与清理前完全一致；核心表全部行（含 BLOB）指纹一致，`integrity_check=ok`、`foreign_key_check` 无错误。浏览器刷新验证三轮补偿历史、22500.00元及两条来源卡片仍在，旧字典消息案件的4条对话及引用也正常恢复。本次新增/续聊和工具执行回归使用临时数据库及 mock 模型，未向现有案件发送新咨询或调用远程模型。

受影响文件：`.gitignore`、`backend/app/service/workflow.py`、`backend/app/service/knowledge.py`、`tests/test_database.py`、`tests/test_flow.py`、`README.md`、`docs/PROJECT_GUIDE.md`。详细存储职责、保留依据和回归说明见 [PROJECT_GUIDE.md](docs/PROJECT_GUIDE.md#58-2026-12-05-实际数据库清理核查)。

## 接口与文档依据

- [LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api.md)：`StateGraph`、节点、边和编译调用。
- [LangGraph SQLite checkpoint](https://github.com/langchain-ai/langgraph/tree/main/libs/checkpoint-sqlite)：`AsyncSqliteSaver`以`thread_id`保存与恢复图状态。
- [阿里云百炼 OpenAI 兼容 Chat API](https://www.alibabacloud.com/help/en/model-studio/qwen-api-via-openai-chat-completions)：`ChatOpenAI` 调用聊天模型。
- [阿里云百炼 LlamaIndex Embedding 示例](https://help.aliyun.com/zh/model-studio/dashscopeembedding-in-llamaindex) 与 [Embedding API](https://help.aliyun.com/zh/model-studio/text-embedding-synchronous-api)：`DashScopeEmbedding` 对法条检索块和查询文本生成向量。项目保留自己的法条解析器与 Milvus 集合，因此不使用示例中的通用目录读取和自动切片。
