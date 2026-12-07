# 第1步：后端分析链路异步化

执行目录：`D:\work\labor_dispute_agent`。本轮仅到异步调用链回归，不修改七节点拓扑、案件/工具响应契约、计算规则、引用ID、检索策略或入库/评测入口。

收尾核对（2026-12-05）：已再次对照本文与[真实联调记录](../evaluation/async_live_validation.json)。107项回归、7案兼容与另起服务恢复、实际资源关闭、真实MCP重算及本文记录的浏览器恢复检查均有结果；本次直接沿用，不重复远程调用或网页联调。本文的全局整轮锁描述是第1步完成时的状态，后续案件级锁与新回归结果另见[第2步报告](CASE_CONCURRENCY_STEP2.md)。

## 1. 改造前阻塞点与处理

先查看了git status、README、PROJECT_GUIDE和实际源码。工作目录已有较多暂存及未跟踪修改，未重置、提交或覆盖这些既有工作。

| 调用位置 | 原阻塞点 | 当前HTTP路径 |
| --- | --- | --- |
| [routes.py](../backend/app/api/routes.py) → [workflow.py](../backend/app/service/workflow.py) | 同步`Analyzer.run / graph.invoke` | `async def`路由 → `await Analyzer.run` → `graph.ainvoke` |
| [routes.py](../backend/app/api/routes.py) → [cases.py](../backend/app/service/cases.py) | 同步整轮`Lock`、ORM、`run_turn / conversation_graph.invoke` | asyncio.Lock等待；ORM有界线程；`await run_turn / conversation_graph.ainvoke` |
| 案件详情 | 同步`get_state`和SQLite Saver | `await get_conversation / aget_state`、AsyncSqliteSaver |
| understand/analyze | 千问结构化Runnable `.invoke` | `.with_structured_output(...).ainvoke` |
| choose_tools | 千问`.bind_tools(...).invoke` | `.bind_tools(...).ainvoke` |
| retrieve | 同步DashScope嵌入与Milvus SDK | 嵌入有界线程；原生AsyncMilvusClient检索 |
| 查条工具/引用全文 | Milvus同步query_iterator | `aarticle_sources / aget_article`将整个查询、迭代、关闭放入有界线程 |
| Rerank | 每次同步`httpx.post` | lifespan复用`httpx.AsyncClient`，`await arank`；原RRF回退规则不变 |
| 补偿工具 | 同步工具 → Blocking Portal → MCP SDK | 异步ToolNode工具直接`await acalculate`；已删除Portal及同步calculate入口 |
| 元数据仓储 | 同步SQLAlchemy Session/事务 | 整个repository方法在一次线程调用内完成创建、使用、提交/回滚、关闭；不跨await传递Session |
| 初始化/释放 | 首次请求懒建对象、无统一释放 | FastAPI lifespan统一创建，AsyncExitStack逆序关闭；同步初始化、Milvus客户端关闭、Engine.dispose也在线程池 |

两个编译图仍来自同一个七节点定义：understand → retrieve → choose_tools → 可选tools/collect_tools → analyze → record。纯状态节点也改为async入口，保持每轮一批工具的行为。

## 2. 锁定版本的能力核对

实际检查了本机已安装类/方法源码，而非仅依据带有async前缀的方法名：

| 依赖 | 锁定版本 | 能力与本轮选择 |
| --- | --- | --- |
| langchain-openai / LangGraph | 1.8.5 / 1.2.25 | 模型Runnable.ainvoke、图ainvoke/aget_state，直接使用 |
| langgraph-checkpoint-sqlite / aiosqlite | 3.1.3 / 0.22.1 | AsyncSqliteSaver.from_conn_string异步上下文，使用同一个CASE_DB_PATH；aiosqlite内部管理SQLite工作线程 |
| PyMilvus | 2.6.17 | search、hybrid_search、query、load_collection、close有原生异步版本；**无异步query_iterator**。向量召回原生异步，完整元数据迭代保留同步并限流入线程池 |
| llama-index-embeddings-dashscope / dashscope | 0.7.0 / 2.1.4 | `_aget_query_embedding/_aget_text_embedding`内部直接调用同步方法，不能据async名字认定无阻塞。沿用现有适配器，有界线程执行 |
| SQLAlchemy | 2.1.9 | 库有异步Engine能力，但项目仍用同步SQLite Engine/Session；本轮保留仓储实现，整操作在线程池执行 |
| httpx | 0.29.0 | Rerank复用AsyncClient；连接在lifespan关闭；MCP每轮SDK上下文自行关闭自己的HTTP和MCP Session |
| MCP SDK | 1.30.0 | 官方Streamable HTTP与ClientSession直接await；参数投影、Schema校验、总超时与错误码原样保留 |

