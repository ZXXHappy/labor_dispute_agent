> 第三阶段已于2026-12-07完成系统接入与本机正式切换，v3已在备份验证后删除。当前状态见 [第三阶段报告](KNOWLEDGE_UPGRADE_PHASE3.md)；以下保留第二阶段执行时的历史状态及验收数据。

# 第二阶段：MySQL 父文档、可靠性补强与正式全量入库

完成日期：2026-12-07。按本轮最新指令，以 **MySQL + SQLAlchemy/asyncmy** 替代 SQLStore/SQLite/MultiVectorRetriever，已完成真实小批量验证、正式全量入库和独立全量一致性验收。**运行配置仍指向 v3，未迁移案件、会话或 LangGraph Checkpoint，未发布第三阶段运行接入。**

## 1. 实际数据与参数

复用 [审核与 ID 调整](KNOWLEDGE_REVIEW_AND_IDS.md) 的原始产物及证据，未重做第一阶段治理或切分参数搜索。入库前及独立验收时均重新执行完整语料与证据门禁。

| 项目 | 实测结果 |
| --- | --- |
| 固定上游 | labor-law-cn `751786201059a55816177936c358f6419e6801a6` |
| 上游全部 / 有效候选 / 官方补充 | 780 / 524 / 1 |
| 合格 / 待核验 / 明确排除 | **434 / 91 / 256** |
| 合格全国 / 省级 / 市级法规 | **76 / 289 / 69** |
| MySQL 实际完整父文档 | **19,233**（法条 19,123，非条文原文单元 110） |
| Milvus 实际子块 | **19,237** |
| 切分 | 1000 字符、零重叠，沿用官方 RCS、中文分隔符及上下文前缀 |
| Embedding | text-embedding-v3，1024 维 |
| 检索 | Dense FLAT/COSINE + 中文 BM25 + RRF + qwen3-rerank |
| 新集合 | `labor_law_v4_1024`，collection_id=470929626973068198 |
| 审核批次摘要 | `f834b0bf102aa193686c4bb67d2c5352af05e5a9df1dbaf2b604b33bd6625335` |

law_id、provision_id、chunk_id 均未改变；原始 [catalog.json](../data/legal_v4/catalog.json)、[provisions.json](../data/legal_v4/provisions.json)、[chunks.jsonl](../data/legal_v4/chunks.jsonl)、[issues.jsonl](../data/legal_v4/issues.jsonl)、[statistics.json](../data/legal_v4/statistics.json) 继续作为可审计、可重建来源。当前仅收录核验后的有效单元；目录中部分收录法规不冒称全文齐备。

## 2. MySQL 部署与隔离

MySQL 纳入 [现有 Compose](../deploy/milvus/compose.yaml)，仅新增服务及独立具名卷，未改 Milvus/etcd/MinIO 的服务配置、卷或端口。官方镜像为 `mysql:8.4`，固定摘要 `sha256:dda33f32f0a2dce4cdbf3ffc3ea4db2a99d8f3fa4f22ad41986995f5b9fa46e5`，实际服务器 **8.4.13**。

使用 InnoDB、utf8mb4、256M buffer pool、100 连接上限、16M packet、健康检查和重启策略。本机 3306 无法绑定，选择 **127.0.0.1:13306**，未向外网暴露。数据卷 `labor-dispute-milvus_mysql`；容器重启并因镜像摘要固定而重建后，881 个演练父文档逐字段摘要与重启前完全相同，见 [restart_persistence.json](../evaluation/mysql_v4/restart_persistence.json)。

法律库为 `legal_knowledge`，隔离测试库为 `legal_knowledge_test`，使用环境变量配置的非 root 应用账号。账号只有两个指定数据库的权限，没有全局管理权限；授权中的下划线已转义，不扩大成其他数据库名的通配权限。密码存于被 Git 忽略的本地 `.env`，未写入源码、示例配置或报告。root 仅用于首次初始化及管理。

未来业务数据库可复用该 MySQL 服务，但应另建数据库及授权；本轮不建立案件表、不迁移任何 SQLite 用户数据。部署、改密和重启说明见 [deploy/mysql/README.md](../deploy/mysql/README.md)。已有卷改密须显式管理操作，不能靠改环境变量或删卷重建。

## 3. 父文档表与异步检索

[legal_storage.py](../backend/app/service/legal_storage.py) 使用 SQLAlchemy 原生 Table、异步 Engine、事务及 MySQL `INSERT ... ON DUPLICATE KEY UPDATE`，没有通用 DocStore、自建连接池或 Repository 框架。

