# 当前系统架构

更新：2026-12-08，包含 Agent 升级第二部分。当前部署使用 MySQL 业务库、MySQL 法律父文档和 Milvus v4；Checkpoint 保留 SQLite。历史实现和迁移过程见 [第三阶段报告](KNOWLEDGE_UPGRADE_PHASE3.md)。

## 请求及状态边界

```mermaid
flowchart TD
    UI[Vue SSE 页面] --> API[FastAPI 单进程]
    API --> Cases[CaseService 案件锁及幂等提交]
    Cases --> Business[MySQL labor_business]
    Cases --> Graph[LangGraph 规划与受控任务图]
    Graph --> Checkpoint[AsyncSqliteSaver 原 SQLite 文件]
    Graph --> Knowledge[异步 KnowledgeBase]
    Knowledge --> Milvus[Milvus v4 子块]
    Knowledge --> Parents[MySQL legal_knowledge 父文档]
    Graph --> MCP[官方 MCP SDK / Worker Rights CN stdio 计算工具]
```

唯一核心图为 understand → prepare_execution → retrieve → retrieve_query（并行）→ merge_retrieval → analyze（调度）。必要事实不足时经 await_input 原生 interrupt 暂停，Command(resume=...) 返回 understand。analyze 通过 Send 并行运行就绪的 analyze_issue，或 choose_tools → tools → execute_tool（并行）→ collect_tools → analyze；必要任务完成才进入 synthesize → record。失败依赖或预算耗尽进入 blocked。分析后的 suggestions 继续作为可选追问，不使用 interrupt。

任务由 [execution.py](../backend/app/service/execution.py) 的固定模板生成，不允许模型构建任意 DAG。法律依赖引用前置争议点结论，计算任务还依赖本争议的法律前提和已确认参数。补查法条的任务先取得原文并复核前提，再执行计算。原有事实合并、工具授权、专业计算参数门禁和分析约束继续生效。

SQLAlchemy ORM 管理四张业务表：`cases`、`case_turns`、`case_commits`、`turn_events`。消息、事实、事实纠正历史和图结果原本就存于 State，由原生 Checkpoint 保管，未增建重复消息表。迁移保留全部主键、thread_id、时间戳和结果指针。

每个事务使用独立 AsyncSession。request_id 唯一约束和原生 MySQL Upsert 仲裁重复预留；判断实际生成的 turn_id，而不依赖 MySQL rowcount 差异。幂等键采用 NO PAD 二进制排序规则，避免把大小写或尾随空格不同的请求合并。

同一案件在单进程异步锁内执行；不同案件可并发。已接纳的写事务通过 shield 等待结束后才释放锁。图 Checkpoint 是草稿；响应验证成功后，业务事务原子更新已发布指针、Turn 结果和 result/done 事件。若该事务失败，历史已发布结果不变。MySQL 和 Checkpoint 不伪装成一个分布式事务。

SSE 观察者不拥有执行任务；断线后后台继续执行，可用 request_id 或 turn_id 恢复。节点事件持久化，正文 text_delta 只是内存预览，失败草稿不能进入正式历史。

## 法律检索与来源

1. 从工作地点、劳动合同履行地等案件事实确定省/市；不使用 IP、户籍或注册地。工资标准城市是独立事实，不能自动替代工作地点。
2. 未知地域仅全国；已知省份加入对应省级；已知城市加入同省该市。冲突或未识别时收窄到全国并通过既有 missing_information/suggestions 追问。
3. 同一表达式传入 Dense 和 BM25；原生 PyMilvus Hybrid Search 通过 RRF 融合。
4. 百炼异步 Rerank 对子候选排序，失败时使用同地域 RRF 排名。
5. provision_id 保序去重，SQLAlchemy 原生 IN 批量恢复完整有效父文档；保持子候选排名，不产生 N+1。
6. 父级 Top K 和上下文字符预算控制，不把截断子块冒充完整法条。

每个争议点一至两个查询，所有查询受同一地域过滤及进程级并发上限。单查询直接保留原排名；双查询按 provision_id 做 RRF 融合，各点 Top K=6，全案正文仍限12000字符。多个争议点共享父文档但保留各自 Query/来源/排名关联；多 Query 批量恢复一次去重后的父 ID。争议点分析仅接收本点证据、前置结论和工具结果；最终综合才读取全案。

任务及结果保存在 Checkpoint，输入指纹识别事实/计划/地域/配置变更并选择性失效。既有 turn_events 仅增加私有工具凭据事件；finished 可直接复用，started 但结果未知时停止重放。显式恢复接口不追加用户消息，保留成功任务；普通同案后续问题仍创建新 Turn。最终 JSON、AnalysisJSONPreview 及 SSE 契约沿用，另增加 blocked 事件；私有凭据不发送到 SSE。

law_id 直接复用上游 ID，provision_id 是完整原文单元键，chunk_id 是 Milvus 子块主键。正式语料434部、父文档19,233、子块19,237；固定审核批次、三个 ID、Schema、1000/0 切分参数未改变。

精确查条同样在 MySQL 应用地域限制；按 provision_id 访问来源也执行相同范围检查。引用提供法规名、条号、地域、官方 URL 和 MySQL 正文。旧 `/api/documents/*` 返回410，历史引用原样展示并标记来源退役，不自动关联同名新版法规。

## 生命周期与故障

FastAPI 和独立 stdio MCP 都由异步上下文管理器持有自己的 HTTP 客户端、AsyncMilvusClient、MySQL AsyncEngine 及受限 SDK 线程池；退出关闭客户端、dispose 引擎、等待在途 SDK。每次服务生命周期创建新池，不跨事件循环复用 asyncmy，不以同步桥接运行数据库协程。

启动检查标准化语料及证据、批次摘要、存储 accepted 状态、验收目录、Schema、模型和1024维配置，并检查 MySQL 批次/行数及 Milvus 数量。未通过即拒绝启动，绝不回退 v3。存活接口只反映进程及配置，不能代替独立全量一致性验收。

图内检索失败记录为 failed 并阻止依赖任务和最终发布；服务直接查询失败仍返回已脱敏的服务错误，不能当作空召回。模型超时、MCP 专业限制和 Rerank 降级保留。若写失败状态时数据库也已不可用，保留原异常，待下次启动将未完成 Turn 标为 interrupted。跨进程执行所有权和远程严格 exactly-once 仍不作保证。

## 部署与维护

MySQL 8.4 LTS、Milvus、etcd、MinIO 使用既有 Compose；MySQL 独立具名卷，开发端口仅本机开放。业务与法律数据库独立账号授权。业务运行账号只有本库 CRUD，DDL 在部署命令中执行。

Checkpoint 仍为 langgraph-checkpoint-sqlite 3.1.3；社区 MySQL Saver 3.0.0 虽支持 asyncmy，但本轮未验证既有 SQLite 检查点的跨实现导入，未将内部表当普通业务表迁移。保留成熟、已验证的 SQLite 恢复路径。

部署入口：[README](../README.md)、[MySQL 说明](../deploy/mysql/README.md)。备份、停止写入要求和回滚限制见发布报告。未来用户案件材料必须与公共法律库隔离；当前仅保留通用读取模块，不提供上传或材料检索。
