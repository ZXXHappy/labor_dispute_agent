# 测试与验证产物清理结果

日期：2026-12-07。范围仅为已完成开发留下的临时产物和重复文档，不改变业务功能、运行配置或正式测试。

## 清理结果

删除 **190 个明确目标，共 13,904 个文件，逻辑大小 1,579,726,022 bytes（约 1.47 GiB）**。这是文件逻辑大小之和，不等同于实测磁盘可用空间增量。删除前已检查 Git 状态、脚本内容、正式代码/测试/部署/文档引用及目标解析路径；没有按名称中包含 test/check/verify 直接删除。

| 类别 | 删除内容及原因 |
| --- | --- |
| 一次性开发脚本 | 32 个；旧源码替换、文档修补、临时探针及历史联调入口，已无正式调用；保留结果 JSON |
| pytest 临时目录 | 100 个、13,724 个文件；确认是 tmp_path 夹具、测试数据库、复制语料、向量样本及 pytest 缓存，不是活动业务数据库 |
| 历史开发日志 | 32 个；旧服务/阶段联调日志，最终结构化验收证据保留；当前前端日志保留 |
| 冗余过程文档 | 旧 README 快照、初始第一阶段过程报告，以及缓存中的第三方 README 和生成的旧 README 片段 |
| 中间测试结果 | 6 份重跑 XML；最终完整回归与组件验收 XML 保留 |
| 重复中间数据 | 3 份 JSON；内容已包含在最终持久化审计、重启验收或性能结果中 |
| 一次性 SQL | 已执行的业务 ID 排序规则校正脚本；正式 ORM 定义、迁移工具及实际验收记录保留 |
| 退役实验数据库 | 3 份 SQLStore SQLite，共 7,593,984 bytes；各 878 个父文档的正文和全部元数据逐条等于对应保留的 provisions.json，可完整重建 |
| 可重建缓存 | Ruff 缓存及 8 个 Python 字节码目录，包含已退役验证脚本的残留字节码 |

旧第一阶段报告中的基线数量、关键测试结果及策略更替已归入 [审核与 ID 最终报告](KNOWLEDGE_REVIEW_AND_IDS.md)，原始基线和核验证据未删。删除旧 README 后更新 [项目入口](../README.md)、[发布报告](KNOWLEDGE_UPGRADE_PHASE3.md) 和 [语料说明](../data/legal_v4/README.md) 的引用；更新 [切分实验报告](CHUNK_SIZE_EXPERIMENT.md) 说明已移除重复 SQLStore 快照。未改写原始实验结果或计费回执。

## 保留的最终报告与证据

- [第三阶段系统发布与最终验收](KNOWLEDGE_UPGRADE_PHASE3.md)：正式切换、业务迁移、233 项回归、44 问及完整 Agent 性能；原始证据在 [phase3/](../evaluation/phase3/)。
- [第二阶段 MySQL/Milvus 全量入库](MILVUS_KNOWLEDGE_UPGRADE.md)：实际规模、Embedding 用量/费用、续传、完整一致性及性能基线；原始证据在 [mysql_v4/](../evaluation/mysql_v4/)。
- [Chunk Size 最终对照实验](CHUNK_SIZE_EXPERIMENT.md)：300/500/1000 对照、44 问答案、配置、Token/费用及选择依据；三组标准化 JSON、共享向量缓存、回执和逐题排名在 [chunk_size/](../evaluation/chunk_size/)。
- [法规审核与三个 ID](KNOWLEDGE_REVIEW_AND_IDS.md)：434 部法规、155 份恢复清单、剩余待核验原因、稳定标识及质量门禁；[review_adjustment/](../data/legal_v4/review_adjustment/)、[evidence/](../data/legal_v4/evidence/) 和许可证保留。
- [领域解耦审计](DOMAIN_DECOUPLING_AUDIT.md)、[上游数据集审计](LABOR_LAW_DATASET_AUDIT.md)：源码/数据结构和质量审计的最终结果，保留历史适用时点，不作为当前运行配置。
- [正文流式最终验证](ANALYSIS_TEXT_STREAM.md)、[外部超时验证](EXTERNAL_TIMEOUTS.md)、[Turn 持久化结果](TURN_PERSISTENCE.md)：各功能最终行为、性能及工程边界，保留对应 evaluation JSON。
- [异步化结果](ASYNC_STEP1.md)、[案件并发结果](CASE_CONCURRENCY_STEP2.md)、[SSE/断线恢复结果](STREAMING_STEP4.md)：分别包含独立功能的最终实测与复现说明，并非重复重跑日志，保留原始阶段时点。
- [早期 Chroma/Milvus 对照结果](../evaluation/REPORT.md)：独立历史实验的最终结果；12 问、旧基线和排名保留，不当作当前部署说明。
- [系统架构](SYSTEM_ARCHITECTURE.md)、[项目 README](../README.md)、[MySQL 部署说明](../deploy/mysql/README.md)：正式项目文档保留。

