# 第三阶段：系统集成与正式切换

执行日期：2026-12-07。**本机正式运行配置已切换至 Milvus v4 和 MySQL 业务库，验收通过；v3 集合及退役资源已删除。** FastAPI 在 `127.0.0.1:8000`、前端在 `127.0.0.1:5173` 运行，未将本地验收表述为公网发布。

沿用 [第二阶段](MILVUS_KNOWLEDGE_UPGRADE.md) 的已验收语料及存储，没有重新全量 Embedding，没有修改效力策略、Chunk Size、三个 ID、Milvus Schema 或 LangGraph 七节点拓扑。

## 1. 最终运行接入

- 知识库：`labor_law_v4_1024`，434份法规、19,233父文档、19,237子块。
- 法律父文档：MySQL `legal_knowledge.legal_provisions`，按需批量读取。
- 业务数据库：MySQL `labor_business`，独立 `labor_app` 非 root 应用账号，只有该库 SELECT/INSERT/UPDATE/DELETE；数据库名授权中的下划线已转义。
- Checkpoint：继续使用原 `data/cases.sqlite3` 和官方 AsyncSqliteSaver。**不得删除该文件及活动 WAL**。
- 固定批次：`f834b0bf102aa193686c4bb67d2c5352af05e5a9df1dbaf2b604b33bd6625335`。
- 模型及切分：text-embedding-v3、1024维、1000字符、零重叠；FLAT/COSINE、中文BM25、RRF、百炼Rerank保持不变。

FastAPI 与独立 stdio MCP 各自创建并关闭异步 HTTP、AsyncMilvusClient 和 MySQL AsyncEngine。asyncmy 的池只属于当前事件循环；数据库访问使用原生异步接口，不进入 SDK 线程池，也没有同步事件循环桥接。

启动重新验证语料/证据及批次摘要，要求 storage 为 accepted、独立全量验收 all_records_equal=true 且非 pilot，并核对验收数量、Schema、模型、维度及 MySQL 实际批次/行数、Milvus实体数量。失败拒绝启动，不回退 v3。只保留拒绝误配旧集合的安全检查，没有双套运行实现。

检索顺序仍为：地域过滤 → Dense + BM25 → RRF → Rerank → provision_id保序去重 → MySQL IN批量恢复 → 父文档Top K → 完整正文预算。40个子候选大于最终父文档数；缺失父文档报完整性错误，不静默丢弃。Rerank失败保留同地域RRF结果；同步检索入口明确要求使用异步接口，不跨循环复用连接池。

## 2. 地域和引用

从 understand 已有事实提取机制中使用工作地点、工作城市、工作省份、劳动合同履行地等键。确定性地域整理使用规范省名及已审核语料的市/省映射；直辖市按省级处理。不使用IP、户籍或注册地；经济补偿参数中的城市另存为“工资标准城市”，不能自动覆盖实际工作地点。

未知只全国；省份明确加入对应省级；城市明确再加入该市。冲突或未识别收窄到全国，通过现有 missing_information/suggestions 追问。Dense和BM25使用同一表达式，SQL精确查条和 provision_id 来源访问使用等价地域条件，降级不绕过限制。

Agent `lookup_law_article` 从注入 State 事实读取地域，模型不能通过工具参数扩大范围。独立 MCP `get_law_article` 是异步只读工具，接受规范 province/city，返回 ok/not_found/ambiguous；它不推断用户地点。

新引用 ID 为 provision_id，正文来自 MySQL 有效父文档，前端显示法名、条号、地域、官方 URL 和完整有效原文入口。新增 `GET /api/law-provisions/{provision_id}`；不生成 PDF 页码或本地文件路径。

历史引用保留原来的法名、ID、正文和来源记录。`GET /api/documents/{filename}` 明确返回410；前端提示来源退役，不按相似法名自动关联新法规。历史消息和历史本地计算记录继续兼容读取。

## 3. 业务迁移与保护结果

迁移前无后端业务写入，使用 SQLite 原生 backup API 生成完整快照，校验 integrity_check，再读取实际 ORM 表。未发现额外待迁移业务表。源表事实如下：

| 表 | 迁移前SQLite | 迁移后MySQL | 核对 |
| --- | ---: | ---: | --- |
| cases | 11 | 11 | 全字段及主键一致 |
| case_turns | 5 | 5 | 请求ID、哈希、响应、状态、时间戳一致 |
| case_commits | 4 | 4 | checkpoint/turn/facts_version指针一致 |
| turn_events | 81 | 81 | 原事件ID、顺序、JSON内容一致 |

