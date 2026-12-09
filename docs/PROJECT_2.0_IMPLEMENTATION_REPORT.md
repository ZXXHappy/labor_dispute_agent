# Project 2.0：任务规划与执行管理升级阶段代码实现报告

> 核查日期：2026-12-08。用途：精读源码、理解 Agent 工程实现、准备开发实习面试。本文以核查时的工作区源码为准，区分代码事实、历史验证记录和仍存在的限制。

## 1. 核查基线、范围与结论

### 1.1 本次分析采用什么证据

本次先读取 Git 状态、提交历史、[项目规范](../AGENTS.md)，再逐层核查入口、状态模型、图连接、节点函数、检索与工具适配、业务事务、前端以及测试。没有启动应用，没有连接或修改数据库、Milvus，也没有重跑会写入测试数据库、缓存、构建目录的测试。本次唯一新增文件是本报告。

核查时 Git HEAD 为 `ac24aad`，提交说明为“feat: 升级法律知识库并接入 MySQL”。工作区已有 40 个变更条目，包含已修改文件和未跟踪文件；此次 Agent 升级尚未形成独立提交。因此：

- **当前实现依据**：工作区实际源码，包含已完成的统一案件流程、Issue Planning 和任务执行升级。
- **升级前对比依据**：读取 `git show HEAD:...` 得到的最近已提交源码，不把旧文档描述直接当作基线。
- **第一部分与第二部分的边界**：统一入口、多轮必要追问、规划 Schema 是先行基础；本阶段在其上增加执行任务、按点检索、调度及工具循环。Git 尚不能给出这两部分各自的独立提交差异。
- **验证依据**：实际测试源码、仓库已有评测 JSON，以及本会话上一实施阶段的终端执行记录。历史执行结果不等同于本次重新验收。

[README](../README.md) 和[当前架构说明](./SYSTEM_ARCHITECTURE.md)与当前拓扑基本一致；[早期持久化轮次说明](./TURN_PERSISTENCE.md)仍描述 SQLite 业务事务和七节点流程，只适合了解演进过程，不能覆盖当前源码。

### 1.2 这一阶段实际解决的问题

原先一次分析只有一个综合检索请求、一个工具批次，检索结果和计算结果主要作为最终 Prompt 的附加上下文。现在，案件被组织为“争议点计划 → 固定模板执行任务 → 法律证据 → 前提分析 → 必要工具 → 争议点结论 → 全案综合”。

主要变化是把**模型提出的法律任务意图**转成**程序可以校验、暂停、复用和恢复的执行状态**。模型不再通过一条自由回复决定任务是否完成，也不能直接给图添加任意节点或执行工具。

当前实现属于受控任务型 Agent，而非开放式自主 DAG Agent。它同时具备三个层次：

1. 语义层：LLM 理解用户陈述、规划争议点、判断法律问题及提出工具需求。
2. 控制层：程序生成 ID、建立依赖、判定就绪、选择允许的能力、校验参数、控制循环及发布门禁。
3. 持久化层：Checkpoint 保存执行状态，业务库保存请求与发布记录，工具凭据补齐外部调用结果与 Checkpoint 之间的恢复窗口。

“已确认事实”在这里主要指用户明确陈述并经结构化提取的事实，不表示系统已审查原始证据或完成司法意义上的事实认定。

## 2. 整体架构与模块协作

### 2.1 分层架构

```mermaid
flowchart TB
    User[用户：首次问题、事实回答、后续问题]
    UI[Vue：Job 状态、SSE、轮询、恢复入口]
    API[FastAPI routes]
    Cases[CaseService：请求接纳、案件锁、执行、发布]
    Repo[CaseRepository：短事务及事件记录]
    Graph[Analyzer：唯一 checkpointed LangGraph]
    Understand[Understand + Issue Planning]
    Plan[固定模板任务规划与指纹协调]
    Scheduler[AgentExecution：就绪调度与受控循环]
    KB[V4KnowledgeBase：异步检索与精确查条]
    ToolNode[原生 ToolNode + 注册工具]
    Model[ChatOpenAI：结构化理解、争议点分析、最终 JSON]
    Business[(业务 MySQL：四张既有表)]
    CP[(SQLite：AsyncSqliteSaver)]
    Milvus[(Milvus：Dense / BM25 子块)]
    Parents[(法律 MySQL：完整父条文)]
    Rerank[在线 Rerank]
    MCP[官方 MCP SDK：补偿试算]
    User --> UI --> API --> Cases
    Cases --> Repo --> Business
    Cases --> Graph
    Graph --> CP
    Graph --> Understand --> Plan --> Scheduler
    Understand --> Model
    Scheduler --> Model
    Scheduler --> KB
    Scheduler --> ToolNode
    KB --> Milvus
    KB --> Parents
    KB --> Rerank
    ToolNode --> KB
    ToolNode --> MCP
    Scheduler -.工具 started / finished 凭据.-> Repo
    Cases -.进度、澄清、受阻、最终结果.-> UI
```

