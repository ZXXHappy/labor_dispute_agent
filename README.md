# 劳动合同争议助手

Vue 3 + FastAPI + LangGraph 的多轮劳动合同争议咨询项目。覆盖解除与终止、未签书面合同、试用期、欠薪、加班、调岗降薪；工伤、社会保险待遇、劳务派遣等暂不提供专项分析。

正式架构：**MySQL 业务数据库 + MySQL 法律父文档库 + Milvus v4**。LangGraph Checkpoint 继续使用 SQLite，保留历史消息、事实纠正及已发布结果。七节点工作流、请求幂等、案件级串行、跨案并发、SSE 节点进度/正文流式输出和断线恢复保持不变。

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

该命令在容器内使用管理权限建库/建表，运行账号仅获指定业务库 CRUD 权限。迁移前通过 SQLite backup API 备份；仅迁移 `cases/case_turns/case_commits/turn_events`，在单个 MySQL 事务中逐字段核对，不迁移 Checkpoint。重复执行不得覆盖已变更的业务数据；目标内容与源不一致时回滚并报错。已有正式业务数据时不要把旧快照当增量同步源重新运行。空白部署使用 `uv run python -m backend.migrate_business --bootstrap-only` 建立业务 Schema；已有部署无需重复迁移。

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

公共法规默认只读取 labor-law-cn 结构化 JSON 及必要的 Markdown。通用 PDF/DOCX/TXT 读取保留在 [document_parser.py](backend/app/service/document_parser.py)，未开发材料上传或材料检索，不写入公共法律集合。[law_parser.py](backend/app/service/law_parser.py) 仅保留新版仍使用的法名、条号及法条标题识别能力。

## API 与引用

| 接口 | 用途 |
| --- | --- |
| `GET /api/health` | 进程存活及当前数据库/集合配置；依赖验收在启动时执行 |
| `POST /api/analyze` | 不保存案件的一次分析 |
| `GET /api/cases`、`GET /api/cases/{case_id}` | 案件列表及历史详情 |
| `POST /api/case-turns` | 幂等消息提交，可传 request_id |
| `POST /api/case-turns/stream` | 持久化 Turn + SSE 进度和正文；同 request_id 可重连 |
| `GET /api/turns/{turn_id}` | 查询执行/提交状态 |
| `GET /api/law-provisions/{provision_id}` | 从 MySQL 读取完整有效原文；地方条文需传规范 province/city |
| `GET /api/documents/{filename}` | 退役接口，返回 410 并说明历史来源不可访问 |

新引用展示法规名、条号、地域、官方链接和 MySQL 正文，不伪造 PDF 页码。历史引用保持原记录，界面明确标记来源退役，不映射到名称相似的新法规。

只读 MCP：`uv run python -m backend.mcp_server`，使用同一 v4 异步生命周期；`get_law_article` 支持省/市范围。Agent 的 `lookup_law_article` 从注入的案件事实获取地域，不能由模型绕过地域限制。

经济补偿继续调用 china-shebao-mcp，仅在用户请求且满足必要参数及专业限制时试算 N/N+1/2N/N+2，不在本地补算或推算地方标准。

## 验证与报告

```powershell
uv run pytest -q -p no:cacheprovider --basetemp=data/test-local
cd frontend
npm test
npm run build
```

真实集成测试需要 MySQL、Milvus 和已验收的 v4 数据。业务测试使用独立 `labor_business_test/labor_test`，法律组件使用 `legal_knowledge_test`；详见部署说明。固定44问用于真实效果回归；受控模型/故障测试只验证工程语义，不冒充效果评测。

- [第三阶段发布报告](docs/KNOWLEDGE_UPGRADE_PHASE3.md)
- [当前系统架构](docs/SYSTEM_ARCHITECTURE.md)
- [第二阶段入库报告](docs/MILVUS_KNOWLEDGE_UPGRADE.md)
- [法规核验与 ID](docs/KNOWLEDGE_REVIEW_AND_IDS.md)
- [Chunk Size 实验](docs/CHUNK_SIZE_EXPERIMENT.md)
- [测试与验证产物清理记录](docs/ARTIFACT_CLEANUP.md)

备份位于 Git 忽略的 `data/backups/phase3/`。回滚须停服，使用成套旧代码、旧业务/Checkpoint 快照和已验证的 v3 数据备份；不得仅修改集合名称让当前 v4 Schema 读取旧集合。第三阶段验收通过后不再保留活动的 v3 实现。
