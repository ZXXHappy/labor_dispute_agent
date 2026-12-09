# 劳动合同争议助手

Vue 3 + FastAPI + LangGraph 的多轮劳动合同争议咨询项目。覆盖解除与终止、未签书面合同、试用期、欠薪、加班、调岗降薪；工伤、社会保险待遇、劳务派遣等暂不提供专项分析。

正式架构：**MySQL 业务数据库 + MySQL 法律父文档库 + Milvus v4**。LangGraph Checkpoint 继续使用 SQLite，保留历史消息、事实纠正及已发布结果。所有分析入口共用案件 Turn 工作流，支持必要事实中断、案件理解与争议点规划；保留请求幂等、案件级串行、跨案并发及 SSE 正文预览。

## 快速启动

在项目根目录执行，使用 Python 3.11+、uv、Node.js 和 Docker Desktop：

```powershell
Copy-Item .env.example .env
# 编辑 .env：填写模型密钥及独立 MySQL 密码，不提交真实密钥。
uv sync --extra dev --locked
docker compose --env-file .env -f deploy/milvus/compose.yaml up -d --wait
```

部署新业务库或迁移已有 SQLite 业务数据时，**先停止业务写入**，再运行：

```powershell
uv run python -m backend.migrate_business --bootstrap --source data/cases.sqlite3
```

该命令在容器内使用管理权限建库/建表，运行账号仅获指定业务库 CRUD 权限。迁移前通过 SQLite backup API 备份；迁移业务表及可选附件元数据，在单个 MySQL 事务中逐字段核对，不迁移 Checkpoint；旧快照缺少附件表时按空表处理。重复执行不得覆盖已变更的业务数据；目标内容与源不一致时回滚并报错。已有正式业务数据时不要把旧快照当增量同步源重新运行。空白部署使用 `uv run python -m backend.migrate_business --bootstrap-only` 建立业务 Schema。升级附件功能的已有部署也执行一次 `--bootstrap-only`，仅补建 `case_attachments` 及索引，不重导旧数据。

```powershell
uv run uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --workers 1
cd frontend
npm install
npm run dev
```

页面：`http://127.0.0.1:5173`，API 文档：`http://127.0.0.1:8000/docs`。生产前端执行 `npm run build`，由反向代理托管并将 `/api` 转发给 FastAPI。应用目前为单进程部署，案件锁与启动中断恢复依赖这一约束；尚未实现账户隔离，不直接开放到公网。

## 数据库和知识库

- MySQL 8.4 LTS 官方 Docker 镜像，独立具名卷；开发端口仅绑定 `127.0.0.1:13306`。
- `legal_knowledge`：19,233 个完整有效父文档，SQLAlchemy/asyncmy 按需批量读取。
- `labor_business`：案件元数据、Turn 幂等账本、正式结果指针、SSE 持久化事件。非 root 账号只具有本库 CRUD 权限。
- `CHECKPOINT_DB_PATH=./data/cases.sqlite3`：LangGraph 原生 AsyncSqliteSaver。历史文件内的原业务表仅保留为旧快照，不再用于运行中的业务读写。不要删除该文件或运行时 WAL。
- `labor_law_v4_1024`：434 份合格法规，19,237 个子块；text-embedding-v3、1024 维、1000 字符、零重叠。完整条文不重复存入 Milvus。

检索链路：案件履行地域过滤 → Dense FLAT/COSINE + 中文 BM25 → RRF → 百炼 Rerank → provision_id 保序去重 → MySQL IN 批量恢复 → 父文档 Top K → 完整正文预算控制。Rerank 失败保留同地域 RRF 排名；Milvus/MySQL 失败明确报错，不回退旧知识库。

地域来自实际工作地点、劳动合同履行地等事实。未知仅全国；已知省份加入对应省级法规；已知城市再加入该市法规。冲突或未识别时收窄到全国并追问，不使用 IP、户籍或公司注册地推定地域，不把工资标准适用城市自动当作工作地点。