正式工具也保留：[入库/门禁入口](../backend/ingest.py)、[44 问评测入口](../backend/evaluate_legal_v4.py)、[官方证据采集](../backend/verify_legal_sources.py)、[可重复业务迁移](../backend/migrate_business.py)。[硬中断子进程助手](../tests/mysql_resume_process.py) 和 [超时受控服务](../tests/timeout_support.py) 被正式测试调用，未误删。项目已有依赖仍被运行代码或正式测试使用，未调整依赖、锁文件或环境变量。

## 暂时保留的疑问项

- [源码学习指南](PROJECT_GUIDE.md) 含独有的详细数据流、教学案例和历史解释，无法简单判定为冗余过程报告；保留，当前运行架构以系统架构文档为准。
- `.uv-cache/async-before.json`、`.uv-cache/milvus-cases-before.json`、`.uv-cache/database-cleanup/` 中的审计/前后 HTTP JSON，以及 `.uv-cache/shebao/` 中的发现、探针、网页轮次和失败 JSON：可能包含唯一的旧案快照、原始协议 Schema 或真实验证证据，未删。
- `.uv-cache/analysis-stream-*`、`.uv-cache/timeout-demo-*`、`.uv-cache/milvus-browser/`：含独立 SQLite/WAL 数据或旧浏览器材料，尚未证明所有内容能由保留证据重建，暂保留。
- `.pytest_cache/` 当前读取报 WinError 5，未更改 ACL 或强制接管目录。
- [前端输出日志](../data/tools-frontend.log) 和 [错误日志](../data/tools-frontend-error.log) 近期仍有写入，未确认停用，保留。
- [数据备份](../data/backups/)、官方刷新证据、审核基线、原始付费向量缓存和调用回执全部保留。备份与部分缓存仍由正式回归/回滚流程引用，不能视为一次性测试垃圾。
- `.uv-cache/` 中 uv 原生包缓存、`.venv/`、前端依赖及构建目录保留，避免影响现有环境和服务。

## 清理后验证

| 检查 | 实际结果 |
| --- | --- |
| 源码/正式测试/部署/依赖/运行配置/正式语料/备份哈希核对 | 清理前记录 20,329 个文件；零缺失，仅语料 README 文档按计划更新；其余 20,328 个文件 SHA256 不变，含活动 SQLite 主文件/WAL/SHM |
| 正式 pytest 收集 | 清理前后均 233 项；仅收集不执行数据库集成测试 |
| 轻量后端回归 | 10 passed，2.40 秒：通用文档读取、缓存损坏、限流/429 有限重试、地域过滤；临时文件位于系统唯一临时目录并在退出时删除 |
| 前端测试 | 4 passed；不重建或覆盖现有 dist |
| 核心模块导入 | FastAPI、配置、知识库、父存储、入库、文档解析、工作流、MCP、评测/迁移/证据工具共 12 个模块导入成功；未执行 lifespan |
| Python 语法 | 62 份正式源码/测试通过 AST 解析，无写入字节码 |
| 运行配置只读检查 | labor_law_v4_1024；labor_business；text-embedding-v3，1024 维，与清理前配置文件一致 |
| 新增断链 | 被删除路径没有残留 Markdown 链接；保留的历史报告可能仍描述当时已退役入口，不据此恢复旧实现 |
| Git 检查 | diff --check 通过；以开始时 Git 状态及文件哈希区分既有开发变更与本次清理，正式源码/测试无新增修改或删除 |
| 在线只读检查 | 前端 127.0.0.1:5173 返回 200；后端 127.0.0.1:8000 连接失败（禁用环境代理后相同），本次未启停服务，未据此声称完成在线系统验收 |

本次未调用付费 API、未入库、未连接 MySQL/Milvus 执行维护命令、未清空或重建任何数据库/集合，未修改案件、会话或 Checkpoint。清理前已存在的源码变更及删除（旧评测/演示入口）保持原状，不计入本次 190 个目标。

## 逐项删除清单

目录条目代表删除其已确认用途的整个临时目录及其生成文件；正式测试源码均保留。以下路径以仓库根目录为基准，已删除路径以代码格式列出。

### pytest 临时目录（100 个）