新增显式依赖aiosqlite及测试依赖pytest-asyncio，未升级其余模型、检索或数据库依赖。CLI仍走同步KnowledgeBase.search/rank；HTTP走asearch/arank，没有绕回同步整条检索或Portal。

## 3. 资源、线程池与兼容

[dependencies.py](../backend/app/dependencies.py)的services改为异步上下文工厂，由[main.py](../backend/app/main.py)的lifespan唯一持有；依赖只从`request.app.state.services`取实例，不会在请求中重新初始化。API和Analyzer使用同一个KnowledgeBase。

创建顺序为有界线程池 → 配置校验/同步KB → 同步ORM → AsyncSqliteSaver/setup → 共享Rerank HTTP → AsyncMilvusClient → Analyzer及两图 → CaseService。关闭顺序由AsyncExitStack反转。正常退出先等待仍在运行的同步任务，再关闭模型客户端、Milvus、HTTP、Saver、ORM和线程池。部分启动失败也清理已经获取的资源。

[blocking.py](../backend/app/service/blocking.py)使用标准ThreadPoolExecutor和asyncio.Semaphore。`BLOCKING_IO_WORKERS=8`限制实际线程及已提交工作数；未获得名额的协程异步等待。请求取消不会提前释放正在执行SDK/Session的名额，实际任务完成后才释放；已取消请求的同步任务在资源关闭前排空。未声称可以强行中断同步SDK网络请求，仍依赖原SDK超时。

**仍走本轮有界线程池的操作：**

1. DashScope查询嵌入（以及lifespan中的同步适配器初始化）。
2. Milvus元数据query_iterator：法名/条号来源解析、全文/页码查询，包含迭代器关闭。
3. ORM仓储的list_cases、get_summary、save_turn；Session生命周期全部处于同一线程调用内。
4. 配置目录校验、同步Milvus集合创建/校验/加载，以及同步客户端关闭、ORM Engine创建/释放、未使用的同步聊天客户端关闭。

原文文件路由仍为同步FastAPI路由，文件系统读取由框架的线程池处理；不属于两个分析入口的外部模型调用。入库CLI、评测和独立只读MCP保持现有同步入口。

AsyncSqliteSaver使用原路径与原序列化格式。没有删除案件、历史状态、工具结果或依赖内部表；旧字典消息和旧本地计算只读展示兼容均保留。切换前备份为[data/backups/cases-before-async-20261205T080253Z.sqlite3](../data/backups/cases-before-async-20261205T080253Z.sqlite3)，没有用备份覆盖当前库。

原有全局整轮锁改为asyncio.Lock，仍在本进程内串行处理多轮turn；本轮不引入案件级锁、任务队列或跨进程协调。健康检查、列表、详情不拿整轮锁。

## 4. 回归结果

### Mock及本地依赖

- 原93项断言保留，迁移异步模型替身、工具入口和状态访问后全部通过。
- 新增14项，完整回归 **107 passed in 59.60s**。
- 最终分类回归：**92项离线**（SQLite/LangGraph真实，模型/SDK或HTTP边界mock）；**15项真实Milvus**（聊天、embedding和排序响应可控mock）。不把真实Milvus测试称为真实模型测试。
- 四个可控等待场景：两个HTTP入口分别等待慢模型或慢补偿工具。释放等待信号前，health、列表以及多轮入口的案件详情均已返回200；分析请求仍未完成，证明未靠等待分析结束伪装并发。
- 校验有界线程池在请求取消后仍保持容量限制；ORM Session创建/使用/关闭始终处于同一工作线程；正常退出及部分启动失败资源均关闭。
- 真实Milvus原生asearch + 可控async Rerank成功、超时、非法index均验证；禁止调用同步search/rank，回退结果严格保持RRF顺序。
- 保留零向量命中精确查条、非法citation_ids过滤、三格式、CLI默认扫描、真实stdio MCP、历史字典Checkpoint和事实纠正等原契约。

### 真实模型与外部服务

详见[evaluation/async_live_validation.json](../evaluation/async_live_validation.json)。使用现有千问配置、Milvus、真实Rerank和china-shebao-mcp，没有替换实际模型或SDK传输。