| 字段/索引 | 设计 |
| --- | --- |
| provision_id | CHAR(64)，主键，ASCII/`ascii_bin` |
| law_id | VARCHAR(128)，ASCII/`ascii_bin`，独立索引 |
| generation | CHAR(64)，仅审核批次绑定，不是法规历史版本 |
| text | TEXT，保存完整有效父文档原文，不含检索前缀 |
| text_sha256 | 原文一致性校验 |
| 常用列 | 法规名称/简称、条号及规范键、条号序号、单元类型、locator、章/节/标签、地域、来源 |
| extra | JSON，保存其余灵活元数据 |
| 精确查询索引 | `(law_name, number_key)`；来源文件作为同一查询的附加条件，不盲目增加来源/地域索引 |

标识只允许无空白 ASCII，配合二进制排序规则区分大小写并排除 PAD SPACE 歧义；真实测试验证大小写不同的主键可分别保存。没有用法名或日期替代 ID，也没有重新生成法规版本哈希。

父文档每 **250 条一事务**批量 Upsert，重复写入不增加逻辑记录。通过原生连接池（默认 4，max_overflow=0）、pool_pre_ping、1800 秒连接回收及显式 `await dispose()` 管理生命周期。父库引擎和案件 SQLite 引擎完全独立。

检索顺序保持：地域过滤 → Dense/BM25 → RRF → Rerank → provision_id 保序去重 → MySQL 原生 IN 批量读取 → 保持原排名 → 父文档 Top K → 上下文预算。40 个子候选通常只发一条父文档 SELECT；恢复缺失父文档会报完整性错误，不静默丢失。真实 SQL 事件计数测试确认一次批量查询，避免 N+1。

新版对外使用 `asearch/asearch_with_trace/aget_article/aarticle_sources`，不跨事件循环桥接 asyncmy。旧版同步服务继续使用既有 v3 实现；第三阶段需接入异步父库及来源访问。没有把 asyncmy 调用塞进同步 SDK 线程池。

## 4. 依赖及修改文件

| 文件 | 变更 |
| --- | --- |
| [compose.yaml](../deploy/milvus/compose.yaml)、[init-test-db.sh](../deploy/mysql/init-test-db.sh) | 官方 MySQL 服务、独立卷、本机端口、健康检查及限定测试库授权 |
| [.env.example](../.env.example)、[config.py](../backend/app/config.py) | MySQL 环境变量、连接池大小、Embedding RPM/TPM；没有真实密码 |
| [legal_storage.py](../backend/app/service/legal_storage.py) | 替换 SQLStore 为 SQLAlchemy/asyncmy 表、批量 Upsert、按排名恢复及精确查条 |
| [knowledge.py](../backend/app/service/knowledge.py) | 移除 MilvusChildStore/MultiVectorRetriever，保留原生混合检索及异步 Rerank，接入 MySQL 恢复；保留 v3 防写保护 |
| [embedding_ingestion.py](../backend/app/service/embedding_ingestion.py) | aiolimiter 限流、tenacity 有限重试、原子状态/向量缓存及损坏恢复 |
| [legal_ingestion.py](../backend/app/service/legal_ingestion.py)、[ingest.py](../backend/ingest.py) | 异步批量管道、同批次校验、稳定主键恢复、两库独立全量验收 |
| [evaluate_legal_v4.py](../backend/evaluate_legal_v4.py) | 复用固定44问、真实向量和检索，地域/精确查条/原生两路检索探针 |
| [test_legal_storage.py](../tests/test_legal_storage.py)、[test_embedding_ingestion.py](../tests/test_embedding_ingestion.py)、[test_mysql_resume.py](../tests/test_mysql_resume.py) | MySQL 真库、限流/真实HTTP429、缓存、事务、跨进程硬中断与重复入库测试 |
| [mysql_resume_process.py](../tests/mysql_resume_process.py) | 测试专用实际硬退出子进程，仅允许隔离测试数据库和集合 |
| [README](../README.md)、[部署说明](../deploy/mysql/README.md)、[语料说明](../data/legal_v4/README.md) | 更新技术选型、运行边界与复现命令 |

新增/提升为直接依赖：**asyncmy 0.2.18、aiolimiter 1.3.0、tenacity 9.2.1**（tenacity 已是既有依赖链中的组件）；继续复用 SQLAlchemy **2.1.9**、PyMilvus **2.6.17**、Document 和 RecursiveCharacterTextSplitter。锁定版本见 [uv.lock](../uv.lock)。

全项目实际引用检查后移除 `langchain-community`、`langchain-classic` 及其 SQLStore/create_kv_docstore/MultiVectorRetriever 执行代码，不再有相关包的 sunset 警告。原切分实验执行脚本退役，保留全部实验语料、结果、回执及历史 SQLite 快照供审计；没有再维护旧父库实现，也未重做 Chunk Size 搜索。