启动检查审核批次、独立存储验收状态、模型、维度、Schema 及两库数量。仅已通过验收的批次可运行。官方核验证据、许可证、固定上游 commit、标准化语料和既有评测均保留。新环境需要先完成同批次知识库部署和验收；普通应用启动不自动向量化或创建集合。

配置见 [.env.example](.env.example) 和 [MySQL 部署说明](deploy/mysql/README.md)。三个 ID、Schema 及切分参数未因第三阶段改变。

## 法律语料命令

```powershell
# 离线门禁，不调用 Embedding。
uv run python -m backend.ingest validate
# 独立遍历 MySQL 和 Milvus，与审核产物逐项比较，不重新 Embedding。
uv run python -m backend.ingest audit
# 复用固定44问及已缓存真实查询向量，调用真实检索/Rerank。
uv run python -m backend.evaluate_legal_v4 --output evaluation/phase3/retrieval44.json
```

重新建库时才显式使用 `ingest --pilot`、验收及全量 `ingest`。普通发布不执行重新全量 Embedding。新增或修订法规必须先完成离线核验、生成和门禁；不要直接向正式集合追加未经审核文本。

公共法规默认只读取 labor-law-cn 结构化 JSON 及必要的 Markdown。案件材料复用 [document_parser.py](backend/app/service/document_parser.py) 解析 PDF/DOCX/TXT，仅进入案件事实上下文，不写入公共法律集合。[law_parser.py](backend/app/service/law_parser.py) 仅保留新版仍使用的法名、条号及法条标题识别能力。

## API 与引用

| 接口 | 用途 |
| --- | --- |
| `GET /api/health` | 进程存活及当前数据库/集合配置；依赖验收在启动时执行 |
| `POST /api/analyze` | 兼容入口，委托同一案件服务并保存案件；成功保留原分析字段，另返回案件和轮次标识 |
| `GET /api/cases`、`GET /api/cases/{case_id}` | 案件列表及历史详情 |
| `POST /api/case-turns` | 幂等消息提交，可传 request_id；回答必要追问时同时传 clarification_id |
| `POST /api/case-turns/stream` | 持久化 Turn + SSE 进度和正文；同 request_id 可重连 |
| `GET /api/turns/{turn_id}` | 查询执行/提交状态 |
| `POST /api/turns/{turn_id}/resume` | 显式恢复当前案件的失败/受阻轮次；request_id 对恢复请求幂等 |
| `POST /api/case-attachments` | multipart 单文件上传；可带 case_id、csv_kind=payroll/attendance，首次上传可创建案件；多选由前端顺序上传 |
| `GET /api/cases/{case_id}/attachments` | 附件元数据、解析状态与来源位置，不返回 CSV 原文 |
| `GET /api/cases/{case_id}/attachments/{attachment_id}` | 案件范围及 SHA-256 校验后的原件下载 |
| `DELETE /api/cases/{case_id}/attachments/{attachment_id}` | 移除本案材料原件，保留历史元数据与审计 |
| `GET /api/law-provisions/{provision_id}` | 从 MySQL 读取完整有效原文；地方条文需传规范 province/city |
| `GET /api/documents/{filename}` | 退役接口，返回 410 并说明历史来源不可访问 |

新引用展示法规名、条号、地域、官方链接和 MySQL 正文，不伪造 PDF 页码。历史引用保持原记录，界面明确标记来源退役，不映射到名称相似的新法规。

只读 MCP：`uv run python -m backend.mcp_server`，使用同一 v4 异步生命周期；`get_law_article` 支持省/市范围。Agent 的 `lookup_law_article` 从注入的案件事实获取地域，不能由模型绕过地域限制。

