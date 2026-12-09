> 2026-12-08 计算服务更新：已使用 Worker Rights CN 替换 Shebao。本文有关 Shebao HTTP、旧参数模型和工具范围的段落保留为历史学习记录，不是当前实现或部署依据；当前传输、能力、参数、许可和边界见 [Worker Rights CN 接入说明](WORKER_RIGHTS_CN_INTEGRATION.md)。
>
> 2026-12-07 第三阶段更新：当前正式架构为 MySQL 业务库 + MySQL 法律父文档库 + Milvus v4；Checkpoint 保留 SQLite。先阅读 [当前系统架构](SYSTEM_ARCHITECTURE.md) 和 [第三阶段报告](KNOWLEDGE_UPGRADE_PHASE3.md)。下文中的旧文件入库、同库 SQLite 业务表及旧来源接口说明属于历史实现，不作为当前部署依据。

# 《劳动合同争议助手》源码学习指南

> 2026-12-07 领域升级说明：产品范围已扩展到六类劳动合同争议，工作流提示词及固定查询后缀已调整，补偿工具仅在本轮有试算意图时提供并校验。完整审计、知识库覆盖、官方法规清单及尚未实施的兼容方案见[领域解耦审计报告](./DOMAIN_DECOUPLING_AUDIT.md)。本指南原解除案例和旧验证记录保留为历史示例，旧行号不作为当前定位依据。

> 初次源码核对日期：2026-12-04；数据库清理、远程MCP替换与Milvus迁移与第1步异步化同步日期：2026-12-05。本文针对当前工作目录中的实际文件（包括尚未提交的修改），不是针对 Git 历史版本。用途：逐步读懂源码、理解技术取舍、准备项目面试。初次核对只分析实现；本次先完成数据库清理（第5.8节），随后把本地试算替换为真正的MCP Client（第6.8节）；两个阶段的验证范围分别记录。第九章案例中的案情、模型输出、检索结果、案件 ID 和时间均为**模拟数据**，不是实际模型调用记录或法律意见。

## 阅读导航与事实边界