## 5. Embedding 与续传可靠性

- 复用已有 BailianEmbeddings/DashScopeEmbedding；每批最多 10 文本、7500 UTF-8 字节，1～4 个任务并发。
- 使用共享 aiolimiter，RPM 为匀速请求限制，TPM 按 UTF-8 字节保守预留、采用漏桶容量控制；默认 RPM=600、TPM=1,200,000，允许配置。每次重试重新计入。限流是单次入库进程级，不宣称账户跨进程全局限流。
- 429、超时和临时服务错误最多尝试 4 次，指数退避加抖动；401 等永久错误不重试。Milvus 批次 Upsert 最多 3 次，已提交但响应丢失时按同一主键重写。
- 精确文本缓存键包含模型、维度、文档/查询类型及完整输入，NPZ 另存身份与向量校验和，读取验证维度、有限值和校验和。临时文件 fsync 后原子替换；硬退出留下的未提交临时文件不会被当作成功缓存。
- 损坏缓存自动删除并重新计算；先保存实际请求回执再提交缓存。状态文件同样原子替换。远端请求成功但本地提交前发生硬退出，仍可能需要重算，不能承诺付费调用恰好一次。
- 重跑先查询 Milvus 已有 chunk_id，跳过成功实体；MySQL 批次事务及原生 Upsert 确保逻辑无重复。拒绝与审核摘要、模型、维度、数据库或集合不一致的批次。
- 两库不做分布式事务。中断期间可以暂有父文档多于子块，但状态不能冒充已验收；恢复后独立遍历两库且逐项一致，才标记 accepted。一次任务失败停止派发新批次，让已发出的其他付费请求完成并落缓存。

正式全量首轮加载 **368.022 秒**，演练加载约 **6.995 秒**，不含后续独立审计、检索评测和测试耗时。全量重复执行约 **8.83 秒**，新增子块为零，付费回执文件摘要不变，见 [repeat_ingestion.json](../evaluation/mysql_v4/repeat_ingestion.json)。

### 实际用量及费用

直接复用之前已验证的 **881 个相同检索文本向量**，仅对剩余 **18,356 个文本**调用真实接口（演练新增3个，正式全量新增18,353个）。本阶段成功 Embedding 请求 **1,846 次**，供应商返回实际用量 **1,738,379 Token**；正式全量无429或重试，损坏缓存恢复由故障测试覆盖。

