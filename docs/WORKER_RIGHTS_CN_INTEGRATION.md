# Worker Rights CN 计算接入

上游：[90le/worker-rights-cn](https://github.com/90le/worker-rights-cn)，固定 commit `1aca0e73818badd03ed2772312c6307fd49ef056`。本项目只保留其确定性计算器、被计算器导入的 source-health 纯函数模块及 Apache-2.0 [LICENSE](../backend/vendor/worker_rights_cn/LICENSE)、[NOTICE](../backend/vendor/worker_rights_cn/NOTICE)。文件来源、原始 SHA-256 和唯一导入修改见 [UPSTREAM.md](../backend/vendor/worker_rights_cn/UPSTREAM.md)。没有复制其案件、Agent、数据库、法源卡片或知识库。

## 为什么需要薄适配

核查的上游 MCP Server 是 stdio JSON-RPC，声明协议 `2025-11-25`；插件 launcher 使用 Node 查找 Python 并启动 Server。原生 `worker_rights.calculate_compensation` 工具是 `{input: {...}}` 包装，只有入职/结束日期、平均工资、地方社平工资、上月工资和解除类型等有限字段，没有 outputSchema。完整 Server 启动时会导入其案件管理、SQLite、法源资源和全部 domain tools。工资/考勤 CSV 解析和 `calculate_overtime` 在 Python 计算器里存在，但没有独立 MCP 工具。

因此没有引入完整 Server。计算专用 [worker_rights_server.py](../backend/app/service/worker_rights_server.py) 用本项目已有 MCP SDK 的 FastMCP 暴露小型 stdio Server；[mcp_client.py](../backend/app/service/mcp_client.py) 保留原先的异步 ClientSession、工具发现、JSON Schema 校验、超时和错误归一化，替换传输及参数契约。没有另造 Client 或 JSON-RPC 协议实现，没有增加依赖。

## 工具与复用函数

| Agent 能力 | MCP 工具 | 直接调用的上游函数 | 返回范围 |
| --- | --- | --- | --- |
| `calculate_severance_pay` | `worker_rights.calculate_compensation` | `calculate` → `service_period`、`cap_wage` | 明确 N/N+1/2N 方案金额及工龄/基数明细 |
| `calculate_unpaid_wages` | `worker_rights.unpaid_wages` | `calculate` | 用户确认的欠薪本金，不从月数猜总额，不另加赔偿 |
| `calculate_unsigned_contract_wages` | `worker_rights.unsigned_contract_wages` | `calculate` | 已确认计赔月数下的二倍工资差额，不重复计入正常工资 |
| `calculate_annual_leave` | `worker_rights.annual_leave` | `calculate` | 已确认天数、专用工资基数、补付倍数下的差额 |
| `calculate_overtime_pay` | `worker_rights.overtime_pay` | `parse_attendance_csv`、`calculate_overtime` | 标准工时逐日金额、合计和考勤摘要 |
| 显式 CSV 导入调用；不是自主规划的工具 | `worker_rights.parse_payroll_csv` | `parse_payroll_csv` | 记录、期间、缺失月份、合计、平均值、来源 SHA-256 |
| 显式 CSV 导入调用；不是自主规划的工具 | `worker_rights.parse_attendance_csv` | `parse_attendance_csv` | 原始记录、逐日工作/加班分钟、来源 SHA-256 |

上游 `calculate` 的综合输出包含多条假设请求路径。适配器只返回当前能力对应的金额，防止把其他附加项目并入 N 或把所有路径当成请求权成立。附加工资项目不使用工龄，调用综合函数时使用内部固定日期作为占位，并丢弃无关补偿路径；占位不进入案件事实、公开输入或金额主张。没有自行编写金额公式。

## 配置和启动

```powershell
# 手工检查服务；正常情况下由应用按调用自动启动，无需额外 Node、HTTP 端口或安装上游插件。
uv run python -m backend.app.service.worker_rights_server

# 默认 command 是运行本项目的 sys.executable。只在需要指定另一个已具备项目依赖的 Python 时设置。
# WORKER_RIGHTS_MCP_COMMAND=D:/work/labor_dispute_agent/.venv/Scripts/python.exe
# WORKER_RIGHTS_MCP_TIMEOUT=30
```

旧 `SHEBAO_MCP_URL`、`SHEBAO_MCP_TIMEOUT` 已不读取；部署环境中的旧变量可移除。唯一计算服务是本地 stdio Worker Rights CN 适配器，没有旧服务 fallback。每次调用使用独立子进程/Session，官方 SDK 负责进程清理；现有 `AGENT_CONCURRENCY` 限制同时执行的任务。冷启动有开销，当前没有增加长期连接池。

## 输入、校验与法律边界

[CalculationInputs](../backend/app/model/calculation.py) 是完整最新事实快照，Unknown/撤回为 null。补偿、二倍工资、年假和加班的工资基数分开记录；每个任务通过 `CAPABILITY_FIELDS` 只选取实际使用的字段。调度和 MCP Server 共用 [prepare_calculation](../backend/app/service/calculations.py)，直接调用 Server 也不能绕过必要参数校验。

- 补偿需实际确认起止日期、平均应得工资、方案、地方社平工资、最低工资及地区年度来源说明；N+1 另需上月工资，不使用上游的自动回退。没有税费计算，也不支持 N+2。
- 上游 `service_period` 只用已满整月折算，没有完整处理整月外天数。本适配器对起止日号不相同的输入停止自动计算，并明确需人工核定；这是一条保守能力边界，不是重新实现法律工龄算法。历史分段、特殊工龄、低于最低工资及长工龄高工资 2N 等情形也停止自动试算。
- 二倍工资计赔月数必须先经案件分析/明确假设确认，不直接用全部在职月数；大于 11 的输入拒绝，不能静默截断。
- 年假使用独立平均工资、未休应补天数及明确补付倍数，不把是否未休、责任成立、已付工资情况交给计算器决定。
- 加班只支持标准工时制；考勤的 day_type 和补休均是外部确认输入，不自动查询节假日，不证明单位安排了加班。跨午夜班次沿用上游按起始日期归集的行为，不是跨日自动拆分引擎。
- 工资 CSV 必须按 `month,gross_wage` 列顺序，升序、不重复、最多 12 条且位于 12 个月窗口；缺失月会报告。CSV 平均值与确认基数冲突时追问。不同工资口径即使数值相同，也不能自动视为相同法律基数。
- 考勤 CSV 列为 `work_date,started_at,ended_at,break_minutes,day_type,compensatory_leave_minutes`；时间格式 `YYYY-MM-DDTHH:MM`，升序、无重叠。日期类型只能是 `workday`、`rest_day`、`statutory_holiday`。上游检查休息及补休分钟、逐日类型冲突和数量上限。
- CSV 工具接收文本，不读取用户任意路径、不上传或保存来源文件；Agent 中的 CSV 文本还必须出现在用户案件历史中，禁止由模型编造表格。当前没有新增文件上传 UI，用户可在现有文本入口提交小型 CSV，仍受消息长度限制。

## 与原执行管理的关系

没有修改 LangGraph 节点拓扑。Understand 结构化输出识别五项注册能力及 `annual_leave` 争议类型；`requested_calculations` 保存本轮明确的计算意图，旧参数存在本身不构成新授权。既有 `IssuePlan` 和固定任务模板生成任务；Analyze 动态发现需求也必须经过该意图白名单和同一任务表、Choose Tools、ToolNode、Collect Tools、Analyze。争议类型与工具能力由 Pydantic/程序双重校验；模型输出的语义权限校验复用原结构化输出的最多一次纠正，仍不合法则拒绝。

保留七态调度、法律前置依赖、事实缺项 interrupt/resume、有限重试、预算和完成门槛。任务参数从验证后的快照注入，模型可见工具参数为空。不同任务的幂等键包含案件、来源 Turn、task_id、能力、固定版本和参数；成功任务结果及原输入版本保留，事实纠正按相关参数与事实重新指纹化。工具版本纳入配置身份；旧服务的失败/受阻轮次技术恢复会重入 Understand，不能复用旧工具参数或成功结果。

Checkpoint 保存任务；原业务库 `turn_events` 继续保存 started/finished 执行凭据，没有新表。技术恢复和重新打开案件的入口、SSE、`AnalysisJSONPreview`、suggestions 及自由输入后续 Turn 沿用原实现。

新结果以 `source=worker-rights-cn`、`data.amount/currency/inputs/details/upstream_revision` 返回。完整输入、CSV 明细和结果留在任务/结果里供核查；发给 Analyze 的工具消息、结果与参数去掉 CSV 原文和逐行明细，保留摘要、来源哈希、数量及金额，避免挤占上下文。法律父文档、Top K、地域过滤和正文预算不变。

上游旧 `LCL-2012#art47` 等锚点只在 `upstream_source_anchors` 中用于软件溯源。不会恢复成本项目父文档、不会转换 provision_id、不会加入 citation_ids 白名单。法律责任和依据仍来自 Agent 与 v4 检索。金额成功不会使责任自动成立。

## 清理与兼容

删除活动的 Shebao HTTP Client/URL/超时配置、旧 `SeveranceInputs` 和整月/免税额请求适配、旧工具描述及前端活动服务标识。保留只读 `SeveranceArguments`、`SeveranceData`、旧响应 source 分支和旧测试样本，这是为了展示历史记录，不能再调用旧服务。旧 Checkpoint 仅迁移同义工资/方案字段，不从 workMonths 伪造日期。前端分别显示旧服务历史卡和新 Worker Rights CN 卡。

## 验证

[test_worker_rights.py](../tests/test_worker_rights.py) 覆盖真实 stdio 工具发现、各金额能力、两类 CSV、实际五任务工具循环、成功复用与选择性失效、动态计算、缺参中断、失败恢复及旧版本恢复。[test_mcp_client.py](../tests/test_mcp_client.py) 是 SDK 边界故障注入；上游计算函数用于确定性业务结果，不以伪造 MCP 响应代替实际传输验证。原终止分析、SSE、案件历史、MySQL、检索和前端回归继续执行。

真实模型测试通过 `RUN_LIVE_AGENT_EVAL=1` 显式启用，结果属于合成样例链路验证，不等同于法律意见质量验收。具体本次执行数量和结果以交付说明及测试输出为准，不能把未执行的浏览器人工流程或所有法律边界宣称为已验证。

### 2026-12-08 实际执行记录

| 验证 | 实际结果 | 范围 |
| --- | --- | --- |
| 全量后端；启用 `RUN_LIVE_AGENT_EVAL=1`、`RUN_RETRIEVAL_GOLD=1` | 306 passed，289.81 秒 | 原流程、案件/Checkpoint/幂等/SSE、真实 MySQL/Milvus、MCP、四个真实模型样例、44 问检索 |
| 补充十二年高工资 2N 边界后复测 `test_worker_rights`、`test_mcp_client`、`test_severance`、`test_timeouts`、`test_workflow` | 93 passed，47.38 秒 | 最新计算校验、真实 stdio、输入/输出适配、必要追问、历史展示、超时及工作流；与全量测试有重叠，不累计为独立样例数 |
| `npm test` | 9 passed | SSE 解码、同案 Turn、追问/恢复、计算结果类型及历史卡识别 |
| `npm run build` | 通过 | vue-tsc 与 Vite 生产构建 |
| 上游文件完整性核对 | 通过 | 回退注明的两行导入适配后，计算器、source-health、LICENSE、NOTICE 的 SHA-256 均与固定 commit 原文件一致 |

四个真实模型样例使用 `qwen3.8-flash`、真实 Embedding/Rerank、业务/法律 MySQL、Milvus；计算调用真实本地 stdio Server。最新记录见 [模型链路结果](../evaluation/worker_rights_cn_live.json)：一般欠薪/未签合同规则咨询无计算；N 方案为 27000 元；欠薪/二倍工资差额/年假分别为 5000/27000/2400 元；考勤加班为 1950 元。实际耗时分别约 27.76、31.87、28.48、23.31 秒。

[44 问检索记录](../evaluation/worker_rights_cn_retrieval.json) 的候选 Recall@6、上下文命中率均为 1.0，逐项检查完整父文档和地域，实际在线 Rerank 未降级；该组的规划/生成使用确定性测试模型，不是 44 个真实 LLM 法律意见样例。

首次全量测试受到本机 Windows 系统代理影响，出现 Rerank 网络降级和本机 HTTP 502；以上复测在测试进程中使用 `NO_PROXY=*`，未改项目网络配置。真实模型试测还发现了空 arguments 兼容及跨争议工具请求问题，已通过空对象严格 Schema、按争议点投影的能力 Schema、程序白名单和有限纠正修正，并完成上述复测。

尚未执行浏览器人工验收或真实劳动争议结论质量评测；没有增加 CSV 文件上传页面。上游工龄、特殊工时、历史分段、税费和多期间工资基数等能力边界仍按本说明处理，不能把工程测试通过解释为全部法律计算场景已覆盖。