图中的应用资源不是每个请求重新创建。[services](../backend/app/dependencies.py#L18)在生命周期内创建知识库、HTTP 客户端、业务数据库、Checkpoint Saver、Analyzer 和案件服务，完成就绪检查后共享给请求。退出时等待案件后台任务、释放连接池及有界线程池。

### 2.2 重要模块及关系

| 层次 | 实际文件及入口 | 职责和协作关系 |
| --- | --- | --- |
| 规划输出契约 | [model/workflow.py](../backend/app/model/workflow.py#L15) | 定义理解输出、争议点草稿、持久 ID 计划及必要问题；是理解模型与程序之间的边界 |
| 规划协调 | [planning.py](../backend/app/service/planning.py#L12) | 校验事实键引用，匹配旧争议点，生成或延续 ID，把依赖下标转成 ID |
| 执行契约 | [model/execution.py](../backend/app/model/execution.py#L31) | 定义争议点分析输出、限定工具请求及任务记录 |
| 执行规则 | [service/execution.py](../backend/app/service/execution.py#L48) | 纯程序逻辑：固定任务模板、拓扑校验、指纹、复用、状态刷新和证据融合 |
| 图及公共流程 | [workflow.py](../backend/app/service/workflow.py#L183) | Analyzer 继承 AgentExecution；拥有模型、工具注册、图编译、理解、interrupt、最终流式综合和记录 |
| 执行节点 | [agent_execution.py](../backend/app/service/agent_execution.py#L24) | 为图提供检索分派、调度、逐点分析、工具选择、执行及收集节点；不是另一套独立 Agent 服务 |
| 检索及工具 | [knowledge.py](../backend/app/service/knowledge.py#L116)、[tools.py](../backend/app/service/tools.py#L50) | 复用已有向量/关键词检索、Rerank、完整父文档、地域限制、MCP 与参数门禁 |
| 案件执行及 HTTP | [cases.py](../backend/app/service/cases.py#L258)、[routes.py](../backend/app/api/routes.py#L25) | 请求幂等、案件串行化、恢复、SSE 和验证后的业务发布 |
| 前端协议及页面 | [turns.ts](../frontend/src/turns.ts#L66)、[App.vue](../frontend/src/App.vue#L7) | 区分工作状态与已发布意见，观察 Turn，展示澄清/受阻并调用恢复 API |

### 2.3 LLM 与程序分别决定什么

| 决策 | LLM 的职责 | 程序的职责 |
| --- | --- | --- |
| 事实和目标 | 理解陈述、纠正、撤回及咨询范围 | 校验结构、归一事实键、合并并保存来源历史 |
| 争议点和 Query | 识别独立争议、拟定查询、解释第二 Query 的价值 | 限定数量、类型、去重条件和理由字段；不自动证明两个 Query 在法律语义上足够不同 |
| 法律依赖 | 提出哪些法律判断是前提 | 拒绝越界、自依赖及环，将依赖转换成固定任务边 |
| 工具需求 | 在理解/分析中提出已允许能力的需求 | 生成任务身份、核准类型与授权、决定就绪后才进入选择层 |
| 工具参数 | 理解用户给出的事实；精确查条调用必须遵守任务参数 | 校验来源、Pydantic 参数、地域及专业边界，注入计算快照 |
| 法律结论 | 产生逐点责任标签、理由及全案文字 | 限定可引用 ID、检查计算前提标签；不独立裁决实体法律问题 |
| 执行与终止 | 不直接决定图完成或执行任意函数 | 维护状态、并发、重试、预算、原生暂停及 required 完成门禁 |
| 正式发布 | 输出候选结果 | 校验响应并用业务事务推进已发布指针 |

## 3. 从提交问题到最终发布的完整流程

### 3.1 实际图拓扑：15 个注册节点

图由 [Analyzer.__init__](../backend/app/service/workflow.py#L184)注册、连接并携带 Checkpoint 编译。实线包含静态边和受控 Command 路由；并行分支由原生 Send 创建。

```mermaid
flowchart TD
    START([START]) --> U[understand]
    U --> Enough{存在必要问题?}
    Enough -->|是| W[await_input：interrupt]
    Answer[同案件新 Turn 回答] --> Resume[Command resume]
    Resume -.恢复暂停任务.-> W
    W -->|获得回答| U
    Enough -->|否| P[prepare_execution]
    P --> R[retrieve：刷新任务并分派]
    R -->|Send，每个就绪 Query| RQ[retrieve_query：受限并行]
    R -->|无新检索任务| M[merge_retrieval]
    RQ --> M
    M --> A[analyze：程序调度器]
    A -->|关键事实不足| W
    A -->|Send，就绪 assessment / analysis| AI[analyze_issue：受限并行]
    AI --> A
    A -->|就绪工具任务且预算允许| C[choose_tools]
    C --> T[tools：Send 分派]
    T --> ET[execute_tool：凭据 + ToolNode]
    ET --> CT[collect_tools：保留结果、有限重试]
    CT --> A
    A -->|必要任务均成功或有依据跳过| S[synthesize：最终流式 JSON]
    S --> REC[record：最终助手消息]
    REC --> END([END])
    A -->|预算耗尽或必要任务受阻| B[blocked]
    B --> END
```

这里有一个容易按名字误读的地方：[AgentExecution._analyze](../backend/app/service/agent_execution.py#L97)是**程序调度器**，不是生成最终答案的模型节点。逐点 LLM 分析在 [AgentExecution._analyze_issue](../backend/app/service/agent_execution.py#L154)，整案最终生成在 [Analyzer._synthesize](../backend/app/service/workflow.py#L477)。

图中 END 也不等于“已发布最终意见”：原生中断可以暂停图，blocked 路径可以结束图；最终发布还要通过案件服务的响应校验和业务事务。

### 3.2 用户提交、请求接纳与基线状态

1. 页面 [submit](../frontend/src/App.vue#L342)在请求发出前生成并记录 requestId，保留首次请求的 originalCaseId，并携带当前 clarificationId。
2. 页面通过 [connectStream](../frontend/src/App.vue#L155)请求流式案件入口。服务端 [stream_case_turn](../backend/app/api/routes.py#L64)先接纳 Turn，再返回带 `X-Turn-ID` 的 SSE 响应。
3. [CaseService.start_turn](../backend/app/service/cases.py#L434)使用 shield 和服务持有的后台 Task，让 SSE 连接不拥有案件执行任务。浏览器断线不直接取消已接纳的后台分析。
4. [CaseRepository.reserve_turn](../backend/app/service/cases.py#L113)依赖 request_id 唯一约束及数据库 Upsert 仲裁重复请求；相同 ID 但原始案件、消息或显式问题标识不同会产生冲突。
5. [CaseService._execute_turn](../backend/app/service/cases.py#L484)取得案件级异步锁，保存案件元数据，读取已发布或已接收的等待/受阻基线，随后进入图。同一案件串行，不同案件可以并发。

首次新案件重发同一 request_id 时，仍应保持原始 case_id 为空；不能把响应中新生成的案件 ID 填回同一次原始请求，否则请求指纹会不同。前端保留 originalCaseId 正是为了这一点。

### 3.3 理解事实与识别争议点

[Analyzer._understand_turn](../backend/app/service/workflow.py#L351)向同一次结构化模型调用提供：已有事实、已有计算快照、上一轮计划、历史咨询目标、最近六条历史消息、本轮输入及 Schema。

模型输出不只是“提取几个关键词”，而是同时完成：

- 提取新增/纠正事实；不把普通工资自动视作解除前平均工资，不从城市推算地方工资标准。
- 判断本轮是新目标，还是对旧目标的补充；补充事实时允许 question 为 null。
- 识别 1—12 个独立争议点，每点 1—2 个 Query；第二个 Query 必须解释补充价值。
- 给出法律依赖下标、已有补偿工具需求和真正阻断判断的必要问题。

[Analyzer._understand](../backend/app/service/workflow.py#L416)随后由程序执行事实键归一、事实合并、计算快照同步、计划 ID 协调和纠正记录保存。新的事实覆盖同义旧值，事实历史保留旧值、新值、来源消息和 Turn。历史并非被完整地无限塞进理解 Prompt；完整对话保存在 State，模型这里只接收最近六条加上累计事实和计划。

从参数和返回值看，这几层不能混为一次“大模型直接更新数据库”：

| 函数 | 输入 | 返回及下一步 |
| --- | --- | --- |
| [_structured](../backend/app/service/workflow.py#L309) | 目标 Pydantic Schema、字符串 Prompt 或消息列表 | 指定模型实例；解析/校验错误最多一次静态纠正，仍失败则抛 ModelOutputError |
| [_understand_turn](../backend/app/service/workflow.py#L351) | 当前消息、事实、旧目标、历史、旧计算快照和旧计划 | TurnUnderstanding，不直接修改 State 或业务表 |
| [_understand](../backend/app/service/workflow.py#L416) | ConversationState | 图状态增量：事实、计算快照、目标、计划、历史及待答问题 |
| [build_issue_plans](../backend/app/service/planning.py#L12) | 已解析理解对象、合并事实、旧计划、事实键归一函数 | 完成 ID 分配及依赖转换的计划字典列表 |

结构化纠正只覆盖模型输出解析及 Pydantic 校验；计划落地时才发现的非法事实键引用会在理解节点中变成 ModelOutputError，不会自动触发同一套语义重规划修复。这解释了为什么“使用结构化输出”不等于“任何不合格计划都会被模型自动修好”。

### 3.4 必要追问、可选追问和技术恢复必须分开

| 路径 | 触发原因 | 请求及执行方式 | 对当前最终分析的影响 |
| --- | --- | --- | --- |
| 必要事实追问 | 理解、逐点分析或计算前置校验发现关键事实不足 | 独立等待节点调用 interrupt；用户同案新 Turn 回答，程序使用 Command(resume=...) | 当前不提交最终分析，返回 waiting_input / clarification |
| 分析后的可选追问 | 最终模型生成 suggestions | 点击建议仅提示输入并聚焦；用户可自由输入，同案创建新 Turn 再 Understand | 当前结果正常发布，不产生原生中断 |
| 技术恢复 | 最新失败/受阻轮次需继续执行 | 调用 resume API，同一个 Turn 通过 ainvoke(None) 或状态更新恢复，不新增用户消息 | 保留成功任务，仅继续可恢复部分；不代替必要事实回答 |

[Analyzer._await_input](../backend/app/service/workflow.py#L294)在 interrupt 前不调用模型、不检索、不写额外消息，也不执行工具。这符合原生恢复会重入节点的要求。恢复后更新输入及历史，清掉待答问题，重新进入 Understand 和计划协调。信息已经充分时，条件边直接去执行准备节点，不强制询问。

### 3.5 进入执行管理、检索和调度

[AgentExecution._prepare_execution](../backend/app/service/agent_execution.py#L37)把 IssuePlan 转成执行任务，协调旧结果并建立当前检索记录。它用 Overwrite 替换计划范围内的映射，清理上轮投影和本轮预算计数，但成功结果的权威副本仍在任务记录中，因此可在后续重新投影出来。

接下来先完成当前案件各 Query 的检索分派与合并，再进入分析调度。检索不受法律结论依赖阻挡：依赖“解除性质结论”的经济补偿争议也可以提前取回法条，但不能提前进行依赖该结论的分析或计算。

调度器每次实际按以下顺序判断：

1. 刷新任务就绪状态，重新投影已存在的工具结果与精确查条证据。
2. 汇总必要问题；有问题则暂停整个案件图。
3. 检查调度循环上限。
4. 分派所有就绪的 assessment / analysis 任务。
5. 对就绪计算任务执行参数预检；缺项则询问，专业限制不支持则记失败。
6. 有可执行工具时，先检查新调用数量是否超预算，再进入工具选择。
7. 所有 required 任务均 succeeded 或 skipped 时，进入最终综合；否则返回 blocked。

因此，这不是一个拿着拓扑序逐项阻塞执行的普通 for 循环，而是“刷新依赖状态 → 分派就绪工作 → 汇聚输出 → 再调度”的受控图循环。

### 3.6 工具结果、最终生成与提交

工具工作由选择、分派、单任务执行、收集四个节点承担。工具返回后仍回到调度器，必要时再运行逐点分析；工具成功本身不会直接提交最终意见。

[Analyzer._synthesize](../backend/app/service/workflow.py#L477)再次检查所有必要任务，再把事实、当前法条、工具结果、争议点计划、逐点结论和任务状态交给最终模型。最终输出仍是原有 analysis 字符串、issues、articles、missing_information、suggestions 和 tool_results 等契约，而非新建前端必须适配的任意分析树。

[Analyzer._record](../backend/app/service/workflow.py#L586)把生成结果附到助手消息中；此时仍属于图内草稿。[CaseService._publish_state](../backend/app/service/cases.py#L534)取实际 Checkpoint，判断中断/受阻/正常完成并用对应响应 Schema 校验，之后才调用 [CaseRepository.commit_turn](../backend/app/service/cases.py#L234)。

最终成功响应、已发布 Checkpoint 指针与 result/done 事件在同一个业务事务中提交。图已结束但发布失败时，之前已发布的结果仍然可见。

## 4. 规划、任务和 State 的数据结构

### 4.1 IssueDraft 与 IssuePlan 的分工

定义见 [IssueDraft](../backend/app/model/workflow.py#L15)、[TurnUnderstanding](../backend/app/model/workflow.py#L64)、[IssuePlan](../backend/app/model/workflow.py#L39)。

| 字段 | 实际含义与约束 |
| --- | --- |
| issue_type | 八类固定枚举，包括 termination、unpaid_wages、written_contract、law_lookup、scope_boundary 等 |
| title / analysis_goal | 争议标题与分析目标；同类型的归一化标题或目标重复会被拒绝，不是通用语义去重 |
| basis_facts | 已有或本轮更新的事实键，最多 40 个；程序检查键存在，不能证明模型列全了法律相关事实 |
| retrieval_queries | 每点 1—2 个，不允许重复 Query |
| second_query_reason | 仅两个 Query 时必须有值；一个 Query 时不能填写理由 |
| depends_on | 模型草稿用本轮零基下标；程序拒绝越界、自依赖、重复依赖和环，持久计划转换为 issue_id |
| calculation_requirements | 目前仅允许 calculate_severance_pay，并要求本轮授权且争议类型为 termination |
| issue_id / task_id | 模型草稿没有这两个字段，由程序分配；计划中的 task_id 后续就是本点最终 analysis 任务的 ID |

[build_issue_plans](../backend/app/service/planning.py#L12)先匹配同类型的旧点：标题或分析目标相同且匹配唯一时延续 ID；新旧同类型都只有一个时也可延续，否则使用 UUID4 新建。它做的是确定性启发式匹配，不是向量语义身份识别。

当 request_severance=true 时，理解输出必须至少规划一项补偿工具需求；因此目前 Analyze 新发现的计算需求并不能绕过 Understand 的全案授权要求。没有授权的普通欠薪/加班金额咨询不会被自动改成补偿计算。

### 4.2 执行任务记录

[ExecutionTask](../backend/app/model/execution.py#L44)创建后以字典保存在 State 中。它不是 MySQL ORM 行。

| 字段 | 类型/用途 |
| --- | --- |
| task_id / issue_id | 关联任务和争议点；任务映射以 task_id 为键 |
| kind | retrieve、assessment、analysis、calculate_severance_pay、lookup_law_article 五种固定类型 |
| status | 七种执行状态，见下一节 |
| depends_on | 必须等待的执行任务 ID |
| legal_depends_on | 记录法律上依赖的争议点 ID，不是第二个独立调度图 |
| fact_keys | 记录本争议声明依赖的事实键；不是可执行事实谓词 |
| fingerprint | 此任务的输入指纹，用于判定结果是否还有效 |
| facts_version | 创建任务时整个 facts_by_key 的哈希；与输入指纹用途不同 |
| origin_turn_id | 任务最初创建的 Turn，复用时保留 |
| attempts | 该任务实际被分派/选择执行的次数；不等于所有底层 HTTP 请求次数 |
| arguments / result | 参数与结果；结果的实际结构由 kind 决定 |
| execution_key | 工具执行去重键，检索/分析任务通常没有此键 |
| error / blocked_reason | 可控错误码及阻塞原因 |
| required | 是否必须完成，当前模板创建的活动任务默认均为 true |

此外，运行中的任务字典会附加 tool_call；分析发现的工具还附加 discovered 和 assessment_fingerprint。这些不是上述 Pydantic 模型的声明字段，而是程序在字典阶段补入的元数据。因此不能把整份运行时任务字典误认为始终经过一个封闭 Pydantic 模型的全量重验。

### 4.3 固定任务模板与三种依赖

模板由 [plan_tasks](../backend/app/service/execution.py#L48)按争议点拓扑顺序生成；子任务 ID 使用基于父任务 ID、类型及 Query 下标/参数摘要的 UUID5，见 [task_id](../backend/app/service/execution.py#L24)。

```mermaid
flowchart LR
    R1[争议A Query1] --> PA[争议A assessment]
    R2[争议A Query2 可选] --> PA
    PA --> FA[争议A analysis]
    FA --> PB[依赖争议B assessment]
    RB[争议B Query] --> PB
    PB --> CB[争议B 补偿计算]
    FA --> CB
    PB --> FB[争议B analysis]
    CB --> FB
    RC[独立争议C Query] --> PC[争议C assessment]
    PC --> FC[争议C analysis]
```

- **法律依赖**：争议 B 依赖 A 的结论，实际等待 A 的最终 analysis 任务。
- **执行依赖**：B 的计算等待本点 assessment 和前置争议最终任务；B 的最终分析等待本点 assessment 及必要计算。
- **事实条件**：理解/逐点分析提出的必要问题，以及计算参数预检决定是否有足够事实。当前没有独立的通用事实谓词列表或事实条件求值引擎。

无工具时有快速完成路径：一次 assessment 已能给出该点结论，程序直接把本点 analysis 标记为 succeeded，不再额外调用一次模型。所以真实记录中 analysis 的 attempts=0 可以是正常结果，并不表示漏执行。

## 5. 任务状态、依赖校验、输入指纹与复用

### 5.1 七种状态及其实际转换

主要状态刷新逻辑在 [refresh_tasks](../backend/app/service/execution.py#L28)。它复制任务记录并调用标准库 TopologicalSorter 检查环，连 skipped 任务也参与校验。

| 状态 | 当前含义 | 典型来源/后续路径 |
| --- | --- | --- |
| pending | 已规划，等待前置任务或准备重新执行 | 等依赖满足后变 ready；失败重试也回到 pending |
| blocked | 前置任务不存在、失败/受阻，或必要事实不足 | 补事实重新规划，或显式恢复后重新计算就绪状态 |
| ready | 所有执行依赖均 succeeded/skipped，且未被事实门禁挡住 | 调度器分派为 running |
| running | 检索/分析已分派，或工具选择与参数校验已完成等待实际执行 | 成功、失败、再次等待补查或异常留在 Checkpoint |
| succeeded | 此任务按类型完成，并保存结果 | 同指纹可以复用；不代表法律责任成立 |
| failed | 检索或工具返回可记录的执行失败 | 可重试错误在次数内回 pending；否则阻塞下游 |
| skipped | 计算经有依据的法律分析认定不适用，或历史任务因计划移除被归档 | 活动计划中的合法跳过满足依赖；同指纹可继续复用 |

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> ready: 前置成功或合法跳过
    pending --> blocked: 依赖缺失、失败或必要事实不足
    ready --> running: 程序分派
    running --> succeeded: 完成并保存结果
    running --> failed: 受控执行失败
    running --> pending: 补查原文后需重新复核
    running --> blocked: 分析发现必要事实不足
    failed --> pending: 有限重试或显式恢复
    blocked --> pending: 恢复或事实更新后重新协调
    pending --> skipped: 前提分析认定计算不适用
```

该图是业务上的主要路径，不是代码强制所有任务逐站经过的严格 FSM。例如无工具的最终分析可直接成功；运行中的分析抛异常时，图执行失败，任务记录可能仍是 running，而不会自动统一转成 failed。

依赖刷新细则是：引用不存在则 blocked；依赖 failed/blocked 则 blocked；依赖尚未终结则 pending；全部满足且原阻塞原因以“缺少事实”开头时仍保持 blocked；否则 ready。后继任务不会因为前置失败而被悄悄标为 skipped。

### 5.2 依赖校验是两层的

第一层是 [TurnUnderstanding.validate_plan](../backend/app/model/workflow.py#L78)：拒绝不合法的争议点引用和争议点环。

第二层是执行模板及动态工具任务建立后的 [refresh_tasks](../backend/app/service/execution.py#L28)：校验实际执行任务图是否有环，对缺失任务引用明确阻塞。

TopologicalSorter 是标准库组件；本项目只围绕其结果补充业务状态，没有另写通用拓扑排序算法。图中的工具回环与任务依赖 DAG 也要区分：LangGraph 控制流允许循环，某一版活动任务的 depends_on 不允许环。

### 5.3 输入指纹的构成

[fingerprint](../backend/app/service/execution.py#L20)对排序后的紧凑 JSON 编码做 SHA-256。排序 key 使相同字典不因字段插入顺序不同而变化；列表顺序和字符串内容仍会影响哈希。

| 指纹对象 | 实际输入 | 意义 |
| --- | --- | --- |
| 检索任务 | Query、地域、basis_facts 取值、检索/执行配置身份 | 相同法条请求能否复用 |
| 争议点基准 | 当前目标、类型、分析目标、全部 Query、相关事实、地域、配置、前置争议点基准指纹，以及相关补偿快照 | 法律分析的依赖范围 |
| 已规划计算 | 争议点基准与完整补偿输入 | 参数或相关法律前提变化后重算 |
| 最终分析 | 争议点基准；有计划计算时还包含补偿输入 | 判断原结论可否复用 |
| 动态工具 | assessment 指纹、工具名及参数 | 新发现工具需求的身份与有效性 |
| 父文档缓存身份 | 地域及配置身份 | 防止扩大地域或跨语料批次使用缓存 |

配置身份来自 [AgentExecution._retrieval_identity](../backend/app/service/agent_execution.py#L31)，包括语料 generation、Top K、正文预算、检索策略及候选配置、RRF、Embedding/Rerank 模型、Rerank URL，还包含 chat_model、MCP 地址和 execution_schema=2。因此它实际上也是较保守的执行配置身份；修改模型或 MCP 地址也可能导致检索缓存失效。

### 5.4 选择性失效和复用的真实算法

[plan_tasks](../backend/app/service/execution.py#L48)不是只看整个案件是否变更，而是逐个稳定 task_id 比对：

1. 取该争议 basis_facts 的当前值；basis_facts 为空时保守绑定全部事实。
2. 重新生成任务输入指纹。
3. 同 ID、同指纹且旧状态为 succeeded 或 skipped：沿用记录、结果、来源 Turn 和事实版本，更新当前依赖。
4. 指纹不同或旧任务未完成：旧记录进入 task_history，创建新的活动记录。
5. 计划已移除的任务归档为 skipped，并标记计划变更；它们不再参与当前活动任务的最终完成判定。
6. 动态工具只有 assessment 指纹一致且状态成功/跳过时才继续挂到本点最终任务。

例如“拖欠工资情况”被改为“已经补发”，而“加班记录”没有改变：若两个争议的事实引用准确且目标/Query 不变，只重做工资相关检索和分析；加班任务可复用。若工资试算参数变动，终止争议的计算输入参与指纹，旧计算及相关分析会失效，但 Query 没变且检索事实基准没变时仍可以复用检索。

这不是自动语义依赖发现引擎。选择性失效依赖模型对 basis_facts 的正确声明及争议点匹配；遗漏相关事实可能使缓存判断过于乐观，目标或 Query 的无意义改写又可能使缓存过于保守。前置基准指纹也不是前置分析全文的内容哈希，当前代码没有把 Prompt 全文、每次结论文本或远程工具实时 Schema 摘要自动纳入所有任务指纹。

### 5.5 三种“版本”不要混淆

- plan_revision：每次 Understand 增加一次，不是执行次数，也不是 Git 版本。
- 任务 facts_version：创建任务时全部事实的哈希；复用任务保留原版本，用于追溯实际输入来源。
- 业务记录 facts_version：正常提交时使用 Turn ID；旧案接入时也可能初始使用 Checkpoint ID，见 [commit_turn](../backend/app/service/cases.py#L234)及 [ensure_commit](../backend/app/service/cases.py#L228)。

因此不能直接拿业务记录的版本字符串与任务事实哈希做相等比较来判定结果有效。实际复用判断使用的是任务输入指纹。

## 6. 多争议点检索、父文档恢复与证据关联

### 6.1 复用了哪些已有能力

当前 [KnowledgeBase](../backend/app/service/knowledge.py#L361)是 V4KnowledgeBase 的别名，没有为了 Agent 再建一个知识库实现。

| 核心函数 | 重要参数与返回值 | 在当前数据流中的作用 |
| --- | --- | --- |
| [_scope](../backend/app/service/agent_execution.py#L25) | State → province/city | 从同一份案件事实确定每个 Query 的地域 |
| [_retrieve](../backend/app/service/agent_execution.py#L48) | State → Command，含任务更新及 Send 列表 | 仅分派 ready 的 retrieve 任务，分派前记录 running/attempts |
| [_retrieve_query](../backend/app/service/agent_execution.py#L58) | current_task、single_query → 单任务更新和检索记录 | 共享 Semaphore 内执行真实检索，失败保存 retrieval_failed |
| [_achildren](../backend/app/service/knowledge.py#L252) | query、候选数 k、地域、trace → 排序后的子块 Document | Embedding、Milvus Dense/BM25/RRF、子块 Rerank |
| [asearch_with_trace](../backend/app/service/knowledge.py#L284) | query、limit、地域、context_chars → 完整父文档及 trace | 保留原单 Query 完整链路 |
| [acandidate_provisions](../backend/app/service/knowledge.py#L300) | query、limit、地域 → 去重父 ID 及 trace | 多 Query 时先不恢复正文，只返回各 Query 排名 |
| [arecover_provisions](../backend/app/service/knowledge.py#L307) | 父 ID 集合、地域 → 完整父条文 | 当前批次恢复后再做地域过滤 |
| [_merge_retrieval](../backend/app/service/agent_execution.py#L80) | 全部当前检索记录与缓存 → retrieved、evidence_store、issue_evidence | 一次协调缺失父 ID、全案选证和缓存收敛 |
| [select_evidence](../backend/app/service/execution.py#L128) | records、issues、parents、rrf_k → 正文列表及按点关联 | 单 Query 保序、双 Query 融合、全案正文预算 |

同步 Embedding SDK 通过已有 [BlockingIO.run](../backend/app/service/blocking.py#L16)进入有界线程池；Milvus、法律 MySQL、Rerank HTTP 使用原生异步接口。不是用一个无限线程池包装全部异步系统。

### 6.2 两层 RRF，不要混成一个过程

第一层 RRF 已在旧检索系统中存在：[V4KnowledgeBase._search_params](../backend/app/service/knowledge.py#L243)为 Dense 和 BM25 创建 AnnSearchRequest，使用同一地域表达式；[V4KnowledgeBase._achildren](../backend/app/service/knowledge.py#L252)调用 PyMilvus hybrid_search，使用原生 RRFRanker。之后按配置对**子块**执行在线 Rerank。

第二层是本次新增的**同争议点多 Query 父条文排名融合**。两个 Query 各自产生父 ID 排名后，按下面的排名贡献相加：

```text
score(provision) = Σ 1 / (rrf_k + 该 provision 在此 Query 中的一基排名)
```

第二层不融合原始 Dense 分数，也没有再发起一次跨 Query 的模型重排。同分时按 provision_id 字符串排序，结果取本点前六。只有一个 Query 时直接使用原列表，不计算这层 RRF。

```mermaid
flowchart TD
    Q1[争议A Query1] --> H1[原生 Dense + BM25 + RRF]
    Q2[争议A Query2] --> H2[原生 Dense + BM25 + RRF]
    Q3[独立争议B Query1] --> H3[原生 Dense + BM25 + RRF]
    H1 --> RK1[子块 Rerank 后父 ID 去重，前6]
    H2 --> RK2[子块 Rerank 后父 ID 去重，前6]
    H3 --> RK3[子块 Rerank 后父 ID 去重，前6]
    RK1 --> Union[全案候选 provision_id 合集]
    RK2 --> Union
    RK3 --> Union
    Union --> Cache{哪些完整父文档缺缓存?}
    Cache --> SQL[缺失 ID 批量恢复同 generation 原文]
    SQL --> Gate[父文档地域复核]
    Gate --> ParentMap[父文档映射]
    ParentMap --> A[争议A 双 Query RRF，前6]
    ParentMap --> B[争议B 单 Query 保序]
    A --> Budget[按点轮流分配全案12000字符预算]
    B --> Budget
    Budget --> Body[去重后的完整正文 retrieved]
    Budget --> Links[issue_evidence：争议点与 Query 来源关联]
```

这是多 Query 路径的实际顺序：先合并当前候选并恢复父文档，再按点融合与预算筛选。它并不是先用融合结果把所有最终不用的父 ID 都剔除后才访问数据库。

### 6.3 单 Query 与多 Query 的恢复区别

案件总检索任务数等于一时，执行节点直接调用原来的完整检索方法。这条方法在父 ID 保序去重后调用底层恢复，再执行原有父级数量及正文预算约束。

案件存在多个 Query 时，即使每个争议点只有一个 Query，也会走候选 ID 路径；各查询不重复恢复完整父文档。合并节点先利用当前缓存，再对缺失 ID 批量恢复。

底层 [recover_parents](../backend/app/service/legal_storage.py#L172)使用去重 ID 的 SQL IN 查询和 generation 约束，按 STORE_BATCH 分批，最后按输入检索顺序返回；缺少同批次父文档会抛完整性错误。

需要准确理解测试中的计数：单 Query 的 `parent_restore_batches=0` 表示**新增的 arecover_provisions 适配方法没有被调用**，不是“单 Query 没有读取 MySQL 父文档”。原完整检索方法内部仍调用底层恢复。多 Query 测试统计该新增方法调用一次；“一次批量方法调用”也不应被推广为任何规模下永远只有一条 SQL。

合并后缓存只保留当前计划候选，见 [合并节点的缓存收敛](../backend/app/service/agent_execution.py#L92)。因此，多轮改写 Query 不会把所有历史法条一直累积到当前 evidence_store；审计性质的任务历史则仍然保留。

### 6.4 Top K、候选数与预算的真实口径

| 参数 | 当前代码口径 |
| --- | --- |
| 争议点最终父级 Top K | [执行常量](../backend/app/service/execution.py#L11)为 6，沿用旧工作流显式传入的数值；不是知识库方法签名默认的 5 |
| 单争议点 Query 数 | 1—2，由规划 Schema 限制 |
| 争议点数量 | 最多 12，由理解 Schema 限制 |
| 子候选数 | `min(200, max(fusion_candidates, limit * 4))`；默认配置和 limit=6 时为 40 |
| Dense / Sparse 请求数量 | 每一路取 `max(k, 配置候选数)`；因此默认配置 20/20 不意味着当前路径实际每路只搜 20，k=40 时两路请求上限均为 40 |
| 全案正文预算 | 12000 个 Python 字符，完整条文能放下才加入，不截断正文 |
| RRF 参数 | 来自同一个配置 rrf_k，默认 60；两层融合使用的是排名，不是同一量纲分数 |

在 [select_evidence](../backend/app/service/execution.py#L128)中，先按排名轮流从每个争议点取条文，同一 provision_id 只计一次预算。最终关联过滤掉未能进入正文集合的条文；未入选候选仍可在 retrieval_records 中追溯。

某篇完整父条文本身超过剩余预算时会整篇跳过，不会自动扩大预算或截成伪完整法条。这维持了完整原文语义，也意味着个别争议点可能只有很少甚至没有可用正文。

### 6.5 证据关联结构与地域边界

State 中的证据分为三类，而不是把同一法条复制到每个争议点：

```text
retrieval_records[query_task_id]
  = {task_id, query, ids, blocks, trace, scope, source}

evidence_store[provision_id]
  = 完整父条文

issue_evidence[issue_id]
  = [{provision_id, query, query_task_id, source, rank}, ...]
```

同一父条文可以在不同 issue_id 下有不同 Query/排名关联，完整正文只在全案检索投影中去重。这里 source 表示检索策略或精确查条来源；法规权威来源则是父文档自己的 source_url、law_name 等元数据。

地域由 [case_region](../backend/app/service/regions.py#L16)仅从案件履行事实确定；未知、冲突或无法识别时收窄为全国。Dense 和 BM25 使用同一 [region_filter](../backend/app/service/knowledge.py#L101)。多 Query 批量恢复后再做父级地域检查；最终引用 legal 类型条文时还会复核。精确查条及按 provision_id 查看原文则通过 [sql_region](../backend/app/service/legal_storage.py#L192)把地域条件直接放入 SQL。

批量通用父文档恢复本身只按 generation 和 ID 查，不自行包含地域 SQL 条件；不要把调用它的各层地域防护误写成底层函数本身的保证。

## 7. 并行分析与完整受控工具循环

### 7.1 并发的实际组成

[Analyzer.__init__](../backend/app/service/workflow.py#L184)创建同一 Analyzer 实例共享的 asyncio.Semaphore；默认 agent_concurrency=4。[检索工作节点](../backend/app/service/agent_execution.py#L58)、[争议点模型调用](../backend/app/service/agent_execution.py#L180)、[工具执行](../backend/app/service/agent_execution.py#L284)获取这个共享许可。

LangGraph Send 负责把当前 ready 工作变成并行节点实例；State 的 tasks、retrieval_records、issue_evidence 等映射通过 [merge_records](../backend/app/service/execution.py#L16)合并。逐点分析工作节点只返回本 issue_id 对应的任务变更，从而避免独立分支把其他分支的新结果覆盖掉。整轮重新规划则通过 Overwrite 明确替换旧映射。

这一设计复用原生图调度和 reducer，没有额外实现一个 asyncio DAG 执行器。项目确实也在服务生命周期中用 create_task/gather 管理后台请求和退出等待，但争议点 fan-out 的主机制是 Send。

并发不是无条件“所有节点均最多四个”：Understand、最终综合和 Choose Tools 的模型调用没有统一包进上述信号量；工具选择在当前批次内还是顺序 for 循环。父文档合并也在独立的异步数据库路径中。业务数据库和 SDK 线程池有各自的池限制。

此外，当前图先汇聚全案检索，再进行分析；并行批次有 superstep 汇聚边界，没有做到每个争议点一完成检索就独立流水线式综合。必要事实 interrupt 也暂停整个案件图，不是只挂起某一个争议点。

### 7.2 逐点分析不是最终提交

[IssueAnalysisDraft](../backend/app/model/execution.py#L31)在旧 LegalAnalysisDraft 上增加：

- fact_assessment：事实陈述与核实情况。
- liability_status：established / not_established / conditional / not_assessed。
- liability_assessment：责任判断理由。
- calculation_applicable 与 calculation_basis：计算是否适用及其法律/假设依据。
- tool_requests：只能是两个已注册能力的判别联合。
- required_questions：最多六个必要问题；本点 analysis 最长 2400 字符。

[AgentExecution._analyze_issue](../backend/app/service/agent_execution.py#L154)只把本点关联正文、按 basis_facts 选出的事实、本点工具结果和前置争议的最终结果放进 Prompt，再用结构化输出得到结果。引用 ID 在程序中限制为本点当前正文已有 ID。

它可以在没有后续工具时直接完成最终任务，也可以把最终任务留为 pending；新工具需求通过 [add_tool_task](../backend/app/service/execution.py#L104)转成标准任务，不能直接调用 Python 工具或绕过选择节点。

补偿需求只能挂到 termination 且本轮 request_severance=true 的争议点；补偿参数来自已有 severance_inputs，而不是让模型在 tool_requests 中附带一份任意数值参数。

### 7.3 Choose Tools 的真实职责

[AgentExecution._choose_tools](../backend/app/service/agent_execution.py#L236)并不是把所有工具交给 LLM 自由挑选。走到此处时，任务类型已经由程序确定：

1. 当前任务必须 ready。
2. 从现有工具注册列表筛出**这一任务指定的能力**。
3. 让模型生成一个合法工具调用；必须恰好一个、名字相同、没有 invalid_tool_calls。
4. 精确查条参数用 LookupArguments 校验，并与任务中的已核准参数严格一致。
5. 补偿参数用 SeveranceInputs 校验，清空模型调用中的参数，由 InjectedState 注入程序快照。
6. 必要时为重复 provider call ID 增加任务后缀，构造 execution_key，记录 running 和 attempts。

因此，LLM 的主要工具需求决策在理解/分析阶段，Choose Tools 在本实现中更接近“受限的 provider 工具调用适配与校验层”。把它描述为自主工具路由器会夸大模型的自由度。

精确查条的来源约束还在 [逐点分析的参数落地逻辑](../backend/app/service/agent_execution.py#L187)：法规名、条号必须在用户历史陈述中出现，或匹配本点已检索条文；指定 source_file 还须在用户文本中出现。当前没有从任意前置模型自由文本自动抽取补偿金额或任意新条号的通用参数生成器。

### 7.4 两个注册工具与参数边界

工具由 [create_tools](../backend/app/service/tools.py#L50)创建，复用原生 ToolNode：

| 工具 | 输入来源 | 真实执行及返回 |
| --- | --- | --- |
| lookup_law_article | 法名、条号、可选来源文件；地域从 InjectedState 注入案件事实 | 查法律 MySQL；返回 ok + 完整条文，或 not_found / ambiguous |
| calculate_severance_pay | InjectedState 注入完整补偿快照；模型不得自行提供隐藏输入 | 参数预检、专业边界检查后调用现有 china-shebao-mcp，保留远程金额和服务原文 |

[prepare_severance](../backend/app/service/tools.py#L15)被调度器和实际工具共同使用，避免“调度时说可执行、调用时使用另一套条件”：

- 需要明确 N/N+1/2N/N+2 方案、应得平均工资、整月工龄/余天、最低工资、社平工资、单独提供的免税额度及标准适用说明。
- N+1/N+2 还需要上月工资，不默认用平均工资代替。
- 缺项返回 needs_input；特殊分段、余天、最低工资保护或其他当前远程工具无法确认的边界返回 unsupported。

这些限制来自现有工具工程边界，不表示系统实现了完整劳动法金额规则引擎。[SeveranceInputs](../backend/app/model/severance.py#L13)与 [SeveranceArguments](../backend/app/model/severance.py#L30)区分用户事实快照和真正发送远程的字段；地方标准不根据城市推算，本地不补算金额。

[ShebaoMCPClient.acalculate](../backend/app/service/mcp_client.py#L46)通过官方 MCP SDK 初始化会话、发现能力、校验远端输入/输出 JSON Schema，再用本地 Pydantic 输出模型及回显参数校验结果。它不是把整段案件事实直接发给任意远程工具。

### 7.5 法律前提如何阻止提前计算

程序有三道不同性质的门禁：

1. **执行依赖门禁**：本点 assessment 和前置争议最终任务未结束时，计算不 ready。
2. **法律/假设依据门禁**：在 [逐点分析的计算判断](../backend/app/service/agent_execution.py#L202)中，若不是 explicit_scenario，则要求 calculation_basis=legal_conclusion，且本点和所有已有前置结果的 liability_status 均为 established；否则生成必要问题并 interrupt。
3. **参数/专业门禁**：法律分析允许后，仍须通过共享预检，不能用缺失、已撤回或不受支持的数值直接调用 MCP。

如果模型提出补查原文，程序先把该 lookup 任务加入 assessment 的前置依赖，将 assessment 和最终任务重新置为 pending。查条任务本身依赖的是原有检索/前置任务集合，而不是反过来依赖未完成的 assessment，从而避免“assessment 等查条、查条又等 assessment”的环。查条结束后再运行 assessment，之后才放行计算。

合法跳过计算也有门槛：仅在 assessment 阶段，模型认定不适用、责任状态为 not_established 且引用了当前允许的条文时，程序才把尚未成功的计算标成 skipped，并记录理由。同一输入后续可复用 skipped；事实变化后必须重新协调。

这些是对模型输出标签和引用存在性的程序检查，不能证明法律推理一定正确。explicit_scenario 是否真正对应用户明确选择、established 是否有充分法律依据，仍依赖模型理解和评测；程序没有实现法律责任的独立形式化证明。

### 7.6 执行、收集与再次分析

[AgentExecution._tools](../backend/app/service/agent_execution.py#L269)为当前工具任务创建 Send；[AgentExecution._execute_tool](../backend/app/service/agent_execution.py#L272)逐个任务调用原 ToolNode，只注入该任务的调用及快照，在信号量内使用外层 `shebao_mcp_timeout + 2` 超时控制。

[AgentExecution._collect_tools](../backend/app/service/agent_execution.py#L304)遍历本批任务，处理缺项和有限重试，再从**全部当前任务**投影工具结果，而不是只返回本批结果或清空之前成功结果。

[AgentExecution._tool_projection](../backend/app/service/agent_execution.py#L322)重建成对 AIMessage/ToolMessage，输出 issue_id、task_id、facts_version、execution_key；成功查条正文也可进入当前证据集合。再次 Analyze 时，可以同时读取法律证据、前置结论及既有计算结果。

注意，函数会重建合法的消息配对，主要保留调用信息和结果；不是逐字保留每次 provider 原始说明文本。精确查条 not_found/ambiguous 在执行层被视为 succeeded，表示调用成功结束，不代表获得法律依据或解决了来源歧义，后续模型仍须正确解释。

### 7.7 终止、重试与超时的准确范围

配置与合法范围见 [Settings](../backend/app/config.py#L37)及 [Settings.validate](../backend/app/config.py#L55)：

| 配置 | 默认值 | 作用 |
| --- | --- | --- |
| AGENT_CONCURRENCY | 4 | 共享的检索/争议点模型调用/工具执行并发许可 |
| AGENT_MAX_CYCLES | 64 | Analyze 调度器进入次数上限 |
| AGENT_MAX_TOOL_CALLS | 24 | 新工具选择批次进入前检查，按任务选择次数计数，重试也消耗预算 |
| AGENT_TOOL_ATTEMPTS | 2 | 自动重试的最大尝试次数，不是“首次之外再重试两次” |

自动重试仅针对 timeout、network_error、execution_error、remote_error；重试前将任务回 pending、清空该次失败结果并记录 retryable 凭据。schema_changed、invalid_result、unsupported 和 outcome_unknown 等不会自动重试。

MCP 客户端对一般传输错误可能映射为 unavailable，它不在上述自动重试集合中。因此不能概括成“所有网络错误一定自动重试”。检索任务也没有在工作节点内部自动套用相同工具重试策略。

循环预算统计调度次数，不是模型 Token 或全部 provider HTTP 次数；工具选择为已完成凭据复用所做的过程也不等同于一次真实远程调用。另有图 recursion_limit、模型/检索服务超时和结构化输出最多两次纠正尝试。必要问题回答后的新 Turn、显式技术恢复会重新开启本次执行预算，不是整个案件终身累计预算。

## 8. Checkpoint、工具凭据、请求幂等与最终发布

### 8.1 持久化边界：三类存储各司其职

| 存储 | 保存什么 | 不承担什么 |
| --- | --- | --- |
| SQLite AsyncSqliteSaver | 对话、当前事实、纠正历史、计划、活动任务及任务历史、检索记录、证据关联、图下一步和原生中断 | 不等于对外已经提交的业务结果 |
| 业务 MySQL 的四张既有表 | 案件元数据、Turn 请求账本、已发布 Checkpoint 指针、进度/终态/私有凭据事件 | 不把每个执行任务都建成 ORM 行，不是分布式工作队列 |
| 法律 MySQL + Milvus | 同 generation 完整父条文、向量及 BM25 子块 | 不保存案件执行状态或用户材料 |

[ConversationState](../backend/app/service/workflow.py#L36)是 TypedDict 和 reducer 定义，不是数据库表模型。状态映射被原生 Saver 序列化，图调用使用 `durability="sync"`。模型客户端、Semaphore、线程池及预览回调没有写入 State。

业务四表为 [CaseRecord / TurnRecord / CaseCommitRecord / TurnEventRecord](../backend/app/model/case.py#L15)。当前升级没有增加表或放宽旧 status CHECK 约束；[Database.session](../backend/app/database.py#L65)每次提供独立短事务，长时间模型/工具等待期间不持有这类业务事务。

### 8.2 工具执行凭据为什么仍然需要

仅有 Checkpoint 时存在一个窗口：远程工具已经返回，进程却在工作节点结果进入 Checkpoint 之前退出。恢复后若再次调用远程，就可能重复执行。

当前实现用 [save_tool_receipt](../backend/app/service/cases.py#L163)在既有 turn_events 中保存 `_tool_receipt`，字段包括 execution_key、status、result 和 Turn 身份。它是执行恢复凭据，不是任务主状态的第二份数据库镜像。

```mermaid
sequenceDiagram
    participant G as 图中的 execute_tool
    participant B as 业务 MySQL 凭据
    participant T as ToolNode / 远程工具
    participant C as LangGraph Checkpoint
    G->>B: 查询 execution_key 最新凭据
    alt 已有 finished
        B-->>G: 保存的结果
        G->>G: 重新校验并复用
    else 只有 started
        G->>G: outcome_unknown，停止自动重放
    else 无凭据或已明确可重试
        G->>B: started
        G->>T: 校验后执行
        T-->>G: 结果或受控服务错误
        G->>B: finished + result
        G->>G: 结果契约校验、更新任务
    end
    G->>C: 返回任务更新，图持久化
```

凭据查询 [tool_receipt](../backend/app/service/cases.py#L155)按同 execution_key 的最新事件读取。执行键由案件、任务来源 Turn、task_id、能力名、能力版本常量、校验后参数和任务指纹共同哈希，不能只凭“同工具、同工资”在不同争议任务间共享结果。

started 在进入实际工具执行的信号量之前就保存，因此它只表示已接纳执行，不能证明远程已经收到请求。只有 started 时选择保守阻止重放，可能牺牲自动恢复可用性，也不能据此声称实现严格 exactly-once。远端没有配合幂等协议，跨系统原子执行无法由本地 Checkpoint 单独保证。

还有一个实现顺序细节：finished 凭据在执行节点返回前、也在外层工具响应 Schema 校验前保存。finished 表示取得并保存了结果，不等同于该结果已通过最终业务校验；复用时仍会重新校验。

超时还存在另一种不确定性：MCP 超时会形成服务错误结果并记录 finished，随后可能按错误码重试；本地知道“未取得结果”，并不能证明远端没有执行。因此，started 未完成窗口的保护不能推广为所有网络失联情况下的远程执行去重保证。当前能力是查条和试算，不应把这套机制直接宣称为支持任意写操作的强幂等执行器。

### 8.3 三层幂等分别约束什么

| 层次 | 实现 | 保证范围 |
| --- | --- | --- |
| 用户提交 | request_id 唯一约束 + 原始请求指纹 + Upsert | 同一请求不会由重复提交者再次启动整轮图 |
| 显式恢复 | 同一 Turn 的私有 `_recovery` 请求标识 + 案件锁 | 相同恢复请求重复到达时读取已有状态，不重复重新开放执行 |
| 工具执行 | execution_key + 任务成功缓存 + finished 凭据 | 已完成任务可复用，填补工具结果到 Checkpoint 的窗口 |

第一层由数据库唯一约束仲裁，第二、三层还依赖当前单进程案件锁和固定图运行方式；工具凭据没有一个跨进程抢占执行的唯一租约机制。

### 8.4 原生中断恢复与技术恢复的细节

必要事实恢复由 [Analyzer.run_turn](../backend/app/service/workflow.py#L223)构造 Command(resume=...)。如果某次失败回答已经消费旧 interrupt，而最新草稿超出了已接收的暂停点，程序从已接收 Checkpoint 以 `as_node="understand"` 建立新的纯等待 task，再提交新的 resume 值；这样不会误用 LangGraph 已缓存的旧回答。

技术恢复由 [CaseService.resume_turn](../backend/app/service/cases.py#L372)负责：

1. 在案件锁内重新读 Turn；不是 failed/blocked 时直接返回现状。
2. 检查最新图状态仍属于该 Turn；已有更新 Turn 时拒绝恢复旧轮次，避免分叉覆盖当前案件。
3. 通过 [reopen_turn](../backend/app/service/cases.py#L168)消费恢复请求标识并记新的 start 事件。
4. blocked 路径重置可恢复失败任务及受阻任务，保留 succeeded/skipped；outcome_unknown 失败不会被重开；必要时记录 retryable。
5. blocked 路径用 `as_node="prepare_execution"` 更新状态后从 retrieve 继续；不是再次调用整个规划模型。
6. 对尚有原生下一步的失败图调用 ainvoke(None)，由 LangGraph 继续未完成工作；若图已完成但发布失败，仅重新发布。

原生等待用户回答的 waiting_input 不由技术恢复接口填入回答。启动时的 [recover_incomplete_turns](../backend/app/service/cases.py#L205)也只把遗留 pending/running 请求标成 failed/interrupted，不自动重放图或远程工具。原生暂停及受阻响应在业务库已是完成接收状态，不会被启动清理误判。

### 8.5 工作事实与已发布意见如何同时保留

[CaseRepository.view](../backend/app/service/cases.py#L214)分别找出已发布指针和最近已接收的等待/受阻 Checkpoint。[CaseService._case_state](../backend/app/service/cases.py#L337)用后者作为当前工作事实和计划，但保留前者的 result。

失败草稿里的事实不会自动覆盖已接收基线；已提取到的纠正历史仍合并保存用于追溯。失败用户消息保留，带新 Turn 标识的助手消息只在该轮被接收后纳入可见历史。

所以案件详情中“当前工作事实”和“上一份成功分析”可能属于不同阶段，这是有意保留历史而非宣布旧分析适用于新事实。产品只是在必要追问或受阻时展示旧意见供查看，新的最终意见仍须重新完成门禁。

### 8.6 结果发布不是一次跨库原子事务

完整发布链路为：

```text
逐任务完成 → synthesize → record → 图 Checkpoint 完成
  → 读取真实 snapshot / checkpoint_id
  → 对中断、受阻或最终结果分别做响应 Schema 校验
  → 业务事务保存 Turn 响应、终态事件
  → 仅最终成功时推进 case_commits
```

必要任务完成至少有两道程序门禁：调度器仅在 required 任务全部 succeeded/skipped 时进入综合；综合节点入口再次拒绝未完成任务。案件服务还拒绝仍有下一步或未处理问题的普通完成状态。

数据库物理 status 仍只有 pending/running/succeeded/failed。waiting_input 和 blocked 响应保存后，物理状态是 succeeded，含义是“这一请求已可靠接收并保存响应”；[CaseRepository._turn](../backend/app/service/cases.py#L89)根据响应 JSON 映射为公开状态。不能直接查询物理 succeeded 数量当作最终分析成功数量。

只有最终成功才更新 case_commits。Checkpoint、业务库和远程服务之间没有分布式事务；已完成图但发布失败时可以重试发布，旧结果指针维持不变。

## 9. SSE、JSON 预览及前端恢复实现

### 9.1 API 交互表

路由集中在 [routes.py](../backend/app/api/routes.py#L25)，响应契约在 [schema/case.py](../backend/app/schema/case.py#L185)。

| API | 当前调用链和用途 |
| --- | --- |
| POST /api/case-turns/stream | start_turn 后观察 stream_events；前端默认提交路径 |
| POST /api/case-turns | 同一案件服务的同步提交；pending/running 重复请求可返回 202 |
| POST /api/analyze | 兼容旧 case 请求字段，但委托同一案件服务；成功保留旧分析字段并附带身份 |
| GET /api/turns/{turn_id} | 查询状态及保存的响应，前端断流后的主要观察方式 |
| POST /api/turns/{turn_id}/resume | 技术恢复，不新增用户消息；request_id 标识本次恢复请求 |
| GET /api/cases、GET /api/cases/{case_id} | 历史与工作状态；详情包含 tasks、issue_evidence、execution_outcome、execution_turn_id 等 |
| GET /api/law-provisions/{provision_id} | 受地域约束的完整有效条文 |

没有维护第二套不带 Checkpoint 的分析图：[Analyzer.run](../backend/app/service/workflow.py#L287)也要求案件服务并委托其执行。

### 9.2 进度与正文使用两条不同通道

[CaseService._execute_turn](../backend/app/service/cases.py#L484)给图安装节点回调；[_TurnProgress](../backend/app/service/workflow.py#L160)识别真实图节点的开始/结束，写入持久事件。节点名及显示名由 [NODE_LABELS](../backend/app/service/turn_events.py#L58)维护。

最终综合的正文预览经 ContextVar 绑定的回调送入服务内存。使用 [Analyzer._stream_analysis](../backend/app/service/workflow.py#L326)直接读取 JSON-mode 模型流，[AnalysisJSONPreview.feed](../backend/app/service/turn_events.py#L26)借助 pydantic-core 部分 JSON 解析，只增量公开根 analysis 字段，并拒绝回退、覆盖、类型变化及重复 analysis 字段。完整 JSON 结束后仍须通过最终 Schema 校验。

SSE 的 text_delta 不是完整 JSON，也不是已提交结果，不逐字写业务事件或 Checkpoint。节点/终态事件持久化，预览文本只在服务内存中。断线后的完整正文恢复依赖保存的最终响应，不保证逐字预览的持久重放。

[stream_events](../backend/app/service/cases.py#L455)跳过以 `_` 开头的私有事件，同时推进内部游标；工具凭据和恢复请求不会作为公共 SSE 帧发送。[CaseRepository.events](../backend/app/service/cases.py#L139)还会把回放起点收敛到最近 recovery start，防止恢复后先读到旧 done 就误判结束。

### 9.3 前端如何观察和展示

| 前端函数/数据 | 当前实际行为 |
| --- | --- |
| [Job](../frontend/src/App.vue#L7) | 记录请求/案件/Turn 身份、阶段、状态、预览、节点运行记录和恢复请求 ID |
| [connectStream](../frontend/src/App.vue#L155) | 先保存 X-Turn-ID；按事件 ID 记录重复运行的节点；处理 result/clarification/blocked |
| [pollTurn](../frontend/src/App.vue#L127) | 断线或已有 Turn ID 时轮询；等待/受阻为正常终态，不会一直显示处理中 |
| [applyResult](../frontend/src/App.vue#L113) | 收敛 Job 状态、清预览、合并当前案件、重新读取案件详情 |
| [mergeCaseTurn](../frontend/src/turns.ts#L109) | 按消息 ID 幂等合并；等待/受阻保留旧 result；更新事实、问题、任务及执行身份 |
| [resumeJob](../frontend/src/App.vue#L230) | 先生成并保存 recoveryRequestId；网络失败时保留，避免未知结果时换 ID 重开执行 |
| [rememberJobs](../frontend/src/App.vue#L80) | 本地保存 pending/running/blocked/failed Job 的观察身份，不把浏览器当作任务权威存储 |
| [restoreBlockedJob](../frontend/src/App.vue#L283) | 重新打开案件且发现受阻 Turn 时查询状态，重建恢复入口 |
| [chooseSuggestion](../frontend/src/App.vue#L336) | 只提示补充和聚焦输入框；不自动发送、不原生中断 |

前端 [readSSE](../frontend/src/sse.ts#L4)按 UTF-8 字节增量解码，正确处理 CRLF、多行 data 和跨读取边界；截断事件不会当成完整响应发布。

当前页面的[进度区域](../frontend/src/App.vue#L494)实际渲染最后阶段、受阻原因、错误及恢复按钮。虽然 Job 保存 nodes 数组，模板没有逐项渲染该数组，也没有任务 DAG 图、每任务执行状态表或按 issue_id 的独立证据面板。不要把“后端已保存任务图”写成“前端已提供完整任务图可视化”。

技术恢复请求目前走普通 JSON 响应，恢复路径没有像首次流式执行那样重新安装完整进度/正文预览回调。因此它支持恢复和轮询状态，但不能据此承诺恢复过程也有完整逐字流式体验。失败 Job 若仅来自浏览器本地记录可重新观察；跨设备重新打开时，自动重建入口专门覆盖的是已有 blocked 详情，不能泛化为任意失败草稿的完整恢复台。

## 10. 与升级前源码的对比

下表“升级前”指核查时 HEAD 的已提交源码；其中包括早先的知识库/MySQL 升级，不是最初的空项目。统一入口和多轮规划来自当前工作区的先行部分，不能把本表所有变化都归功于第二部分单独实施。

| 维度 | HEAD 已提交实现 | 当前工作区实现 | 保留与真正改变的部分 |
| --- | --- | --- | --- |
| 图组织 | 七节点；同一结构分别 compile 成普通 graph 与 checkpointed conversation_graph | 唯一 checkpointed 图，15 个注册节点，Command / Send 控制调度 | 保留 LangGraph；取消独立一次性执行核心，新增调度、分派、汇聚、等待、受阻、综合节点 |
| 请求入口 | 旧 analyze 直接调用不保存案件的 Analyzer.run；案件接口另走 CaseService | analyze、case-turns、SSE 及 Python 兼容调用统一进入案件服务 | 路由兼容保留，底层执行权统一 |
| 理解与规划 | 事实/目标/单检索串；没有 IssuePlan 执行管理 | 一次结构化理解同时产出事实、争议点、Query、依赖、工具需求及必要问题 | 保留事实归一和计算快照，增加规划 Schema 及程序 ID |
| 必要追问 | 主要通过最终 missing_information / suggestions 提示 | 原生 interrupt/resume 与最终可选 suggestions 同时存在 | suggestions 没有被 interrupt 替代 |
| 检索 | 全案一个综合 search_query，显式父级 limit=6 | 按点 1—2 Query 并行；多 Query 先候选后统一恢复；同点双 Query 排名融合 | 保留 Dense/BM25/PyMilvus RRF/Rerank/地域/父文档；改变组织粒度 |
| 工具调用 | 一次 Choose Tools 可产生一个工具批次，收集后直接最终分析 | 规划/分析产生工具任务；每任务受限选择、独立执行、结果投影后再次 Analyze | 保留注册工具、ToolNode、MCP 与参数 Schema；改变时机及闭环 |
| 任务管理 | 没有独立任务映射、状态、输入指纹和执行依赖 | 固定任务类型、七状态、拓扑校验、任务历史、选择性失效和复用 | 新增执行层，没有引入通用 DAG 框架 |
| 状态持久化 | 已有 SQLite Checkpoint、业务 Turn 账本及提交指针 | 同样组件保存更多 State，既有事件表新增私有工具/恢复凭据 | 不新增任务表，不迁移成 MySQL Saver |
| 失败恢复 | 启动标记 interrupted；没有本阶段的同 Turn 技术恢复及工具凭据闭合窗口 | 显式恢复最新失败/受阻 Turn；复用成功任务和 finished 凭据，未知调用停止重放 | 不是服务启动后自动恢复全部任务 |
| 输出发布 | 图结果校验后业务事务发布 | 保留事务边界，新增 required 任务完成门禁与等待/受阻响应 | 保留 provision_id、完整条文、最终 JSON 和预览组件 |
| 前端 | 已有多案件历史、SSE 与轮询 | 增加必要问题标识、blocked、恢复请求身份和重新打开受阻案件入口 | 没有新增任务 DAG 可视化页面 |

为什么选择这种演进：项目已具备成熟的异步检索、原生图持久化和业务账本，最缺的是“某个结果属于什么争议和任务、是否依赖前置结论、事实改变后是否仍有效”。把这层补在现有 State 和执行节点上，可以保持检索基础设施和响应契约稳定，也避免再维护一套并行的任务数据库。

## 11. 工程验证：测试源码、真实记录与证据边界

### 11.1 本次报告没有重新执行测试

本次任务只允许新增报告。现有真实集成 fixture 会清空隔离业务测试库，检索可能写向量缓存，前端构建也会产出文件，因此本次没有启动 pytest、npm test、build 或应用服务。

下面的通过数字来自**本会话上一实施阶段实际终端执行记录**，不是本次新跑出来的结果，也不是把“测试函数存在”当作“测试通过”。仓库可直接重新阅读的评测证据是两个 JSON；上一轮全量终端记录没有在本阶段保存为带源码哈希的独立 JUnit 报告，不能据此声称未来任意工作区快照都已通过相同验收。

### 11.2 执行记录汇总

| 验证批次 | 实际历史结果 | 覆盖和解释 |
| --- | --- | --- |
| 后端全量，启用真实模型及 44 问标志 | 280 passed，179.49 秒，无跳过 | 包括原有回归及本阶段新增测试；不是 280 个真实法律意见质量样本 |
| 将真实检索 fixture 的业务账本切换为真实 MySQL 后，定向运行整个真实检索模块 | 5 passed，63.61 秒 | 单/多 Query、44 问检索、两个真实模型样例；使用当前隔离业务库 |
| 最后父缓存收敛修正后的执行测试 | 15 passed，6.74 秒 | 包含当前缓存剔除断言、调度与故障恢复等 |
| 同一修正后的真实检索定向测试 | 2 passed，3 deselected，5.92 秒 | 仅复验单/多 Query 检索；未选中的三个用例不能算作本批执行 |
| 前端 Node 测试 | 8 passed | SSE 字节边界和案件响应合并逻辑；不是浏览器 E2E |
| 前端类型检查和生产构建 | vue-tsc 与 Vite build 成功 | 证明类型及构建链路，不证明所有真实 UI 操作已验收 |

最后两项缓存收敛定向复验发生在上一轮全量之后；应保留这个顺序，不把全量数字表述成所有末次编辑都重新完整运行过一次。

测试类别应按实际使用的组件判断，而不只看 pytest marker 或文件名：

| 类别 | 本项目对应内容 | 能证明什么 |
| --- | --- | --- |
| 规则单元测试 | Pydantic 非法计划参数化校验、依赖环等纯函数检查 | 结构/规则约束，无外部服务质量结论 |
| 离线编排集成 | 执行管理和中断用例中的真实 LangGraph、SQLite Saver、SQLAlchemy，与模型/检索/MCP 替身 | 调度顺序、状态、持久化和可重复故障恢复 |
| 数据库集成 | 真实 MySQL 请求、提交、私有凭据及重启测试 | 原生 SQL 方言、事务与跨连接持久性；模型和工具仍可用替身 |
| 真实检索效果 | Milvus、法律 MySQL、缓存向量、在线 Rerank，加确定性计划 | 实际召回、地域、父正文完整性、融合与预算，不评价规划模型 |
| 真实模型/服务样例 | 两个未替换聊天模型及 MCP 的端到端案例 | 这些具体样例的链路可运行，不是通用法律准确率 |
| 前端逻辑单元测试 | Node 直接调用 SSE 解析、响应合并 | 协议及纯逻辑，未挂载真实页面 |
| 静态与构建验证 | vue-tsc、Vite | 类型和打包链路，非用户操作验收 |

### 11.3 十五个执行管理用例实际验证什么

[执行测试模块](../tests/test_agent_execution.py)使用真实 LangGraph 与隔离 Checkpoint/业务存储，但模型、检索和远程计算大多是确定性替身，适合验证状态与故障语义。

| 场景与测试入口 | 核查到的关键断言 |
| --- | --- |
| [单点及预算](../tests/test_agent_execution.py#L69) | 一次 Query、不选择多余工具、必要任务完成、正文预算及 Top K；当前候选外父缓存剔除 |
| [并行查询及共享证据](../tests/test_agent_execution.py#L82) | 实际并发进入检索替身、并发峰值受限、父正文去重、每点 Query 关联不丢失 |
| [法律依赖先于计算](../tests/test_agent_execution.py#L110) | 前置争议先分析，后点接收前置结果；计算后再分析并保存任务元数据 |
| [动态计算进入选择层](../tests/test_agent_execution.py#L126) | 新发现计算不绕过 Choose Tools；不同争议任务参数相同也使用不同执行身份 |
| [单工具失败与独立成功](../tests/test_agent_execution.py#L138) | 查条失败阻塞后继，独立计算成功保留；恢复不重做成功计算，重复恢复幂等 |
| [凭据落盘后工作节点异常](../tests/test_agent_execution.py#L166) | 图尚未保存工作结果时发生故障；恢复复用 finished 凭据，远程替身只调用一次 |
| [事实纠正选择性失效](../tests/test_agent_execution.py#L191) | 工资事实更正只重做相关点；其他点复用，纠正旧值仍保留 |
| [循环预算](../tests/test_agent_execution.py#L207) | 超限返回 blocked，不提前发布最终 result |
| [法律前提未满足](../tests/test_agent_execution.py#L217) | conditional 不直接计算；先 interrupt，明确假设回答后恢复 |
| [有限重试与恰好用完预算](../tests/test_agent_execution.py#L231) | 受控错误后有限重试，成功后仍可综合，不被已用工具预算错误拦截 |
| [未知凭据不重放](../tests/test_agent_execution.py#L251) | started 无结果时阻止调用；显式恢复和后续尝试仍不能盲目重放 |
| [含 skipped 的依赖环](../tests/test_agent_execution.py#L271) | skipped 也不能隐藏环 |
| [查条后复核再计算](../tests/test_agent_execution.py#L278) | 工具选择顺序、两次 assessment 和最后 analysis；证明控制顺序，不是法条充分性评审 |
| [动态计算参数变更与复用](../tests/test_agent_execution.py#L298) | 改工资后相关计算重做，Query 可复用，未变参数后续不重复调用 |
| [合法跳过在后续保持](../tests/test_agent_execution.py#L315) | 同输入下 skipped 不被错误重新放行为计算 |

### 11.4 原有机制和真实 MySQL 的验证范围

- [规划与中断测试](../tests/test_issue_planning.py#L59)覆盖连续必要追问、充分事实不问、ID 延续、非法依赖/事实引用、纠正历史、重复请求、过期问题冲突、暂停重启及兼容 analyze/SSE。
- [真实业务库暂停恢复测试](../tests/test_phase3.py#L62)验证 MySQL 请求状态、SQLite 原生暂停重启及同案可选后续问题。
- [真实业务库凭据恢复测试](../tests/test_phase3.py#L95)在真实 MySQL 保存 finished 后注入异常，关闭并重新打开 Checkpoint，恢复后不重复调用远程替身。
- [原有 Turn 测试](../tests/test_turns.py)覆盖并发去重、失败发布保留旧结果、事务及旧 Checkpoint 接入；[流式测试](../tests/test_stream.py)与 [JSON 预览测试](../tests/test_analysis_preview.py)继续约束 SSE 和预览。
- [工具及补偿测试](../tests/test_tools.py)、[补偿边界测试](../tests/test_severance.py)覆盖注册调用、参数限制、金额来源及历史远程结果保护。
- [前端响应合并测试](../frontend/tests/turns.test.mjs)覆盖等待、受阻、历史结果保留、重复回放和恢复完成后的 suggestions；[SSE 测试](../frontend/tests/sse.test.mjs)覆盖增量字节解析。

这里的“真实 MySQL 恢复”不意味着故障用例里的远程计算也是真实 MCP。故障注入需要确定性替身；真实远程调用成功链路由下面的模型样例单独验证。

### 11.5 44 问真实检索评测

证据：[agent_part2_retrieval.json](../evaluation/agent_part2_retrieval.json)，生成于 `2026-12-07T18:39:04+00:00`，即本地 12 月 8 日。

| 项目 | 已保存结果 |
| --- | --- |
| 集合 | labor_law_v4_1024 |
| Embedding / Rerank | text-embedding-v3 / qwen3-rerank |
| 查询数及组织 | 44 问，按相同地域分组，每案最多三个争议点 |
| Top K / 正文预算 | 6 / 12000 字符 |
| candidate_recall_at_6 | 1.0，即各问金标条文进入候选 44/44 |
| context_recall | 1.0，即预算分配后关联上下文仍保留金标 44/44 |
| 数据及地域 | 检查完整父正文与本地审核语料相同、地域正确、在线重排无 fallback |

[真实检索评测函数](../tests/test_agent_real_retrieval.py#L82)使用确定性 ExecutionModel 指定计划，检索走真实缓存 Query 向量、Milvus、法律 MySQL 和在线 Rerank。真实缓存是复用已生成向量，不是伪造检索排名；这组结果不评价自动争议点识别、模型生成 Query 的质量或最终法律意见质量。

每问金标是一项 expected_provision_id，44/44 不等于每个案件所需全部法条均已召回。当前测试函数计算并保存召回率，但没有 assert 一个最低召回阈值；未来即使测试断言仍通过，也必须检查输出指标，不能自动等同于仍然达到 1.0。

### 11.6 两个真实模型与 MCP 样例

证据：[agent_part2_live.json](../evaluation/agent_part2_live.json)，生成于 `2026-12-07T18:39:48+00:00`。实际模型为 qwen3.8-flash，业务库为 labor_business_test；不是示例配置默认模型名称。

| 样例 | 已保存实际结果 |
| --- | --- |
| 欠薪与未签书面合同的一般规则咨询 | succeeded；识别 unpaid_wages、written_contract 两点；18.02 秒；7 个最终引用；没有必要追问和计算调用 |
| 明确选择 N 的固定标准假设试算 | succeeded；termination；22.72 秒；MCP 结果 ok；2 个最终引用 |

样例源和断言见 [test_live_model_and_mcp_complete_case](../tests/test_agent_real_retrieval.py#L127)。该路径没有替换真实模型和远程计算，也没有使用假检索结果；使用真实业务/法律 MySQL、Milvus 及在线模型链路。与金标回归不同，这两个样例没有装入 Query 缓存替身，走知识库现有 Embedding 路径。

记录中一般规则样例的两个最终 analysis 任务 attempts=0，而两个 assessment 均为 1，正好体现无工具快速完成路径；试算样例则有 assessment、计算、analysis 各一次的闭环。

这些断言主要检查流程成功、争议类型和工具成功状态，不含法律专家评分、结论对照、引用支持度逐句审查或大量纠错/对抗样例。因此只能称为两个真实服务端到端样例，不能称为完整法律质量验收。历史初轮模型测试曾发现不必要追问和第二 Query 理由遗漏，相关门禁/Prompt及结构化纠正已调整；保存的两个 JSON 反映最新记录，不是所有试验均一次通过的证明。

## 12. 当前限制、边界及尚未验证事项

以下不是本次新增改动建议的执行清单；本次仅记录源码事实，不修改实现。

| 范围 | 当前已实现 | 限制或尚未验证 |
| --- | --- | --- |
| 单进程可靠性 | 案件锁、数据库请求唯一约束、Checkpoint、工具凭据 | 无跨进程案件锁、任务租约或 worker 选主；不能用多个应用进程同时执行同一案件来推导相同保证 |
| 外部执行幂等 | finished 复用，started 未知停止重放 | 无远端 exactly-once 协议；当前没有专门的人工对账/确认凭据 API，恢复按钮不能自行消除 outcome_unknown |
| 法律依赖 | 等待前置最终任务，校验模型责任标签，必要时追问 | 法律依赖是否识别正确仍依赖模型；合法性不由程序规则引擎独立裁定 |
| 事实可信度 | 用户陈述结构化、纠正历史、计算快照 | 不等于证据审查；没有案件材料证据核验系统，也没有通用事实条件谓词求值器 |
| 选择性失效 | 依赖声明、目标、Query、参数、地域、配置指纹 | basis_facts 可能遗漏，标题/目标匹配是启发式；Prompt 全文及实际结论内容没有完整自动版本化 |
| 工具能力 | 两个固定能力，严格参数与授权边界 | 没有欠薪、加班、二倍工资等任意金额计算器；不会自主创建新工具或任意计算 DAG |
| 计算方案 | 用户明确选择的四种方案及专业门禁 | 不会在没有确认输入时自动从判决结论推导任意金额参数；复杂工龄、余天等受既有工具边界限制 |
| 查条成功 | 区分 ok/not_found/ambiguous，保留原文与来源 | not_found/ambiguous 也满足执行完成状态；后续不得因此臆造法律依据，当前没有统一的“每个肯定法律结论必须有引用”的硬验证器 |
| 计算前提标签 | 程序检查 established、explicit_scenario 等 | 标签由模型生成；前置结果一律要求 established 的规则较粗，对 not_assessed 等非责任型前置结论可能保守阻塞 |
| 并发策略 | Send fan-out、共享 Semaphore、原生异步 I/O | 不是所有模型调用统一受同一个许可控制；全案检索及分析批次存在汇聚边界，必要追问暂停全案 |
| 上下文预算 | 当前检索正文去重并限 12000 字符；每点分析文本有长度限制 | 不是全 Prompt Token 预算；事实、计划、Schema、前置分析、工具完整结果及配对 ToolMessage 仍会增加输入，且部分内容重复 |
| 长期状态 | 父缓存收敛到当前候选，审计历史保留 | 对话及 task_history 没有长期 TTL/压缩/归档策略，Checkpoint 文件增长仍需运维考虑 |
| 失败状态 | 查询/工具失败可记录并阻塞下游，原生失败图可恢复 | 结构化分析、选择、父恢复和综合异常可直接使 Turn failed，任务可能仍 running；不是每个异常都会统一映射为任务 failed |
| 自动恢复 | 显式恢复，原生中断回答，成功结果复用 | 启动仅标失败，不自动继续；显式恢复重新开启局部预算，不是无限后台自愈 |
| 旧案兼容 | 旧完成 Checkpoint 接入、旧响应和历史来源保留 | 没有覆盖所有旧拓扑正在执行的任意中间 Checkpoint 到新拓扑的迁移；不能把完成结果兼容等同于任意在途任务热迁移 |
| 前端体验 | 阶段状态、原因、恢复按钮、重新打开 blocked 案件 | 没有 DAG 可视化；技术恢复没有完整正文流回调；本阶段没有浏览器 E2E 验收 |
| 法律质量 | 两个真实模型样例及真实检索评测 | 未进行大样本真实模型、专家逐条评审、复杂事实冲突或提示注入专项质量评测 |

还有两处理解源码时值得特别留意：

1. [guard_remote_explanation](../backend/app/service/workflow.py#L137)沿用严格金额保护：远程计算成功后，定性说明若含数字、中文数词或指定金额单位，可能被替换为通用说明；issues/suggestions/missing_information 也会被过滤。这保护金额来源，但不能保证所有逐点法律解释都会原样保留到最终界面。
2. 全案最终契约仍然是扁平 JSON 和 analysis 文本。内部已经按点存储结果和证据，最终按点行文主要由 Prompt 约束，不是一个强类型的对外 issue_analyses 数组。兼容性由此较好，但程序不能仅凭响应 Schema 证明最终文字已逐点完整覆盖。

## 13. 推荐源码学习路线与面试讲解方式

### 13.1 按一次正常调用的顺序阅读

建议先选“一个独立法律问题”，再选“解除性质 → 补偿试算”的依赖案例，不要一开始同时展开全部模块。

| 顺序 | 阅读入口 | 先回答的问题 | 重点概念 |
| --- | --- | --- | --- |
| 1 | [前端 submit](../frontend/src/App.vue#L342) → [connectStream](../frontend/src/App.vue#L155) | 浏览器如何生成并保留请求身份？为什么分原始案件 ID 与响应案件 ID？ | 请求幂等、SSE 观察者 |
| 2 | [stream_case_turn](../backend/app/api/routes.py#L64) → [start_turn](../backend/app/service/cases.py#L434) → [reserve_turn](../backend/app/service/cases.py#L113) | 什么请求才获得真正执行权？ | 数据库唯一约束、Upsert、后台 Task 与 shield |
| 3 | [_execute_turn](../backend/app/service/cases.py#L484) → [_case_state](../backend/app/service/cases.py#L337) | 为什么不能直接拿最新图草稿当下一轮基线？ | 案件锁、已发布指针、已接收暂停态 |
| 4 | [ConversationState](../backend/app/service/workflow.py#L36) → [图注册](../backend/app/service/workflow.py#L184) → [run_turn](../backend/app/service/workflow.py#L223) | 哪些值可合并，哪些要显式覆盖？ | TypedDict、reducer、Overwrite、Checkpoint |
| 5 | [_understand_turn](../backend/app/service/workflow.py#L351) → [TurnUnderstanding](../backend/app/model/workflow.py#L64) → [_understand](../backend/app/service/workflow.py#L416) | 事实和法律计划如何从模型输出落成可信结构？ | Pydantic、Prompt 与程序校验分工 |
| 6 | [build_issue_plans](../backend/app/service/planning.py#L12) → [plan_tasks](../backend/app/service/execution.py#L48) | 争议点和任务为什么是两层？ID 如何稳定、依赖如何变成任务边？ | 稳定身份、UUID5、拓扑依赖 |
| 7 | [fingerprint](../backend/app/service/execution.py#L20) → [refresh_tasks](../backend/app/service/execution.py#L28) | 什么变更使任务失效？就绪是否等于事实成立？ | 输入快照、缓存失效、状态机 |
| 8 | [_retrieve](../backend/app/service/agent_execution.py#L48) → [_retrieve_query](../backend/app/service/agent_execution.py#L58) → [_achildren](../backend/app/service/knowledge.py#L252) | 并行从哪里发生？每条 Query 如何应用同一地域？ | Send、Semaphore、异步 Milvus、两种召回 |
| 9 | [_merge_retrieval](../backend/app/service/agent_execution.py#L80) → [recover_parents](../backend/app/service/legal_storage.py#L172) → [select_evidence](../backend/app/service/execution.py#L128) | 完整条文为什么只恢复一次却能服务多个争议？ | 父子检索、IN 批量、RRF、关联与预算 |
| 10 | [_analyze](../backend/app/service/agent_execution.py#L97) → [_analyze_issue](../backend/app/service/agent_execution.py#L154) | 程序调度器与模型推理节点怎样合作？ | ready frontier、受控法律任务、快速完成路径 |
| 11 | [_choose_tools](../backend/app/service/agent_execution.py#L236) → [注册工具](../backend/app/service/tools.py#L50) → [_execute_tool](../backend/app/service/agent_execution.py#L272) | 谁决定能力，谁决定参数，谁真正执行？ | 受限绑定、InjectedState、Pydantic、MCP |
| 12 | [_collect_tools](../backend/app/service/agent_execution.py#L304) → [_tool_projection](../backend/app/service/agent_execution.py#L322) → 调度器 | 为什么第二次 Analyze 不会丢掉第一次成功结果？ | 结果权威来源、消息配对、重试与循环 |
| 13 | [_synthesize](../backend/app/service/workflow.py#L477) → [_stream_analysis](../backend/app/service/workflow.py#L326) → [_record](../backend/app/service/workflow.py#L586) | 什么时候才可以生成最终意见？预览为什么不等于发布？ | 发布门禁、流式 JSON、增量解析 |
| 14 | [_publish_state](../backend/app/service/cases.py#L534) → [commit_turn](../backend/app/service/cases.py#L234) → [applyResult](../frontend/src/App.vue#L113) | 图成功后还可能在哪里失败？历史结果怎样保留？ | 业务事务、Checkpoint 指针、前端幂等合并 |
| 15 | [_await_input](../backend/app/service/workflow.py#L294)、[resume_turn](../backend/app/service/cases.py#L372)、[工具凭据](../backend/app/service/cases.py#L155) | 用户回答与技术恢复各走哪条路？崩溃窗口如何闭合？ | interrupt、Command、ainvoke(None)、幂等边界 |

### 13.2 结合测试做第二轮阅读

第一轮理解正常路径后，再按这个顺序读故障：

1. [单争议点测试](../tests/test_agent_execution.py#L69)：手工画出“检索 → assessment → 最终任务快速成功 → 综合”的状态，不要误以为一定有两次逐点 LLM 调用。
2. [依赖分析测试](../tests/test_agent_execution.py#L110)：追踪经济补偿任务为什么即使先检索到了法条，也必须等前置结论。
3. [并行测试](../tests/test_agent_execution.py#L82)：看事件同步如何证明并发，而不是仅看函数有 async 关键字。
4. [纠正测试](../tests/test_agent_execution.py#L191)：分别写出修改前后的任务 ID 和 fingerprint，理解“ID 相同但结果失效”。
5. [失败与部分成功测试](../tests/test_agent_execution.py#L138)：看任务局部成功、全案不发布、恢复复用三件事如何同时成立。
6. [凭据崩溃测试](../tests/test_agent_execution.py#L166)及[真实业务库版本](../tests/test_phase3.py#L95)：明确故障注入发生在 finished 已提交、Checkpoint 未接收节点输出的窗口。
7. [原生多轮追问测试](../tests/test_issue_planning.py#L59)：区分图暂停、请求已接收、同案新 Turn 与最终可选建议。
8. [真实检索模块](../tests/test_agent_real_retrieval.py#L36)及评测 JSON：最后再核对服务效果，避免把测试替身的可控结果理解为真实检索质量。

### 13.3 面试中可围绕这些问题解释设计

**为什么既有图循环，又说任务是 DAG？** 图循环是执行控制流，负责多次调度、工具收集和恢复；任务 DAG 描述某一计划版本下谁必须等待谁。控制流可循环，不代表数据依赖可以成环。

**为什么有 Checkpoint 还需要业务提交指针？** Checkpoint 保存可恢复草稿，图完成不代表响应通过校验或业务事务成功。case_commits 决定用户看见哪份正式意见。

**为什么有 Checkpoint 还需要工具凭据？** 工具可能已返回但节点输出未落图检查点。finished 凭据复用填补窗口，started 未知时不盲重放；这仍不是跨服务严格 exactly-once。

**为什么事实变化后不直接清空全部结果？** 独立争议的输入可以不变。稳定任务 ID 加输入指纹允许选择性复用；但前提是相关事实和依赖声明可靠，不能把哈希算法当作语义正确性的证明。

**为什么不让 LLM 自己生成任意执行 DAG？** 法律争议识别需要语义推理，而执行身份、状态、依赖和副作用控制需要可校验的程序边界。当前通过固定任务类型与注册能力把模型输出限制在可执行契约内。

**为什么计算成功不代表应当支付？** 计算只回答给定参数与方案的数值问题。法律责任由前置争议分析和事实条件决定；假设试算还必须明确不代表现实责任成立。

**为什么单 Query 不再做一次融合？** 它已经完成 Dense/BM25 的原生 RRF 和子块重排；再做跨 Query 融合没有第二条排名可融合，只会增加处理。当前只在同点双 Query 时做第二层排名融合。

**这个实现是否省掉了所有额外模型成本？** 没有。相较原单次最终分析，当前增加逐点 assessment，必要时还有工具选择和计算后分析；无工具时有快速完成路径，输入可复用，但本阶段没有给出全量成本或延迟对照实验。

## 14. 源码核查索引与本次交付边界

核心核查范围：

- 模型：[执行模型](../backend/app/model/execution.py)、[理解及计划模型](../backend/app/model/workflow.py)、[计算模型](../backend/app/model/severance.py)、[业务记录](../backend/app/model/case.py)、[HTTP Schema](../backend/app/schema/case.py)。
- 执行：[规划协调](../backend/app/service/planning.py)、[固定任务与证据规则](../backend/app/service/execution.py)、[执行节点](../backend/app/service/agent_execution.py)、[图与模型流程](../backend/app/service/workflow.py)。
- 外部能力：[知识库](../backend/app/service/knowledge.py)、[法律父文档存储](../backend/app/service/legal_storage.py)、[重排](../backend/app/service/rerank.py)、[注册工具](../backend/app/service/tools.py)、[MCP 客户端](../backend/app/service/mcp_client.py)、[地域](../backend/app/service/regions.py)、[有界线程池](../backend/app/service/blocking.py)。
- 应用与发布：[案件服务及仓库](../backend/app/service/cases.py)、[API](../backend/app/api/routes.py)、[数据库会话](../backend/app/database.py)、[生命周期](../backend/app/dependencies.py)、[配置](../backend/app/config.py)、[SSE 预览及事件](../backend/app/service/turn_events.py)。
- 前端：[主页面](../frontend/src/App.vue)、[Turn 协议与合并](../frontend/src/turns.ts)、[SSE 解析](../frontend/src/sse.ts)、[前端测试脚本](../frontend/package.json)、[响应合并测试](../frontend/tests/turns.test.mjs)。
- 验证与文档：[执行测试](../tests/test_agent_execution.py)、[真实检索和模型测试](../tests/test_agent_real_retrieval.py)、[规划及中断测试](../tests/test_issue_planning.py)、[真实业务库测试](../tests/test_phase3.py)、[共享测试资源](../tests/conftest.py)、[检索评测](../evaluation/agent_part2_retrieval.json)、[模型评测](../evaluation/agent_part2_live.json)、[README](../README.md)、[系统架构](./SYSTEM_ARCHITECTURE.md)。

本报告没有把设计目标、历史文档或测试名称直接替换为实现结论；没有修改业务、测试、配置、数据库和知识库，也没有删除、清理或重构任何现有内容。源码行号针对本次核查快照，后续编辑会使其偏移。