1. [整体架构](#一项目整体架构)
2. [启动顺序与对象生命周期](#二项目启动流程)
3. [Model、Schema、State 全量说明](#三modelschema-和-state)
4. [API 与业务调用链](#四api-层与-service-层)
5. [数据库与状态恢复](#五数据库与状态持久化)
6. [LangGraph 工作流逐段解读](#六langgraph-核心工作流)
7. [RAG 入库、检索与引用](#七rag-知识库)
8. [Vue 页面与接口协作](#八前端实现)
9. [四轮咨询及重启恢复案例](#九完整业务案例演示模拟数据)
10. [测试、缺陷与优化优先级](#十测试与工程质量)
11. [源码学习路线与面试问题](#十一项目学习路线)

路径均相对本文所在目录。链接旁的 `L数字` 是初次源码核对时的行号；2026-12-05 精简后部分行号已变化，请以类名、函数名定位。图中的箭头若标注“逻辑关联”，不代表数据库外键。

### 首先纠正几种容易产生的误解

| 问题 | 当前实际实现与依据 |
| --- | --- |
| 每轮只调用两次聊天模型吗？ | **成功分析为两次结构化输出 + 一次工具选择，共三个聊天调用阶段**；计算缺项、超范围或服务异常只执行理解和选择两个阶段，代码直接生成提示。即使工具选择为空，也会调用 `await bind_tools(...).ainvoke(...)`。见 [工作流](../backend/app/service/workflow.py) `Analyzer._understand`、`_choose_tools`、`_analyze`（L191、211、249）。供应商重试不包含在这个应用层次数中。 |
| 单轮、多轮是否两套图定义？ | `Analyzer.__init__` 只有 **一个 `StateGraph(ConversationState)` 定义**，编译为两个实例：无 Checkpointer 的 `graph` 与带 Checkpointer 的 `conversation_graph`（L106、122、126）。 |
| MCP / Tool Calling 尚未实现？ | 都已实现，但相互独立：工作流保留本地查条，并通过官方SDK调用远程补偿MCP；[MCP 入口](../backend/mcp_server.py) 单独以 stdio 提供 `get_law_article`。计算工具已经是MCP Client；独立只读查条MCP入口仍保留。Milvus Dense、内置BM25、RRF及模型Rerank已实现，详见第七章与迁移报告。 |
| 程序启动就完成全部初始化？ | 导入时注册路由；FastAPI lifespan在接收请求前进入异步`services()`上下文创建资源，退出按逆序关闭。请求依赖只读取app.state.services。见 [依赖工厂](../backend/app/dependencies.py) 与 [入口](../backend/app/main.py)。 |
| 业务数据库与 Checkpoint 是两个文件吗？ | 默认同为 `data/cases.sqlite3`，但由不同连接和事务管理：SQLAlchemy 管 `cases`，`SqliteSaver` 管检查点表。 |
| 每次分析都会持久化吗？ | `/api/case-turns` 持久化；`/api/analyze` 不保存本次分析状态，虽然它使用的 `Analyzer` 初始化时仍会打开 Checkpoint 连接。 |
| Checkpoint 保证整轮成功或整轮回滚吗？ | 不保证。按步骤保存草稿；详情只从case_commits指向的已提交Checkpoint读取事实/结果，成功响应校验后才更新该指针，失败用户消息仍保留。 |

## 一、项目整体架构

### 1.1 定位与已实现能力

这是一个面向本机单用户的劳动合同争议初步分析 MVP，目标覆盖解除与终止、未签书面合同、试用期、工资拖欠、加班工资、调岗降薪，知识库扩展仍在准备阶段。用户在同一案件持续描述、补充或纠正事实，系统继承当前咨询目标，以本地入库法规检索结果辅助模型分析，并保存各轮结果供重启后恢复。它并未自动认定案件真实事实、核验地方工资标准或提供完整诉讼代理流程。

完整业务路径是：页面发消息 → API 参数校验 → 创建/确认案件元数据 → 恢复该案件的图状态 → 提取增量事实与咨询目标 → 向量检索 → 模型选择是否调用精确查条/经济补偿 N 试算工具 → 基于事实、法条和工具结果生成结构化分析 → 校验引用来源 → 记录助手消息 → 返回结果 → 页面刷新案件详情。依据：[CaseService.turn](../backend/app/service/cases.py) L99、[Analyzer](../backend/app/service/workflow.py) L94、[App.vue](../frontend/src/App.vue) `submit`。

### 1.2 技术栈及各自承担的工作

版本区间来自 [pyproject.toml](../pyproject.toml) 与 [前端依赖清单](../frontend/package.json)，精确解析版本分别由 [uv.lock](../uv.lock)、[package-lock.json](../frontend/package-lock.json) 固定，不能把区间下限当作当前安装版本。

| 层次 | 技术/约束 | 实际用途 |
| --- | --- | --- |
| 语言与环境 | Python ≥3.11、uv；TypeScript ~5.9 | 类型标注、业务与模型编排；前端类型检查 |
| HTTP | FastAPI ≥0.115 <1、Uvicorn ≥0.30 <1 | 异步分析路由、依赖注入、lifespan、OpenAPI、HTTP Schema 校验 |
| 数据校验 | Pydantic（已显式声明≥2.10 <3） | LLM 输出验证、请求/响应契约；已在项目依赖中独立声明 |
| 编排 | LangGraph ≥1 <2、checkpoint-sqlite ≥3 <4 | 状态图、消息 Reducer、工具节点、SQLite 检查点 |
| 模型接入 | langchain-core/openai ≥1 <2；openai ≥3 <4 | `ChatOpenAI`、消息、工具、结构化输出、模型协议适配 |
| 聊天模型 | 默认 `qwen-flash`；百炼 OpenAI 兼容地址 | 温度 0，`enable_thinking=False`；不是直接调用官方 OpenAI 模型 |
| Embedding | 默认 `text-embedding-v3`；dashscope ≥2 <3、llama-index-embeddings-dashscope ≥0.7 <1 | LlamaIndex `DashScopeEmbedding` 经自定义适配器生成Milvus Dense向量；不是用 LlamaIndex 搭建整条 RAG |
| 检索库 | Milvus Standalone 2.6.24 / PyMilvus 2.6.17 | Docker命名卷；Dense、中文内置BM25、RRF融合与元数据查询；可选远程Rerank |
| 业务存储 | SQLAlchemy ≥2 <3、SQLite | ORM 案件元数据；Checkpoint 另用原生 `sqlite3` |
| 文档解析 | pypdf ≥5 <7、python-docx ≥1.1 <2 | PDF 文本与页码、DOCX 正文段落；TXT 自行解码 |
| 工具协议 | mcp ≥1.30 <2 | 独立只读 stdio MCP 服务 |
| 前端 | Vue ^3.5、Vite ^7、plugin-vue ^6、vue-tsc ^3.1 | 单文件页面、响应式状态、开发代理；无 Router、Pinia、Axios |
| 开发验证 | pytest ≥8 <10、httpx ≥0.27 <1、reportlab ≥4 <5 | 离线 API/图/数据库测试、生成测试 PDF |

### 1.3 系统架构图

```mermaid
flowchart TB
    U[用户浏览器] --> V[Vue App.vue]
    V -->|开发环境 /api 代理| API[FastAPI routes]
    API --> CS[CaseService]
    API -->|单次 analyze| A[Analyzer]
    CS --> R[CaseRepository]
    R --> ORM[Database / SQLAlchemy]
    ORM -->|cases| DB[(cases.sqlite3)]
    CS --> A
    A --> G[同一 StateGraph 的两个编译实例]
    G -->|多轮| CP[AsyncSqliteSaver]
    CP -->|checkpoints / writes| DB
    G --> C[ChatOpenAI / 百炼千问]
    G --> KB[KnowledgeBase]
    G --> T[本地 LangChain 工具]
    T --> KB
    T --> MCPC[官方MCP Client / AnyIO]
    MCPC --> HTTPMCP[china-shebao Streamable HTTP]
    KB --> CH[(Milvus Dense + BM25 + 元数据)]
    KB --> E[BailianEmbeddings → DashScopeEmbedding]
    ING[独立 ingest CLI] --> KB
    F[PDF / DOCX / TXT] --> ING
    API -->|原文接口| F
    MC[MCP 外部客户端] --> MS[独立 stdio MCP Server]
    MS -->|另建 KnowledgeBase 对象| KB
```

API 服务、入库脚本和 MCP 服务可读取同一路径的持久化知识库，但不是共享同一个 Python 对象。只有单个 `services()` 创建的 `Analyzer` 和其本地查条工具共享该 `KnowledgeBase` 实例。[知识库](../backend/app/service/knowledge.py) `KnowledgeBase.__init__`、[工具工厂](../backend/app/service/tools.py) `create_tools`、[MCP](../backend/mcp_server.py) `get_law_article` 是区别所在。

### 1.4 目录与文件职责清单

```text
labor_dispute_agent/
├─ backend/
│  ├─ ingest.py                 离线入库 CLI
│  ├─ mcp_server.py             独立 stdio 只读查条入口
│  └─ app/
│     ├─ main.py                FastAPI 应用装配
│     ├─ config.py              环境配置 dataclass
│     ├─ dependencies.py        懒加载服务工厂
│     ├─ database.py            ORM Engine / Session 生命周期
│     ├─ exceptions.py          异常映射与日志脱敏
│     ├─ api/routes.py          六个业务 HTTP 路由
│     ├─ model/case.py          ORM 与内部案件 dataclass
│     ├─ model/workflow.py      两个 LLM 输出 Pydantic 类
│     ├─ model/severance.py     最新参数快照、MCP入参和结构化输出
│     ├─ schema/analysis.py     单次分析请求
│     ├─ schema/case.py         案件、分析、工具响应契约
│     └─ service/
│        ├─ cases.py            元数据仓储与案件业务编排
│        ├─ workflow.py         状态、图、模型调用、引用装配
│        ├─ knowledge.py        读取、分条、切块、入库、检索、查全文
│        ├─ rerank.py           独立异步Rerank端点、索引校验与回退
│        ├─ blocking.py         有界线程执行与关闭前排空
│        ├─ tools.py            查条工具与状态注入计算工具
│        └─ mcp_client.py       官方SDK连接、工具发现/校验、原生异步调用
├─ frontend/
│  ├─ index.html                页面挂载点
│  ├─ vite.config.ts            Vue 插件与 /api 开发代理
│  ├─ tsconfig.json             严格 TS 检查
│  ├─ package.json / package-lock.json
│  └─ src/ main.ts / App.vue / style.css
├─ tests/                       九个测试模块、conftest.py及空 __init__.py
├─ deploy/milvus/compose.yaml    独立Docker Standalone部署
├─ evaluation/                  固定标签、迁移前基线、三策略数据与验证报告
├─ data/                        运行资料、SQLite、向量库及已有测试残留
├─ docs/PROJECT_GUIDE.md         本学习文档
├─ pyproject.toml / uv.lock      Python 依赖与锁文件
├─ .env.example / .gitignore     配置示例与忽略规则
└─ README.md                    操作说明及历史验证记录
```

逐文件阅读入口：

| 文件 | 职责与关键对象 |
| --- | --- |
| [main.py](../backend/app/main.py) | 创建 `app`、安装异常处理、CORS、注册 `router`。 |
| [config.py](../backend/app/config.py) | `Settings`、`load_dotenv`、`validate`、`document_dirs`。 |
| [dependencies.py](../backend/app/dependencies.py) | `services` 组合并缓存四个对象；三个 `get_*` 供 `Depends` 使用。 |
| [database.py](../backend/app/database.py) | `Database.__init__` 创建 Engine/工厂/业务表，`session` 管提交回滚。 |
| [exceptions.py](../backend/app/exceptions.py) | 三种业务异常、HTTP 错误响应、上游错误分类、脱敏日志过滤。 |
| [routes.py](../backend/app/api/routes.py) | 六个端点，HTTP 边界校验、依赖声明、dataclass 转字典、原文路径防护。 |
| [model/case.py](../backend/app/model/case.py) | `Base`、`CaseRecord`、`CaseSummary`、`CaseMessage`、`CaseDetail`。 |
| [model/workflow.py](../backend/app/model/workflow.py) | `TurnUnderstanding` 与 `LegalAnalysisDraft`，不是数据库表。 |
| [schema/analysis.py](../backend/app/schema/analysis.py) | `CaseRequest`。 |
| [schema/case.py](../backend/app/schema/case.py) | HTTP Pydantic 契约，含远程结果及历史只读类型，含工具判别联合。 |
| [service/cases.py](../backend/app/service/cases.py) | `_case_message` 兼容消息转换、`CaseRepository`、`CaseService`。 |
| [service/workflow.py](../backend/app/service/workflow.py) | `ConversationState`、辅助归一化、`Analyzer` 七节点图。 |
| [service/knowledge.py](../backend/app/service/knowledge.py) | `TextSpan`、`Article`、`BailianEmbeddings`、解析辅助函数及 `KnowledgeBase`。 |
| [service/tools.py](../backend/app/service/tools.py) | 闭包形式的两个本地工具；无需 MCP 通信。 |
| [service/mcp_client.py](../backend/app/service/mcp_client.py) | `ShebaoMCPClient`、`MCPServiceError`；通过官方SDK调用远程，不计算金额。 |
| [model/severance.py](../backend/app/model/severance.py) | `SeveranceInputs`、`SeveranceArguments`、`SeveranceData`，分别校验最新事实、最少远程入参和服务输出。 |
| [ingest.py](../backend/ingest.py) | 参数处理、扫描或复制文档、逐文件入库及错误退出码。 |
| [mcp_server.py](../backend/mcp_server.py) | `FastMCP` 注册单一 `get_law_article`，每次调用新建知识库对象。 |
| [main.ts](../frontend/src/main.ts)、[index.html](../frontend/index.html) | 导入样式、`createApp(App).mount('#app')`。 |
| [App.vue](../frontend/src/App.vue) | 全部前端类型、API 封装、案件/输入/加载状态、视图及引用/计算卡片。没有拆分子组件。 |
| [style.css](../frontend/src/style.css) | 两栏布局、对话/引用/试算卡片、800px/600px 响应式规则。 |
| [vite.config.ts](../frontend/vite.config.ts)、[tsconfig.json](../frontend/tsconfig.json) | 代理与编译设置；代理默认后端 `127.0.0.1:8000`，可用 `VITE_API_PROXY` 改写。 |
| [测试目录](../tests) | 完整用例映射见第十章，不能将模拟模型测试描述为真实千问效果测试。 |

所有后端包目录与 [tests](../tests) 中的 `__init__.py` 均为空，只作包标识，不承担启动逻辑。[.vscode/settings.json](../.vscode/settings.json) 仅设置终端使用环境文件；[.gitignore](../.gitignore) 忽略密钥、依赖缓存、构建结果、默认案件库、数据库备份目录和法规文件。运行目录中已有日志/测试产物不是另一套业务源码；本次维护只备份并删除确认空置的旧消息表，不清理其他运行资料。

### 1.5 模块依赖与边界

`main → routes → dependencies → Settings / KnowledgeBase / Analyzer / CaseService`；`CaseService → CaseRepository → Database → CaseRecord`；`Analyzer → create_tools → ShebaoMCPClient → 官方SDK ClientSession → Streamable HTTP`。本地查条仍共享Analyzer的KnowledgeBase；远程计算只接收经过白名单投影的参数，金额规则不在本地实现。

HTTP 层依赖 `schema` 做契约；业务层只返回 dataclass 或字典，不主动构造 HTTP 响应 Schema。`model` 目录本身不代表统一技术类别：其中既有 ORM、dataclass，也有 Pydantic。类型划分要看基类与用途，不能只看目录名。

## 二、项目启动流程

### 2.1 第一阶段：Python 导入与 FastAPI 装配

以 `uv run uvicorn backend.app.main:app --reload --host 127.0.0.1 --port 8000` 为例，Uvicorn 加载 [main.py](../backend/app/main.py)。实际顺序如下：

1. 导入 FastAPI/CORS，然后导入 [routes.py](../backend/app/api/routes.py) 的 `router`。路由模块先导入 `Settings` 等依赖。
2. [config.py](../backend/app/config.py) L8 执行 `load_dotenv()`；**此时只装载环境变量和定义类，不实例化 `Settings`**。字段的 `default_factory` 到 `Settings()` 时才读取环境变量。
3. [dependencies.py](../backend/app/dependencies.py) 导入 `Database`、`CaseService`、`KnowledgeBase`、`Analyzer`。这些模块完成类/函数定义；[model/case.py](../backend/app/model/case.py) 把表与索引加入 ORM metadata，尚未连接数据库。
4. [exceptions.py](../backend/app/exceptions.py) 导入时给 LlamaIndex 日志器安装 `_RedactEmbeddingProviderLog`。随后定义错误处理函数。
5. `router = APIRouter(prefix='/api')`，各装饰器向路由器登记六个端点。依赖声明只描述将来如何取对象。
6. 回到 [main.py](../backend/app/main.py) L8：创建 FastAPI，调用 `install_exception_handlers(app)`，登记 CORS，再 `app.include_router(router)`。此时仅完成应用装配，必须等待ASGI lifespan初始化完成后才接收请求。

同一模块的 Python 导入会缓存；上面描述的是首次导入，不是每个请求重新执行。`--reload` 的新服务进程会重新经历这些步骤。

### 2.2 第二阶段：FastAPI lifespan创建资源

[main.py](../backend/app/main.py)注册[dependencies.lifespan](../backend/app/dependencies.py)，由异步`services()`上下文在启动时创建：

1. `BlockingIO(BLOCKING_IO_WORKERS)`：固定工作线程和提交名额上限，默认8；配置校验与目录准备在线程内执行。
2. 同一个KnowledgeBase：同步集合初始化/校验在线程池；CLI仍可直接构造同步KB。
3. 同步Database/Engine与cases表初始化在线程池，使用原CASE_DB_PATH。
4. `AsyncSqliteSaver.from_conn_string(str(case_db_path))`并await setup；aiosqlite管理异步连接，和ORM访问同一文件。
5. 复用的httpx.AsyncClient，用于Rerank；构造AsyncMilvusClient并await load_collection。元数据query_iterator仍在线程池。
6. Analyzer注入Saver和线程池，创建ChatOpenAI及两工具；一个七节点StateGraph编译为graph与conversation_graph。前者无Saver，后者使用注入的AsyncSqliteSaver。
7. CaseService持有仓储、Analyzer与线程池，以case_id维护案件级asyncio.Lock；同案整轮串行、不同案件可并发。元数据仓储Session从不跨await。

启动完成后存入`app.state.services`；异步get_settings/get_analyzer/get_case_service只返回相应实例，不重新连接或初始化。同步工具/客户端不在请求事件循环上执行外部I/O。

### 2.3 资源关闭与同步边界

使用AsyncExitStack统一回收。正常退出先排空取消请求仍在运行的同步任务，然后逆序关闭模型SDK客户端、原生异步Milvus、Rerank HTTP、Saver、ORM Engine、同步Milvus及工作线程。已获取资源在部分启动失败时同样回收。

`BlockingIO.run`用标准ThreadPoolExecutor与asyncio.Semaphore限制线程及已提交任务数；等待名额时让出事件循环。取消请求不会提前释放运行中的SDK/Session名额，任务实际完成后释放。不强行停止同步SDK，仍遵守其超时。详情/列表不拿案件锁，模型或工具等待不阻塞这些端点。

| 对象 | 持有与关闭 |
| --- | --- |
| API Settings/KnowledgeBase/Analyzer/CaseService | lifespan每个进程一套，依赖从app.state读取 |
| 同步ORM Session | 每次repository整操作在线程内创建、提交/回滚、关闭；返回dataclass而非活动Session |
| AsyncSqliteSaver连接 | lifespan的aiosqlite异步上下文创建/关闭；不由Analyzer构造或关闭 |
| 模型同步/异步客户端 | Analyzer记录实际创建的客户端，lifespan退出关闭；运行时调用只用异步入口 |
| Rerank HTTP与AsyncMilvusClient | lifespan复用，退出显式关闭 |
| 远程MCP Session/HTTP | 工具直接await；每次调用自身上下文关闭，不使用Portal |
| 独立只读MCP的KnowledgeBase | 单独进程内缓存；与HTTP配置一致，对象不共享 |

七个旧案件的读取快照在首次切换后完全一致，旧字典状态和工具历史继续可读。详细阻塞点表、版本源码核对和真实资源关闭证据见[第1步报告](ASYNC_STEP1.md)。

### 2.4 配置字段全表

定义：[Settings](../backend/app/config.py) L12，`frozen=True` 的配置 dataclass。

| 字段 | 环境变量与默认值 | 使用者 |
| --- | --- | --- |
| `api_key: str` | `DASHSCOPE_API_KEY`，空字符串 | `validate`、ChatOpenAI、DashScopeEmbedding |
| `base_url: str` | `BAILIAN_BASE_URL`，`https://dashscope.aliyuncs.com/compatible-mode/v1` | 聊天模型；嵌入 SDK 不读取此字段 |
| `chat_model: str` | `CHAT_MODEL`，`qwen-flash` | Analyzer、健康检查 |
| `embedding_model: str` | `EMBEDDING_MODEL`，`text-embedding-v3` | Embedding 客户端、向量子目录 |
| `shebao_mcp_url: str` | `SHEBAO_MCP_URL`，`https://www.shebao.org/mcp` | 官方MCP客户端，仅计算时连接 |
| `shebao_mcp_timeout: float` | `SHEBAO_MCP_TIMEOUT`，30秒 | 连接、发现与调用的总超时，须大于0且不超过120秒 |
| `pdf_dir: Path` | `PDF_DIR`，`./data/pdfs` | 入库、原文访问 |
| `docx_dir: Path` | `DOCX_DIR`，`./data/docxs` | 同上 |
| `txt_dir: Path` | `TXT_DIR`，`./data/txts` | 同上 |
| `milvus_uri/token/collection/timeout` | `MILVUS_URI/TOKEN/COLLECTION/TIMEOUT` | 默认localhost19530、空token、labor_law_v3_1024、30秒 |
| `embedding_dimension` | `EMBEDDING_DIMENSION=1024` | 配置与集合及实际输出均校验 |
| `retrieval_strategy` | `RETRIEVAL_STRATEGY=hybrid_rerank` | dense/hybrid/hybrid_rerank |
| `dense_candidates/sparse_candidates/fusion_candidates` | `DENSE_CANDIDATES=20/SPARSE_CANDIDATES=20/FUSION_CANDIDATES=40` | 两路召回与融合候选 |
| `blocking_io_workers` | `BLOCKING_IO_WORKERS=8` | 同步SDK/ORM线程及提交名额上限（1–64） |
| `rrf_k` | `RRF_K=60` | Milvus RRFRanker平滑参数 |
| `rerank_model/url/timeout` | `RERANK_MODEL/RERANK_URL/RERANK_TIMEOUT` | 模型默认qwen3-rerank、URL默认空（RRF回退）、超时10秒；本机.env已按当前平台文档独立配置完整URL |
| `case_db_path: Path` | `CASE_DB_PATH`，`./data/cases.sqlite3` | ORM 与 Checkpointer |

`document_dirs` 是计算属性，返回扩展名到目录的映射，不是额外配置字段。相对路径依赖进程工作目录；更换启动目录可能打开另一份数据库或向量库。配置示例见 [.env.example](../.env.example)，本文不复制实际密钥文件。

## 三、Model、Schema 和 State

### 3.1 六种数据表示为什么共存

同一案件会经历不同表示：ORM 只负责持久化元数据；内部 dataclass 是业务返回快照；HTTP Pydantic 类校验接口契约；LLM Pydantic 类约束模型任务输出；`TypedDict` 表达图的共享通道；LangChain 消息携带模型协议与历史结果。它们的字段相似，不代表它们都映射到数据库表。

本章覆盖生产数据模型：业务ORM、内部dataclass、HTTP/LLM与远程参数Pydantic模型、一个业务State。远程替换新增参数快照/入参/返回类型和远程状态联合，旧本地响应类仅用于历史读取。异常类和服务类不属于数据模型；测试替身单列于第十章。

### 3.2 SQLAlchemy ORM

定义文件：[model/case.py](../backend/app/model/case.py)。

| 类 | 全部字段/结构 | 创建、消费及必要性 |
| --- | --- | --- |
| `Base(DeclarativeBase)` L10 | 无业务字段；提供 metadata 和 ORM 声明基类 | 模块加载定义；`CaseRecord` 继承；`Database.__init__` 用 `Base.metadata.create_all`。不是一张表。 |
| `CaseRecord(Base)` L14 | `id: Mapped[str]`，Text 主键；`title`、`created_at`、`updated_at` 均 Text 非空；表名 `cases` | `CaseRepository.save_turn(new_case=True)` 构造，Session 插入；`get_summary/list_cases` 查询；更新轮次只改 `updated_at`。`ix_cases_updated_at` 为更新时间降序索引。 |

时间不是数据库 datetime 类型，而是 `_timestamp()` 生成的 UTC ISO 字符串；案件 ID 为服务层生成的 UUID 字符串。表中没有案情、消息、事实、分析正文或用户归属字段。

### 3.3 内部 dataclass：案件快照与法规解析

| 类与定义位置 | 每个字段含义 | 生产者 → 消费者；为什么需要 |
| --- | --- | --- |
| `CaseSummary`，[model/case.py](../backend/app/model/case.py) L27 | `id: str` 案件标识；`title: str` 首条消息截取；`created_at: str` 创建时间；`updated_at: str` 最近轮次开始时间 | `CaseRepository._summary(CaseRecord)` → 列表 API、`CaseService.get_case`。脱离 Session 的只读元数据快照；`frozen=True`。 |
| `CaseMessage`，同文件 L35 | `id: int` 展示用序号；`role: Literal['user','assistant']`；`content: str` 正文；`created_at: str`；`result: dict \| None = None` 对应轮分析 | `_case_message` 将旧 dict 或 LangChain 消息转换 → `CaseDetail.messages`、轮次返回。不是 ORM 消息表。 |
| `CaseDetail`，同文件 L44 | `summary: CaseSummary`；`messages: list[CaseMessage]` 全量对话；`facts: dict[str,str]` 当前事实；`question: str` 当前目标；`result: dict \| None` 当前状态中的分析 | `CaseService.get_case` 合并 ORM summary 和 Checkpoint → 详情 API、`CaseService.turn`。把两个存储来源组装成一个业务对象。 |
| `Settings`，[config.py](../backend/app/config.py) L12 | 24个配置字段见2.4；`document_dirs` 为属性 | `services`、入库 CLI、MCP 与测试直接创建 → 资源初始化。不可变配置，不是案件内容。 |
| `TextSpan`，[knowledge.py](../backend/app/service/knowledge.py) L33 | `start: int` 文本区间起点；`end: int` 排他终点；`page: int \| None` PDF 1-based 页码，非 PDF 为 None | `_join_text` 建源文本偏移；`parse_articles` 重建条内偏移 → `Article.page_spans`、`_pages_in_range`。使跨页法条仍能追溯页码。 |
| `Article`，同文件 L40 | `number: str` 原条号数字部分（含“之”）；`text: str` 完整条文；`page_spans: tuple[TextSpan,...]` 条内页区间；`pages` 属性为去重排序页码 | `parse_articles` → `_chunks`、`split_source_articles`。解析期完整条文对象；它不等于 HTTP `ArticleResponse`，不含文件名、引用 ID 等展示字段。 |

`frozen=True` 禁止字段重新绑定，不会深度冻结列表/字典。例如 `CaseDetail.facts` 仍是可变字典；不能把这些模型理解成完全不可变持久化对象。

### 3.4 Pydantic 请求模型

| 类与定义 | 字段、限制 | 生成与使用 |
| --- | --- | --- |
| `CaseRequest`，[schema/analysis.py](../backend/app/schema/analysis.py) L4 | `case: str`，长度 10–12000 | FastAPI 解析 `/api/analyze` JSON 创建 → `routes.analyze` strip 后传 `Analyzer.run`。无历史/案件 ID。 |
| `MessageRequest`，[schema/case.py](../backend/app/schema/case.py) L94 | `message: str`，长度 1–12000 | 当前没有单独以它为请求类型的端点；作为下述类的继承基类复用约束。 |
| `CaseTurnRequest(MessageRequest)` | 继承message；case_id可省略/null；新增可选request_id（1–200字符，不能全空白） | 先用唯一request_id预留轮次再创建案件；省略ID时生成新ID，保留旧调用方式；同ID不同case_id或消息409。 |

长度约束发生在 strip 之前，所以全空格仍需路由检查。`GET` 路径参数与健康检查没有另外定义 Pydantic 请求类。

### 3.5 HTTP 分析与案件响应模型

以下定义均在 [schema/case.py](../backend/app/schema/case.py)。这些对象主要由 FastAPI 根据路由返回的字典进行响应验证和序列化，而非 Service 手动实例化。

| 类 | 每个字段与用途 | 谁生成数据 → 谁使用 |
| --- | --- | --- |
| `ArticleResponse` L6 | `id: str` 被允许的引用 ID；`law_name: str` 法规名称；`article_number: str` 条号；`article_label: str` 完整标题；`text: str` 全文；`source_file: str` 原文件；`source_type: str` pdf/docx/txt；`pages: list[int]`；`start_page/end_page: int \| None = None` | `KnowledgeBase.get_article` 产生正文与来源，`_analyze` 或查条工具补 `id` → 分析引用和 `LookupSuccess.article`。`get_article` 本身不保证带 ID。 |
| `AnalysisResponse` L84 | `facts: list[str]` 格式化事实；`issues: list[str]`；`articles: list[ArticleResponse]`；`analysis: str`；`missing_information: list[str]`；`suggestions: list[str] = []`；`tool_results` 工具联合列表，默认工厂空列表 | `_analyze` 从事实、LLM draft、知识库和工具结果装配 → `/analyze`、消息 result、案件 result、轮响应 result。HTTP 中模型输出的 `citation_ids` 已被替换成完整文章。 |
| `CaseSummaryResponse` L102 | `id/title/created_at/updated_at: str`，与内部 summary 一一对应 | 列表路由 `asdict(CaseSummary)`，详情嵌套 summary → 前端侧栏。 |
| `CaseMessageResponse` L109 | `id: int`；`role` 用户/助手；`content: str`；`created_at: str`；`result: AnalysisResponse \| None = None` | `_case_message` 生成业务数据，`asdict` 或 `__dict__` 输出 → 详情与轮响应。`result` 为该条助手消息当时快照。 |
| `CaseDetailResponse` L117 | `summary: CaseSummaryResponse`；`messages: list[CaseMessageResponse]`；`facts: dict[str,str]`；`question: str`；`result: AnalysisResponse \| None`（此字段无默认，必须提供，可为 null） | `get_case → asdict(CaseDetail)` → 前端 `useCase`；首次模型失败可返回 result=null。 |
| `CaseTurnResponse` | 保留case_id/messages/facts/question/result及外层analysis/articles/suggestions；新增turn_id/request_id/status=succeeded | 发布前由Service完整校验并保存JSON；成功重发原样读取，不重新执行图。 |
| `TurnStatusResponse` | turn_id/request_id/case_id、status、last_stage、checkpoint_id、facts_version、error_code、时间及response | GET /api/turns/{turn_id}；重复pending/running的POST返回202；重复failed的POST返回已有失败状态。 |

### 3.6 工具响应：按名称与状态判别

定义：[schema/case.py](../backend/app/schema/case.py)、[model/severance.py](../backend/app/model/severance.py)。

| 工具/模型 | 结构与用途 |
| --- | --- |
| lookup_law_article | LookupSuccess/NotFound/Ambiguous；全文ArticleResponse或候选来源，保留原有引用卡片 |
| SeveranceInputs | 完整最新快照：type、monthlySalary、workMonths、remainderDays、city、noticeSalary、avgWage、taxFreeLimit、minimumWage、standardContext、requiresSpecialRules。未知/撤回为null |
| SeveranceArguments | 仅远端实际接受的monthlySalary、workMonths、type、avgWage、taxFreeLimit，另有可选city/noticeSalary；extra=forbid，金额有限非负，月份严格整数 |
| SeveranceData | 服务输出必填grossSeverance、netSeverance、tax、taxFreeLimit、canonicalUrl；可选折算N、工资基数、封顶、基础/额外部分；允许保留远端额外字段 |
| SeveranceToolResponse | name=calculate_severance_pay；result按status分为ok、needs_input、unsupported、service_error |
| SeveranceSuccess | source、arguments、data、原始content、范围核对minimum_wage、standard_context、limitations；内容来自远程，非模型生成 |
| SeveranceNeedsInput | message及missing_fields，没有金额 |
| SeveranceUnsupported / ServiceError | message，异常另有脱敏code，没有金额 |
| CompensationParameters/Success/NeedsInput/ToolResponse | 仅读取已保存的estimate_compensation历史结果；旧工具不注册，不执行；前端标记“历史本地试算” |

外层用name选工具类型，内层用status选结果。MCP输入/输出另按本次tools/list的JSON Schema验证，成功数据还经过Pydantic校验；canonicalUrl限制HTTP(S)。可选参数在HTTP Schema中可能补null，前端只列非空参数；真正发送给MCP的字典始终exclude_none。

### 3.7 两个 LLM 结构化输出模型

定义：[model/workflow.py](../backend/app/model/workflow.py) L6、14；生产者为 `Analyzer._structured` 对供应商输出的解析/校验。

| 类 | 全字段与消费者 | 技术意义 |
| --- | --- | --- |
| `TurnUnderstanding(BaseModel)` | `fact_updates: dict[str,str]` 本轮新增/更正（也允许补入近期未回复事实）；`question: str \| None` 新咨询目标或 null；`search_query: str` 检索草案。由 `_understand_turn` 创建 → `_understand` 合并。 | 一般案情仍提增量事实，计算参数另输出完整最新快照；与 State 的 facts_by_key/search_query 不同，它是增量理解结果。原三个字段仍必需；另有severance_inputs完整计算快照及request_severance布尔意图，默认空快照/false兼容旧测试及非计算轮次。question可null不代表可省略。 |
| `LegalAnalysisDraft(BaseModel)` | `issues: list[str]`；`analysis: str`；`citation_ids: list[str]`；`missing_information: list[str]`；`suggestions: list[str]`。由 `_analyze` 调 `_structured` 创建 → 代码过滤并装配 AnalysisResponse 字典。 | 故意不让模型返回完整文章/工具执行结果，减少编造来源与金额的机会。字段描述引导输出，但 suggestions 数量不是 Pydantic max_length 强约束，最终由代码截至 2。 |

这两个类虽在 `model` 包，仍是 Pydantic，不是 dataclass。`Field(description=...)` 的中文说明会进入 `model_json_schema()`，随 Prompt 发给模型；真正的格式限制由 Pydantic 解析验证，真正的业务依据限制由后续代码与提示词共同承担。

### 3.8 ConversationState 全字段与更新规则

定义：[workflow.py](../backend/app/service/workflow.py) L26。`TypedDict(total=False)` 表示类型层面允许部分字段缺失，**不是运行时 Pydantic 校验器**；节点返回的也只是局部更新。

| State 字段 | 类型/含义 | 写入者 → 读取者 | 更新语义 |
| --- | --- | --- | --- |
| `incoming_message` | `str` 本轮输入 | `run/run_turn` → understand、choose_tools | 普通覆盖 |
| `facts_by_key` | `dict[str,str]` 当前事实快照 | `_understand` → retrieve 查询、choose_tools、注入计算工具、analyze、get_case | 普通覆盖；增量合并由 `_merge_facts` 自己完成 |
| `question` | `str` 当前咨询目标 | `_understand` → choose_tools、analyze、get_case | 普通覆盖，代码显式继承历史目标 |
| `search_query` | `str` 最终拼接的检索查询 | `_understand` → `_retrieve` | 每轮覆盖 |
| `retrieved` | `list[dict]` 检索块及成功精确查条文章 | `_retrieve`、`_collect_tools` → choose_tools/analyze | 每轮先覆盖；工具阶段按 ID 去重后覆盖 |
| `messages` | `Annotated[list[AnyMessage], add_messages]` 用户/助手历史 | 入口写 HumanMessage、record 写 AIMessage → understand、analyze、get_case | 消息 Reducer 按消息 ID 合并/追加 |
| `severance_inputs` | `dict`，经Pydantic验证的最新计算快照 | understand → InjectedState/计算工具 | 每轮完整覆盖，撤回写null，不保留被更正的旧数 |
| `request_severance` | `bool`，本轮是否需要试算 | understand → choose_tools | true而无计算tool_call时显式报错，不能转模型心算 |
| `tool_messages` | 同上，当前工具协议消息 | `_choose_tools` 用 `Overwrite` 重置 → ToolNode 追加 ToolMessage → collect/analyze | 每轮工具选择成功返回时重置；若选择调用先失败，旧通道可能仍在 |
| `tool_results` | `list[dict]` 已执行工具的结构化包装 | choose 清空、collect 写入 → analyze | 普通覆盖 |
| `result` | `dict` 最新已生成分析 | `_analyze` → `_record`、get_case/turn | 普通覆盖；若本轮在 analyze 前失败可能仍为旧 result |

### 3.9 LangChain 消息与无显式类的载荷

| 表示 | 当前使用方式 |
| --- | --- |
| `HumanMessage` | `run_turn` 创建用户历史，`_choose_tools` 创建工具选择提示，带 created_at 的历史用户消息可存档。 |
| `AIMessage` | `_record` 创建最终助手历史；`content=analysis`，`additional_kwargs={created_at,result}`。工具选择返回的 AIMessage 则携带 `tool_calls`。 |
| `ToolMessage` | ToolNode 执行结果，`tool_call_id` 对应 AIMessage 的调用 ID，content 是 JSON 字符串。 |
| `AnyMessage` | 多种 LangChain 消息类型的联合类型标注，不是项目另写的类。 |
| `Document` | LangChain 导入类型：`page_content` 检索文本、`metadata` 法条及页码；由 `split_source_articles` 创建，映射为Milvus实体；非 python-docx 的 Document。 |
| 检索块/工具结果/result 字典 | 没有独立业务 dataclass；完整字段契约见本章与第七章。内部字典直到 HTTP 出口才接受对应 Schema 校验。 |

### 3.10 完整模型关系图

```mermaid
classDiagram
    Base <|-- CaseRecord
    CaseRecord ..> CaseSummary : Repository._summary
    CaseSummaryResponse ..> CaseSummary : 相同字段的HTTP契约
    CaseDetail *-- CaseSummary
    CaseDetail *-- CaseMessage
    CaseDetailResponse *-- CaseSummaryResponse
    CaseDetailResponse *-- CaseMessageResponse
    CaseMessageResponse --> AnalysisResponse
    CaseDetailResponse --> AnalysisResponse
    CaseTurnResponse *-- CaseMessageResponse
    CaseTurnResponse --> AnalysisResponse
    MessageRequest <|-- CaseTurnRequest
    CaseRequest ..> ConversationState : run
    CaseTurnRequest ..> ConversationState : run_turn
    ConversationState --> TurnUnderstanding : understand任务
    TurnUnderstanding ..> ConversationState : 合并事实与目标
    ConversationState --> LegalAnalysisDraft : analyze任务
    LegalAnalysisDraft ..> AnalysisResponse : 过滤引用并装配
    AnalysisResponse *-- ArticleResponse
    AnalysisResponse *-- LookupToolResponse
    AnalysisResponse *-- CompensationToolResponse
    LookupToolResponse --> LookupSuccess
    LookupToolResponse --> LookupNotFound
    LookupToolResponse --> LookupAmbiguous
    LookupSuccess *-- ArticleResponse
    LookupAmbiguous *-- ArticleSourceResponse
    CompensationToolResponse --> CompensationSuccess
    CompensationToolResponse --> CompensationNeedsInput
    CompensationSuccess *-- CompensationParameters
    Article *-- TextSpan
    Article ..> Document : split_source_articles
    Document ..> ArticleResponse : 检索后取全文并补ID
    Settings ..> ConversationState : 配置驱动运行
```

```mermaid
flowchart LR
    JSON[HTTP JSON] --> REQ[CaseRequest 或 CaseTurnRequest]
    REQ --> SERVICE[API → Analyzer 或 CaseService]
    SERVICE --> STATE[ConversationState / HumanMessage]
    STATE --> TU[LLM → TurnUnderstanding]
    TU --> MERGE[增量合并 facts_by_key]
    MERGE --> RAG[Document → 检索块字典]
    RAG --> TOOL[可选工具 → tool_results]
    TOOL --> LAD[LLM → LegalAnalysisDraft]
    LAD --> ASSEMBLE[citation_ids 过滤 / 全文装配 / result 字典]
    ASSEMBLE --> AI[AIMessage.additional_kwargs.result]
    AI --> DETAIL[CaseSummary + CaseMessage → CaseDetail]
    DETAIL --> HTTP[CaseDetailResponse 或 CaseTurnResponse]
    ASSEMBLE -->|单次分析| AR[AnalysisResponse]
```

### 3.11 结构相似模型并列比较及精简空间

| 对比对象 | 相似点 | 分开定义的理由 | 合理优化方向（未实施） |
| --- | --- | --- | --- |
| CaseRecord / CaseSummary / CaseSummaryResponse | 四个元数据字段一样 | ORM 有 Session/表行为；dataclass 是业务快照；Pydantic 是 HTTP 边界 | 保留边界，用统一映射或契约测试减少字段漂移；不建议直接返回 ORM 代替全部层。 |
| CaseMessage / CaseMessageResponse | 消息字段相同 | 前者兼容内部 dict，result 只标 dict；后者校验嵌套 AnalysisResponse | 可以统一转换入口；当前 `asdict` 与 `__dict__` 两套方式可收敛。 |
| CaseDetail / CaseDetailResponse | 一样的聚合形状 | 内部模型不绑定 HTTP 细节，外部校验嵌套内容 | 可由 DTO 映射函数集中转换，不必让 Service 直接依赖 FastAPI。 |
| LegalAnalysisDraft / AnalysisResponse | issues、analysis、缺项、建议 | Draft 含 citation_ids；最终 Response 含代码生成 facts、完整 articles、tool_results | 不应简单合并，否则把来源/工具结果生成权交给模型。 |
| TurnUnderstanding / ConversationState | question、search_query 与事实有关 | 前者是单次理解增量；后者包含完整状态、历史和产物 | 保留；可为内部 result/retrieved 补 TypedDict，减少裸 dict。 |
| CaseDetailResponse / CaseTurnResponse | 都有消息、事实、目标、结果 | 详情返回全量，轮响应返回末尾两条且不含 summary | 可统一“详情即发送结果”或使用明确增量响应；需考虑兼容客户端。 |
| CaseTurnResponse 外层分析 / result 中分析 | analysis、articles、suggestions 重复 | 当前接口兼容形状，源码未声明进一步理由 | 下一版本可去外层重复字段，或明确标记兼容字段；不要在本文分析时改接口。 |
| Article / Document / ArticleResponse | 都有文本 | 原文解析、向量块、HTTP 全文处于不同阶段 | 保留职责差别，抽出共享元数据类型有价值。 |
| MessageRequest / CaseTurnRequest | message 约束 | 继承复用 | 当前仅一个子类，无独立调用者；可内联，收益较小。 |
| Python HTTP 类型 / App.vue TS 类型 | 字段重复 | 跨语言契约 | 可从 OpenAPI 生成 TS；当前 TS 只表示页面用到的部分，不能当完整后端 Schema。 |

## 四、API 层与 Service 层

### 4.1 六个业务接口逐项核对

统一前缀 `/api`，定义于 [routes.py](../backend/app/api/routes.py)。此外 FastAPI 使用默认文档能力提供 `/docs`、`/redoc`、`/openapi.json`，它们不是另写的业务路由。

| 方法、路径与函数 | 参数/请求模型 | 依赖注入 | 响应/调用链 | 主要异常 |
| --- | --- | --- | --- | --- |
| `GET /api/health`，`health` L21 | 无 | `get_settings → request.app.state.services[0]` | 普通 dict，无显式 response_model：`{status:'ok',chat_model:...}` | 配置/对象初始化失败可 500；不检测实时上游可用性 |
| `POST /api/analyze`，`analyze` L26 | JSON `CaseRequest.case` 10–12000；strip 后不能空 | `get_analyzer` | `await Analyzer.run → graph.ainvoke → result`；`AnalysisResponse` | 参数 422；上游 502/504；内部 500 |
| `GET /api/cases`，`list_cases` L34 | 无分页、筛选参数 | `get_case_service` | `await CaseService.list_cases → 有界线程repository.list_cases → select → CaseSummary → asdict`；`list[CaseSummaryResponse]` | 数据库 500 |
| `POST /api/case-turns` | CaseTurnRequest；strip message | get_case_service | 预留去重→案件锁→图执行→响应校验→事务发布；已有请求返回原轮次/结果 | pending/running重发202；不同输入409；空白422；案件不存在404；模型502/504；数据库/程序500 |
| `POST /api/case-turns/stream` | 同上，Vue生成request_id | get_case_service | 共享执行入口，服务持有后台任务，StreamingResponse观察持久化事件 | 格式/冲突在响应头前校验；执行失败走error/done；断线不取消轮次 |
| `GET /api/turns/{turn_id}` | 轮次ID | get_case_service | ORM读取持久化状态及成功响应；TurnStatusResponse | 缺失404 |
| `GET /api/cases/{case_id}` | 路径case_id | get_case_service | ORM发布指针→指定Checkpoint的事实/结果；用户历史保留，未发布助手草稿过滤 | 无案件404；读取错误500 |
| `GET /api/documents/{filename}`，`document` L54 | 路径文件名；白名单扩展名与目录 | `get_settings` | 根据 `Settings.document_dirs` 读源文件；TXT PlainTextResponse、DOCX/PDF FileResponse | 非法/不存在/不支持 404；TXT 无法解码 422 |

### 4.2 多轮完整调用链

见 [CaseService](../backend/app/service/cases.py) L77：

1. API校验并strip消息；request_id缺省时生成。ORM先原子预留轮次，唯一约束去重；已有请求直接返回状态/保存响应，不创建案件。
2. 只有预留成功者进入_case_lock(case_id)；新案使用预留时生成的ID，续案在锁内确认存在。
3. running/prepare，保存案件元数据；在执行图前固定旧已完成Checkpoint为初始发布指针。
4. 从已发布Checkpoint取事实、目标与计算快照；排除未发布助手草稿，保留用户历史；run_turn执行七节点，回调记录实际阶段，Saver写草稿。
5. 取得完成Checkpoint，CaseTurnResponse校验成功后，一个ORM事务保存成功响应、succeeded状态及case_commits指针。
6. 返回保存响应；发生异常则记录failed与最后阶段，详情继续使用旧发布指针。错误格式保留，并通过X-Turn-ID查询轮次。

案件锁覆盖第2至第6步，包含图读取已有状态、执行七节点、保存Checkpoint、读取最终详情与组装响应。锁登记和引用计数修改没有await；持有者与等待者都计数，正常返回、异常、等待者取消均在finally减计数，归零即删除。不同案件使用不同锁；仅保证同进程、同一lifespan服务实例内的顺序。ORM事务仍只覆盖每次仓储读写，模型等待不持有Session或长事务。可控事件验收见[第2步报告](CASE_CONCURRENCY_STEP2.md)。

成功响应末两条为本轮user/assistant，新消息附带turn_id；失败用户消息仍可能造成历史中连续user。未发布助手消息不展示、不带入下一轮历史。完整契约与实测次数见[TURN_PERSISTENCE.md](TURN_PERSISTENCE.md)。

### 4.3 CaseService 与 CaseRepository 的关系

| 维度 | CaseRepository | CaseService |
| --- | --- | --- |
| 负责什么 | `cases` 元数据的增/查/更新时间与 ORM 转快照 | 新案/续案流程、并发锁、触发图、合并元数据和会话状态、响应组合 |
| 是否知道 LangGraph | 不知道 | 依赖 Analyzer |
| 是否保存聊天正文 | 不保存；`save_turn` 名称容易误导 | 委托 Analyzer + Saver 保存 |
| 返回类型 | `CaseSummary` 列表/单个/None；写方法返回 None | `CaseDetail`/None、轮次字典 |
| 事务边界 | 每个仓储方法各自 Session/事务 | 没有覆盖 ORM + Checkpoint 的总事务 |

仓储隔离 SQLAlchemy 操作，Service 隔离业务编排，是可单独替换测试的边界。当前 Service 同时承担了 HTTP 形状拼装，导致 `turn` 返回值与 `CaseTurnResponse` 字段重复维护，是后续可以精简的地方。

### 4.4 异常处理真实路径

[exceptions.py](../backend/app/exceptions.py) `install_exception_handlers` L119 安装三类异常处理器，再注册 `_catch_unexpected` HTTP 中间件。已知 HTTP/校验/案件缺失经异常处理器；其余异常在中间件捕获，避免外层 ServerErrorMiddleware 将原始异常再次抛进服务日志。

| 异常条件 | 状态与 detail |
| --- | --- |
| `CaseNotFoundError` | 404 `案件不存在` |
| `RequestValidationError` | 422 `请求参数无效`，不回显输入/字段细节 |
| HTTP 404 | 404 `资源不存在` |
| HTTP 422 | 仅允许 `案情不能为空`、`消息不能为空`、`文本文件无法解码`，其他统一参数无效 |
| `APITimeoutError`、DashScope timeout/GatewayTimeout，或 APIStatusError 408/504 | 504 `模型服务响应超时，请稍后重试` |
| OpenAI APIError、DashScopeError、EmbeddingServiceError、ModelOutputError | 502 `模型服务暂时不可用，请稍后重试` |
| KnowledgeServiceError | 503 `Milvus 知识库不可用或集合配置不匹配，请检查检索服务`；不作为空命中 |
| SQLAlchemyError、sqlite3.Error | 500 `数据库暂时不可用，请稍后重试` |
| 其他异常 | 500 `服务发生错误，请稍后重试` |

`_structured` 只包装输出解析/验证相关错误；网络错误继续向上，由统一层分类。没有应用自写的自动重试或降级分析；底层 SDK 的默认重试行为不能当作项目设计的恢复策略。

`_log_failure` 使用方法、路由模板（不带实际案件 ID/文件名）、异常类名及 traceback 的文件/行号/函数名，不记录异常文本或局部变量；遍历 cause/context 时避免循环。`_RedactEmbeddingProviderLog` 把该 LlamaIndex 日志器 ERROR 及以上内容替换成固定文字。此策略不代表所有第三方、访问日志或部署日志都已全局脱敏。

## 五、数据库与状态持久化

### 5.1 ORM Engine、Session 与事务

[Database](../backend/app/database.py) L14 的 `create_engine(URL.create('sqlite', database=str(path.resolve())), connect_args={'timeout':30})` 指定业务库绝对路径，超时 30 秒。Engine 是连接管理入口，不是 Session。`sessionmaker(..., expire_on_commit=False)` 生成每次操作独立的工作会话，提交后保留对象字段可访问性。

`session()` 是 `@contextmanager`：yield Session 给仓储；正常返回 `commit()`，异常 `rollback()` 后重新抛出；外层 `with session_factory()` 最终关闭会话。因此重复主键插入失败不会污染下一个业务操作。`create_all` 只为 metadata 中不存在的表/索引建结构，并不是 Alembic 迁移，不会把老消息自动迁入 Checkpoint。

`CaseRepository.list_cases` 按 `updated_at DESC, created_at DESC` 排序；`get_summary` 用主键 `session.get`；日期存为字符串，当前生成的统一 UTC ISO 格式利于排序，但旧数据格式若不统一，排序仍可能不符真实时间。依据：[cases.py](../backend/app/service/cases.py) L46、53、58。

### 5.2 同一文件中的两套存储责任

```mermaid
flowchart TB
    subgraph F[默认 data/cases.sqlite3]
        C["cases：id / title / created_at / updated_at"]
        T["case_turns：唯一request_id / turn_id / status / stage / checkpoint_id / response"]
        P["case_commits：每案已发布checkpoint_id / turn_id / facts_version"]
        E["turn_events：实际节点事件与已提交结果事件"]
        CP["checkpoints：thread_id / checkpoint_ns / checkpoint_id / parent_checkpoint_id / type / checkpoint BLOB / metadata BLOB"]
        W["writes：thread_id / checkpoint_ns / checkpoint_id / task_id / task_path / idx / channel / type / value BLOB"]
        SYS["sqlite_sequence：SQLite 系统表，保留；当前 messages 旧表已备份并删除"]
        C -.->|id 等于 thread_id，逻辑关联，无外键| CP
        CP -.->|线程、命名空间、检查点关联| W
    end
    ORM[SQLAlchemy Engine + 每次 Session] --> C
    ORM --> T
    ORM --> P
    ORM --> E
    SAVER[aiosqlite.Connection + AsyncSqliteSaver] --> CP
    SAVER --> W
    subgraph VECTOR[另一存储位置]
        CH["Milvus labor_law_v3_1024：Dense + BM25 + 检索正文 + 法规元数据"]
    end
    KB[KnowledgeBase] --> CH
```

Checkpoint 表结构不是项目 ORM 声明，而是当前安装依赖 `langgraph.checkpoint.sqlite.aio.AsyncSqliteSaver.setup()` 创建。本次读取了依赖实现：`checkpoints` 复合主键为 `(thread_id, checkpoint_ns, checkpoint_id)`；`writes` 复合主键再含 `task_id,idx`。依赖内部会启用 WAL，并兼容较旧 writes 表的 task_path 列。这是**库级机制**，不要误记为业务代码显式执行了 WAL 配置/迁移。

### 5.3 AsyncSqliteSaver如何工作

资源入口在[dependencies.py](../backend/app/dependencies.py)：异步上下文`AsyncSqliteSaver.from_conn_string` → await setup → 注入Analyzer → compile(checkpointer=saver)。路径与原库相同，不转换或删改Checkpoint。

图以节点执行的步骤/超步生成检查点，不是等HTTP成功时才写一次。Saver序列化通道值、版本、元信息及中间任务写入；消息在BLOB里，不是普通JSON消息表。aget_state还原StateSnapshot；内部保留checkpoint_id并区分草稿与发布，轮次接口公开阶段和提交版本，不公开原始next/tasks。

AsyncSqliteSaver内部用异步锁协调连接，aiosqlite管理SQLite工作线程；它与Service按case_id的整轮asyncio.Lock是两层保护。前者短暂协调连接访问，后者维护同案业务顺序；不同案件不共享整轮锁。

`case_id` 来自 UUID，`run_turn/get_conversation` 均设置：

```python
config = {"configurable": {"thread_id": case_id}}
```

同 ID 恢复相同线程，另 ID 隔离通道历史；没有另建 thread_id 映射表、租户 ID 或外键级权限机制。不给 checkpoint_id 时读取最新版本；项目没有对外提供版本回滚、检查点列表或删除 API。

### 5.4 保存与恢复的内容

| 内容 | 位置与恢复方式 |
| --- | --- |
| 标题、创建/更新时间 | ORM `cases`；仓储查询 |
| 用户/助手全文 | State.messages；最终助手 `content` 为 analysis |
| 当前结构化事实与目标 | case_commits指向的Checkpoint内facts_by_key/question；最新图状态可能是未发布草稿 |
| 最近一次分析 | 已发布Checkpoint内result；轮次表还保存成功HTTP响应 |
| 各历史轮的完整结果 | 每条 AIMessage.additional_kwargs.result，含当时事实字符串、引用全文和工具结果 |
| 最新工具协议 | State.tool_messages 中 HumanMessage/AIMessage.tool_calls/ToolMessage；正常下一轮选择阶段重置 |
| 最新结构化工具执行结果 | State.tool_results；历史结果也嵌在各轮 result 中 |
| 最新检索查询/命中 | State.search_query / retrieved；旧版 checkpoint 记录仍可能保留历史步骤快照 |

历史助手结果包含事实的 `list[str]` 快照，但没有为每个历史轮额外定义 `facts_by_key` 业务表。若要结构化恢复任意一轮的全部通道，需要检查点历史能力，当前 API 没有直接提供。

```mermaid
flowchart TD
    REQ[case-turns 请求] --> RESERVE[唯一request_id预留并去重]
    RESERVE --> META[案件锁内提交元数据]
    META --> LOAD[已发布事实基线与过滤后历史]
    LOAD --> USER[写入 incoming_message / 追加 HumanMessage]
    USER --> U[understand 更新事实与目标]
    U --> R[retrieve / choose_tools / 可选工具]
    R --> A[analyze 产生新 result]
    A --> RECORD[record 追加带 result 的 AIMessage]
    RECORD --> DONE[保存草稿Checkpoint]
    DONE --> VALIDATE[Pydantic响应校验]
    VALIDATE --> COMMIT[事务提交轮次成功与发布指针]
    COMMIT --> READ[详情读取已发布事实和分析]
    USER -.-> SAVE[各执行步骤可形成 Checkpoint]
    U -.-> SAVE
    R -.-> SAVE
    A -.-> SAVE
    STOP[进程退出后重启] --> REOPEN[新建对象，打开相同路径]
    REOPEN --> GET[GET详情按发布指针读取Checkpoint]
    GET --> READ
```

### 5.5 单次与多轮的持久化差异

| 模式 | 调用 | 保存本次会话？ | 历史来源 |
| --- | --- | --- | --- |
| 单次 | `Analyzer.run(case)` → `self.graph.ainvoke` | 否；无 thread config、无 Saver | 只使用本次输入；旧 previous_messages 内部参数已删除，HTTP 契约不变 |
| 多轮 | `CaseService.turn` → `Analyzer.run_turn` → `conversation_graph.ainvoke` | 是；元数据和 Checkpoint 分开提交 | 从 thread_id 恢复已有 State，再写入本轮输入 |

两种模式执行相同节点，都会尝试工具选择、支持工具与引用、执行 record。单次即使产生 AIMessage，也只在内存中构造，`run` 最终仅返回 result。

### 5.6 旧数据/Checkpoint 兼容的实际范围

1. [CaseRepository](../backend/app/service/cases.py) 使用与旧 `cases` 表相同的四字段，不改其数据；[test_database.py](../tests/test_database.py) 继续验证 ORM 初始化不会改变其他数据库中的旧 messages/checkpoints 表，包括未迁移的非空消息表。这是避免启动时自动删表的保护测试，不代表当前工作库还保留 messages；该测试的简化 checkpoint 表也不是任意旧结构兼容证明。
2. `_case_message` 遇 dict 直接 `CaseMessage(**item)`；遇 LangChain 消息从 additional_kwargs 取时间/结果。
3. [workflow.py](../backend/app/service/workflow.py) 的 `_message_role/_message_content/_message_result` 允许读取旧 dict 或新消息对象。
4. `_merge_facts` 在续聊时归一化旧键，如“工龄”变“工作年限”；只读旧详情时不会主动改写旧事实。
5. `add_messages` 在新轮次输入更新时会把支持的旧字典消息转换为 LangChain 消息；旧顶层 result/created_at 可由库的消息转换进入附加字段。已有测试验证历史 result 和续聊序号仍保留。
6. [test_workflow.py](../tests/test_workflow.py) `test_legacy_dict_checkpoint_is_readable_and_continuable` 构造的是可被现用 Saver 读取的旧 State 内容。没有覆盖任意跨版本序列化格式、所有旧节点执行中断状态或损坏库。

兼容策略是有限读取兼容，不是正式版本化迁移系统。若其他数据库仍有普通 messages 表，其内容不会被自动加载进当前案件详情；非空时必须先评估迁移，不能直接删除。

### 5.7 模型调用失败时状态如何保留

`save_turn` 在调用模型前提交，因此即使第一轮理解失败，案件记录通常已存在。图入口的用户消息也可进入检查点；[test_first_turn_failure_keeps_user_message_and_can_resume](../tests/test_workflow.py) 验证首轮失败后保留一条 user，下一次补充仍可恢复目标与待处理事实。

| 失败位置 | 可能保留的状态 | 对页面的影响 |
| --- | --- | --- |
| `_understand` 模型校验失败 | 新用户消息；旧 facts/question/result；新案 result=None | 发送报错，但刷新侧栏和详情可能看到未回复消息 |
| `_retrieve` / `_choose_tools` / 工具阶段失败 | 本轮事实/目标可能已存草稿 | 详情继续显示旧提交事实与分析；GET轮次返回failed与最后阶段 |
| `_analyze` 失败 | 新事实、检索、工具结果可能已存草稿 | 旧已发布结果仍可读，新事实不配给旧分析 |
| record/响应校验/发布失败 | 新result或完整图状态可能已写入草稿 | 无发布事务成功则不展示新结果；同ID重发查询失败状态 |
| 发布成功但HTTP响应丢失 | 成功响应及提交指针已保存 | 同request_id重发返回保存结果，图和消息数不增加 |

同request_id重发不重新执行图，返回已有轮次/成功响应；不同ID是明确的新轮次。项目没有调用invoke(None)精确续跑，重启将中断轮次标failed/interrupted。模型回顾未回复用户事实仍是语义恢复；已发布事实/分析则由case_commits固定，草稿不发布。尚未写入Checkpoint的内容与数据库故障不保证保留。

### 5.8 2026-12-05 实际数据库清理核查

本节是当前工作库的实际核查与维护记录，第九章仍为模拟案例。先以只读连接检查 [cases.sqlite3](../data/cases.sqlite3) 的全部 sqlite_master 对象、行数、列、外键、索引及 Checkpoint 序列化格式，再短暂停服进行一次性维护。

| 表 | 清理前 | 清理后 | 结论 |
| --- | ---: | ---: | --- |
| cases | 6行 | 6行 | SQLAlchemy 业务元数据，四字段和索引不变 |
| checkpoints | 72行 | 72行 | SqliteSaver 版本化状态，表结构及所有BLOB不变 |
| writes | 156行 | 156行 | SqliteSaver 中间任务写入，表结构及所有BLOB不变 |
| messages | 0行 | 删除 | 无生产读写，无其他表/视图/触发器依赖，无待迁移数据 |
| sqlite_sequence | 0行 | 0行，保留 | SQLite AUTOINCREMENT 系统表，不手动删除或改写结构 |

messages 原字段为 id、case_id、role、content、result_json、created_at，主键为自增整数，case_id 曾以外键关联 cases。删除它时专属索引 ix_messages_case_id 随表移除。cases、checkpoints、writes 的列和主键见第5.2节；ix_cases_updated_at 及三个核心表的主键索引全部保留。不存在其他闲置业务表；6个案件ID与6个 Checkpoint 线程ID对应，失败请求保留的用户消息也没有删除。

使用 `sqlite3.Connection.backup()` 创建清理前备份 [cases-before-messages-cleanup-20261205T050832Z.sqlite3](../data/backups/cases-before-messages-cleanup-20261205T050832Z.sqlite3)，包含提交到 WAL 的内容。备份先通过完整性检查和全部表指纹比对；进入显式维护事务后再次确认数据库未改变且 messages 仍为空，再 DROP 这一个表。此维护操作未放入生产初始化、Database 构造函数、服务启动或请求路径。备份目录加入 Git 忽略。

**保留兼容的实际证据**：全部72条 Checkpoint 均可反序列化，其中4条含旧字典消息；1个案件的最新状态仍为4条旧字典消息，writes 中另有6个字典消息值。因此保留 `_case_message`、`_message_role/_message_content/_message_result`、`add_messages`、旧事实键别名及旧结果的可选字段默认值。这些代码适配的是 Checkpoint 消息内容，与已删除的同名业务表无关。没有为了删兼容而改写历史 Checkpoint。

**代码清理范围**：全后端 AST 导入/引用检查未发现废弃消息 ORM、消息 SQL 方法或闲置导入。`CaseRecord` 是唯一业务 ORM；`CaseMessage`、各 HTTP Schema、配置字段及仓储方法均仍在使用。仅移除 `Analyzer.run` 中生产已无调用的旧 `previous_messages` 参数/历史拼接分支，以及 Analyzer、KnowledgeBase 中没有读取方的两处 `self.settings` 属性。多轮仍由 run_turn 与 Saver 恢复历史，一次性 HTTP 请求仍仅接收 case。

**验证**：清理前54项离线测试通过；清理后56项通过（20.97s），前端完整构建通过。新增两项数据库测试验证新库仅有三个核心表，以及显式备份/删空旧表后新建数据、事实纠正、引用、历史结果和重启恢复。原非空旧消息表保留测试继续通过。全部6案清理前后的 HTTP 列表/详情和 OpenAPI 完全相同；核心表全部行及BLOB指纹相同，integrity_check=ok、foreign_key_check无错误。浏览器刷新恢复补偿案六条消息、22500.00元和两条来源，旧字典案四条消息和四条引用也能恢复。本次未向真实案件追加咨询或执行远程模型请求；新建、续聊及工具执行回归使用临时库与mock模型。

如需恢复备份，应先停服，通过 SQLite 备份接口恢复并验证，避免直接覆盖运行中的 WAL 数据库。完整文件清单、备份SHA256和操作记录见 [README](../README.md#数据库与冗余清理记录2026-12-05)。

## 六、LangGraph 核心工作流

### 6.1 图的数量、节点与真实边

生产代码只有 [Analyzer.__init__](../backend/app/service/workflow.py) L106 一次 `StateGraph` 定义，每个 Analyzer 对象编译两个图实例。测试另有用于模拟旧状态的 `OldState` 图，不能算生产业务第二套工作流。

```mermaid
flowchart LR
    S([START]) --> U[understand]
    U --> R[retrieve]
    R --> C[choose_tools]
    C --> Q{最后 AIMessage 有 tool_calls?}
    Q -->|有| T[tools / ToolNode]
    T --> COL[collect_tools]
    COL --> A[analyze]
    Q -->|无| A
    A --> REC[record]
    REC --> E([END])
```

七个节点，没有循环边、没有多轮工具规划循环、没有 `interrupt` 等待人工的节点。用户的下一轮消息是新的 `invoke`，其多轮能力来自同 thread_id 的状态恢复。

### 6.2 节点输入输出与数据传递

#### 多轮正文流式（2026-12-07）

`POST /api/case-turns/stream`继续共用原后台轮次入口。仅SSE创建的轮次为`Analyzer.run_turn`传on_text；ContextVar把回调隔离到该次图执行，不进入State或Checkpoint。analyze沿用同一ChatOpenAI、同一prompt与LegalAnalysisDraft Schema，使用`bind(response_format={"type":"json_object"}).astream`获取原始分块，根字段analysis的字符串增量通过`text_delta`预览。跨块引号、转义、Unicode和代理对由[turn_events.py](../backend/app/service/turn_events.py)处理，其他字段不预览；完整JSON由LegalAnalysisDraft.model_validate_json校验，之后引用和远程金额保护、响应校验、提交仍按原链路执行。

预览解析后续已简化为累计JSON后调用锁定pydantic-core 2.50.5的from_json（allow_partial="trailing-strings"）；只发送新增后缀，已结束字符串冻结。标准库object_pairs_hook在完整文档中检查重复根analysis，避免库的后值覆盖语义；相同重复值可能比旧实现晚报错，但不提交无效结果。类体91→43行、实例字段11→3，没有新增依赖；174项回归及性能/行为差异见[正文流式报告](ANALYSIS_TEXT_STREAM.md#后续使用pydantic-core简化预览解析)。

预览只存CaseService内存，SSE按原轮询粒度合并真实模型片段；结束即回收，不写turn_events或历史消息。result仍与发布事务一起保存后才可发送。Vue按request_id/case_id追加临时助手气泡，最终用同一DOM key替换正文；错误或断线清除预览，断线沿用原轮次查询，切案只显示所属案件。已知MCP金额保护在预览期间也生效。一次性分析和原JSON轮次调用保持非正文流式接口。真实百炼、断线和失败验收见[正文流式报告](ANALYSIS_TEXT_STREAM.md)。

#### 外部请求超时（2026-12-07 核对）

单次分析 `Analyzer.run → graph.ainvoke`，案件咨询 `CaseService.turn/start_turn → _execute_turn → Analyzer.run_turn → conversation_graph.ainvoke`，共享下列客户端。详情只读取已提交Checkpoint；超时不会把草稿事实配给旧分析。

| 环节 | 实际请求与生效设置 | 超时处理 |
| --- | --- | --- |
| understand / choose_tools / analyze | 同一 ChatOpenAI，结构化及 bind_tools 均用 ainvoke；CHAT_TIMEOUT（默认60秒）传入 OpenAI 同步/异步根客户端 | 复用HTTP504或SSE error；旧SDK重试策略保留 |
| retrieve 的 Dense Embedding、CLI 入库 | BailianEmbeddings → LlamaIndex 批处理 → 项目内 DashScopeEmbedding 薄适配 → 官方 TextEmbedding.call(request_timeout=EMBEDDING_TIMEOUT)，默认30秒；在线请求仍在有界线程池 | requests Timeout转现有DashScope APITimeoutError，复用失败处理；不是只给await限时 |
| Milvus 检索/全文/初始化 | MILVUS_TIMEOUT默认30秒；search/hybrid_search/写入已有逐调用设置，补齐同步has/create/describe/load及异步load；query_iterator保留timeout并用于每次next；close仅释放本地缓存 | KnowledgeServiceError，HTTP503或SSE error，不返回正常零命中 |
| Rerank | 原有可复用 AsyncClient.post / CLI同步 httpx.post 的 RERANK_TIMEOUT，默认10秒 | 记录rerank_fallback reason=timeout，保留RRF候选顺序 |
| MCP补偿 | 原有 SHEBAO_MCP_TIMEOUT，默认30秒；httpx超时、ClientSession read_timeout_seconds、整个异步会话asyncio.timeout | 原有timeout错误码及service_error工具结果，模型不冒充计算结果 |

HTTP超时为客户端请求各阶段/读等待限制，Milvus为逐RPC deadline；它们不是整个图的统一墙钟时限。MCP另有现有整体异步时限。本次没有新增重试、取消操作、恢复逻辑或轮次状态。具体文件及149项回归和真实慢响应网页检查见 [超时验证报告](EXTERNAL_TIMEOUTS.md)。

| 节点 | 输入通道 | 输出通道 | 是否调用外部服务 |
| --- | --- | --- | --- |
| `understand` → `_understand` L191 | incoming_message、facts_by_key、question、messages | facts_by_key、question、search_query | 聊天结构化调用 1 |
| `retrieve` → `_retrieve` L207 | search_query | retrieved | 查询embedding + Milvus Dense/BM25/RRF，可选模型Rerank |
| `choose_tools` → `_choose_tools` L211 | incoming_message、question、facts_by_key、retrieved | tool_messages（Overwrite）、tool_results=[] | 聊天工具选择调用 |
| `tools` → `ToolNode` | tool_messages 最后 AI tool_calls、注入 State | 追加匹配 ToolMessage | 本地法条查询或经MCP Client调用远程服务；不直接再调 LLM |
| `collect_tools` → `_collect_tools` L230 | tool_messages、retrieved | tool_results、合并后的 retrieved | 无新模型请求 |
| `analyze` → `_analyze` L249 | facts、question、retrieved、tool_results、历史建议、可选工具消息 | result | 成功分析时执行第二次结构化调用；计算缺项/异常直接给提示；引用装配时再次本地查全文 |
| `record` → `_record` L317 | result | messages 追加 AIMessage | 无；图框架负责持久化 |

```mermaid
flowchart TB
    INPUT[incoming_message + HumanMessage] --> UNDER[understand]
    OLD[历史 facts_by_key / question / messages] --> UNDER
    UNDER --> FACT[合并事实 facts_by_key]
    UNDER --> GOAL[question]
    UNDER --> QUERY[search_query]
    QUERY --> RET[retrieve → retrieved chunks]
    FACT --> CHOOSE[choose_tools]
    GOAL --> CHOOSE
    RET --> CHOOSE
    CHOOSE --> TM[本轮 tool_messages]
    TM --> TOOLS[ToolNode → ToolMessages]
    FACT -->|InjectedState| TOOLS
    TOOLS --> COLL[collect_tools]
    COLL --> TR[tool_results]
    COLL --> BLOCK[retrieved chunks + 精确查条全文]
    FACT --> ANALYZE[analyze]
    GOAL --> ANALYZE
    BLOCK --> ANALYZE
    TR --> ANALYZE
    RET -->|无工具分支| ANALYZE
    ANALYZE --> RESULT[result]
    RESULT --> RECORD[record → AIMessage.result]
    RECORD --> MSG[messages 历史]
```

### 6.3 第 1 段：入口不是完整 State 重建

`run_turn`（[workflow.py](../backend/app/service/workflow.py) L128）只传入 incoming_message 和一条带 UTC created_at 的 HumanMessage。图会按 thread_id 读取旧状态，Reducer 将这条新消息与旧消息合并；它没有显式把全部历史从 SQL 消息表查出再传进去。

`run(case)` 只把本次输入包装为 HumanMessage，调用不带 Checkpointer 的图并返回 result。原来的 `previous_messages` 内部参数只有一个测试调用，已于2026-12-05连同人工拼接历史分支删除；需要多轮历史时使用 `run_turn`，从 Checkpoint 恢复，不影响 `/api/analyze` 的原有请求/响应。

### 6.4 第 2 段：结构化输出边界 `_structured`

L148 的核心是：

```python
parsed = await self.model.with_structured_output(schema, method="json_mode").ainvoke(prompt)
```

`schema` 为 TurnUnderstanding 或 LegalAnalysisDraft；Pydantic 的 Schema JSON 也被显式放进提示词。JSON mode 负责要求 JSON 形式，解析器按 Pydantic 校验字段，二者共同工作；**不是仅有 JSON mode 就自动保证所有业务规则正确**。

捕获 OutputParserException/ValidationError/ValueError/TypeError，包装 ModelOutputError；返回值若不是指定类实例也报错。不使用旧版固定问卷或解析失败默认“成功”结果；上游网络异常由统一 HTTP 层处理。

### 6.5 第 3 段：理解一轮、合并事实、继承目标

`_understand_turn` L157 取 `history[-6:]`，只把 role/content 送入模型；没有把历史每条 result 或无限长对话全部塞进去。`_understand` 先取 `history[:-1]` 去掉刚追加的本轮 HumanMessage，防止本轮重复出现，然后用单独“本轮消息”字段传入。

事实提示词 L165 起规定：只记录用户明确事实；fact_updates 只返回新增/纠正；未回复且未入库的最近历史也可补提；工资规范为元数字串、工龄尽量规范年月天；用户撤回的事实写“未知”覆盖。是否正确提取这些语义仍取决于模型，不存在代码级自然语言真值判定。

`_fact_key` L56 用 NFKC、strip、移除普通空格、别名表归一化键：工龄/服务年限/在职年限/本单位工作年限/工作时长/计入工龄 → 工作年限；平均工资/月平均工资/过去十二个月平均工资/离职前十二个月平均工资/月平均应得工资 → 解除前十二个月平均工资；最低工资/当地最低工资 → 当地最低月工资；当地月平均工资 → 当地上年度职工月平均工资。

`_merge_facts` L61 先归一化旧键，再用 updates 覆盖同键。它只保留非空键和值；**空字符串不会删除旧事实**，因此提示词要求撤回写“未知”。键归一化不是值解析；自然语言工资/工龄由结构化模型提取到Pydantic快照，没有本地金额/工龄解析器。试算时从当前快照同步中文业务事实，统一最低工资、补偿社平、税务免税额度等同义键，撤回值标为未知。结构校验不能证明用户陈述或模型提取的语义真实。

目标继承实际表达式为：

```python
question = (understood.question or state.get("question") or message).strip()
```

本轮新目标优先，null/空串使用历史目标，再没有则使用本轮文本。它不基于标点机械检测“新问题”；识别由第一次 LLM 完成。空白但非空字符串目标会 strip 成空串，这是尚未增加非空后置校验的边界。

模型生成的 search_query 先 strip，空则 ModelOutputError；最终 State 查询为 `question + 模型查询 + 全部“键 值”事实` 空格拼接。2026-12-07 已移除 `_retrieve` 固定追加的“劳动合同解除”。全部事实仍参与拼接，可能重复目标词或带入切换目标前的旧事实，后续查询投影方案见审计报告。

### 6.6 第 4 段：检索后仍进行工具选择

`_retrieve` 调 `await knowledge.asearch(state['search_query'], limit=6)`。再由 `_choose_tools` 用当前输入、目标、最新事实、检索块创建 HumanMessage，调用 `await model.bind_tools(available_tools).ainvoke([prompt])`。当本轮 `request_severance=false` 时，候选中不包含补偿工具；模型返回未获允许的工具名会在执行前报错。

工具选择规则由提示词表达：用户点名法规和条号时精确查；普通分析可不查；用户请求解除/终止的补偿试算或更正相关参数时尝试计算，即使缺项也交工具报告，不向远端发送不完整参数。意图识别仍依赖模型；代码会检查候选工具和要求试算时是否返回了计算调用。返回必须是 AIMessage 且 `invalid_tool_calls` 为空，否则报 ModelOutputError。

```python
return {"tool_messages": Overwrite([prompt, response]), "tool_results": []}
```

`Overwrite` 绕过消息追加语义，丢弃上轮工具协议后重新开始；不改用户/助手对话 messages。`_tool_route` 检查最后消息的 tool_calls，有则进 ToolNode，否则直接 analyze。一次可返回多个工具调用，但只执行这一批；结果不会再送回 choose_tools 规划下一批。

### 6.7 第 5 段：工具状态注入、消息配对与结果收集

[create_tools](../backend/app/service/tools.py) L12 闭包绑定现有 KnowledgeBase：

* `lookup_law_article(law_name, article_number, source_file=None)` 先调用 article_sources 规范化查候选；0 个 not_found，多个 ambiguous，1 个再 get_article，成功补 `source_file::article_label` ID。精确查询阶段不走 embedding，但整个图此前仍已经做过向量检索。
* `calculate_severance_pay(inputs: Annotated[dict, InjectedState('severance_inputs')])` 从最新完整计算快照注入，模型可见参数为空。伪传inputs会被ToolNode的真实状态覆盖，见 [test_severance.py](../tests/test_severance.py)。

ToolNode 依据 AIMessage.tool_calls 执行并返回 ToolMessages。`_collect_tools` L230 收集 AI 调用的 ID 映射，逐个 ToolMessage 查匹配、`json.loads(content)`；未知 ID/无效 JSON 报 ModelOutputError。成功包成 `{name,tool_call_id,result}`。成功查到的完整文章追加进 retrieved，并以 block.id 去重；工具结果在同 ID 时后写覆盖原检索块，使该法条全文可进入最终分析。

ToolNode 的错误处理是依赖库能力，项目未自定义统一工具错误响应模型；若 content 不是合法 JSON、工具结果结构错误，仍可能在 collect 或 HTTP 出口失败。不能把“框架可处理异常”等同于所有工具异常都得到业务级恢复。

### 6.8 真正的远程MCP Client与规则限制

[mcp_client.py](../backend/app/service/mcp_client.py) 使用现有官方Python MCP SDK 1.30.x的`streamable_http_client`和`ClientSession`，不是HTTP接口伪装，也不运行本地转发脚本。每次远程计算依次initialize、tools/list、校验本次输入Schema、tools/call、校验本次输出Schema及Pydantic结果，独立关闭Session。地址/总超时来自Settings的SHEBAO_MCP_URL及SHEBAO_MCP_TIMEOUT；启动和历史读取没有第三方网络依赖。

异步ToolNode中的补偿工具直接await官方SDK的acalculate；已移除Blocking Portal及同步calculate入口，不新建远程事件循环线程。每轮MCP/HTTP Session仍在自己的异步上下文内关闭。总超时包含连接、发现、调用；SDK异常组中的超时与结构错误被识别并转换为不含原始上游文本的错误码。

参数取自`TurnUnderstanding.severance_inputs`完整最新快照，上一轮快照只供理解上下文，缺失/撤回为null；使用Pydantic而非金额/工龄正则。整年/月转为总整月数，余天独立保留。例如两年五个月=workMonths 29，不是补偿月数2.5。只传monthlySalary、workMonths、type、avgWage、taxFreeLimit及必要的city/noticeSalary，完整案情、历史、最低工资及说明不发送。

现场工具要求avgWage与taxFreeLimit分别明确提供，城市不会自动查出它们。N/N+1/2N/N+2均须用户选方案；N+1/N+2另需上月工资，不使用远端默认等于平均工资的行为。本地最低工资只做范围门槛：低于最低工资时返回unsupported，不补算；余天/不足整月、特殊工龄分段、高工资且超过12年的2N也停止输出。后者远端也套12年封顶，法律适用口径尚未确认。N+2作为协商方案，不作法律定性。

只采用structuredContent的实际数字和text content返回的说明/依据；前端直接读远程字段。服务返回错误、结构变更、无法确认的规则或缺参数时，代码直接输出提示，不调用LLM编造金额，更没有本地计算回退。原本地算法模块及解析函数已删除；旧Schema只为恢复历史结果保留。

官方说明：[china-shebao-mcp](https://github.com/DDTer/china-shebao-mcp)、[Python SDK客户端](https://github.com/modelcontextprotocol/python-sdk/blob/v1.x/docs/client.md)。最新现场Schema和13个固定测试探针保存于 [shebao_contract.json](../tests/fixtures/shebao_contract.json)。实测半年工龄、超过/恰好三倍工资、N+1上月工资、不受保护低工资等边界；完整数值与限制见 [README](../README.md#第二阶段已替换china-shebao-mcp-远程试算)。

### 6.9 第 6 段：分析、动态追问、引用校验

`_analyze` L249 按以下顺序装配：

1. 将 retrieved 建成 `allowed[id]` 映射；将完整事实字典格式化为 `键：值` 列表。
2. 从全部历史 assistant/ai 消息的 result 中提取 suggestions，作为历史追问；不是只看上一轮。
3. Prompt 包含当前目标、facts、历史追问、检索块、tool_results 和 LegalAnalysisDraft Schema。要求只用给定法条、未知不当已知、not_found 不代表法律不存在、歧义请用户选择、needs_input 不猜金额。
4. 若计算结果为needs_input/unsupported/service_error，直接生成提示和缺项，不调用分析模型；否则存在工具结果时传入 `[*tool_messages, HumanMessage(分析prompt)]`，保留供应商原 AI tool_calls 和匹配 ToolMessages；无工具结果则只传分析 prompt 字符串。最终结构化调用不会把全部对话历史无差别带入。
5. 对 draft.citation_ids 做 allowlist 过滤，去重；逐条用 law_name/article_number/source_file 调 `get_article`，取全文后补本轮允许引用的 id。取不到全文则不展示该引用。
6. 如果没有任何 blocks，清空引用并在 analysis 末尾追加“当前无可引用的入库法条。”。若有命中但模型未选有效引用，不会自动追加此句。
7. 成功远程结果经 `guard_remote_explanation` 装配金额摘要（只读应发、税额和到手字段）；过滤模型解释/焦点/建议/缺项中的数字及中文金额，模型只作定性说明。历史远程结果读取时复用此保护，Checkpoint原文不改写。
8. missing_information 先合并全部 needs_input 工具缺项，再合并模型缺项，调用 `_unique_text` 去重；suggestions 去重、排除历史已给出的相同问句，最多两条。

普通分析追问由本轮目标、事实和RAG动态生成；计算缺项则由已验证的远程入参及适用范围直接列出。去重仅为 NFKC、去空白和末尾问号/句号后的字面匹配，**不是语义向量去重**；“工资多少”和“平均工资是多少”仍可能重复。已问但没答的条件可继续出现在 missing_information 和 analysis，只是不机械再放进相同建议按钮。

引用校验保证 ID 来源于本轮可用资料，不能证明模型论证正确，亦未核验 analysis 自由文本是否偷偷提到未允许法条。检索块命中后最终返回全文，因此全文中可能有模型未见到的段落；这是当前设计的解释边界。

### 6.10 第 7 段：记录对话与 Reducer 原理

`_record` L317 创建 `AIMessage(content=result['analysis'], additional_kwargs={'created_at':now,'result':result})`。只返回一条新消息，不重新复制全部历史。

`Annotated[T, add_messages]` 中 T 是字段类型，后面的函数告诉 LangGraph 多个更新如何归并。普通通道默认后值覆盖；消息通道通过 add_messages 按消息 ID 追加或更新同 ID，而不是单纯 Python list 拼接。LangChain 生成的 UUID 消息 ID 与页面展示的整数 id 不同：`_case_message` 对数字 ID 保留，对非数字 ID 用历史枚举序号。历史 UI ID 因而主要是展示标识，不应作为稳定数据库消息主键使用。

工具消息也用同一 Reducer，但 `_choose_tools` 用 Overwrite 开新批次；工具消息保存在独立通道，不会作为额外用户对话显示。AnyMessage 允许多类型协议消息；CaseMessage 则把用户界面的角色收窄为 user/assistant，这也是二者不能直接合并的原因。

### 6.11 多轮对话时序

```mermaid
sequenceDiagram
    participant UI as Vue
    participant API as FastAPI
    participant CS as CaseService
    participant DB as ORM cases
    participant G as ConversationGraph
    participant CP as AsyncSqliteSaver
    participant L as ChatOpenAI
    participant K as KnowledgeBase
    participant T as ToolNode
    loop 每条用户消息
        UI->>API: POST case-turns(message, case_id或null)
        API->>CS: turn
        CS->>DB: 新建/更新元数据并提交
        CS->>G: invoke(输入, thread_id=case_id)
        G->>CP: 读取已有状态 / 保存执行步骤
        G->>L: 结构化理解 TurnUnderstanding
        L-->>G: fact_updates / question / search_query
        G->>K: search(query, limit=6)
        K-->>G: 检索块
        G->>L: bind_tools 选择工具
        L-->>G: AIMessage，可能有 tool_calls
        opt 存在工具调用
            G->>T: 执行本批调用，注入最新事实
            T-->>G: 匹配 tool_call_id 的 ToolMessages
        end
        G->>L: 结构化分析 LegalAnalysisDraft
        L-->>G: 焦点/分析/引用ID/缺项/建议
        G->>K: 按允许ID取完整法条
        G->>CP: 保存 result 与最终 AIMessage
        G-->>CS: 状态
        CS->>G: get_state 最新 values
        CS-->>API: 轮响应字典
        API-->>UI: CaseTurnResponse
        UI->>API: GET cases，再 GET cases/id
    end
```

## 七、RAG 知识库

### 7.1 入库入口与三种格式

[ingest.py](../backend/ingest.py) `main` L10：命令行可传文件路径；不传则扫描 Settings 的三个目录的**直接子文件**，不递归。没发现文件时 argparse 报错。外部文件按后缀复制到对应目录，文件名相同可能覆盖目标；随后 `KnowledgeBase.ingest_file` 解析入库。对 OSError/ValueError 记录失败、继续处理其他文件，最后若有失败退出码 1；没有捕获所有上游 API/Embedding 异常，不能承诺任何失败类型都会继续。

[knowledge.py](../backend/app/service/knowledge.py) `read_source` L100：

| 格式 | 实际加载策略 | 限制 |
| --- | --- | --- |
| PDF | pypdf.PdfReader 逐页 extract_text，页码从 1 起；用换行拼接并记录 TextSpan | 无 OCR；扫描件空文本报错；不实现版面/表格语义识别 |
| DOCX | python-docx Document.paragraphs，非空正文段落之间双换行 | 不遍历表格、页眉页脚；没有可靠页码 |
| TXT | `decode_txt` 先 utf-8-sig，再 gb18030 | 两种均失败报错；不实现编码探测模型 |

`_join_text` 只统一 CRLF/CR 为 LF、去每个片段两端空白、跳过空片段、记录位置；不是复杂法律文档清洗器，没有删除页眉/页脚、OCR 噪声纠正或语义去重。

### 7.2 分条与长条切分

`ARTICLE_RE` L24 必须在行首匹配“第…条”，支持中文、阿拉伯/全角数字、附加条“之一”；排除紧随“规定/的规定/所述/所列/明确/指出/要求”等常见正文引用。它是启发式正则，不能保证所有文体完全分准。

`parse_articles` L170 取本标题到下一标题前作为完整 Article.text，并把源 TextSpan 映射成条文内偏移。开头第一个条标题前的说明/序言不作为文章单独保存；最后一条后全部尾文可能一起进入最后一条。

`_chunks` L197：若全文≤默认 `max_chars=2200`，整条作为一个块；否则按空行或缩进换行划段，尽可能合并到阈值。没有 overlap，也没有对超长单一段落硬切：一个段落本身超过 2200 时块仍会超限。参数名是字符数，不是模型 token 数。

### 7.3 Milvus实体、主键与引用

`split_source_articles`仍输出LangChain Document。入库时映射为显式Milvus字段：`pk`（VARCHAR64 SHA256、AutoID关闭）、`text`（VARCHAR65535、chinese分析器）、`dense`（1024 FLOAT_VECTOR）、`sparse`（数据库内置BM25函数输出）、law_name/article_number/source_file/source_type、pages（JSON数字列表）、part、可空start_page/end_page、full_text。另保存规范化law_key/number_key，供元数据过滤。非PDF pages=[]，全文仅首块保存（其他块空字符串）。

VARCHAR限制按UTF-8字节校验；超过65535字节的正文/全文明确拒绝，不截断或静默丢字。保留原有分条和段落切块规则，超长单段仍可能超过模型输入预算。

块主键沿用 `sha256(f'{文件名}:{全文件块枚举索引}:{块正文}')`。引用ID仍是 `source_file::article_label`，同一条多个块共享引用ID；案件ID与tool_call_id的职责不变。

### 7.4 入库、更新与模型一致性

[KnowledgeBase](../backend/app/service/knowledge.py)用官方PyMilvus连接Standalone，没有Lite或Chroma路径。集合description记录schema版本、embedding模型和维度；启动检查Dense维度、主键、chinese分析器与BM25函数。`BailianEmbeddings`继续复用原DashScope客户端（每批10文本）；写入与查询向量都校验维度与有限数值。换模型必须新集合重建，不混用同维度的不同模型。

先完成整文件解析、字节验证、全部embedding，再upsert所有新块；全部写入成功后才删除 `旧主键集合 - 新主键集合`。重复导入块数稳定，内容更新后旧块不再返回，embedding失败不清理原数据。多批upsert及旧块删除不是跨批原子事务，写入中途失败可能暂存新旧数据，重导可收敛；同文件多进程并发入库需外部串行协调。CLI保留默认三目录扫描与显式路径参数。

### 7.5 三种检索路径及回退

CLI/评测的`KnowledgeBase.search(query, limit=5)`签名保持不变；HTTP的两个编译图经`Analyzer._retrieve()` await `KnowledgeBase.asearch(..., limit=6)`，使用原生AsyncMilvusClient和异步Rerank。lifespan工厂只建一个KnowledgeBase并交给Analyzer；CLI和独立只读MCP使用相同Settings，MCP进程内缓存其KnowledgeBase。

* dense：DashScope查询向量，Milvus Dense FLAT/COSINE检索。
* hybrid：Dense和内置BM25分别20候选，由Milvus `hybrid_search` 的 `RRFRanker(k=60)` 融合最多40块。不在Python重写BM25或RRF。
* hybrid_rerank：在RRF之后将候选的法规名、条号、块正文交给独立URL配置的qwen3-rerank；验证结果为完整、唯一、有效index和降序有限评分，映射回原Milvus记录后取limit。

Rerank未配置、超时、HTTP/网络错误或响应索引无效，本轮保留RRF顺序并记录fallback_reason与实际策略hybrid，不转回Dense或Chroma。Milvus错误抛KnowledgeServiceError，HTTP503；正常零命中为[]。无工具命中仍可精确查条，不能把服务失败当作法规不存在。

`_item()`返回字段不变：id、law_name、article_number、article_label、text（块正文）、source_file、source_type、pages。同条多个块仍可能同时返回，图的citation_ids允许表和全文装配保持原逻辑；评测单独先折叠引用ID再取Top5。

`search_with_trace`仅供评测记录Dense/BM25/RRF/Rerank候选、块主键、引用ID、分数、排序index与执行策略。额外的两路诊断查询耗时另列diagnostic_ms，不计入latency_ms；后者包含真实查询embedding、实际检索与模型排序。不用全局last_trace，避免请求相互覆盖。

### 7.6 精确查询与来源

保留`normalize_article_number`、`normalize_law_name`与`_number_key`：展示条号保持原写法，本地工具跨中英文数字/书名号/简称/日期后缀匹配。`article_sources()`用预存law_key/number_key过滤Milvus，来源可筛选，返回按文件名去重排序的候选，不做embedding，也不再全库Python扫描。

`get_article()`保持实际law_name、规范化条号、可选source_file的签名和精确行为。通过query_iterator获取全部块，按来源和part排序，优先首块full_text，缺失按part拼接；合并全部页码。直接MCP未指定来源时仍按文件名选首个，本地lookup工具先做歧义判断；未找到/多个来源/指定来源契约不变。

### 7.7 引用与评测

解析→块实体→DashScope Dense与数据库BM25→Milvus RRF→可选模型排序→最多6块→允许引用ID过滤→get_article全文与页码→ArticleResponse→引用卡片。原文路由从配置的原始文件目录读取，PDF链接附`#page=n`；不是从向量库导出原文。

见[迁移报告](../evaluation/REPORT.md)、[人工标注查询](../evaluation/queries.json)、[Chroma迁移前基线](../evaluation/chroma_baseline.json)、[Milvus三策略原始数据](../evaluation/milvus_results.json)。六份法规276块固定12问，按引用ID折叠后Recall@5全部1.0；MRR@5依次为Chroma Dense0.9375、Milvus Dense0.9375、Hybrid0.9167、Hybrid+Rerank1.0。平均检索耗时依次200.81/191.36/178.48/582.43ms。默认建议hybrid_rerank，RRF可作低延迟选项；小样本不支持泛化结论。

### 7.8 已实现、未实现、建议功能边界

| 状态 | 内容 |
| --- | --- |
| 已实现 | 三格式解析、按条切块、页码溯源、百炼embedding、Milvus Dense/内置BM25/RRF/模型Rerank、全文查条、引用 ID allowlist、本地 Tool Calling、独立只读查条MCP、官方SDK远程补偿MCP Client |
| 未实现 | OCR、网络法规抓取、自动法规时效/地区适用判断、多轮工具执行循环、真实用户/权限系统 |
| 建议优化 | 扩大固定检索评测与真实法律分析评测；改进超长段落切分、索引原子替换、版本与来源校验；不能把这些写成已有亮点 |

## 八、前端实现

### 8.1 页面入口、组件与类型

[index.html](../frontend/index.html) 的 `#app` 经 [main.ts](../frontend/src/main.ts) 挂载 [App.vue](../frontend/src/App.vue)。Vue `<script setup lang='ts'>` 使用 Composition API；全部界面和逻辑集中在一个组件中，无前端路由、全局状态库和独立 API 模块。[style.css](../frontend/src/style.css) 提供侧栏、对话、卡片与移动端布局。

App 内 TypeScript 类型及全部字段（它们只在编译期存在，不会验证 fetch 返回值）：

| 类型 | 字段与后端对应 |
| --- | --- |
| `Article` | id/law_name/article_number/article_label/text/source_file/source_type 都是 string，pages 为 number[]；对应 ArticleResponse 的页面所需子集，无 start_page/end_page |
| `LookupExecution` | name 固定 lookup_law_article、tool_call_id、result；result 的 status 为 ok/not_found/ambiguous，law_name/article_number/candidates 可选；未声明成功 article，页面从 result.articles 显示文章 |
| `CompensationExecution`（历史只读） | name 固定 estimate_compensation、tool_call_id；result 为 needs_input（missing_fields、basis）或 ok（amount、compensation_months、wage_base、parameters 年月天/三种工资、steps、basis、standard_context）；省略后端 provided_facts/currency/scenario/high_wage_cap_applied |
| `SeveranceExecution` | calculate_severance_pay；按状态展示远程金额/税额/到手、实际非空参数、返回明细/原文/来源，或缺项、范围限制、服务异常 |
| `Result` | facts/issues/articles/analysis/missing_information/suggestions，tool_results 可选；兼容旧结果缺工具字段 |
| `CaseSummary` | id/title/created_at/updated_at |
| `CaseMessage` | id/role/content/created_at/result，可空结果 |
| `CaseDetail` | summary/messages/facts/question/result，与详情 API 对应 |
| `TurnResponse` | case_id/messages/facts/question/result/suggestions；没有声明后端外层 analysis/articles，因为页面不使用 |

这也说明“前端类型没有字段”不等于后端没返回；`requestJson<T>` 最后的 `data as T` 只是断言，不是 Pydantic 式运行时校验。

### 8.2 响应式状态与派生值

| 状态/计算值 | 用途 |
| --- | --- |
| `cases` | 侧栏元数据列表 |
| `activeCase` | 当前案件完整详情，可空代表新案空白页 |
| `selectedMessageId` | 正在查看哪条助手消息的历史分析 |
| `caseText` | 原始输入框内容；提交后请求内容保存在pending任务中 |
| `viewVersion` | 每次切案/新案递增，阻止过时异步响应覆盖新视图 |
| `jobs/currentJob/pendingJobs` | 按request_id维护任务，绑定case_id；进度/结果不会串到当前其他案件 |
| `viewCaseId/draftKey/detailVersion` | 当前案件/未建案视图及详情请求版本，防止旧响应覆盖新视图 |
| `loading` | 当前案件任务未结束或正在打开详情；其他案件可独立发送 |
| `error` | 可见错误字符串 |
| `suggestionHint` | 点击建议后的补充提示 |
| `caseInput` | textarea DOM 引用，用于 focus |
| `suggestions` | 从当前案件最新 result 取前两条；不随历史分析选择改变 |
| `selectedResult` | 优先选择历史消息result；详情尚未刷新时可直接使用本案流中已保存的完整result |
| `lookupResults/compensationResults/severanceResults` | 对所选轮的 tool_results 按 name 筛选，类型守卫供模板使用 |

因此看历史轮时，事实摘要仍是**当前** facts，建议仍是最新建议，而下方分析卡片为**所选历史轮**。面试解释 UI 数据时要指出这个时间维度差别。

### 8.3 页面初始化与历史恢复

`onMounted`（[App.vue](../frontend/src/App.vue) L187）先 `refreshCases → GET /api/cases`；再读 localStorage 的 `labor-active-case`，若此 ID 仍在列表中则 `openCase → GET /api/cases/{id}`。

`useCase` 设置 activeCase，倒序查最后 assistant 作为选中分析，保存 localStorage。localStorage **只保存案件 ID，不保存对话正文或分析**；完整历史来自服务器。没有已保存 ID 时显示空白新案，不自动打开列表第一条。

`openCase` 递增 viewVersion，取详情后只有版本仍一致才更新页面；它不为取详情请求单独设置 loading，因此切换详情期间没有独立加载指示。失败只在当前版本显示提示。

### 8.4 新建案件、多轮发送与 API 映射

`startNewCase` L127 只清页面与 localStorage，并递增版本，**没有新建案件接口请求**。第一次 submit 才发 `case_id:null`。

`submit` L143：

1. trim并检查当前案件loading，创建request_id和按案任务，localStorage保存原消息、原case_id。
2. Fetch POST /api/case-turns/stream；保存响应头/事件中的turn_id，start绑定案件，节点事件显示实际进度。
3. result只在后端提交后发送；直接应用完整结构化结果，同时刷新列表/详情，只有仍在对应案件才更新视图。
4. 断线时已知turn_id改GET轮次查询；未知则以原request_id和原case_id重新POST。切案不取消后台任务；页面卸载只中止Fetch读取。
5. 完成后移除pending存储；刷新页面也能恢复未完成任务。

页面不调用/api/analyze或/api/health；请求数取决于是否重连/轮询及详情刷新，不再固定三次。UTF-8和SSE跨块解析见[sse.ts](../frontend/src/sse.ts)。

| 前端行为 | 后端端点 |
| --- | --- |
| 初始化侧栏/发送后刷新 | GET /api/cases |
| 点击历史案/恢复上次活动案 | GET /api/cases/{case_id} |
| 新案首次发送/续聊/纠正/换目标 | POST /api/case-turns/stream |
| 已知turn_id后的断线恢复 | GET /api/turns/{turn_id} |
| 显示历史轮分析 | 无新请求，读已加载消息.result |
| 点击可选追问 | 无请求，显示提示并聚焦输入 |
| PDF/TXT 查看、DOCX 下载 | GET /api/documents/{filename} |

### 8.5 引用、试算与异常展示

相关模板在 [App.vue](../frontend/src/App.vue) L270 起。issues、articles、analysis、missing_information 均从 selectedResult 读；not_found 显示“未找到”，ambiguous 显示候选文件，要求用户在后续消息中指定来源，没有直接下拉选择接口。

`documentUrl` L178 对文件名 encodeURIComponent；PDF 页码用 #page；外链 target=_blank 并 rel=noopener；DOCX 直接下载。Vue 文本插值不使用 v-html，模型文字不会直接当 HTML 执行。

经济补偿卡片按 result.status 显示缺项或金额/参数/步骤；金额字符串不经 JS 浮点重算。法律依据文字来自工具 basis。选择历史助手会恢复该轮旧金额，不会随当前事实被重算覆盖。

普通JSON请求仍取detail错误；SSE通过流式TextDecoder按完整事件解码。后台轮次独立于连接，读取断开后按原ID恢复；AbortController只停止页面卸载时的观察，不代表取消后台。首版没有LLM逐token展示、用户取消后台或跨进程任务队列。

## 九、完整业务案例演示（模拟数据）

### 9.1 模拟约定与可复用载荷定义

本章仅演示代码数据流，不调用真实模型、不写真实案件、不重新入库。案件为虚构员工陈某；ID 固定用 `11111111-1111-4111-8111-111111111111`。下面的法条正文是**模拟测试文本**，不是任何正式法条全文。假设模拟知识库存在一份 `模拟劳动合同法.txt`，其中存储条号“ 四十 / 四十七 / 八十七 ”（实际值没有两侧空格）。

为避免把大量相同嵌套 JSON 复制到每一步，先定义精确的示例符号：`B40/B47/B87` 表示下表对应的检索块字典；`R1…R4` 表示各轮下方实际展示的 result；`Hn/An` 表示第 n 轮 LangChain 用户/最终助手消息；`C` 表示上述案件 ID。这些符号仅用于表格/状态说明，**不是 HTTP 请求或数据库中实际保存的字符串引用**。每轮 HTTP 响应单独给出实际 JSON。

```json
[
  {"id":"模拟劳动合同法.txt::第四十条","law_name":"模拟劳动合同法","article_number":"四十","article_label":"第四十条","text":"第四十条【模拟文本】不能胜任情形需核实培训、调岗及通知程序。","source_file":"模拟劳动合同法.txt","source_type":"txt","pages":[]},
  {"id":"模拟劳动合同法.txt::第四十七条","law_name":"模拟劳动合同法","article_number":"四十七","article_label":"第四十七条","text":"第四十七条【模拟文本】经济补偿需结合计入工龄与工资基数核算。","source_file":"模拟劳动合同法.txt","source_type":"txt","pages":[]},
  {"id":"模拟劳动合同法.txt::第八十七条","law_name":"模拟劳动合同法","article_number":"八十七","article_label":"第八十七条","text":"第八十七条【模拟文本】赔偿路径应先核实解除性质。","source_file":"模拟劳动合同法.txt","source_type":"txt","pages":[]}
]
```

设本例每条恰好一块，所以检索块 text 与全文相同；一般情况不保证相同。`get_article` 初始不带 id，`_analyze` 补 id；HTTP ArticleResponse 再为无页码的 start_page/end_page 输出 null。

所有轮次均使用CaseTurnRequest。当前路径为预留去重→案件锁→save_turn→Analyzer.run_turn/持久化草稿→响应校验→事务发布→CaseTurnResponse。下面保留的模拟案例未展开新增轮次字段；真实契约见[轮次报告](TURN_PERSISTENCE.md)。

### 9.2 第一轮：描述被辞退，咨询补偿路径

前端请求：

```json
{"message":"公司以不能胜任工作为由辞退我，没有培训也没有调岗，我能拿多少钱？","case_id":null}
```

API 校验 message 长度，Service 新建 C，标题取首句前 40 字符，提交元数据；`run_turn` 输入 `{incoming_message:原文,messages:[H1]}`，此前没有案件状态。

第一次结构化 LLM 输入（Prompt 固定指令见 [workflow.py](../backend/app/service/workflow.py) `_understand_turn`；以下列出实际业务载荷，Schema 为 `TurnUnderstanding.model_json_schema()`，不是省略的业务内容）：

```json
{"已有事实":{},"历史咨询目标":null,"最近历史":[],"本轮消息":"公司以不能胜任工作为由辞退我，没有培训也没有调岗，我能拿多少钱？"}
```

模拟 `TurnUnderstanding` 输出：

```json
{"fact_updates":{"解除情况":"被辞退","解除理由":"不能胜任工作","培训调岗情况":"未培训且未调岗"},"question":"被辞退后可以获得哪些补偿或赔偿？","search_query":"不能胜任 未培训未调岗 解除 补偿 赔偿"}
```

更新事实 `F1={解除情况:被辞退,解除理由:不能胜任工作,培训调岗情况:未培训且未调岗}`，目标 Q1 为上述 question。最终送 search 的查询为：

```text
被辞退后可以获得哪些补偿或赔偿？ 不能胜任 未培训未调岗 解除 补偿 赔偿 解除情况 被辞退 解除理由 不能胜任工作 培训调岗情况 未培训且未调岗 劳动合同解除
```

模拟检索结果为 `[B40,B47,B87]`，最多 6 条，结构见 9.1。工具选择模型输入为本轮消息/Q1/F1/这些 blocks，模拟返回 `AIMessage(content='',tool_calls=[])`，因此跳过 ToolNode。用户只问多少钱，并未明确选择 N，不能凭空算金额。

第二次结构化 LLM 的业务输入：目标 Q1、facts 为 F1 按顺序格式化的三条字符串、历史追问 `[]`、retrieved_blocks `[B40,B47,B87]`、tool_results `[]`、LegalAnalysisDraft Schema。模拟输出：

```json
{"issues":["解除性质与补偿路径"],"analysis":"应先核实解除性质，再区分补偿或赔偿路径；目前不能仅凭被辞退确定金额。","citation_ids":["模拟劳动合同法.txt::第四十条","模拟劳动合同法.txt::第四十七条","伪造来源.txt::第一条"],"missing_information":["工作年限","解除前十二个月平均应得工资","解除通知内容"],"suggestions":["在本单位工作多久？","解除前十二个月平均应得工资是多少？"]}
```

代码过滤伪造引用，装配 B40/B47 对应完整文章形成 R1，record 生成 A1。Checkpoint 最新逻辑值如下；实际表中为序列化 BLOB，不是此表形式：

| 通道 | 第一轮最终值 |
| --- | --- |
| incoming_message | 本轮输入原文 |
| facts_by_key / question | F1 / Q1 |
| search_query | 上述查询去掉末尾 `_retrieve` 临时附加的“ 劳动合同解除” |
| retrieved | [B40,B47,B87] |
| tool_messages | 本轮工具选择 HumanMessage、无 tool_calls 的 AIMessage |
| tool_results | [] |
| result | R1 |
| messages | [H1,A1]；A1.additional_kwargs.result=R1，二者有各自 created_at |

最终 HTTP JSON（模拟，后续各轮沿用这一真实响应结构）：

<details>
<summary>展开本轮两次结构化调用的完整业务输入载荷（固定指令与 Schema 另见源码）</summary>

理解调用载荷；运行时另加 `Schema=TurnUnderstanding.model_json_schema()`：

```json
{
  "已有事实": {},
  "历史咨询目标": null,
  "最近历史": [],
  "本轮消息": "公司以不能胜任工作为由辞退我，没有培训也没有调岗，我能拿多少钱？"
}
```

分析调用最后一条提示的载荷；运行时另加 `Schema=LegalAnalysisDraft.model_json_schema()`：

```json
{
  "当前咨询目标": "被辞退后可以获得哪些补偿或赔偿？",
  "facts": [
    "解除情况：被辞退",
    "解除理由：不能胜任工作",
    "培训调岗情况：未培训且未调岗"
  ],
  "历史追问": [],
  "retrieved_blocks": [
    {
      "id": "模拟劳动合同法.txt::第四十条",
      "law_name": "模拟劳动合同法",
      "article_number": "四十",
      "article_label": "第四十条",
      "text": "第四十条【模拟文本】不能胜任情形需核实培训、调岗及通知程序。",
      "source_file": "模拟劳动合同法.txt",
      "source_type": "txt",
      "pages": []
    },
    {
      "id": "模拟劳动合同法.txt::第四十七条",
      "law_name": "模拟劳动合同法",
      "article_number": "四十七",
      "article_label": "第四十七条",
      "text": "第四十七条【模拟文本】经济补偿需结合计入工龄与工资基数核算。",
      "source_file": "模拟劳动合同法.txt",
      "source_type": "txt",
      "pages": []
    },
    {
      "id": "模拟劳动合同法.txt::第八十七条",
      "law_name": "模拟劳动合同法",
      "article_number": "八十七",
      "article_label": "第八十七条",
      "text": "第八十七条【模拟文本】赔偿路径应先核实解除性质。",
      "source_file": "模拟劳动合同法.txt",
      "source_type": "txt",
      "pages": []
    }
  ],
  "tool_results": []
}
```

</details>

```json
{
  "case_id": "11111111-1111-4111-8111-111111111111",
  "messages": [
    {
      "id": 1,
      "role": "user",
      "content": "公司以不能胜任工作为由辞退我，没有培训也没有调岗，我能拿多少钱？",
      "created_at": "2026-12-04T02:00:00.000000+00:00",
      "result": null
    },
    {
      "id": 2,
      "role": "assistant",
      "content": "应先核实解除性质，再区分补偿或赔偿路径；目前不能仅凭被辞退确定金额。",
      "created_at": "2026-12-04T02:00:05.000000+00:00",
      "result": {
        "facts": [
          "解除情况：被辞退",
          "解除理由：不能胜任工作",
          "培训调岗情况：未培训且未调岗"
        ],
        "issues": [
          "解除性质与补偿路径"
        ],
        "articles": [
          {
            "id": "模拟劳动合同法.txt::第四十条",
            "law_name": "模拟劳动合同法",
            "article_number": "四十",
            "article_label": "第四十条",
            "text": "第四十条【模拟文本】不能胜任情形需核实培训、调岗及通知程序。",
            "source_file": "模拟劳动合同法.txt",
            "source_type": "txt",
            "pages": [],
            "start_page": null,
            "end_page": null
          },
          {
            "id": "模拟劳动合同法.txt::第四十七条",
            "law_name": "模拟劳动合同法",
            "article_number": "四十七",
            "article_label": "第四十七条",
            "text": "第四十七条【模拟文本】经济补偿需结合计入工龄与工资基数核算。",
            "source_file": "模拟劳动合同法.txt",
            "source_type": "txt",
            "pages": [],
            "start_page": null,
            "end_page": null
          }
        ],
        "analysis": "应先核实解除性质，再区分补偿或赔偿路径；目前不能仅凭被辞退确定金额。",
        "missing_information": [
          "工作年限",
          "解除前十二个月平均应得工资",
          "解除通知内容"
        ],
        "suggestions": [
          "在本单位工作多久？",
          "解除前十二个月平均应得工资是多少？"
        ],
        "tool_results": []
      }
    }
  ],
  "facts": {
    "解除情况": "被辞退",
    "解除理由": "不能胜任工作",
    "培训调岗情况": "未培训且未调岗"
  },
  "question": "被辞退后可以获得哪些补偿或赔偿？",
  "result": {
    "facts": [
      "解除情况：被辞退",
      "解除理由：不能胜任工作",
      "培训调岗情况：未培训且未调岗"
    ],
    "issues": [
      "解除性质与补偿路径"
    ],
    "articles": [
      {
        "id": "模拟劳动合同法.txt::第四十条",
        "law_name": "模拟劳动合同法",
        "article_number": "四十",
        "article_label": "第四十条",
        "text": "第四十条【模拟文本】不能胜任情形需核实培训、调岗及通知程序。",
        "source_file": "模拟劳动合同法.txt",
        "source_type": "txt",
        "pages": [],
        "start_page": null,
        "end_page": null
      },
      {
        "id": "模拟劳动合同法.txt::第四十七条",
        "law_name": "模拟劳动合同法",
        "article_number": "四十七",
        "article_label": "第四十七条",
        "text": "第四十七条【模拟文本】经济补偿需结合计入工龄与工资基数核算。",
        "source_file": "模拟劳动合同法.txt",
        "source_type": "txt",
        "pages": [],
        "start_page": null,
        "end_page": null
      }
    ],
    "analysis": "应先核实解除性质，再区分补偿或赔偿路径；目前不能仅凭被辞退确定金额。",
    "missing_information": [
      "工作年限",
      "解除前十二个月平均应得工资",
      "解除通知内容"
    ],
    "suggestions": [
      "在本单位工作多久？",
      "解除前十二个月平均应得工资是多少？"
    ],
    "tool_results": []
  },
  "analysis": "应先核实解除性质，再区分补偿或赔偿路径；目前不能仅凭被辞退确定金额。",
  "articles": [
    {
      "id": "模拟劳动合同法.txt::第四十条",
      "law_name": "模拟劳动合同法",
      "article_number": "四十",
      "article_label": "第四十条",
      "text": "第四十条【模拟文本】不能胜任情形需核实培训、调岗及通知程序。",
      "source_file": "模拟劳动合同法.txt",
      "source_type": "txt",
      "pages": [],
      "start_page": null,
      "end_page": null
    },
    {
      "id": "模拟劳动合同法.txt::第四十七条",
      "law_name": "模拟劳动合同法",
      "article_number": "四十七",
      "article_label": "第四十七条",
      "text": "第四十七条【模拟文本】经济补偿需结合计入工龄与工资基数核算。",
      "source_file": "模拟劳动合同法.txt",
      "source_type": "txt",
      "pages": [],
      "start_page": null,
      "end_page": null
    }
  ],
  "suggestions": [
    "在本单位工作多久？",
    "解除前十二个月平均应得工资是多少？"
  ]
}
```

### 9.3 第二轮：补充年限和工资，目标继承

```json
{"message":"我在本单位工作了三年，解除前十二个月平均应得工资为9000元，包含奖金津贴补贴。","case_id":"11111111-1111-4111-8111-111111111111"}
```

Service 检查 C 存在，仅更新 updated_at；State 恢复 F1/Q1/[H1,A1]，追加 H2。第一次结构化 LLM 输入为已有 F1、历史目标 Q1、最近历史 H1/A1 的 role+content、当前原文；不传旧助手 result 的全文。模拟输出：

```json
{"fact_updates":{"工龄":"3年0个月0天","平均工资":"9000"},"question":null,"search_query":"不能胜任解除 工龄三年 平均应得工资9000 补偿赔偿条件"}
```

模型特意返回别名，以演示代码归一化：`工龄 → 工作年限`、`平均工资 → 解除前十二个月平均工资`。F2 为 F1 加 `工作年限=3年0个月0天`、`解除前十二个月平均工资=9000`；Q1 继承。

最终查询是 `Q1 + 本轮search_query + F2所有键值 + ' 劳动合同解除'`，具体为：

```text
被辞退后可以获得哪些补偿或赔偿？ 不能胜任解除 工龄三年 平均应得工资9000 补偿赔偿条件 解除情况 被辞退 解除理由 不能胜任工作 培训调岗情况 未培训且未调岗 工作年限 3年0个月0天 解除前十二个月平均工资 9000 劳动合同解除
```

模拟命中 `[B47,B40,B87]`；工具选择仍返回空 tool_calls，因为未明确选择 N。**有工资和工龄不意味着 N 工具参数齐全**，当地两项标准和明确选择仍缺，系统不能擅自以工资×年限作最终法律结论。

第二次结构化 LLM 输入：Q1、F2 格式化五条 facts、R1 的两条历史追问、当前三条检索块、空工具结果、Schema。模拟输出：

```json
{"issues":["补偿或赔偿的适用条件"],"analysis":"已记录三年工龄及9000元平均应得工资，仍须核实解除通知与解除性质，不能直接确定最终金额。","citation_ids":["模拟劳动合同法.txt::第四十七条","模拟劳动合同法.txt::第四十条"],"missing_information":["解除通知内容","拟采用的请求路径"],"suggestions":["请补充解除通知写明的具体理由？"]}
```

Checkpoint：incoming_message=本轮；facts_by_key=F2；question=Q1；search_query=上文查询去检索附加词；retrieved=[B47,B40,B87]；tool_messages 换为本轮选择消息；tool_results=[]；result=R2；messages=[H1,A1,H2,A2]，A1 仍含 R1，A2 含 R2。HTTP 返回最后两条 H2/A2：

<details>
<summary>展开本轮两次结构化调用的完整业务输入载荷（固定指令与 Schema 另见源码）</summary>

理解调用载荷；运行时另加 `Schema=TurnUnderstanding.model_json_schema()`：

```json
{
  "已有事实": {
    "解除情况": "被辞退",
    "解除理由": "不能胜任工作",
    "培训调岗情况": "未培训且未调岗"
  },
  "历史咨询目标": "被辞退后可以获得哪些补偿或赔偿？",
  "最近历史": [
    {
      "role": "human",
      "content": "公司以不能胜任工作为由辞退我，没有培训也没有调岗，我能拿多少钱？"
    },
    {
      "role": "ai",
      "content": "应先核实解除性质，再区分补偿或赔偿路径；目前不能仅凭被辞退确定金额。"
    }
  ],
  "本轮消息": "我在本单位工作了三年，解除前十二个月平均应得工资为9000元，包含奖金津贴补贴。"
}
```

分析调用最后一条提示的载荷；运行时另加 `Schema=LegalAnalysisDraft.model_json_schema()`：

```json
{
  "当前咨询目标": "被辞退后可以获得哪些补偿或赔偿？",
  "facts": [
    "解除情况：被辞退",
    "解除理由：不能胜任工作",
    "培训调岗情况：未培训且未调岗",
    "工作年限：3年0个月0天",
    "解除前十二个月平均工资：9000"
  ],
  "历史追问": [
    "在本单位工作多久？",
    "解除前十二个月平均应得工资是多少？"
  ],
  "retrieved_blocks": [
    {
      "id": "模拟劳动合同法.txt::第四十七条",
      "law_name": "模拟劳动合同法",
      "article_number": "四十七",
      "article_label": "第四十七条",
      "text": "第四十七条【模拟文本】经济补偿需结合计入工龄与工资基数核算。",
      "source_file": "模拟劳动合同法.txt",
      "source_type": "txt",
      "pages": []
    },
    {
      "id": "模拟劳动合同法.txt::第四十条",
      "law_name": "模拟劳动合同法",
      "article_number": "四十",
      "article_label": "第四十条",
      "text": "第四十条【模拟文本】不能胜任情形需核实培训、调岗及通知程序。",
      "source_file": "模拟劳动合同法.txt",
      "source_type": "txt",
      "pages": []
    },
    {
      "id": "模拟劳动合同法.txt::第八十七条",
      "law_name": "模拟劳动合同法",
      "article_number": "八十七",
      "article_label": "第八十七条",
      "text": "第八十七条【模拟文本】赔偿路径应先核实解除性质。",
      "source_file": "模拟劳动合同法.txt",
      "source_type": "txt",
      "pages": []
    }
  ],
  "tool_results": []
}
```

</details>

```json
{
  "case_id": "11111111-1111-4111-8111-111111111111",
  "messages": [
    {
      "id": 3,
      "role": "user",
      "content": "我在本单位工作了三年，解除前十二个月平均应得工资为9000元，包含奖金津贴补贴。",
      "created_at": "2026-12-04T02:01:00.000000+00:00",
      "result": null
    },
    {
      "id": 4,
      "role": "assistant",
      "content": "已记录三年工龄及9000元平均应得工资，仍须核实解除通知与解除性质，不能直接确定最终金额。",
      "created_at": "2026-12-04T02:01:05.000000+00:00",
      "result": {
        "facts": [
          "解除情况：被辞退",
          "解除理由：不能胜任工作",
          "培训调岗情况：未培训且未调岗",
          "工作年限：3年0个月0天",
          "解除前十二个月平均工资：9000"
        ],
        "issues": [
          "补偿或赔偿的适用条件"
        ],
        "articles": [
          {
            "id": "模拟劳动合同法.txt::第四十七条",
            "law_name": "模拟劳动合同法",
            "article_number": "四十七",
            "article_label": "第四十七条",
            "text": "第四十七条【模拟文本】经济补偿需结合计入工龄与工资基数核算。",
            "source_file": "模拟劳动合同法.txt",
            "source_type": "txt",
            "pages": [],
            "start_page": null,
            "end_page": null
          },
          {
            "id": "模拟劳动合同法.txt::第四十条",
            "law_name": "模拟劳动合同法",
            "article_number": "四十",
            "article_label": "第四十条",
            "text": "第四十条【模拟文本】不能胜任情形需核实培训、调岗及通知程序。",
            "source_file": "模拟劳动合同法.txt",
            "source_type": "txt",
            "pages": [],
            "start_page": null,
            "end_page": null
          }
        ],
        "analysis": "已记录三年工龄及9000元平均应得工资，仍须核实解除通知与解除性质，不能直接确定最终金额。",
        "missing_information": [
          "解除通知内容",
          "拟采用的请求路径"
        ],
        "suggestions": [
          "请补充解除通知写明的具体理由？"
        ],
        "tool_results": []
      }
    }
  ],
  "facts": {
    "解除情况": "被辞退",
    "解除理由": "不能胜任工作",
    "培训调岗情况": "未培训且未调岗",
    "工作年限": "3年0个月0天",
    "解除前十二个月平均工资": "9000"
  },
  "question": "被辞退后可以获得哪些补偿或赔偿？",
  "result": {
    "facts": [
      "解除情况：被辞退",
      "解除理由：不能胜任工作",
      "培训调岗情况：未培训且未调岗",
      "工作年限：3年0个月0天",
      "解除前十二个月平均工资：9000"
    ],
    "issues": [
      "补偿或赔偿的适用条件"
    ],
    "articles": [
      {
        "id": "模拟劳动合同法.txt::第四十七条",
        "law_name": "模拟劳动合同法",
        "article_number": "四十七",
        "article_label": "第四十七条",
        "text": "第四十七条【模拟文本】经济补偿需结合计入工龄与工资基数核算。",
        "source_file": "模拟劳动合同法.txt",
        "source_type": "txt",
        "pages": [],
        "start_page": null,
        "end_page": null
      },
      {
        "id": "模拟劳动合同法.txt::第四十条",
        "law_name": "模拟劳动合同法",
        "article_number": "四十",
        "article_label": "第四十条",
        "text": "第四十条【模拟文本】不能胜任情形需核实培训、调岗及通知程序。",
        "source_file": "模拟劳动合同法.txt",
        "source_type": "txt",
        "pages": [],
        "start_page": null,
        "end_page": null
      }
    ],
    "analysis": "已记录三年工龄及9000元平均应得工资，仍须核实解除通知与解除性质，不能直接确定最终金额。",
    "missing_information": [
      "解除通知内容",
      "拟采用的请求路径"
    ],
    "suggestions": [
      "请补充解除通知写明的具体理由？"
    ],
    "tool_results": []
  },
  "analysis": "已记录三年工龄及9000元平均应得工资，仍须核实解除通知与解除性质，不能直接确定最终金额。",
  "articles": [
    {
      "id": "模拟劳动合同法.txt::第四十七条",
      "law_name": "模拟劳动合同法",
      "article_number": "四十七",
      "article_label": "第四十七条",
      "text": "第四十七条【模拟文本】经济补偿需结合计入工龄与工资基数核算。",
      "source_file": "模拟劳动合同法.txt",
      "source_type": "txt",
      "pages": [],
      "start_page": null,
      "end_page": null
    },
    {
      "id": "模拟劳动合同法.txt::第四十条",
      "law_name": "模拟劳动合同法",
      "article_number": "四十",
      "article_label": "第四十条",
      "text": "第四十条【模拟文本】不能胜任情形需核实培训、调岗及通知程序。",
      "source_file": "模拟劳动合同法.txt",
      "source_type": "txt",
      "pages": [],
      "start_page": null,
      "end_page": null
    }
  ],
  "suggestions": [
    "请补充解除通知写明的具体理由？"
  ]
}
```

### 9.4 第三轮：纠正之前的事实

```json
{"message":"工龄说错了，应为两年五个月，工资和其他事实不变。","case_id":"11111111-1111-4111-8111-111111111111"}
```

Service 保存更新时间，图恢复 F2/Q1 后加 H3。第一次结构化输入：F2、Q1、最近历史 H1/A1/H2/A2（四条）、本轮纠正文。模拟输出：

```json
{"fact_updates":{"工作年限":"2年5个月0天"},"question":null,"search_query":"不能胜任解除 工作年限两年五个月 平均工资9000 补偿条件"}
```

`_merge_facts` 覆盖同键旧“3年0个月0天”，其余不变。F3=F2 但工作年限改为 2年5个月0天，Q1 继续继承。旧 R2 中三年事实和分析不回写改动，保留当时快照。

```text
被辞退后可以获得哪些补偿或赔偿？ 不能胜任解除 工作年限两年五个月 平均工资9000 补偿条件 解除情况 被辞退 解除理由 不能胜任工作 培训调岗情况 未培训且未调岗 工作年限 2年5个月0天 解除前十二个月平均工资 9000 劳动合同解除
```

模拟命中 `[B47,B40]`，工具选择为空。第二次结构化输入为 Q1、F3、前三条已出现的历史追问、当前 blocks、空工具结果、Schema。模拟输出：

```json
{"issues":["更正工龄对补偿分析的影响"],"analysis":"本轮采用两年五个月工龄，原三年陈述已被覆盖；解除性质和请求路径仍需核实，历史轮次保留当时分析。","citation_ids":["模拟劳动合同法.txt::第四十七条"],"missing_information":["解除通知内容","拟采用的请求路径"],"suggestions":[]}
```

Checkpoint 最新 facts=F3、result=R3、retrieved=[B47,B40]，其余本轮输入/查询/工具选择按前述更新；messages=[H1,A1,H2,A2,H3,A3]。A2.result 仍为 R2，A3.result 才是 R3。HTTP：

<details>
<summary>展开本轮两次结构化调用的完整业务输入载荷（固定指令与 Schema 另见源码）</summary>

理解调用载荷；运行时另加 `Schema=TurnUnderstanding.model_json_schema()`：

```json
{
  "已有事实": {
    "解除情况": "被辞退",
    "解除理由": "不能胜任工作",
    "培训调岗情况": "未培训且未调岗",
    "工作年限": "3年0个月0天",
    "解除前十二个月平均工资": "9000"
  },
  "历史咨询目标": "被辞退后可以获得哪些补偿或赔偿？",
  "最近历史": [
    {
      "role": "human",
      "content": "公司以不能胜任工作为由辞退我，没有培训也没有调岗，我能拿多少钱？"
    },
    {
      "role": "ai",
      "content": "应先核实解除性质，再区分补偿或赔偿路径；目前不能仅凭被辞退确定金额。"
    },
    {
      "role": "human",
      "content": "我在本单位工作了三年，解除前十二个月平均应得工资为9000元，包含奖金津贴补贴。"
    },
    {
      "role": "ai",
      "content": "已记录三年工龄及9000元平均应得工资，仍须核实解除通知与解除性质，不能直接确定最终金额。"
    }
  ],
  "本轮消息": "工龄说错了，应为两年五个月，工资和其他事实不变。"
}
```

分析调用最后一条提示的载荷；运行时另加 `Schema=LegalAnalysisDraft.model_json_schema()`：

```json
{
  "当前咨询目标": "被辞退后可以获得哪些补偿或赔偿？",
  "facts": [
    "解除情况：被辞退",
    "解除理由：不能胜任工作",
    "培训调岗情况：未培训且未调岗",
    "工作年限：2年5个月0天",
    "解除前十二个月平均工资：9000"
  ],
  "历史追问": [
    "在本单位工作多久？",
    "解除前十二个月平均应得工资是多少？",
    "请补充解除通知写明的具体理由？"
  ],
  "retrieved_blocks": [
    {
      "id": "模拟劳动合同法.txt::第四十七条",
      "law_name": "模拟劳动合同法",
      "article_number": "四十七",
      "article_label": "第四十七条",
      "text": "第四十七条【模拟文本】经济补偿需结合计入工龄与工资基数核算。",
      "source_file": "模拟劳动合同法.txt",
      "source_type": "txt",
      "pages": []
    },
    {
      "id": "模拟劳动合同法.txt::第四十条",
      "law_name": "模拟劳动合同法",
      "article_number": "四十",
      "article_label": "第四十条",
      "text": "第四十条【模拟文本】不能胜任情形需核实培训、调岗及通知程序。",
      "source_file": "模拟劳动合同法.txt",
      "source_type": "txt",
      "pages": []
    }
  ],
  "tool_results": []
}
```

</details>

```json
{
  "case_id": "11111111-1111-4111-8111-111111111111",
  "messages": [
    {
      "id": 5,
      "role": "user",
      "content": "工龄说错了，应为两年五个月，工资和其他事实不变。",
      "created_at": "2026-12-04T02:02:00.000000+00:00",
      "result": null
    },
    {
      "id": 6,
      "role": "assistant",
      "content": "本轮采用两年五个月工龄，原三年陈述已被覆盖；解除性质和请求路径仍需核实，历史轮次保留当时分析。",
      "created_at": "2026-12-04T02:02:05.000000+00:00",
      "result": {
        "facts": [
          "解除情况：被辞退",
          "解除理由：不能胜任工作",
          "培训调岗情况：未培训且未调岗",
          "工作年限：2年5个月0天",
          "解除前十二个月平均工资：9000"
        ],
        "issues": [
          "更正工龄对补偿分析的影响"
        ],
        "articles": [
          {
            "id": "模拟劳动合同法.txt::第四十七条",
            "law_name": "模拟劳动合同法",
            "article_number": "四十七",
            "article_label": "第四十七条",
            "text": "第四十七条【模拟文本】经济补偿需结合计入工龄与工资基数核算。",
            "source_file": "模拟劳动合同法.txt",
            "source_type": "txt",
            "pages": [],
            "start_page": null,
            "end_page": null
          }
        ],
        "analysis": "本轮采用两年五个月工龄，原三年陈述已被覆盖；解除性质和请求路径仍需核实，历史轮次保留当时分析。",
        "missing_information": [
          "解除通知内容",
          "拟采用的请求路径"
        ],
        "suggestions": [],
        "tool_results": []
      }
    }
  ],
  "facts": {
    "解除情况": "被辞退",
    "解除理由": "不能胜任工作",
    "培训调岗情况": "未培训且未调岗",
    "工作年限": "2年5个月0天",
    "解除前十二个月平均工资": "9000"
  },
  "question": "被辞退后可以获得哪些补偿或赔偿？",
  "result": {
    "facts": [
      "解除情况：被辞退",
      "解除理由：不能胜任工作",
      "培训调岗情况：未培训且未调岗",
      "工作年限：2年5个月0天",
      "解除前十二个月平均工资：9000"
    ],
    "issues": [
      "更正工龄对补偿分析的影响"
    ],
    "articles": [
      {
        "id": "模拟劳动合同法.txt::第四十七条",
        "law_name": "模拟劳动合同法",
        "article_number": "四十七",
        "article_label": "第四十七条",
        "text": "第四十七条【模拟文本】经济补偿需结合计入工龄与工资基数核算。",
        "source_file": "模拟劳动合同法.txt",
        "source_type": "txt",
        "pages": [],
        "start_page": null,
        "end_page": null
      }
    ],
    "analysis": "本轮采用两年五个月工龄，原三年陈述已被覆盖；解除性质和请求路径仍需核实，历史轮次保留当时分析。",
    "missing_information": [
      "解除通知内容",
      "拟采用的请求路径"
    ],
    "suggestions": [],
    "tool_results": []
  },
  "analysis": "本轮采用两年五个月工龄，原三年陈述已被覆盖；解除性质和请求路径仍需核实，历史轮次保留当时分析。",
  "articles": [
    {
      "id": "模拟劳动合同法.txt::第四十七条",
      "law_name": "模拟劳动合同法",
      "article_number": "四十七",
      "article_label": "第四十七条",
      "text": "第四十七条【模拟文本】经济补偿需结合计入工龄与工资基数核算。",
      "source_file": "模拟劳动合同法.txt",
      "source_type": "txt",
      "pages": [],
      "start_page": null,
      "end_page": null
    }
  ],
  "suggestions": []
}
```

### 9.5 第四轮：改变咨询目标，并精确查询条文

```json
{"message":"先不问金额了。我已收到书面解除通知，但没有培训和调岗，请精确查询《模拟劳动合同法》第40条，并分析解除程序。","case_id":"11111111-1111-4111-8111-111111111111"}
```

Service 路径不变。理解模型输入已有 F3、Q1，最近六条历史 H1/A1/H2/A2/H3/A3，本轮原文；模拟输出：

```json
{"fact_updates":{"通知情况":"收到书面解除通知"},"question":"解除程序是否合法，模拟劳动合同法第40条规定了什么？","search_query":"不能胜任 书面通知 未培训未调岗 解除程序 第40条"}
```

F4=F3 加通知情况；Q4 覆盖 Q1。工龄、工资依旧保留，但当前目标不再是金额。

```text
解除程序是否合法，模拟劳动合同法第40条规定了什么？ 不能胜任 书面通知 未培训未调岗 解除程序 第40条 解除情况 被辞退 解除理由 不能胜任工作 培训调岗情况 未培训且未调岗 工作年限 2年5个月0天 解除前十二个月平均工资 9000 通知情况 收到书面解除通知 劳动合同解除
```

模拟向量命中 `[B40]`。工具选择模型输入本轮消息/Q4/F4/[B40]，输出如下调用（这里不是结构化输出第 2 次，而是中间的工具选择调用）：

```json
{"type":"ai","content":"","tool_calls":[{"name":"lookup_law_article","args":{"law_name":"模拟劳动合同法","article_number":"40"},"id":"call-demo-4","type":"tool_call"}]}
```

ToolNode 执行：`article_sources('模拟劳动合同法','40',None)` 通过 `_number_key` 找到库存“ 四十 ”的来源；`get_article` 用实际参数取全文。ToolMessage.tool_call_id 为 call-demo-4，content 为以下对象的 JSON 字符串：

```json
{"status":"ok","article":{"law_name":"模拟劳动合同法","article_number":"四十","article_label":"第四十条","text":"第四十条【模拟文本】不能胜任情形需核实培训、调岗及通知程序。","source_file":"模拟劳动合同法.txt","source_type":"txt","pages":[],"id":"模拟劳动合同法.txt::第四十条"}}
```

collect_tools 产生 `[{name:'lookup_law_article',tool_call_id:'call-demo-4',result:上述对象}]`，同 ID 的 B40 被工具全文替代。第二次结构化 LLM 实际输入是消息序列：工具选择 HumanMessage → 原始带 tool_calls AIMessage → 匹配 ToolMessage → 分析 HumanMessage。最后一条的载荷为 Q4、F4 格式化事实、此前全部历史建议、合并后的 B40 全文、上述 tool_results、Schema。

模拟 LegalAnalysisDraft：

```json
{"issues":["不能胜任解除的前置条件与通知程序"],"analysis":"当前改为程序咨询：已收到书面通知不意味着全部条件已满足，应结合未培训、未调岗事实及通知内容继续核实。","citation_ids":["模拟劳动合同法.txt::第四十条"],"missing_information":["通知生效时间与具体内容"],"suggestions":["通知写明的生效时间和具体理由是什么？"]}
```

Checkpoint：incoming_message=第四轮原文；facts_by_key=F4；question=Q4；search_query=上文去检索附加词；retrieved 为 B40 全文；tool_messages 保留本轮选择提示、原始 AI tool_calls、匹配 ToolMessage；tool_results 为上述包装；result=R4；messages 变为八条 H1/A1/H2/A2/H3/A3/H4/A4，只有这八条进入页面对话。

<details>
<summary>展开本轮两次结构化调用的完整业务输入载荷（固定指令与 Schema 另见源码）</summary>

理解调用载荷；运行时另加 `Schema=TurnUnderstanding.model_json_schema()`：

```json
{
  "已有事实": {
    "解除情况": "被辞退",
    "解除理由": "不能胜任工作",
    "培训调岗情况": "未培训且未调岗",
    "工作年限": "2年5个月0天",
    "解除前十二个月平均工资": "9000"
  },
  "历史咨询目标": "被辞退后可以获得哪些补偿或赔偿？",
  "最近历史": [
    {
      "role": "human",
      "content": "公司以不能胜任工作为由辞退我，没有培训也没有调岗，我能拿多少钱？"
    },
    {
      "role": "ai",
      "content": "应先核实解除性质，再区分补偿或赔偿路径；目前不能仅凭被辞退确定金额。"
    },
    {
      "role": "human",
      "content": "我在本单位工作了三年，解除前十二个月平均应得工资为9000元，包含奖金津贴补贴。"
    },
    {
      "role": "ai",
      "content": "已记录三年工龄及9000元平均应得工资，仍须核实解除通知与解除性质，不能直接确定最终金额。"
    },
    {
      "role": "human",
      "content": "工龄说错了，应为两年五个月，工资和其他事实不变。"
    },
    {
      "role": "ai",
      "content": "本轮采用两年五个月工龄，原三年陈述已被覆盖；解除性质和请求路径仍需核实，历史轮次保留当时分析。"
    }
  ],
  "本轮消息": "先不问金额了。我已收到书面解除通知，但没有培训和调岗，请精确查询《模拟劳动合同法》第40条，并分析解除程序。"
}
```

分析调用最后一条提示的载荷；运行时另加 `Schema=LegalAnalysisDraft.model_json_schema()`：

```json
{
  "当前咨询目标": "解除程序是否合法，模拟劳动合同法第40条规定了什么？",
  "facts": [
    "解除情况：被辞退",
    "解除理由：不能胜任工作",
    "培训调岗情况：未培训且未调岗",
    "工作年限：2年5个月0天",
    "解除前十二个月平均工资：9000",
    "通知情况：收到书面解除通知"
  ],
  "历史追问": [
    "在本单位工作多久？",
    "解除前十二个月平均应得工资是多少？",
    "请补充解除通知写明的具体理由？"
  ],
  "retrieved_blocks": [
    {
      "id": "模拟劳动合同法.txt::第四十条",
      "law_name": "模拟劳动合同法",
      "article_number": "四十",
      "article_label": "第四十条",
      "text": "第四十条【模拟文本】不能胜任情形需核实培训、调岗及通知程序。",
      "source_file": "模拟劳动合同法.txt",
      "source_type": "txt",
      "pages": []
    }
  ],
  "tool_results": [
    {
      "name": "lookup_law_article",
      "tool_call_id": "call-demo-4",
      "result": {
        "status": "ok",
        "article": {
          "id": "模拟劳动合同法.txt::第四十条",
          "law_name": "模拟劳动合同法",
          "article_number": "四十",
          "article_label": "第四十条",
          "text": "第四十条【模拟文本】不能胜任情形需核实培训、调岗及通知程序。",
          "source_file": "模拟劳动合同法.txt",
          "source_type": "txt",
          "pages": []
        }
      }
    }
  ]
}
```

</details>

```json
{
  "case_id": "11111111-1111-4111-8111-111111111111",
  "messages": [
    {
      "id": 7,
      "role": "user",
      "content": "先不问金额了。我已收到书面解除通知，但没有培训和调岗，请精确查询《模拟劳动合同法》第40条，并分析解除程序。",
      "created_at": "2026-12-04T02:03:00.000000+00:00",
      "result": null
    },
    {
      "id": 8,
      "role": "assistant",
      "content": "当前改为程序咨询：已收到书面通知不意味着全部条件已满足，应结合未培训、未调岗事实及通知内容继续核实。",
      "created_at": "2026-12-04T02:03:05.000000+00:00",
      "result": {
        "facts": [
          "解除情况：被辞退",
          "解除理由：不能胜任工作",
          "培训调岗情况：未培训且未调岗",
          "工作年限：2年5个月0天",
          "解除前十二个月平均工资：9000",
          "通知情况：收到书面解除通知"
        ],
        "issues": [
          "不能胜任解除的前置条件与通知程序"
        ],
        "articles": [
          {
            "id": "模拟劳动合同法.txt::第四十条",
            "law_name": "模拟劳动合同法",
            "article_number": "四十",
            "article_label": "第四十条",
            "text": "第四十条【模拟文本】不能胜任情形需核实培训、调岗及通知程序。",
            "source_file": "模拟劳动合同法.txt",
            "source_type": "txt",
            "pages": [],
            "start_page": null,
            "end_page": null
          }
        ],
        "analysis": "当前改为程序咨询：已收到书面通知不意味着全部条件已满足，应结合未培训、未调岗事实及通知内容继续核实。",
        "missing_information": [
          "通知生效时间与具体内容"
        ],
        "suggestions": [
          "通知写明的生效时间和具体理由是什么？"
        ],
        "tool_results": [
          {
            "name": "lookup_law_article",
            "tool_call_id": "call-demo-4",
            "result": {
              "status": "ok",
              "article": {
                "id": "模拟劳动合同法.txt::第四十条",
                "law_name": "模拟劳动合同法",
                "article_number": "四十",
                "article_label": "第四十条",
                "text": "第四十条【模拟文本】不能胜任情形需核实培训、调岗及通知程序。",
                "source_file": "模拟劳动合同法.txt",
                "source_type": "txt",
                "pages": [],
                "start_page": null,
                "end_page": null
              }
            }
          }
        ]
      }
    }
  ],
  "facts": {
    "解除情况": "被辞退",
    "解除理由": "不能胜任工作",
    "培训调岗情况": "未培训且未调岗",
    "工作年限": "2年5个月0天",
    "解除前十二个月平均工资": "9000",
    "通知情况": "收到书面解除通知"
  },
  "question": "解除程序是否合法，模拟劳动合同法第40条规定了什么？",
  "result": {
    "facts": [
      "解除情况：被辞退",
      "解除理由：不能胜任工作",
      "培训调岗情况：未培训且未调岗",
      "工作年限：2年5个月0天",
      "解除前十二个月平均工资：9000",
      "通知情况：收到书面解除通知"
    ],
    "issues": [
      "不能胜任解除的前置条件与通知程序"
    ],
    "articles": [
      {
        "id": "模拟劳动合同法.txt::第四十条",
        "law_name": "模拟劳动合同法",
        "article_number": "四十",
        "article_label": "第四十条",
        "text": "第四十条【模拟文本】不能胜任情形需核实培训、调岗及通知程序。",
        "source_file": "模拟劳动合同法.txt",
        "source_type": "txt",
        "pages": [],
        "start_page": null,
        "end_page": null
      }
    ],
    "analysis": "当前改为程序咨询：已收到书面通知不意味着全部条件已满足，应结合未培训、未调岗事实及通知内容继续核实。",
    "missing_information": [
      "通知生效时间与具体内容"
    ],
    "suggestions": [
      "通知写明的生效时间和具体理由是什么？"
    ],
    "tool_results": [
      {
        "name": "lookup_law_article",
        "tool_call_id": "call-demo-4",
        "result": {
          "status": "ok",
          "article": {
            "id": "模拟劳动合同法.txt::第四十条",
            "law_name": "模拟劳动合同法",
            "article_number": "四十",
            "article_label": "第四十条",
            "text": "第四十条【模拟文本】不能胜任情形需核实培训、调岗及通知程序。",
            "source_file": "模拟劳动合同法.txt",
            "source_type": "txt",
            "pages": [],
            "start_page": null,
            "end_page": null
          }
        }
      }
    ]
  },
  "analysis": "当前改为程序咨询：已收到书面通知不意味着全部条件已满足，应结合未培训、未调岗事实及通知内容继续核实。",
  "articles": [
    {
      "id": "模拟劳动合同法.txt::第四十条",
      "law_name": "模拟劳动合同法",
      "article_number": "四十",
      "article_label": "第四十条",
      "text": "第四十条【模拟文本】不能胜任情形需核实培训、调岗及通知程序。",
      "source_file": "模拟劳动合同法.txt",
      "source_type": "txt",
      "pages": [],
      "start_page": null,
      "end_page": null
    }
  ],
  "suggestions": [
    "通知写明的生效时间和具体理由是什么？"
  ]
}
```

### 9.6 第五步：关闭服务、重新启动并恢复历史案

本步骤为模拟操作说明，本次文档任务没有实际关闭用户的服务。

1. 进程结束后，内存里的 Settings/Analyzer/Service 消失；已提交的cases/checkpoints/writes及Milvus Docker命名卷数据仍在。
2. 从相同工作目录、相同配置路径启动后端。导入阶段注册路由，第一次依赖请求重新创建服务对象并打开原有存储；没有把案例四轮重新调模型运行。
3. 页面刷新，`GET /api/cases` 返回包含 C 的 summary；浏览器 localStorage 如果还保存 C，自动 `GET /api/cases/C`，也可手动点击侧栏。
4. `CaseService.get_case(C)` 读 ORM summary，`Analyzer.get_conversation(C)` 用 thread_id=C 读取最新 Checkpoint values。`_case_message` 转换八条消息，得到 facts=F4、question=Q4、result=R4。
5. 详情 HTTP 形状为 `{summary:{id:C,title:首条前40字符,created_at:首轮元数据时间,updated_at:第四轮元数据时间},messages:[四轮八条完整消息],facts:F4,question:Q4,result:R4}`。这是结构表示；所有符号应展开为本章相应 JSON。
6. `useCase` 选 A4 展示 R4；点击 A2 可看仍含“三年”的 R2；当前事实摘要仍是“两年五个月”。第五轮再提交时从 F4 继续，理解模型只取最近六条历史（H2/A2/H3/A3/H4/A4）。

恢复详情不需要调用聊天模型或查询 embedding，但当前粗粒度服务工厂仍要求有非空 API Key 才能初始化读取服务。若重启时切换了工作目录/CASE_DB_PATH，则会访问另一份案件库，而非自动找到旧数据。

### 9.7 可选远程试算分支（模拟）

上述案例为法律分析的模拟，计算参数未完整展示。若后来明确选择N，并给定固定测试标准：平均应得工资9000、最低2500、补偿社平10000、税务公告免税额度单独为360000、两年五个月整和测试说明，则severance_inputs记录workMonths=29、remainderDays=0。ToolNode注入该快照，MCP Client发送最少参数，远程实际探针返回grossSeverance=22500。页面展示服务数字和原文，不由本地算法重算。

缺任一必要标准时返回needs_input；仅有城市名不补出社平或免税额。旧版只需两项工资标准的本地例子已不适用。原模拟案件JSON仍表示非计算分析结果，不代表新版本MCP远程调用记录。

## 十、测试与工程质量

### 10.1 测试总览：函数数不等于用例数

当前后端[tests](../tests)有12个模块、78个test函数、**136个用例**：保留原126项，新增10项SSE/后台生命周期验收；121项离线，15项真实Milvus及mock模型。前端另3项字节解析测试。真实千问、MCP及浏览器断线/切案核查另记。

| 模块 | test 函数数 | 参数展开后 | 层次 |
| --- | --- | --- | --- |
| [test_database.py](../tests/test_database.py) | 4 | 4 | 真实临时 SQLite 的仓储/事务、空旧表维护与恢复集成 |
| [test_flow.py](../tests/test_flow.py) | 7 | 7 | 假模型/embedding + 真实解析/Milvus/HTTP/MCP子进程集成 |
| [test_workflow.py](../tests/test_workflow.py) | 7 | 7 | 脚本化 LLM、假知识库 + 真实 LangGraph/Saver |
| [test_tools.py](../tests/test_tools.py) | 2 | 2 | 工具契约与单批工具执行图集成 |
| [test_mcp_client.py](../tests/test_mcp_client.py) | 5 | 24 | SDK边界、真实响应回放、超时和结构错误 |
| [test_severance.py](../tests/test_severance.py) | 9 | 26 | 最新参数/方案/缺项/适用范围、HTTP、模型数字输出保护和重启链路 |
| [test_exceptions.py](../tests/test_exceptions.py) | 8 | 12 | 错误映射/日志脱敏/异常传播 |
| [test_retrieval.py](../tests/test_retrieval.py) | 6 | 11 | 真实Milvus更新/全文/BM25/RRF与mock排序、离线HTTP排序响应/503 |
| [test_async_flow.py](../tests/test_async_flow.py) | 6 | 14 | 可控慢调用并发、线程限制/Session边界、正常/失败生命周期、原生异步Milvus及RRF回退 |
| [test_case_concurrency.py](../tests/test_case_concurrency.py) | 7 | 8 | 跨案模型并发、同案保存与事实继承、失败恢复、取消与锁回收、短写取消边界 |
| [test_turns.py](../tests/test_turns.py) | 10 | 11 | 持久化轮次、并发去重、成功重发、失败草稿隔离、响应校验/发布事务故障、取消及重启 |
| [test_stream.py](../tests/test_stream.py) | 7 | 10 | 事件、握手前后断线、提交边界、跨端点去重、后台关闭和旧轮次回放 |
| 合计 | 78 | 136 | 121离线 + 15真实Milvus；前端另3项，真实外部模型另记 |

### 10.2 数据库测试：每个用例验证什么

定义：[test_database.py](../tests/test_database.py)。

| 测试函数 | 验证内容 |
| --- | --- |
| `test_legacy_case_database_is_reused_without_changing_other_tables` L13 | 手工建旧 cases/messages/checkpoints；新仓储读旧案、新建案、保持旧标题、按时间排序、释放 Engine 后重开；确认旧表与数据和索引未被破坏。仅验证 ORM 不改其他表，不是加载该简化 checkpoints 表进入实际图。 |
| `test_repository_rolls_back_failed_write_and_closes_session` L64 | 重复主键抛 IntegrityError、更新缺案抛 CaseNotFoundError；之后仍可写第二案，证明 Session 回滚与关闭有效。 |
| `test_new_database_creates_only_current_tables` | 新 Database 与 Saver 只创建 cases/checkpoints/writes，不创建消息业务表。 |
| `test_backed_up_empty_message_table_cleanup_preserves_graph_and_restart` | 临时库先创建多轮历史；备份并显式删除空旧表，检查核心表结构/数据一致，重启恢复、纠正事实和引用可用，历史结果不变，旧表不被重新创建。 |

### 10.3 三格式与端到端协议测试

定义：[test_flow.py](../tests/test_flow.py)。

| 测试函数 | 验证内容 |
| --- | --- |
| `test_three_formats_retrieval_mcp_and_http` L116 | 生成跨页 PDF、超长 DOCX、GB18030 TXT；识别附加条号，正文“第二条规定”不误分条；切块与重复入库；全文/页码；非法 citation_id 过滤；模型只见块而响应取全文；启动真实 stdio MCP 子进程并 list/call 工具；HTTP analyze/health、PDF/TXT/DOCX 原文、类型/下载头、缺文件/非法路径/旧路径/无效编码。 |
| `test_file_errors` L261 | TXT 不可解码、无条标题、空 PDF 正文分别报错。 |
| `test_api_key_is_required` L278 | 空 DASHSCOPE_API_KEY 不能 validate。 |
| `test_case_history_and_followup_persist` L284 | HTTP 首轮、补充、纠正、第二案隔离、排序、清缓存重读、续聊、缺案404，核对 checkpoints 确实存在。 |
| `test_one_shot_uses_current_input_without_persisting_history` | 单次 run 只接收本次陈述，理解输入没有外传历史；执行后 Checkpoint 仍为空，返回分析事实正确。替换仅服务于已删除 previous_messages 参数的旧测试。 |
| `test_bailian_embedding_adapter_uses_dashscope` L388 | 模型名/API key/batch_size=10 传递正确，文档与查询走对应客户端方法，持久化路径包含 bailian/模型名。 |
| `test_ingest_cli_reports_errors_and_continues` L430 | 模拟无参数目录扫描，坏编码、无条文、空 PDF 失败仍导入 good.txt，退出码1与错误信息正确。 |

`fake_bailian` fixture 在此模块 autouse，也被其他模块显式导入：用 FakeEmbedding 的 SHA256 前8字节做假向量，用 FakeChatModel 返回脚本字典再校验为 Pydantic。它验证管道与契约，不测法律语义召回质量。MCP 子进程只做 metadata 查全文，不需要真正远程 embedding。

`make_pdf`、`make_docx` 生成测试资料；PDF 条文是测试文本而非正式法律。FastAPI TestClient 运行应用内请求，不代表真实浏览器/反向代理链路已测。

### 10.4 工作流状态测试

定义：[test_workflow.py](../tests/test_workflow.py)。

| 测试函数 | 验证内容 |
| --- | --- |
| `test_facts_goals_dynamic_questions_and_citations` L136 | 两次结构化任务的类型/顺序；事实继承、别名归一化、工资补充、工龄覆盖；新目标切换；动态建议与历史去重；伪造引用过滤；所有助手消息有 result。其 `model.calls` 只记录结构化调用，**不是全部聊天调用数**，bind_tools 在替身中另行返回空 AIMessage。 |
| `test_cases_isolated_restarted_and_one_shot` L180 | 不同 case_id 隔离；单次 run 不加案件元数据；关闭连接后新建 Analyzer 恢复旧消息/引用并继续。 |
| `test_legacy_dict_checkpoint_is_readable_and_continuable` L207 | 用测试 `OldState` 图保存旧字典消息；现用服务读历史结果、续聊后归一化事实，原结果保留，展示序号连续。 |
| `test_structured_output_failure_is_explicit_and_prior_state_survives` L251 | 理解输出缺字段显式 ModelOutputError，旧助手结果保留，修复替身后继续纠正。 |
| `test_first_turn_failure_keeps_user_message_and_can_resume` L264 | 首轮失败保留案件与用户消息、result=None；之后补充能找回未回复事实与咨询目标，历史出现三条消息。 |
| `test_analysis_output_failure_does_not_erase_prior_turn` L283 | LegalAnalysisDraft 校验失败不抹掉上轮分析。 |
| `test_no_retrieval_limits_citations_and_deduplicates_suggestions` L292 | 零检索禁引用、追加无依据说明；缺项去重、问号宽窄兼容去重、建议最多两条。 |

`FakeKnowledge` 记录查询、返回固定测试文章；`ScriptedModel` 依输入文字产生脚本化理解与分析，可注入 fail_schema；`case_system` fixture 使用临时案件库。`OldState` 为测试局部 TypedDict，仅含旧 messages/facts_by_key/question/result，不是第二套生产 State。

### 10.5 本地工具测试

定义：[test_tools.py](../tests/test_tools.py)。

| 测试函数 | 验证内容 |
| --- | --- |
| `test_lookup_normalization_full_text_pages_ambiguity_and_missing` L15 | 书名号/法名简称/日期后缀/全角数字/中文条号匹配、跨页全文与起止页、查不到、另一来源歧义、指定来源与不存在来源。 |
| `test_graph_executes_one_batch_and_returns_matching_messages_without_vector_hits` L76 | 向量空命中仍执行精确查条；一批含找到/未找到两个调用；工具调用 ID 与 ToolMessages 配对并原样进入最终模型；只保留合法引用；工具协议不进页面 messages；下一轮清空工具结果。 |

`ToolModel` 记录 selections/final_messages，通过 selected_calls 和 updates 控制工具选择与理解结果；不进行真实工具规划质量评测。

### 10.6 远程计算与状态测试

定义：[test_mcp_client.py](../tests/test_mcp_client.py)（24项）、[test_severance.py](../tests/test_severance.py)（26项）。

SDK边界使用捕获的真实工具定义及固定测试响应，验证initialize/list/call、精确参数、原生异步入口直接await且无同步桥接、独立Session、输出原样传递、输入/输出结构变更、缺工具/错误响应/无结构化数据/不安全URL、返回参数不匹配、超时取消、网络异常和ExceptionGroup脱敏。测试替换传输/Session，避免默认测试访问公网；真正连接已用官方SDK另行验证，不能混淆两者。

状态集成验证：隐藏注入参数、旧工具不注册、缺任一必要参数不猜标准、N+1/N+2缺上月工资不调用、余天/最低工资/特殊高薪2N/冲突标准/上月零工资范围阻断、各方案原样采用远端数据、请求计算却无tool_call时显式失败。多轮链路验证缺工资→补9000后27000→工龄更正29个月后22500、匹配ToolMessage、超时状态不冒用旧金额、HTTP结果与后端重启后历史恢复。另注入模型错误阿拉伯数字及中文金额，验证自由文本不能带出远端未返回的假设金额；重启读取旧远程解释也过滤错误数字，不改写Checkpoint。没有复制远程算法到测试中。

实际探针数据见 [shebao_contract.json](../tests/fixtures/shebao_contract.json)，含N、N+1、2N、N+2、5/6/29/30个月、三倍边界、高工资封顶及最低工资不受保护的原始记录。

### 10.7 异常、安全响应与日志测试

定义：[test_exceptions.py](../tests/test_exceptions.py)。

| 测试函数 | 数量与验证内容 |
| --- | --- |
| `test_case_not_found_is_the_only_case_404` L40 | 1项：详情和续案的缺案404文案一致。 |
| `test_workflow_key_error_is_internal_and_redacted` L50 | 1项：内部 KeyError 为500，不误当404；日志包含类型/路由/函数位置但不含秘密。 |
| `test_upstream_model_failure_is_502_and_redacted` L73 | 4组：APIConnectionError、DashScopeError、EmbeddingServiceError、ModelOutputError；均502且不回显案情/密钥。 |
| `test_upstream_timeout_is_504` L88 | 2组：OpenAI 与 DashScope Timeout；映射504。 |
| `test_llm_error_propagates_through_langgraph_to_http_handler` L97 | 1项：真实 LangGraph 运行中模型网络异常传至 HTTP，仍正确502脱敏。 |
| `test_database_error_is_500` L115 | 1项：在临时库删 cases 后查询 OperationalError 映射数据库500。 |
| `test_invalid_request_is_422_without_echoing_input` L129 | 1项：错误数据类型不回显敏感输入，单次/轮次空白字符串提示正确。 |
| `test_embedding_provider_log_omits_raw_response` L148 | 1项：LlamaIndex ERROR 响应日志过滤器不输出秘密。 |

本模块 `client` fixture 清理 dependency_overrides，`FailingAnalyzer` 和局部模型替身用于可控故障注入。它导入 `httpx2` 构造当前 OpenAI SDK 接受的请求对象；项目显式 dev 依赖写的是 `httpx`，httpx2 当前由依赖链提供。跨环境升级需要核对锁文件，不能仅凭 pytest 已通过忽视隐式依赖。

### 10.8 分次实际验证结果与未验证项

2026-12-04，本次使用当前已有虚拟环境执行（没有安装/升级依赖）：

```powershell
# $guideTestTemp 为系统临时目录下本次新生成的唯一目录
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp $guideTestTemp
# 从仓库根目录执行前端静态类型检查，不输出构建文件
.\frontend\node_modules\.bin\vue-tsc.cmd --noEmit -p frontend/tsconfig.json
```

结果：**54 passed in 12.50s**；前端类型检查退出码 0。测试写入新的独立临时目录，不操作已有业务案件或重建现有知识库。未执行真实模型请求、未启动/停止用户服务，也未重新运行生产入库。

[README.md](../README.md) 记录过真实网页联调与前端 build 成功，这是仓库已有记录；本文不将它当作本次独立复验。`vue-tsc` 通过只说明类型检查，没有覆盖浏览器交互或完整 Vite 构建过程。

2026-12-05 数据库清理回归另执行 `pytest -q -p no:cacheprovider --basetemp .uv-cache/pytest-cleanup-after --tb=short`，**56 passed in 20.97s**；`npm --prefix frontend run build` 通过。此次实际停服/重启并维护了当前案件库，浏览器只读恢复旧案和工具/引用卡片，既有案件未追加轮次；与上述2026-12-04仅学习核对的验证范围不同。备份及逐行指纹校验见第5.8节。

### 10.9 并发、数据一致性与安全性的实际水平

| 方面 | 已实现保障 | 实际局限 |
| --- | --- | --- |
| 请求并发 | CaseService以case_id加锁，同案整轮串行、跨案可并发；持有者/等待者引用计数归零回收；Saver 有短连接访问锁；仓储每操作独立 Session | 锁不跨 worker/进程；详情/列表不拿案件锁；单次 analyze 无案件状态、不受此锁保护 |
| 数据一致性 | 响应校验后，轮次成功与发布指针在同一ORM事务提交；详情从同一已提交Checkpoint读事实/分析 | ORM与Saver无共同事务；图完成但发布失败仍是草稿；元数据更新时间可能代表失败请求 |
| 恢复性 | 持久化轮状态、唯一request_id、保存响应、GET轮次查询；旧dict兼容 | 中断标failed不自动续跑；旧客户端不提供request_id则每次仍是新请求；磁盘损坏、权限错误无恢复方案 |
| HTTP 输入 | Pydantic 长度、空白校验、文件名白名单/resolve防穿越 | 无案件 ID 格式限制、总会话长度/分页限制；每条限12000不等于上下文总量有限 |
| 身份权限 | 默认本机127.0.0.1示例、开发 CORS 白名单 | 无认证/租户隔离；CORS不是身份验证；知道ID就可读详情，原文端点也无用户权限 |
| 隐私 | 统一安全错误与日志裁剪；前端敏感信息提醒；配置被 gitignore | 用户案情、工具facts、历史result、Checkpoint 明文/可反序列化留在本地；没有加密、脱敏存储、保留期和删除接口 |
| 大模型边界 | 结构化格式校验、引用ID允许表、计算交给远程工具；远程金额摘要只读工具字段，模型仅作定性说明 | Prompt仍可能被注入；无事实来源逐条标注，无法保证事实提取语义或法律结论；工具数字正确性仍依赖第三方及用户参数 |
| 文档来源 | 文件+条号+页码能溯源 | 不校验法规权威性、有效期、地区适用性或文件是否入库后被替换 |

### 10.10 潜在缺陷、冗余与优化优先级（均未在本次实施）

优先级按当前单用户 MVP 下的数据正确性与后续扩展风险排列；“建议”不是已实现承诺。

| 优先级 | 问题与源码证据 | 影响与建议 |
| --- | --- | --- |
| 已处理（后端） | turn_id/request_id、四状态、阶段、提交Checkpoint及facts_version | 后端已实现去重与校验后发布，详见[轮次报告](TURN_PERSISTENCE.md)；跨连接整轮原子事务未引入。 |
| 已处理（客户端） | [App.vue](../frontend/src/App.vue)提交前生成并持久化request_id | 流断开后查询原轮次或重发原ID，不把相同文本自动合并为一轮；后台仍限单进程。 |
| P1（跨进程） | 单进程案件级锁已实现；[cases.py](../backend/app/service/cases.py) `_case_lock/turn` | 同案件多 worker 仍可交叉写；跨进程版本校验/队列不在第2步范围。 |
| P1（对外部署前） | 无账号、授权、原文权限；[routes.py](../backend/app/api/routes.py) 全部端点 | 增加身份、案件归属、访问控制与保留/删除策略；本机试用现状应如实说明。 |
| P1 | `ingest_file` 先删旧块再 embed/add；[knowledge.py](../backend/app/service/knowledge.py) L267 | 上游失败导致旧索引已消失；先构建新版本、成功后切换；法规源文件复制与索引提交也需协调。 |
| 已处理 | 首次请求初始化竞争与缺少资源关闭 | 已改为lifespan统一创建/关闭；健康检查仅返回已初始化配置，并不探测所有上游实时状态。启动失败时不会接收请求。 |
| P2 | 工具内部裸 dict，非法结果可能保存后才在 HTTP 校验失败；[workflow.py](../backend/app/service/workflow.py) collect/analyze | 在写入 result 前校验统一内部结果契约，区分工具执行失败与业务 needs_input；针对异常工具名/错误JSON补测试。 |
| P2 | 引用仅过滤 citation_ids，自由文本无逐项约束；[workflow.py](../backend/app/service/workflow.py) _analyze | 仍可能提及未允许法条或错误解读。远程试算已有数字输出约束；后续可做结构化“论点→引用”映射及离线法律语义评测。 |
| P2 | `_chunks` 超长单段不硬切；检索无最低相关性阈值；[knowledge.py](../backend/app/service/knowledge.py) _chunks/search | 大段超模型预算、低相关条文被强行召回；补 token/字符兜底切分，在现有三策略小样本评测基础上扩大样本再选择阈值。 |
| P2 | 法名/数字归一化能力只在本地 lookup 工具路径；MCP 直调 get_article；[mcp_server.py](../backend/mcp_server.py) | 两个入口语义不一致，多来源 MCP 自动选第一个。统一明确的来源解析策略和歧义契约；保留版本差异。 |
| P2 | article_sources 全量扫描；历史 messages/result/建议一直增长；[knowledge.py](../backend/app/service/knowledge.py)、[workflow.py](../backend/app/service/workflow.py) | 大库查条变慢，长期案件检查点增长且分析提示越来越长。元数据索引/缓存、分页与历史摘要、保留期设计。 |
| 已处理（首版） | [App.vue](../frontend/src/App.vue)按案任务与详情版本，卸载中止读取 | 已实际验证切案不串消息及断线恢复；全面浏览器自动化竞态矩阵仍未提供。 |
| P3 | DTO字段重复、CaseTurnResponse外层重复，`__dict__`/asdict并用；[schema/case.py](../backend/app/schema/case.py)、[cases.py](../backend/app/service/cases.py) | 集中映射与OpenAPI TS生成，版本化移除重复字段；不要不加分析地合并所有模型。 |
| 已处理 | 本地补偿模块对knowledge私有数字解析的反向耦合 | 已删除本地计算/解析模块；MCP、AnyIO、httpx、jsonschema、Pydantic已显式声明，仍应关注依赖升级兼容。 |
| P3 | 全部前端集中一个 App；无测试/lint/格式化/CI配置；源码未配置这些工具 | 拆API客户端/分析卡片/会话状态时先建立有效交互测试；此任务不进行重构。 |

当前自动测试尚未覆盖：多进程同案竞争、真实断电/磁盘满、真实模型不规范工具调用、长上下文截断、Prompt Injection、符号链接逃逸、全面浏览器竞态与真实法律语义质量。切案/断线已有真实浏览器核查，响应校验及事务故障已有可控测试；不能由136项通过推导所有故障可靠。

## 十一、项目学习路线

### 阶段一：先理解系统边界，不急着看 Prompt

阅读：[pyproject.toml](../pyproject.toml)、[frontend/package.json](../frontend/package.json)、[config.py](../backend/app/config.py)、[main.py](../backend/app/main.py)、[dependencies.py](../backend/app/dependencies.py)。

掌握 `Settings`、`services`、三个 `get_*`、app 装配。知识点：Python 模块导入缓存、dataclass/frozen/default_factory、环境变量、Path、lru_cache、FastAPI Depends、CORS。

学完应能解释：为什么 health 也要求 API Key？哪些东西导入时发生，哪些第一次请求发生？为什么修改环境变量后缓存配置不自动更新？同一机器两个 worker 是否共享 Python 对象？

### 阶段二：跟踪最短 HTTP 链路与类型边界

阅读：[schema/analysis.py](../backend/app/schema/analysis.py)、[schema/case.py](../backend/app/schema/case.py)、[model/case.py](../backend/app/model/case.py)、[routes.py](../backend/app/api/routes.py)。

掌握 `CaseRequest/CaseTurnRequest/CaseTurnResponse/AnalysisResponse`、`CaseSummary/CaseDetail/CaseMessage`。知识点：Pydantic required vs nullable/default、Literal、Annotated判别联合、dataclass.asdict、Python类型标注与运行时验证区别。

学完应能解释：CaseSummary 为什么不是数据库表？`question: str|None` 不设默认为何仍必须给字段？result.articles 从哪里来？为什么 LLM Draft 不直接等于 HTTP Response？

### 阶段三：只用数据库理解案件元数据

阅读：[database.py](../backend/app/database.py)、[cases.py](../backend/app/service/cases.py)、[test_database.py](../tests/test_database.py)。

掌握 `Base/CaseRecord`、`Database.session`、`CaseRepository._summary/list_cases/get_summary/save_turn`、`CaseService.get_case/turn`。知识点：ORM映射、Session单位工作、commit/rollback、contextmanager、UUID、UTC时间、进程内锁。

学完应能解释：为什么 Session 每次新建、Engine 长期存在？`save_turn` 为什么没有存消息？首轮失败后案件为何仍在？同一SQLite文件为何仍不能自动跨两套连接回滚？

### 阶段四：从一次 run 看懂 LangGraph

阅读：[workflow.py](../backend/app/service/workflow.py) 的 State、构图、run/run_turn、understand/retrieve/analyze/record；配合 [model/workflow.py](../backend/app/model/workflow.py)、[test_workflow.py](../tests/test_workflow.py)。

先跟工具选择为空的路径，再看工具分支。知识点：TypedDict(total=False)、StateGraph节点局部更新、普通通道覆盖、消息Reducer、结构化LLM输出、Prompt输入裁剪。

学完应能手画七节点图，并解释：一个定义为何能两个compile？为什么有两次结构化调用却三次聊天阶段？事实如何覆盖/保留？目标如何继承？为什么空值不能删除事实？

### 阶段五：用重启与失败理解持久化

阅读：[workflow.py](../backend/app/service/workflow.py) Checkpointer初始化/get_conversation，及 [test_workflow.py](../tests/test_workflow.py) 的 legacy/failure/restart 用例、[test_flow.py](../tests/test_flow.py) 持久化用例。

掌握`AsyncSqliteSaver`、thread_id、StateSnapshot.values、消息 additional_kwargs、`_case_message`。知识点：状态序列化、检查点与事务区别、失败重试幂等、运行状态与展示状态。

学完应能解释：用户消息为何能先于助手保存？新事实配旧分析如何出现？旧dict兼容到什么程度？普通messages表为何没读？`invoke(新输入)`与恢复中断任务是否一样？

### 阶段六：独立学习 RAG，不依赖聊天模型

阅读：[knowledge.py](../backend/app/service/knowledge.py)、[ingest.py](../backend/ingest.py)、[test_flow.py](../tests/test_flow.py) 三格式用例。

掌握 TextSpan/Article、read_source/parse_articles/_chunks/split_source_articles、BailianEmbeddings、KnowledgeBase.ingest_file/search/get_article/article_sources。知识点：正则、区间偏移与页码、文档块与元数据、向量嵌入适配、Milvus持久化、内置BM25、RRF与模型排序、SHA256 ID。

学完应能解释：为何按法律条文而非固定字符直接切？为何仍可能有超长chunk？为什么首块保存full_text？引用ID为什么不是向量ID？中文“第四十条”和“40”在两个查询函数中的处理有何差异？

### 阶段七：工具调用与可靠计算

阅读：[tools.py](../backend/app/service/tools.py)、[mcp_client.py](../backend/app/service/mcp_client.py)、[workflow.py](../backend/app/service/workflow.py) choose/collect、[test_tools.py](../tests/test_tools.py)、[test_severance.py](../tests/test_severance.py)、[mcp_server.py](../backend/mcp_server.py)。

掌握 tool装饰器、闭包绑定、bind_tools、AIMessage.tool_calls、ToolNode、InjectedState、ToolMessage配对、官方MCP SDK、原生异步工具、统一生命周期、有界同步I/O。知识点：模型可见参数与运行时注入、最少远程入参、Schema校验、错误边界、单批执行与工具循环区别、MCP协议边界。

学完应能解释：为什么参数不让模型再传工龄和工资？补偿工具为何返回needs_input？严格大于三倍与等于三倍有何区别？本地LangChain工具为什么不等于MCP工具？

### 阶段八：理解 Vue 的异步 UI 与接口协作

阅读：[main.ts](../frontend/src/main.ts)、[App.vue](../frontend/src/App.vue)、[vite.config.ts](../frontend/vite.config.ts)、[style.css](../frontend/src/style.css)。

掌握 ref/computed/onMounted、requestJson、useCase/openCase/startNewCase/submit/chooseSuggestion/documentUrl、viewVersion。知识点：响应式派生状态、TypeScript联合与类型守卫、fetch异步、localStorage、竞态隔离、浏览器URL片段。

学完应能解释：点“新案件”是否已写数据库？发送一次为何有三次HTTP？看历史分析为何摘要还是当前事实？版本号如何避免过时响应覆盖？API泛型断言为何不提供运行时验证？

### 阶段九：用测试证据组织面试叙述

阅读：[exceptions.py](../backend/app/exceptions.py) 与九个测试模块，再回读第九章模拟案例。

练习从“一个请求如何走完系统”讲起，再展开四个设计取舍：两阶段结构化理解/分析为何分离；RAG块与全文引用为何分离；元数据和Checkpoint为何分工；金额计算为何交确定性工具。最后主动解释限制：无全轮原子事务、锁不跨进程、已有小样本检索评测但真实法律分析语义尚无系统评测。

可以用下面四段作为面试回答框架（需按自己真实参与工作描述，不把建议当已完成工作）：

1. **业务与架构**：基于 FastAPI/Vue 的多轮案件咨询，LangGraph 维护事实、目标与历史，Milvus混合检索法规，SQLite恢复状态。
2. **核心实现**：一次理解输出增量事实，代码合并；检索后模型可选本地工具，最后生成结构化分析，引用ID允许表过滤后取全文展示。
3. **工程验证**：136个后端用例覆盖解析、异步HTTP、Checkpoint、工具、Milvus、案件锁、轮次去重、发布隔离及SSE生命周期（121离线、15实际Milvus）；前端另3项解析测试，真实网页/模型结果另记。
4. **改进取舍**：轮次状态、客户端重试恢复已接入；跨进程一致性和完整浏览器自动化仍需独立设计。

## 附录：本次文档核查清单

| 核查对象 | 对照依据与结果 |
| --- | --- |
| 源码范围 | 通读所有非空后端Python、前端Vue/TS/CSS、九个测试模块、配置与两个独立入口；空包初始化文件无额外逻辑 |
| 图数量/节点 | 1个生产StateGraph定义、每Analyzer 2个compile、7节点、1次条件分支、无工具循环，与构图代码逐项一致 |
| 模型覆盖 | 1个ORM实体+Base、6个dataclass、多个Pydantic类（含远程参数和历史只读响应）、1个生产State，逐字段检查；前端8个type与测试替身另列 |
| API | 6个业务端点的方法/路径/Schema/依赖/调用链与路由装饰器一致 |
| 存储 | 相同默认SQLite文件、不同连接/事务；ORM仅cases、Saver表由依赖创建；单次run不存状态 |
| LLM | 两次with_structured_output(json_mode)加一次bind_tools，和真实调用位置一致；未把测试替身计数误当全部模型调用 |
| RAG | 真实切分、最终6块、百炼embedding适配、Milvus内置BM25与RRF、可选模型Rerank、ID过滤/取全文；OCR未实现 |
| 工具边界 | 图内本地查条与远程计算已实现；计算通过官方MCP Client；项目另有独立只读MCP入口，查条来源歧义策略差异明确 |
| 示例 | 全部标模拟；前端请求可通过相应请求Schema；最终响应按CaseTurnResponse结构展开，法条为模拟文本 |
| 验证 | 2026-12-04：54项离线测试及前端类型检查通过；2026-12-05：56项及完整前端构建通过，另核对实际库指纹、HTTP契约与浏览器历史恢复；该数据库清理阶段未重复真实模型联调；随后MCP替换另有真实千问网页联调（见补记） |
| 修改范围 | 初次只编写本文；2026-12-05另按第5.8节精简未使用代码，显式备份/删除空旧消息表及其索引；核心案件/状态/历史资料未删除或重建 |





## 远程MCP替换验证补记（2026-12-05）

本次实际连接china-shebao服务并发现Schema，执行13个固定参数探针。浏览器使用现有千问配置验证缺项、补参数、工龄纠正及远程金额卡片；旧版历史卡片继续只读。最终82项离线回归和完整前端构建通过，含参数回传校验、各方案/缺调用保护、金额解释约束、旧远程结果读取保护及中文事实同义键纠正。真实SDK不可达端口/极短超时均返回service_error且无金额。该阶段会新建明确标注的联调测试案件，未修改数据库清理阶段保留的原有案件。

真实联调案件：`bf9e0a9f-3868-47e0-a985-18dcb5db1e2a`。固定测试参数9000工资、2500最低、10000补偿社平、单独360000免税额度，不代表任何城市真实标准。网页依次验证缺项、36个月N=27000、纠正29个月N=22500、明确上月11000的N+1=33500、撤回免税额度后只提示缺项；后端保存实际千问tool_calls，重启/刷新后恢复历史远程卡片。

随后同案补回固定免税额度并明确选择2N，真实调用 `call_65dea8f593034508b189c273` 返回45000元；未发送该方案不用的上月工资。卡片将applicableMonths标为服务采用的N月数，直接展示原字段，不推算2N总月数。实际千问曾在旧轮解释中编造假设金额，已通过只读远程字段的数字摘要与非数字解释约束阻断，旧Checkpoint内容保留而展示经相同保护。

## Milvus迁移验证补记（2026-12-05）

运行时已移除Chroma依赖、初始化和VECTOR_DIR；旧索引目录未删除，唯一用途是已保存的迁移前基线。完整实测环境、命令、文件清单、回退及浏览器记录见[迁移报告](../evaluation/REPORT.md)。旧字典Checkpoint兼容逻辑继续保留；没有对案件或LangGraph内部表执行迁移。

## 第1步异步调用链验证补记（2026-12-05）

现有两个分析入口、七节点、模型调用、AsyncSqliteSaver、Rerank和MCP均已走异步调用。Milvus原生异步召回；embedding、元数据迭代器和ORM保留同步并经有界线程池。原93项 + 新14项 = 107项通过；真实7案恢复、续聊、MCP27000→22500、Rerank回退和模型等待期间health/list响应已验证。文件清单、剩余线程调用、实测命令及证据见[ASYNC_STEP1.md](ASYNC_STEP1.md)。

## 第2步案件级并发补记（2026-12-05）

第1步真实服务、重启和浏览器结果已核对并直接引用，未重复远程请求。CaseService由全局锁改为按case_id加锁，保护整轮状态读取、图执行/保存、最终详情与响应；等待者取消不拆分同案锁，引用归零回收，取消中的短ORM写等待结束再放行下一轮。新增8项受控事件测试，全部115项回归通过。验收细节与复现命令见[CASE_CONCURRENCY_STEP2.md](CASE_CONCURRENCY_STEP2.md)。

## 持久化轮次与发布边界补记（2026-12-05）

增量新增case_turns、case_commits；唯一request_id先去重再建案，四状态与实际执行阶段持久化，提供GET /api/turns/{turn_id}。完整响应校验后才原子提交成功状态、响应与发布Checkpoint指针，草稿事实不再搭配旧分析。新增11项后126项回归通过（75.80秒），实际库7案/162个Checkpoint/376条writes及索引和BLOB指纹不变，后端已重启。文件清单、图执行/消息计数、接口与复现命令见[TURN_PERSISTENCE.md](TURN_PERSISTENCE.md)，实库记录见[turn_persistence_validation.json](../evaluation/turn_persistence_validation.json)。

## 第4步SSE与断线恢复补记（2026-12-06）

新增POST /api/case-turns/stream，使用相同预留/执行逻辑，服务持有任务，浏览器断开只终止观察。实际节点回调发送start/node_start/node_end/result/error/done，retrieve文案为“检索与重排”；result事件与第3步成功发布事务一同提交。turn_events增量保存事件，Vue按案件维护任务，已知ID查询、未知ID按原request_id重连，完整结果复用已有卡片。

最终**136 passed in 78.57s**，前端3项解析测试和构建通过。真实Uvicorn/Vue验证进度先于结果、握手前后断线仍仅一轮、切案隔离、引用及MCP27000元卡片。末次额外重启被自动执行策略拒绝，现有已联调服务保留运行，旧事件兼容的最后修改需下次正常重启加载。详细边界、文件、复现步骤与证据见[STREAMING_STEP4.md](STREAMING_STEP4.md)、[stream_live_validation.json](../evaluation/stream_live_validation.json)。