计算服务已替换为 Worker Rights CN，唯一计算 MCP 使用 stdio；默认由现有官方 MCP ClientSession 启动当前 Python 解释器。支持经济补偿 N/N+1/2N、已确认欠薪本金、未签合同二倍工资差额、未休年假补付工资、标准工时制加班费，以及工资/考勤 CSV 解析。直接复用固定版本的上游 Python 函数，不重写公式、不引入其案件管理或法库。输入、适用边界、许可证和验证方式见 [Worker Rights CN 接入说明](docs/WORKER_RIGHTS_CN_INTEGRATION.md)。

## Agent 规划与受控执行

Understand 使用同一次 Pydantic 结构化输出提取事实、更新咨询目标并规划独立法律争议点。每点默认一个 Query，最多两个，第二个必须说明补充价值。模型只能引用本轮争议点下标；程序校验事实引用、重复争议点、工具能力及依赖环后，生成并尽量延续 issue_id/task_id。第二部分已接入按争议点并行检索、固定模板任务调度及工具循环。

每个 Query 继续使用原生 Dense + BM25 + RRF + Rerank，地域范围完全相同。单 Query 保留原排名；双 Query 按 provision_id 做 RRF 融合。多 Query 先取父 ID，再统一批量恢复完整原文，同一父条文可以关联多个争议点。每点仍取原 Top K=6，全案共享原有 12000 字符正文预算，按争议点轮流分配，不截断完整条文。关联保留 Query、来源、排名和检索任务 ID。

程序生成 retrieve → assessment → calculation/lookup → analysis 任务，法律依赖使用前置争议点的 analysis 结果；检索可并行，依赖结论的分析必须等待。任务状态为 pending、blocked、ready、running、succeeded、failed、skipped，保存在 Checkpoint。Analyze 调度器只允许注册工具需求经过 Choose Tools、原 ToolNode 和 Collect Tools，再回到 Analyze。补查原文必须先完成并重新复核法律前提，之后才能放行计算。责任未成立且未明确选择假设试算时暂停询问；计算成功不构成责任成立的依据。所有必要任务完成后才进入最终流式 JSON 综合，失败或预算耗尽返回 blocked，保留之前的已发布意见。

输入指纹覆盖争议点事实、材料来源、目标、Query、地域、检索配置、前置计划和相关计算参数；事实纠正后归档失效任务，保留不受影响的成功任务。工具执行键包含案件、来源 Turn、任务、能力版本和参数。既有 turn_events 保存私有 started/finished 工具凭据，补齐工具结束到 Checkpoint 的恢复窗口；凭据不经 SSE 暴露。任务调度不另建表；仅附件元数据使用独立的 case_attachments 表。

已取得 finished 凭据的任务恢复时直接复用；仅有 started 而没有确认结果时标记 outcome_unknown 并停止自动重放。不能承诺进程故障边界上的严格 exactly-once。已确认的暂时性错误在有限次数内重试；显式恢复保留成功任务，只重开失败及其下游任务。工具版本变更时沿原有节点边重新 Understand，不能重放旧服务的参数或中间结果。不同案件共享并发上限，工具调用预算在调用前检查。

两种追问同时保留：

- **必要事实**：Understand 输出阻塞问题后进入独立 `await_input` 节点，调用 LangGraph 原生 `interrupt()`。响应和 SSE 事件使用 `waiting_input`／`clarification`，不生成最终 result。前端显示必要问题并恢复输入能力；回答使用同案新 request_id 及 clarification_id，通过 `Command(resume=...)` 回到 Understand，可连续多轮。信息充分时直接分析。
- **可选建议**：最终分析继续返回原有 suggestions，点击只提示用户补充，不中断、不阻止发布。后续消息在同一案件创建新 Turn。

新客户端优先使用 `/api/case-turns/stream`。未传 clarification_id 的旧客户端可直接回答当前同案问题；传入旧问题标识会被拒绝。`/api/analyze` 的请求仍用 case 字段，额外支持 case_id/request_id/clarification_id；首次调用现在会保存案件，必要追问返回澄清响应，成功响应保留原字段并增加标识。

