# Milvus 迁移、评测与本机复现

日期：2026-12-05。执行根目录：`D:\work\labor_dispute_agent`。运行时已切换到 Docker Milvus Standalone；Chroma 包、初始化和 VECTOR_DIR 已移除，旧索引目录保留但不再读取。

## 1. 实测环境与配置

- Docker Desktop 4.95.0，Windows CLI 29.8.2，Linux/WSL 2 engine，Compose v5.6.0。
- Milvus `milvusdb/milvus:v2.6.24` / PyMilvus `2.6.17`，按官方2.6.24发行说明配对。etcd `v3.5.25`、MinIO `RELEASE.2024-12-18T13-15-44Z`；均固定镜像标签。
- 项目独立 Compose project `labor-dispute-milvus`，独立Docker命名卷（Linux文件系统），未接管本机其他项目的 `milvus-*` 容器及其绑定目录。仅19530/9091映射到127.0.0.1。
- 正式集合 `labor_law_v3_1024`，实际 `text-embedding-v3` 输出1024维。保留原 `BailianEmbeddings / DashScopeEmbedding`、10文本嵌入批大小。
- Dense：FLAT/COSINE；Sparse：chinese分析器 + 内置BM25函数 + SPARSE_INVERTED_INDEX/BM25。主键是原SHA256、AutoID关闭。
- 默认 `hybrid_rerank`；Dense/BM25各20候选、RRF k=60、最多40融合候选、最后取调用方limit。工作流仍取6块。
- 本机账户Rerank独立使用 `qwen3-rerank` / `https://maas.qianwenaiapi.com/compatible-api/v1/reranks`，超时10秒。按**当前千问AI平台**官方文档核对，不从Chat URL或阿里云其他地域地址推导。
- API工厂仍为Analyzer提供同一个KnowledgeBase实例；单次和多轮图共用同一个七节点定义。CLI、API、独立只读MCP共用Settings。MCP进程内缓存连接。

## 2. 固定语料与指标

[queries.json](queries.json)包含12个预先人工指定的直接相关法条标签，覆盖不能胜任、违纪、经济补偿、工资基数、违法解除、离职证明、仲裁时效、医疗期、年休假、孕期保护、试用期和裁员程序。六份原始DOCX/TXT共276块；每份文件的SHA256和块数保存在两个原始结果文件。PDF长条和特殊字符检查另用独立测试语料，不混入评测集合。

在移除Chroma依赖前读取可访问的旧索引，并确认其**全部块主键集合**等于原始法规重新解析后的主键集合。Milvus由同一原始文件重新入库；评测前再次核对主键集合、文件指纹及查询标签。没有用模型改写预期法条。

指标定义：先按`source_file::article_label`折叠多个块，再取Top5；Recall@5为命中预期法条数/预期法条数，MRR@5为首个相关法条排名的倒数（未命中为0），对12问取均值。当前每问标注一个主要相关条文，不表示其他法条都不相关。

| 路径 | Recall@5 | MRR@5 | 平均端到端检索耗时 | 中位耗时 | Rerank回退 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Chroma Dense，迁移前 | 1.0000 | 0.9375 | 200.81ms | 未记录 | 不适用 |
| Milvus Dense | 1.0000 | 0.9375 | 191.36ms | 184.12ms | 0 |
| Milvus Hybrid，RRF | 1.0000 | 0.9167 | 178.48ms | 151.81ms | 0 |
| Milvus Hybrid + Rerank | 1.0000 | 1.0000 | 582.43ms | 551.11ms | 0 |

原始数据：[Chroma基线](chroma_baseline.json)、[Milvus三组数据](milvus_results.json)。每问含完整Dense/BM25/RRF/Rerank候选、块主键、引用ID、分数、返回index、请求策略/实际策略与回退原因。Dense基线保留候选引用ID。模型重排后的trace分数仍标识原RRF分数；不是把RRF分数冒充模型评分。

耗时从查询embedding开始，包含Milvus检索和实际模型Rerank请求，排除连接/加载集合、聊天模型与全文引用装配。为了观察每阶段候选，评测额外执行与hybrid_search相同参数的两路诊断查询，其`diagnostic_ms`单列，不计入检索耗时。正式search不执行这些额外查询。各策略顺序运行一次，没有重复试验、并发负载或置信区间，网络/缓存波动可能解释Hybrid比Dense更快；小样本不足以证明普遍优越。

### 排序变化

`q02`：“员工严重违反公司的规章制度，可以解除劳动合同吗？”预期《劳动合同法》第三十九条：

- Dense排第4，前3为第三十八条、实施条例第十八条、第十九条。
- RRF排第2，第三十八条仍排第1。
- 模型Rerank排第1，后续为实施条例第十九条、第二十六条等。