1. 新异步后端启动后，7个已有案件的详情与改造前HTTP快照完全一致，包括消息、分析、引用和工具历史。
2. 真实`/api/analyze`耗时8782.40ms，期间`/api/health`用7.28ms、`/api/cases`用10.15ms返回200，二者完成时分析仍未结束。返回第四十条等引用，原文下载200。该单次观察不代表负载基准。
3. 旧字典消息案件`eb4d4175-363a-4d9c-a3d8-0b4358233237`从6条消息续为8条；先前消息完整保留，工作三年事实继承，精确查条收到实际tool_call。
4. 原MCP联调案件继续使用明确的固定测试标准。原生异步MCP调用`call_a702a8769eb44a3baf6e44cf`：36个月、N、9000元，返回27000元；更正29个月后`call_5622bdc0b8ff4e7bbc20687a`返回22500元。旧轮次工具历史保留；这些工资标准不代表真实地方公告。
5. 实际异步Milvus检索中，Rerank URL未配置及真实端点极短超时均记录RRF回退，继续返回6块。非法index使用mock测试，未声称真实服务返回过非法index。
6. 另启动服务实例读取同一个CASE_DB_PATH，7案全部消息、分析、工具历史与最新快照一致；正常关闭该实例后，实际AsyncSqliteSaver、AsyncMilvusClient、Rerank HTTP、聊天客户端和线程池均已关闭。主后端仍在8000运行。
7. 浏览器刷新恢复旧案及新增轮次；远程卡片展示最新22500元、实际参数和来源。页面字段及引用卡片无需改动。

原有模型目标识别/解释偏差不因异步化自动解决；本轮未修改提示词或法律判断规则，不把链路回归宣称为法律分析质量评测。

## 5. 修改文件

- [routes.py](../backend/app/api/routes.py)：分析、续聊、列表、详情及健康检查异步。
- [dependencies.py](../backend/app/dependencies.py)、[main.py](../backend/app/main.py)：lifespan统一资源创建、共享和关闭。
- [cases.py](../backend/app/service/cases.py)、[workflow.py](../backend/app/service/workflow.py)：await仓储/状态、异步锁、七节点与模型ainvoke。
- [knowledge.py](../backend/app/service/knowledge.py)、[rerank.py](../backend/app/service/rerank.py)：原生异步Milvus召回、同步元数据/embedding线程隔离、复用异步HTTP。
- [mcp_client.py](../backend/app/service/mcp_client.py)、[tools.py](../backend/app/service/tools.py)：移除Portal，补偿工具直接await官方SDK；查条工具异步。
- [blocking.py](../backend/app/service/blocking.py)、[config.py](../backend/app/config.py)、[.env.example](../.env.example)：有界线程资源及其容量配置。
- [pyproject.toml](../pyproject.toml)、[uv.lock](../uv.lock)：aiosqlite与pytest-asyncio。
- [tests/conftest.py](../tests/conftest.py)、八个原测试模块：改用异步断言、原生异步替身和同循环资源fixture；HTTP测试使用AsyncClient/ASGITransport。Milvus fixture不再意外用于离线测试。
- [test_async_flow.py](../tests/test_async_flow.py)：慢调用、并发响应、线程边界、生命周期与异步检索回退。
- [README](../README.md)、[PROJECT_GUIDE](PROJECT_GUIDE.md)、本文及真实联调记录。

## 6. 本地复现

以下每条命令执行目录均为 **`D:\work\labor_dispute_agent`**。保留当前`.env`；未配置BLOCKING_IO_WORKERS时默认8。

```powershell
Set-Location D:\work\labor_dispute_agent
docker compose -f deploy/milvus/compose.yaml up -d --wait --wait-timeout 120
uv sync --extra dev --locked

# 离线回归：92项；不需要Milvus或真实模型
uv run pytest -q -m "not milvus" -p no:cacheprovider --basetemp .uv-cache/pytest-async-offline-final

# 真实Milvus集成：15项，模型使用mock
uv run pytest -q -m milvus -p no:cacheprovider --basetemp .uv-cache/pytest-async-milvus-final

# 专门复现慢模型/慢工具等待时健康检查、列表、详情可响应
uv run pytest -q tests/test_async_flow.py -k waiting_analysis -p no:cacheprovider --basetemp .uv-cache/pytest-async-waiting

# 完整107项
uv run pytest -q -p no:cacheprovider --basetemp .uv-cache/pytest-async-all

# 后端终端；在lifespan启动完成后接收请求
uv run uvicorn backend.app.main:app --host 127.0.0.1 --port 8000

# 前端终端；原页面继续使用http://127.0.0.1:5173
npm --prefix frontend run dev

# 保留原CLI入口；只看参数不调用真实模型
uv run python -m backend.ingest --help
uv run python -m backend.evaluate_retrieval --help
```

真实服务复现：打开既有案件续聊，或POST两个分析入口；在异步请求未完成时另一个终端请求`GET /api/health`和`GET /api/cases`。查看[evidence](../evaluation/async_live_validation.json)中固定测试参数及实际调用ID。切换后无需重新入库，也无需迁移SQLite文件。

官方能力参考：[AsyncSqliteSaver](https://reference.langchain.com/python/langgraph.checkpoint.sqlite/aio/AsyncSqliteSaver)、[AsyncMilvusClient](https://milvus.io/api-reference/pymilvus/v2.6.x/MilvusClient/Client/AsyncMilvusClient.md)。本轮具体方法行为同时以锁定安装版本源码核对。