两种追问和任务管理沿用原表与数据库 CHECK 约束，不迁移 LangGraph 内部表：既有 case_turns 的数据库 succeeded 表示本次请求已完成接收并保存响应，服务根据响应 JSON 对外区分 succeeded、waiting_input 与 blocked。等待及受阻响应的 Checkpoint 保存在原轮次，启动时不会当成未完成请求标失败。case_commits 仍只指向最终分析；案件详情展示已接收的待答事实及计划，同时保留上一份已发布分析。失败草稿不覆盖当前事实，事实变更事件保存在 Checkpoint，保留旧值、新值和来源消息。

## 案件材料上传与分析

聊天输入框支持原生多选、上传/解析状态、发送前移除、材料勾选和历史下载。上传先创建元数据，不自动启动分析；JSON Turn 的 `attachment_ids` 是本轮选定材料的完整快照，省略沿用已有选择，空列表撤回全部。原始请求指纹包含附件选择；完成请求即使后来删除原件仍可幂等重放。附件清单和用户消息中的材料 ID 在案件重新打开后恢复。

原件存于 `CASE_ATTACHMENT_DIR`（默认 `data/attachments/`，已 Git 忽略），文件名仅为程序 UUID 加校验后的扩展名。MySQL `case_attachments` 保存案件 ID、原文件名、字节数、SHA-256、类型、解析状态、文本/位置或 CSV 摘要及删除时间。Checkpoint 保存参与本轮的可信来源快照、事实出处和计算来源绑定；工具状态仍使用原有任务模型及凭据。部署备份应同时覆盖业务 MySQL、原件目录和 Checkpoint。

```mermaid
flowchart TD
    F[Vue 多选材料] --> U[独立 multipart 上传]
    U --> V[大小/格式/数量校验与 UUID 原件存储]
    V --> D[PDF/DOCX/TXT 原解析器]
    V --> C[工资/考勤 CSV 原 MCP 解析工具]
    D --> M[MySQL 案件附件元数据]
    C --> M
    M --> T[文字 + attachment_ids 提交 Turn]
    T --> H[案件和原件哈希核对 / 有界材料快照]
    H --> A[现有 Understand + Issue Planning]
    A --> Q{缺少事实或材料冲突?}
    Q -->|是| I[原生 interrupt / resume]
    I --> A
    Q -->|否| E[原有检索与任务调度]
    E --> W[Choose Tools / Tools / Collect Tools]
    W --> E
    E --> R[最终分析 / SSE / Checkpoint / MySQL 提交]
```

材料事实使用独立 `material_facts`，程序核对附件 ID、原文位置和逐字引文，填入真实来源哈希；不是司法认定的事实。用户与材料冲突时沿原生必要追问暂停；模型引文不合法可经原有一次有限纠错，持续失败不能发布结果。CSV 摘要由程序直接关联来源，原文只从本案已校验快照注入 `CalculationInputs`，不要求用户把 CSV 再粘贴到聊天，也不允许模型自行构造行。工资用途、工时制度、计赔期间及法律责任仍由事实理解和法律分析判断。

每文件上限 10 MiB，每轮 10 个，每案保留 30 个未删除附件。上传路由使用 FastAPI 原生请求总量及 multipart 文件/字段数量限制，业务再分块校验单文件大小；FastAPI 最低版本相应设为当前锁定的 0.165。解析结果上限 40 万字符、PDF 最多 300 页、DOCX 解压总量 40 MiB；材料文本进入模型最多 16000 字符（按所选文件均分，每份最多 40 个片段），CSV 只传统计摘要。法律检索 Top K=6、完整父条文预算 12000 及 Milvus v4 保持原值。长材料当前采用前部有界片段，模型上下文标记截断，界面提示只使用有界片段；尚未实现案件材料全文检索。

删除原件或在下一轮取消勾选后，重新 Understand 会撤回以该材料为唯一依据的事实及参数，并用现有输入指纹使相关结果失效；独立有效任务仍可复用。用户另行明确确认的事实保留。技术恢复也核对材料变化，变化时沿既有边重新理解。已发布历史不会被删除动作改写；MySQL 解析内容、历史引用和 Checkpoint 中的旧材料快照仍用于审计，移除不等于历史数据彻底擦除。