见 [business_migration.json](../evaluation/phase3/business_migration.json)。迁移在一个 MySQL 事务中使用原生 Upsert，已有主键不覆盖，随后独立比较完整规范JSON摘要；不同即回滚。隔离 MySQL 测试将同一备份重复迁移两次，内容和数量完全一致。发布后不把旧SQLite表当作持续同步源。

业务ID及幂等键使用 `utf8mb4_0900_bin`（NO PAD），保留大小写与尾随空格差异；迁移过程中检查并修正初始 PAD SPACE 列定义，实际测试 `Case`、`case`、`case ` 是三个不同请求。时间戳保留原ISO字符串，不修改时区或重新编号。仅建立原ORM需要的主键、唯一键、更新时间和案件/Turn索引。

事务与发布语义保留：数据库唯一约束仲裁请求预留；同案锁内执行；已接纳事务等待结束后才释放锁；只有响应验证后才在同一业务事务更新已发布指针、成功结果及result/done事件。失败Checkpoint仍是草稿，不发布给历史案件。数据库中断导致失败状态也暂时无法写入时，保留原异常，重启标记 interrupted，不自动重放模型调用。

**事实、多轮消息、纠正记录和图分析原本保存在Checkpoint中，并不存在独立SQLite事实/消息业务表。本轮保留这些原生状态，不为迁移制造重复表，也不将Checkpoint盲目拷贝进MySQL。**