- `data/test-domain-baseline-20261207-a/`
- `data/test-domain-pytest-cache/`
- `data/test-domain-validation-20261207-a/`
- `data/test-embedding-reliability/`
- `data/test-legal-phase1-20261207/`
- `data/test-legal-phase1-cache/`
- `data/test-legal-phase1-final-20261207/`
- `data/test-legal-phase1-final-cache/`
- `data/test-legal-phase1-release-20261207/`
- `data/test-legal-phase1-release-cache/`
- `data/test-legal-phase1-smoke-20261207/`
- `data/test-legal-phase1-smoke-cache/`
- `data/test-mysql-components-v2/`
- `data/test-mysql-components-v3/`
- `data/test-mysql-final-components/`
- `data/test-mysql-final-v4/`
- `data/test-mysql-hard-resume/`
- `data/test-mysql-phase2-full-regression/`
- `data/test-mysql-preflight/`
- `data/test-phase1-final/`
- `data/test-phase2-final/`
- `data/test-phase2-unit/`
- `data/test-phase3-a/`
- `data/test-phase3-accepted/`
- `data/test-phase3-b/`
- `data/test-phase3-c/`
- `data/test-phase3-conflict/`
- `data/test-phase3-d/`
- `data/test-phase3-faults/`
- `data/test-phase3-final-components/`
- `data/test-phase3-lifecycle/`
- `data/test-phase3-native/`
- `data/test-phase3-prepublish/`
- `data/test-phase3-release3/`
- `data/test-reassessment-cache/`
- `data/test-reassessment-focused/`
- `data/test-reassessment-regression/`
- `data/test-review-final-corpus/`
- `data/test-review-final-v1/`
- `data/test-review-ids-20261207/`
- `data/test-review-milvus-v1/`
- `data/test-review-regression-v2/`
- `data/test-review-regression-v3/`
- `data/test-run-stage1/`
- `data/test-tools-stage1/`
- `data/pytest-cache-mysql/`
- `data/pytest-cache-review/`
- `.uv-cache/pytest-async-all/`
- `.uv-cache/pytest-async-baseline/`
- `.uv-cache/pytest-async-concurrent/`
- `.uv-cache/pytest-async-first/`
- `.uv-cache/pytest-async-milvus-final/`
- `.uv-cache/pytest-async-offline-final/`
- `.uv-cache/pytest-async-resources/`
- `.uv-cache/pytest-async-resources2/`
- `.uv-cache/pytest-case-concurrency-all/`
- `.uv-cache/pytest-case-locks/`
- `.uv-cache/pytest-cleanup-after/`
- `.uv-cache/pytest-cleanup-before/`
- `.uv-cache/pytest-mcp-contract-final/`
- `.uv-cache/pytest-mcp-existing/`
- `.uv-cache/pytest-mcp-final/`
- `.uv-cache/pytest-mcp-full/`
- `.uv-cache/pytest-mcp-guard-final/`
- `.uv-cache/pytest-mcp-new/`
- `.uv-cache/pytest-mcp-release/`
- `.uv-cache/pytest-milvus-final/`
- `.uv-cache/pytest-milvus-first/`
- `.uv-cache/pytest-milvus-integration/`
- `.uv-cache/pytest-milvus-long/`
- `.uv-cache/pytest-milvus-offline/`
- `.uv-cache/pytest-milvus-second/`
- `.uv-cache/pytest-milvus-shared/`
- `.uv-cache/pytest-partial-core-boundaries-01/`
- `.uv-cache/pytest-partial-core-contracts-01/`
- `.uv-cache/pytest-partial-core-initial-01/`
- `.uv-cache/pytest-preview-core-full-01/`
- `.uv-cache/pytest-stream-all/`
- `.uv-cache/pytest-stream-final/`
- `.uv-cache/pytest-stream-final-fixed/`
- `.uv-cache/pytest-stream-initial/`
- `.uv-cache/pytest-stream-lifespan/`
- `.uv-cache/pytest-stream-unit/`
- `.uv-cache/pytest-text-contract-01/`
- `.uv-cache/pytest-text-contract-02/`
- `.uv-cache/pytest-text-final-01/`
- `.uv-cache/pytest-text-full-01/`
- `.uv-cache/pytest-text-initial-01/`
- `.uv-cache/pytest-timeouts-20261207a/`
- `.uv-cache/pytest-timeouts-20261207b/`
- `.uv-cache/pytest-timeouts-20261207c/`
- `.uv-cache/pytest-timeouts-final-20261207/`
- `.uv-cache/pytest-timeouts-full-20261207/`
- `.uv-cache/pytest-tools-final/`
- `.uv-cache/pytest-turns-adjusted/`
- `.uv-cache/pytest-turns-extended/`
- `.uv-cache/pytest-turns-final/`
- `.uv-cache/pytest-turns-initial/`
- `.uv-cache/pytest-turns-new/`
- `.uv-cache/pytest-turns-offline/`

### 一次性脚本（根缓存 27 个）