`q09`年休假问中，Dense将年休假条例第三条排第1，RRF降为第2，模型重排恢复第1。这也说明混合检索不保证每问都提升。

**默认建议**：本机现有模型配置可用时选`hybrid_rerank`，本样本提高了首条相关性，平均增加约0.4秒；低延迟需求可选`hybrid`，并保留排序质量取舍。未配置/超时/非法index时自动保留RRF顺序，日志记录原因，禁止静默宣称执行了模型排序。

## 3. 验证分层与结果

### 自动化：93项通过

- 81项离线mock/真实SQLite与LangGraph契约测试；不连接模型服务。
- 12项连接真实Docker Milvus，聊天和embedding使用mock；集合随机命名并在测试结束删除。覆盖三格式、重复upsert、版本删除旧块、嵌入失败保留旧数据、三种召回、RRF排序、模拟index映射和回退、法名与条号/来源歧义、全文/页码、API、真实MCP stdio协议。
- 新增长条PDF跨两页且全文超过2200中文字符，验证多part回读；人为清空full_text后按part拼接；DOCX/TXT空pages；大于65535 UTF-8字节明确拒绝且原数据不清理；模型/维度错配和实际向量维度错误均失败。
- 无向量命中时精确查条、非法citation_ids过滤、多轮事实纠正及旧Checkpoint恢复契约保留。
- Rerank离线响应测试涵盖重复、负数、越界、布尔、缺失index、非法评分次序、超时和有效映射。
- 最后全量：`93 passed in 58.32s`；增加共享KnowledgeBase实例断言后，受影响的三格式/API/MCP用例单独通过。前端`vue-tsc + vite build`通过，引用卡片无需修改。

### 实际模型与服务

- 真实DashScope embedding完成276块首次重建、全量重复导入与显式路径导入；实际维度1024。Milvus中文分析器实测返回“劳动、合同、劳动合同、解除、通知”。
- 三策略36次评测检索使用真实Milvus、真实embedding和真实qwen3-rerank，无模型回放；Rerank组12次均实际执行，无回退。
- 真实Rerank端点设极短超时，`executed_strategy=hybrid / fallback_reason=timeout`；清空URL则为`not_configured`，均仍返回6块。非法index为mock响应，不能称作真实服务返回错误index。
- 独立MCP真实stdio客户端initialize/list_tools/call_tool，读取劳动合同法第四十七条成功。
- 真实`POST /api/analyze`返回200并展示第四十条来源；原文接口200。真实`/api/case-turns`从原有旧字典消息案件继续，事实“工作三年/不胜任”保留，4条历史消息变6条，查条实际tool_call为`call_19f109a9c8624c4d8e1c0903`。
- 停止实际Milvus standalone后请求`/api/analyze`返回503及明确Milvus提示，没有空命中或Chroma回退；恢复后再次核对276块和查询。记录在[live_validation.json](live_validation.json)。
- 旧案续聊中千问曾沿用旧“金额试算”目标解释本轮查条，虽然精确工具、来源与历史恢复正常。这是模型目标识别偏差，本次未改动工作流语义；检索评测不等于完整法律分析评测。

### 浏览器

1. 正式库打开旧案件`eb4d4175-363a-4d9c-a3d8-0b4358233237`：旧轮次和TXT/DOCX引用仍可见。发送“Milvus迁移联调：继续本案，不修改已有事实。本轮只精确查询《劳动合同法》第47条，请展示完整条文及来源，不进行金额试算。”得到完整第四十七条及来源；后端重启后恢复。
2. 用独立集合`test_labor_browser_20261205`和临时案件SQLite验证两页测试PDF，不污染正式语料或案件。页面展示跨页全文、“PDF第1页/第2页”；点击第2页链接并在集成浏览器打开同一原文的`#page=2`URL，HTTP200、PDF文件头和pages=[1,2]均核验。PDF阅读器内部当前页控件未向辅助工具暴露，没有把它声称为自动化像素断言。
3. 验证后恢复正式`.env`集合与原案件库，继续使用Milvus；临时PDF验证服务停止。原前端5173保留，额外实测启动时5173/5174已占用，Vite自动使用5175。

[PDF浏览器记录](browser_pdf_validation.json)。独立PDF测试数据仅用于验证UI，不属于正式法规。

## 4. 本机实际执行过的PowerShell命令

**以下每条命令的执行目录均为 `D:\work\labor_dispute_agent`**；后端和前端分别在独立终端运行。现有`.env`含有效密钥，不要覆盖；新环境才复制示例填写账户配置。