核对 [社区MySQL Saver 3.0.0](https://pypi.org/project/langgraph-checkpoint-mysql/3.0.0/)、[依赖声明](https://github.com/tjni/langgraph-checkpoint-mysql/blob/main/pyproject.toml) 和 [AsyncMySaver源码](https://github.com/tjni/langgraph-checkpoint-mysql/blob/main/langgraph/checkpoint/mysql/asyncmy.py)：提供asyncmy支持，声明checkpoint>=2.1.2；当前项目实际为LangGraph1.2.25、checkpoint4.3.2、sqlite saver3.1.3。未验证既有SQLite序列化状态及历史指针的跨实现导入，因此不声称该组件已与当前历史库完整兼容，不新增依赖，继续使用已验证的SQLite Saver。

MySQL容器重建/重启和后端重启后，原11案、205个checkpoints、506条writes逐记录核对不变，见 [restart_and_preservation.json](../evaluation/phase3/restart_and_preservation.json)。本轮真实验收保留2个明确标记的系统集成案件，执行4轮消息后，最终数量如下：

| 数据 | 最终数量 |
| --- | ---: |
| MySQL cases / case_turns / case_commits / turn_events | 13 / 9 / 6 / 149 |
| SQLite checkpoints / writes | 241 / 614 |
| 未完成pending/running Turn | 0 |

新增记录均为本轮测试，不是迁移复制或丢失原数据。最终资源及授权见 [release_resources.json](../evaluation/phase3/release_resources.json)。

## 4. 实际验收与性能

最终全项目回归 **233 passed，99.66秒**，包括真实MySQL、Milvus、第一阶段曾未执行的Milvus覆盖以及硬中断恢复：[final_regression.xml](../evaluation/phase3/final_regression.xml)。最后补强启动验收标志检查后，运行接入、原生存储故障及生命周期专项 **18 passed**：[final_components.xml](../evaluation/phase3/final_components.xml)。前端 **4个SSE解析测试通过**，TypeScript检查和Vite构建通过。

保留/迁移原有业务、Turn、Checkpoint、并发、流式预览、异常和MCP测试，调整为异步ORM。退役测试仅涉及旧PDF/DOCX/TXT公共法规入库、v3 Schema/full_text/页码恢复、旧来源下载和只服务于旧临时SQLite部署的演示；其仍有价值的能力分别由通用文档解析、v4原生检索/全文/过滤、运行API和真实端到端测试覆盖，没有以Mock检索结果替代效果评测。

| 固定44问（标准答案未修改） | 第二阶段基线 | 本阶段首次 | 切换/重启后最终 |
| --- | ---: | ---: | ---: |
| 父文档Recall@5 | 1.0000 | 1.0000 | **1.0000** |
| 父文档MRR@5 | 0.9280 | 0.9280 | **0.9280** |
| 平均纯检索耗时 | 283.15ms | 286.94ms | **280.00ms** |
| P95 | 318.36ms | 329.19ms | **361.07ms** |

首次和最终原始结果分别见 [retrieval44.json](../evaluation/phase3/retrieval44.json)、[retrieval44_final.json](../evaluation/phase3/retrieval44_final.json)。纯检索包含真实Milvus/RRF、远程Rerank及MySQL恢复，复用已有真实查询向量缓存。最终P95比基线高42.71ms，平均值略低；没有据一次网络测量声称显著性能改善，也没有修改标准答案迎合指标。

实际验证全国、省级、深圳市及广州市互斥范围；两路原生检索都命中正确范围；完整父文档恢复及去重正确。解释（一）第三十二条仍只有审核保留的有效原第二款，已隔离失效款项和待核验附件未恢复入上下文。

真实HTTP/Agent及浏览器结果：

| 场景 | 完整响应 | 首段正文 | 结果 |
| --- | ---: | ---: | --- |
| 深圳欠薪分析、精确第三十条、SSE | 15.65s | 未单独采样 | 成功，4个真实引用 |
| 改正为广州及三个月欠薪，主动断开后同request_id重连 | 9.56s | 4.86s | 成功，保留历史轮次，无深圳市法规泄漏 |
| 并行另一案件经济补偿N试算 | 21.37s | 18.93s | 真实远程MCP成功，恢复完整法条 |
| 浏览器续问试用期第十九条 | 10.94s | 未独立计时 | 实际UI提交、进度、正文、完整引用成功 |

浏览器耗时为服务端Turn创建至提交间隔，其余为HTTP流观察耗时；不是同一测试的平均值。证据：[欠薪SSE](../evaluation/phase3/agent_wages.sse)、[纠正重连](../evaluation/phase3/agent_corrected.json)、[补偿MCP](../evaluation/phase3/agent_compensation.json)、[运行验收](../evaluation/phase3/runtime_acceptance.json)、[浏览器验收](../evaluation/phase3/browser_e2e.json)。幂等重放按同一Pydantic契约比较SSE/HTTP默认字段，重复提交不重跑图，冲突返回409。

真实stdio MCP已使用v4异步父库完成第47条查询。受控拒绝连接测试验证MySQL明确数据库错误、Milvus知识库错误且不回退；真实Rerank传输失败使用同地域RRF并恢复完整父文档。模型/MCP超时、失败发布回滚、同案串行/跨案并发、池退出和重启恢复均有回归覆盖。官方来源URL的HEAD探针返回200；这仅证明当时可访问，不代替效力审核或保证第三方网站长期可用。

本阶段没有重新全量Embedding。44问查询复用付费向量缓存；新增真实Agent问句有正常查询Embedding，聊天与Rerank也真实调用，未取得账户账单，不虚报本阶段为零费用。

## 5. 独立全量一致性与资源

正式切换后再次独立遍历MySQL父文档及Milvus实际实体，与审核产物逐字段比对，**all_records_equal=true**。无混批、缺父、孤立子块、重复逻辑主键或已排除法规/失效单元。见 [persistence_audit.json](../evaluation/phase3/persistence_audit.json)。

- MySQL完整有效父文档19,233；DATA_LENGTH=32,178,176B，INDEX_LENGTH=9,535,488B，为InnoDB页统计。
- Milvus实际实体19,237，Dense FLAT/COSINE及Sparse BM25均Finished、已索引19,237、pending=0。
- 单集合实际索引磁盘字节当前接口未提供，不以向量原始大小冒充。
- generation、law_id、provision_id、chunk_id及检索正文/父正文/地域/来源与审核数据一致。

没有放行91份待核验记录，没有修改既有部分收录边界。

## 6. 正式切换、备份和清理

实际 `.env` 与示例默认均为v4/MySQL业务库；移除PDF_DIR/DOCX_DIR/TXT_DIR/CASE_DB_PATH等失效配置，Checkpoint改用独立CHECKPOINT_DB_PATH。MySQL已纳入原Compose，重建仅MySQL服务，法律库及业务库重启持久化正常，未修改Milvus/etcd/MinIO服务或卷。

清理前备份并验证：

1. SQLite原始业务/Checkpoint全库快照，含已提交WAL内容，integrity_check成功；独立MySQL测试从备份重复迁移内容一致。
2. v3的276条全部输入字段、Dense向量、Schema、BM25 Function及索引配置导出；用官方CollectionSchema.construct_from_dict恢复到隔离临时集合，全部输入字段及Dense向量逐项一致，零Embedding；临时集合随即删除。
3. 旧本地17个文件共8,503,608B压缩备份，逐文件哈希验证；包含原六份法规、重复旧目录及旧Chroma缓存，未从旧文件重新解析、向量化或写入正式知识库；前项仅为隔离备份恢复验证。
4. 旧Git代码快照、环境配置本地备份、切换前MySQL一致性导出，以及切换后MySQL/Checkpoint快照。备份包含私有数据和配置，全部位于Git忽略的 `data/backups/phase3/`，不提交。

见 [rollback_audit.json](../evaluation/phase3/rollback_audit.json)。回滚需要停服并恢复成套旧代码/环境、SQLite快照和已验证的v3导出，不能仅将当前v4配置指向旧Schema。已验证数据恢复路径，不宣称自动无损同步本次发布之后的全部新业务写入。

已删除：

- `labor_law_v3_1024`；两个未运行的 `timeout_demo_*` 旧测试集合。Milvus最终只保留v4。
- `data/pdfs`、`data/docxs`、`data/txts`、`data/law`、`data/vector`，均先检查绝对路径及备份哈希。
- v3同步查询、文件Upsert、full_text/页码恢复及 `ingest_legacy_file` 实现。
- law_parser中无人调用的旧手工分块、文件法条解析实现，保留新版仍用的名称、条号规范化及ARTICLE_RE。
- 旧 `backend/evaluate_retrieval.py`、两个依赖旧文件入库或临时SQLite运行服务的demo；保留固定44问、历史结果及有价值回归。

清单见 [cleanup.json](../evaluation/phase3/cleanup.json)。**没有暂缓删除的v3运行依赖**。保留的SQLite是活动Checkpointer/必要备份及历史实验审计快照，不是第二套父文档库；隔离MySQL测试库保留供回归，测试后业务表为空。官方核验证据、标准化数据、许可证、原评测和审计记录均保留。

## 7. 修改文件及依赖

| 文件 | 本轮职责 |
| --- | --- |
| [config.py](../backend/app/config.py)、[.env.example](../.env.example) | 默认v4、业务MySQL、独立Checkpoint配置，去除旧目录配置，敏感字段不进入Settings repr |
| [database.py](../backend/app/database.py)、[model/case.py](../backend/app/model/case.py) | 原生异步会话、MySQL兼容字段及幂等ID精确比较；SQLite文件引擎仅供隔离测试 |
| [migrate_business.py](../backend/migrate_business.py) | 管理初始化、备份、原生Upsert迁移、全字段核对及重复执行保护 |
| [dependencies.py](../backend/app/dependencies.py)、[cases.py](../backend/app/service/cases.py) | 服务生命周期、异步ORM、保留事务/并发/发布/SSE语义 |
| [knowledge.py](../backend/app/service/knowledge.py)、[legal_storage.py](../backend/app/service/legal_storage.py) | 唯一v4实现、启动门禁、MySQL完整原文与精确来源地域过滤 |
| [regions.py](../backend/app/service/regions.py)、[workflow.py](../backend/app/service/workflow.py)、[tools.py](../backend/app/service/tools.py) | 事实地域传递、冲突追问、注入式精确查条；未增节点 |
| [routes.py](../backend/app/api/routes.py)、[schema/case.py](../backend/app/schema/case.py)、[mcp_server.py](../backend/mcp_server.py) | 原文端点、引用兼容字段、旧来源410及异步MCP |
| [App.vue](../frontend/src/App.vue) | 新版官方/父原文引用，历史失效来源提示 |
| [compose.yaml](../deploy/milvus/compose.yaml)、[部署说明](../deploy/mysql/README.md) | 独立业务账号、部署/迁移/测试与卷维护 |
| [test_phase3.py](../tests/test_phase3.py)、其余相关业务/流式测试 | 真库迁移/幂等/并发/恢复/地域/来源/MCP/故障；迁移旧同步测试并退役旧机制测试 |
| [README](../README.md)、[系统架构](SYSTEM_ARCHITECTURE.md)、[PROJECT_GUIDE](PROJECT_GUIDE.md) | 当前部署、接口与架构；独立历史 README 后续已清理，原始指标与证据保留在各功能最终报告中 |

本轮**没有新增依赖**，复用已锁定SQLAlchemy2.1.9、asyncmy0.2.18、PyMilvus2.6.17、官方Document及splitter、MCP和SQLite Saver。SQLStore、create_kv_docstore、MultiVectorRetriever及community/classic依赖没有重新引入。通用PDF/DOCX/TXT读取模块继续保留，与公共法律入库隔离。

## 8. 已知边界

地域整理依赖规范省名及已核验城市映射；未识别的地名会收窄和追问，不宣称覆盖全部口语地名。官方证据仍是既有核验时点快照；91份待核验、部分收录及后续法规修订由既有离线审核流程处理。

44问是固定小型回归集，不能代表全部法律问答质量；P95存在远程服务波动，本轮未作性能归因。账户实际账单与Milvus单集合索引字节未取得。

继续单worker；没有账户隔离，也没有跨进程案件锁。Checkpoint保留SQLite，不能因业务已迁MySQL就删除。health是存活/配置接口，不替代依赖实时健康或独立全量验收。

本轮未开发材料上传、动态路由、多Agent、多争议规划、Query Decomposition、Corrective RAG、新计算工具或工作流拓扑重构。第三阶段验收及本机切换完成后停止。