边界：不提供 OCR；扫描、加密、损坏或空文本材料明确失败。DOCX 提取正文段落和顶层表格行，不承诺页眉、批注、修订或嵌套对象的完整还原。CSV 仅支持上游固定列结构（工资 `month,gross_wage`；考勤 `work_date,started_at,ended_at,break_minutes,day_type,compensatory_leave_minutes`），不支持任意 Excel 表格。未增加账户认证，案件范围校验沿用当前本地单用户部署前提，不构成多租户授权系统。独立上传未单独增加客户端上传幂等键，网络结果不明时可从案件附件列表核对后再重试。

实现入口：[附件管理](backend/app/service/attachments.py)、[材料来源和撤回](backend/app/service/materials.py)、[材料 Schema](backend/app/model/material.py)、[统一案件服务](backend/app/service/cases.py)、[Understand](backend/app/service/workflow.py)、[执行指纹](backend/app/service/execution.py)、[前端](frontend/src/App.vue)。复用依据：[FastAPI 文件上传](https://fastapi.tiangolo.com/tutorial/request-files/)、[原生请求限制](https://fastapi.tiangolo.com/advanced/request-body-limits/)、[python-docx 正文块遍历](https://python-docx.readthedocs.io/en/latest/api/document.html)。

对失败回答重试时，从已接收暂停状态通过 LangGraph 状态更新建立新的等待 task，再使用原生 resume，避免复用旧 task 的已消费回答。该步骤只重入等待节点。当前仍采用单进程案件锁；不支持多个应用进程同时执行同一 Checkpoint。AGENT_CONCURRENCY、AGENT_MAX_CYCLES、AGENT_MAX_TOOL_CALLS、AGENT_TOOL_ATTEMPTS 控制并发和预算，默认分别为 4、64、24、2。

## 验证与报告

```powershell
uv run pytest -q -p no:cacheprovider --basetemp=data/test-local
cd frontend
npm test
npm run build
```

真实集成测试需要 MySQL、Milvus 和已验收的 v4 数据。业务测试使用独立 `labor_business_test/labor_test`，法律组件使用 `legal_knowledge_test`；详见部署说明。固定44问用于真实效果回归；受控模型/故障测试只验证工程语义，不冒充效果评测。

真实模型与 MCP 样例需显式设置 RUN_LIVE_AGENT_EVAL=1；44问通过多争议点执行流程的真实检索回归需 RUN_RETRIEVAL_GOLD=1，AGENT_EVAL_OUTPUT 可指定结果 JSON。前者验证端到端模型调用，后者使用确定性规划/生成模型和真实检索，不能当作法律意见质量评测。

附件专项测试为 [test_attachments.py](tests/test_attachments.py)，常规用例使用真实文件解析器、真实 stdio MCP 和确定性模型验证任务语义；`RUN_ATTACHMENT_LIVE=1` 启用额外的真实模型+MySQL+Milvus+Embedding/Rerank+附件计算完整链路，`ATTACHMENT_EVAL_OUTPUT=evaluation/attachments_live.json` 保存本次结果。不应把跳过的真实用例报告为通过。浏览器验收另覆盖原生多选、发送前删除、SSE、技术恢复、刷新后历史附件及结果展示。

2026-12-09 附件功能验证记录：

| 验证 | 实际结果与范围 |
| --- | --- |
| 后端全量 | 开启 `RUN_ATTACHMENT_LIVE=1`、`RUN_LIVE_AGENT_EVAL=1`、`RUN_RETRIEVAL_GOLD=1`，`pytest -q --basetemp=.uv-cache/attachments-final-full -p no:cacheprovider`：329 passed，342.54 秒，无跳过 |
| 最后一次材料专项回归 | 21 passed、1 skipped，22.43 秒；这次快速回归未启用真实模型开关，跳过项已在上面的全量运行中启用并通过 |
| 前端 | `npm test`：10 passed；`npm run build`：vue-tsc 与 Vite 均通过 |
| 真实附件到最终分析 | CSV+TXT，经真实模型 qwen3.8-flash、MySQL、SQLite Checkpoint、Milvus、Embedding/Rerank 和 stdio MCP，32.15 秒，二倍工资差额 27000 元，3 个法律引用；见 [本次链路记录](evaluation/attachments_live.json) |
| 浏览器 | 原生一次选择 CSV+DOCX，显示两份解析状态，发送前删除 DOCX；CSV 与文字经 SSE 提交，首次引文校验拒绝后，通过现有恢复按钮成功完成；显示 27000 元及 4 条法律引用。刷新后案件、附件选择、结果与下载入口恢复 |
| 安全和恢复 | 真实五格式文件解析、PDF 加密/空文本、损坏/伪装格式、大小/数量/并发配额、multipart 前置限制、路径和跨案件拒绝、原件哈希、CSV 来源哈希、材料冲突 interrupt/resume、重启读取 Checkpoint、附件替换选择性重算和原请求重放均有专项测试 |

本次改动文件（保留此前已存在的架构及 MCP 升级工作，不包含那些阶段的全部历史改动）：

| 职责 | 文件 |
| --- | --- |
| 附件生命周期、来源校验 | [attachments.py](backend/app/service/attachments.py)、[materials.py](backend/app/service/materials.py)、[material.py](backend/app/model/material.py) |
| 模型和协议扩展 | [model/case.py](backend/app/model/case.py)、[model/workflow.py](backend/app/model/workflow.py)、[schema/case.py](backend/app/schema/case.py) |
| 案件入口和执行 | [routes.py](backend/app/api/routes.py)、[cases.py](backend/app/service/cases.py)、[workflow.py](backend/app/service/workflow.py)、[agent_execution.py](backend/app/service/agent_execution.py)、[execution.py](backend/app/service/execution.py) |
| 解析和运行配置 | [document_parser.py](backend/app/service/document_parser.py)、[config.py](backend/app/config.py)、[main.py](backend/app/main.py)、[exceptions.py](backend/app/exceptions.py)、[migrate_business.py](backend/migrate_business.py) |
| 前端 | [App.vue](frontend/src/App.vue)、[turns.ts](frontend/src/turns.ts)、[style.css](frontend/src/style.css) |
| 测试 | [test_attachments.py](tests/test_attachments.py)、[test_turns.py](tests/test_turns.py)、[test_database.py](tests/test_database.py)、[test_phase3.py](tests/test_phase3.py)、[turns.test.mjs](frontend/tests/turns.test.mjs)；旧测试只更新新增表后的 Schema 断言，未删除用例 |
| 部署和验证记录 | [.env.example](.env.example)、[.gitignore](.gitignore)、[pyproject.toml](pyproject.toml)、[uv.lock](uv.lock)、[README.md](README.md)、[attachments_live.json](evaluation/attachments_live.json) |

- [第三阶段发布报告](docs/KNOWLEDGE_UPGRADE_PHASE3.md)
- [当前系统架构](docs/SYSTEM_ARCHITECTURE.md)
- [第二阶段入库报告](docs/MILVUS_KNOWLEDGE_UPGRADE.md)
- [法规核验与 ID](docs/KNOWLEDGE_REVIEW_AND_IDS.md)
- [Chunk Size 实验](docs/CHUNK_SIZE_EXPERIMENT.md)
- [测试与验证产物清理记录](docs/ARTIFACT_CLEANUP.md)

备份位于 Git 忽略的 `data/backups/phase3/`。回滚须停服，使用成套旧代码、旧业务/Checkpoint 快照和已验证的 v3 数据备份；不得仅修改集合名称让当前 v4 Schema 读取旧集合。第三阶段验收通过后不再保留活动的 v3 实现。