```powershell
# 执行目录：D:\work\labor_dispute_agent
Set-Location D:\work\labor_dispute_agent

# 本机Docker Desktop安装位置；其他机器也可从开始菜单启动
Start-Process -FilePath "$env:LOCALAPPDATA/Programs/DockerDesktop/Docker Desktop.exe" -WindowStyle Hidden
docker version
docker compose version

# 启动并等待独立Standalone健康，数据保存在项目专属Docker命名卷
docker compose -f deploy/milvus/compose.yaml up -d --wait --wait-timeout 120
docker compose -f deploy/milvus/compose.yaml ps

# 同步锁定依赖；无Chroma包
uv sync --extra dev --locked

# 默认扫描三个法规目录，重新入库；同样命令重复执行块数仍为276
uv run python -m backend.ingest

# 显式文件参数（同样保留）
uv run python -m backend.ingest "data/txts/职工带薪年休假条例.txt"

# 后端终端；使用现有.env的Milvus及模型配置
uv run uvicorn backend.app.main:app --host 127.0.0.1 --port 8000

# 前端终端；默认5173，占用时按Vite日志实际地址访问（本次额外启动为5175）
npm --prefix frontend run dev

# 独立只读MCP（stdio；在MCP客户端中启动）
uv run python -m backend.mcp_server

# 离线与真实Milvus测试分开；无需真实模型额度
uv run pytest -q -m "not milvus" -p no:cacheprovider --basetemp .uv-cache/pytest-milvus-offline
uv run pytest -q -m milvus -p no:cacheprovider --basetemp .uv-cache/pytest-milvus-integration

# 完整测试与前端构建
uv run pytest -q -p no:cacheprovider --basetemp .uv-cache/pytest-milvus-final
npm --prefix frontend run build

# 真实三策略评测：会调用embedding和排序模型，有账户调用费用
uv run python -m backend.evaluate_retrieval

# 仅停服并保留所有卷；恢复使用上面的up命令
docker compose -f deploy/milvus/compose.yaml stop standalone
```

`backend.evaluate_retrieval`默认核对保存的基线语料指纹、块ID和查询标签；原文或标签已修改时明确拒绝直接比较。它只评测Milvus，不依赖或重新安装Chroma。

## 5. 交付文件与边界

- [Compose](../deploy/milvus/compose.yaml)：独立项目、固定镜像、健康检查与卷。
- [Settings](../backend/app/config.py)、[环境示例](../.env.example)：移除VECTOR_DIR，新增Milvus、候选策略和独立Rerank配置；实际`.env`同步更新且不提交密钥。
- [knowledge.py](../backend/app/service/knowledge.py)：原解析函数不变；Milvus实体、中文BM25、Dense、upsert更新、检索、元数据查条和诊断。
- [rerank.py](../backend/app/service/rerank.py)：独立模型接口、返回校验与回退原因。
- [ingest.py](../backend/ingest.py)、[mcp_server.py](../backend/mcp_server.py)、[exceptions.py](../backend/app/exceptions.py)：CLI/MCP资源处理和503边界。
- [pyproject.toml](../pyproject.toml)、[uv.lock](../uv.lock)：移除langchain-chroma及仅由其引入的依赖，固定PyMilvus。
- [test_flow.py](../tests/test_flow.py)、[test_tools.py](../tests/test_tools.py)、[test_retrieval.py](../tests/test_retrieval.py)：迁移原契约并增加实际Milvus集成和排序错误测试。
- [evaluate_retrieval.py](../backend/evaluate_retrieval.py)、本目录五份JSON记录、[README](../README.md)、[PROJECT_GUIDE](../docs/PROJECT_GUIDE.md)：固定评测、证据与运行说明。

工作流、工具选择、citation_ids、HTTP契约、现有前端引用卡片及案件持久化未因检索迁移改变；没有删除或迁移案件和LangGraph内部表。旧字典消息兼容继续保留。没有复制Chroma数据目录作为新库，也没有保留运行回退。

剩余边界：同文件多进程入库需要外部串行协调；多批写入不具备全文件原子替换；超长单段解析规则未改，超过数据库字节限制明确报错；Rerank失败降级为RRF，不保证和成功排序结果一致；固定12问不足以证明法律分析正确性。

## 官方依据

- [Milvus Windows Docker部署](https://milvus.io/docs/v2.6.x/install_standalone-windows.md)：Docker Desktop / WSL 2与Compose部署路径。
- [Milvus 2.6发行说明](https://milvus.io/docs/zh/v2.6.x/release_notes.md)：2.6.24与Python SDK2.6.17版本配对。
- [Chinese分析器](https://milvus.io/docs/v2.6.x/chinese-analyzer.md)、[RRF Ranker](https://milvus.io/docs/v2.6.x/rrf-ranker.md)：数据库中文分析和官方混合排序能力。
- [当前千问平台OpenAI兼容重排序](https://platform.qianwenai.com/docs/api-reference/rerank/openai-rerank)：实际完整URL、qwen3-rerank、results.index和score返回结构。