- `.uv-cache/analysis_preview_before.py`
- `.uv-cache/async_before.py`
- `.uv-cache/async_live.py`
- `.uv-cache/async_restart_probe.py`
- `.uv-cache/async_workflow.py`
- `.uv-cache/chroma_baseline.py`
- `.uv-cache/finalize_milvus_docs.py`
- `.uv-cache/fix_async_test_clients.py`
- `.uv-cache/measure_preview.py`
- `.uv-cache/migrate_async_tests.py`
- `.uv-cache/milvus_analyzer.py`
- `.uv-cache/milvus_browser_setup.py`
- `.uv-cache/milvus_outage.py`
- `.uv-cache/milvus_recovered.py`
- `.uv-cache/probe_analysis_stream.py`
- `.uv-cache/probe_local_http.py`
- `.uv-cache/probe_partial_core.py`
- `.uv-cache/probe_real_mcp_stream.py`
- `.uv-cache/probe_shebao_connect.py`
- `.uv-cache/replace_knowledge.py`
- `.uv-cache/simplify_preview.py`
- `.uv-cache/turn_migration_probe.py`
- `.uv-cache/update_async_docs.py`
- `.uv-cache/update_milvus_docs.py`
- `.uv-cache/update_milvus_tests.py`
- `.uv-cache/validate_milvus_live.py`
- `.uv-cache/verify_stream_live.py`

### 一次性脚本（子目录 5 个）

- `.uv-cache/shebao/finalize_docs.py`
- `.uv-cache/shebao/real_failure_check.py`
- `.uv-cache/shebao/update_guide.py`
- `.uv-cache/shebao/update_readme.py`
- `.uv-cache/database-cleanup/clean_empty_messages.py`

### 旧开发日志（28 个）

- `.uv-cache/async-api-error.log`
- `.uv-cache/async-api.log`
- `.uv-cache/milvus-api-error.log`
- `.uv-cache/milvus-api.log`
- `.uv-cache/milvus-final-api-error.log`
- `.uv-cache/milvus-final-api.log`
- `.uv-cache/stream-api-error.log`
- `.uv-cache/stream-api.log`
- `.uv-cache/text-stream-card-error.log`
- `.uv-cache/text-stream-card.log`
- `.uv-cache/text-stream-live-error.log`
- `.uv-cache/text-stream-live.log`
- `.uv-cache/timeout-demo-error.log`
- `.uv-cache/timeout-demo.log`
- `.uv-cache/timeout-ui-error.log`
- `.uv-cache/timeout-ui.log`
- `.uv-cache/turn-api-error.log`
- `.uv-cache/turn-api.log`
- `.uv-cache/shebao/backend-error.log`
- `.uv-cache/shebao/backend-final-error.log`
- `.uv-cache/shebao/backend-final.log`
- `.uv-cache/shebao/backend-release-error.log`
- `.uv-cache/shebao/backend-release.log`
- `.uv-cache/shebao/backend-release2-error.log`
- `.uv-cache/shebao/backend-release2.log`
- `.uv-cache/shebao/backend.log`
- `.uv-cache/database-cleanup/backend-error.log`
- `.uv-cache/database-cleanup/backend.log`

### 旧后端日志（4 个）

- `data/tools-backend.log`
- `data/tools-backend-error.log`
- `data/tools-backend-stage2.log`
- `data/tools-backend-stage2-error.log`

### 重复过程文档（2 个）

- `docs/README_BEFORE_PHASE3.md`
- `docs/KNOWLEDGE_UPGRADE_PHASE1.md`

### 中间测试 XML（6 个）

- `evaluation/phase3/initial_regression.xml`
- `evaluation/phase3/native.xml`
- `evaluation/phase3/native_final.xml`
- `evaluation/phase3/prepublish_regression.xml`
- `evaluation/phase3/regression_pending.xml`
- `evaluation/mysql_v4/hard_resume_tests.xml`

### 重复中间数据（3 个）

- `evaluation/phase3/full_persistence_audit_output.json`
- `evaluation/mysql_v4/restart_before.json`
- `.uv-cache/preview_simplification_metrics.json`

### 一次性 SQL

- `evaluation/phase3/business_identifier_collation.sql`

### 可重建实验 SQLite（3 个）

- `evaluation/chunk_size/runs/300/provisions.db`
- `evaluation/chunk_size/runs/500/provisions.db`
- `evaluation/chunk_size/runs/1000/provisions.db`

### 缓存中的重复文档（2 个）

- `.uv-cache/shebao/README.md`
- `.uv-cache/shebao/readme_mcp_section.md`

### Ruff 缓存

- `.ruff_cache/`

### Python 字节码目录（8 个）

- `backend/__pycache__/`
- `backend/app/__pycache__/`
- `backend/app/api/__pycache__/`
- `backend/app/model/__pycache__/`
- `backend/app/schema/__pycache__/`
- `backend/app/service/__pycache__/`
- `tests/__pycache__/`
- `evaluation/chunk_size/__pycache__/`