按核对的 [text-embedding-v3 官方公开同步价](https://help.aliyun.com/zh/model-studio/text-embedding-v3) 0.5 元/百万 Token，计算约 **0.8691895 元**。这不是账户实际扣费；免费额度、折扣及账单不可访问，不能据此填零或宣称实际已扣该金额。Query 使用先前真实向量缓存，Rerank 继续真实调用；Rerank 适配器不提供计费回执，其费用未取得。

用量摘要见 [embedding_usage_summary.json](../evaluation/mysql_v4/embedding_usage_summary.json)，实际请求回执见 [embedding_usage_v2.jsonl](../data/legal_v4/embedding_usage_v2.jsonl)。旧阶段演练和切分实验用量另保留，未重复算成本阶段新请求。

## 6. 小批量、全量及真实检索验收

小批量选择原44问实验的完整法规，并加入非条文单元和已处理部分废止条文，共 **881 父文档/884 子块**。SQLAlchemy Upsert、异步批量读取、排序、地域、部分失效隔离及原生 Dense/BM25/RRF/Rerank 均通过，之后才开始全量。

| 44问真实回归 | 小批量 | 正式全库 |
| --- | ---: | ---: |
| 父级 Recall@5 | 1.0000 | **1.0000** |
| 父级 MRR@5 | 0.9432 | **0.9280** |
| 平均耗时 | 265.26 ms | **283.15 ms** |
| P95 耗时 | 283.91 ms | **318.36 ms** |
| 真实 Rerank / 完整父文档恢复 / 去重 | 通过 | 通过 |

完整名次及候选见 [pilot_retrieval.json](../evaluation/mysql_v4/pilot_retrieval.json)、[full_retrieval.json](../evaluation/mysql_v4/full_retrieval.json)。耗时包含 Milvus、RRF、实际 Rerank 和 MySQL 恢复，使用统一的真实 Query 向量缓存；不把时延变化归因于数据库性能。

扩库后 q10 的固定标准法条由第2降至第3，q44 由第1降至第2，其余题名次不变。44问全部仍命中前五。长条 >300 字符子集14问 Recall=1.000、MRR=0.9643；>1000 子集5问 Recall=1.000、MRR=0.9000，见 [long_retrieval.json](../evaluation/mysql_v4/long_retrieval.json)。没有为追平小库 MRR 改标准答案、切分参数或开展新搜索。

地域未知只全国；省份已知只增加对应省级；城市已知只增加对应市级。真实测试覆盖广东省、深圳市、广州市互相排除，以及其他省份排除；Dense 与 BM25 采用同一过滤表达式。精确查询支持规范法名和中文/阿拉伯条号，数据来自 MySQL 原文表。

完整门禁禁止待核验、历史、废止、未来版本和失效单元写入。解释（一）第三十二条仅恢复有效的原第二款；最低工资规定的3个待核验附件单元不在父库或子块中。入库前校验原产物与官方证据哈希，之后独立全量遍历 MySQL 和 Milvus，每条比较 ID、完整正文/检索正文、地域、来源及批次：**无孤立子块、缺失父文档、重复逻辑主键或混批记录**。

全量实体验收见 [persistence_audit.json](../data/legal_v4/persistence_audit.json)，状态见 [storage.json](../data/legal_v4/storage.json)。只有上述独立一致性验收成功后状态才为 accepted；这表示数据验收，不代表正式服务已经切换。

## 7. 实际资源与回归

| 资源 | 实测/说明 |
| --- | --- |
| MySQL 实际行数 | 19,233，SELECT 全表核对；不使用估算 TABLE_ROWS 代替 |
| InnoDB DATA_LENGTH | 32,178,176 B |
| InnoDB INDEX_LENGTH | 9,535,488 B；information_schema 页统计，不宣称等于整个 Volume 文件大小 |
| Milvus 实际实体/统计行数 | 19,237 / 19,237 |
| Dense 索引 | FLAT/COSINE，19,237 行已索引，Finished，pending=0 |
| Sparse 索引 | SPARSE_INVERTED_INDEX/BM25，19,237 行已索引，Finished，pending=0 |
| Dense 原始向量估算 | 78,794,752 B（19,237×1024×4），不是索引实际磁盘大小 |
| 单集合索引实际磁盘字节 | 当前接口未返回，未取得；不以向量原始大小冒充 |
| 容器内存快照 | MySQL约500.6MiB，Milvus约454.9MiB；为一次 Docker stats 快照，不是最低资源或峰值承诺 |

全套 **236 项通过**，含真实 MySQL 和既有 Milvus 回归：[regression.xml](../evaluation/mysql_v4/regression.xml)。最后补充受控 ID 空白拒绝、测试库保护及新版真实 Rerank 传输失败降级后，存储/可靠性/硬中断专项 **8 项通过**：[final_components.xml](../evaluation/mysql_v4/final_components.xml)。降级探针恢复 MySQL 完整父文档并保持深圳地域限制，不算入44问准确率。

硬退出测试使用实际 MySQL、Milvus 和已付费缓存，分别在 MySQL 提交后、Milvus 第一个批次提交后 `os._exit`，退出码86/87；新进程重新入库后完整验收通过，再重跑无重复且零额外付费，见 [hard_resume.json](../evaluation/mysql_v4/hard_resume.json)。真实本地 HTTP 429 经官方 DashScope SDK 传递，验证4次上限；不把受控故障响应当成真实检索效果。MySQL 测试还验证事务回滚、二进制 ID、一次 IN 查询及池关闭。

独立保护核对见 [final_resources.json](../evaluation/mysql_v4/final_resources.json)：案件库文件摘要未变，cases=11、case_turns=5、case_commits=4、checkpoints=205；v3 的276个实体及文本摘要未变。隔离故障测试集合已删除，MySQL 测试表为空。

## 8. 阶段边界与剩余事项

当前仍运行 `labor_law_v3_1024`，未切换应用依赖或删除 v3，未迁移 SQLite 案件、会话或 Checkpoint。旧文件和旧法条解析中仍为 v3 运行服务的代码暂留；SQLStore 父库实现及相关依赖已完全移除。第三阶段再处理运行接入、MCP异步查条、来源访问、发布及最终旧资源下线。

91份待核验和13部部分收录法规的既有边界不变；本轮没有凭数量或缺日期放宽实质效力/地域条件。官方证据为固定审核时点快照，今后修订需重新审核和重建，不提供历史适用分析。

本阶段未开发材料上传、Agent地域识别、多争议规划、Query Decomposition、Corrective RAG、新计算工具或 LangGraph 拓扑重构。44问属于小型固定回归集，不等于全库法律语义质量保证；MRR的轻微下降、Rerank账单及独立索引磁盘字节未取得均已如实记录。

**第二阶段完成，停在正式运行接入之前，等待第三阶段指令。**
