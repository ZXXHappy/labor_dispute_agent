> 第三阶段已退役依赖旧 SQLite 临时服务/文件入库的演示脚本。当前工程验证请运行 [回归测试](../tests/test_timeouts.py)；正式运行与真实端到端结果见 [第三阶段报告](KNOWLEDGE_UPGRADE_PHASE3.md)。以下保留历史实现审计记录。

# 外部调用超时核对与验证

日期：2026-12-07。范围：外部请求超时，沿用现有七节点图、案件锁、发布事务、API/SSE错误和前端提示。

## 调用链与发现

- `/api/analyze → Analyzer.run → graph.ainvoke`。
- `/api/case-turns → CaseService.turn → _execute_turn → Analyzer.run_turn → conversation_graph.ainvoke`。
- `/api/case-turns/stream → start_turn → 后台_execute_turn`，共用同一执行和保存入口。
- `understand`、`analyze`使用`with_structured_output(...).ainvoke`；`choose_tools`使用`bind_tools(...).ainvoke`，共用Analyzer的ChatOpenAI实例。
- `retrieve → KnowledgeBase.asearch`：有界线程池执行同步Embedding，然后原生AsyncMilvusClient Dense/Hybrid RPC，最后可复用异步HTTP客户端Rerank。
- 本地查条工具和最终引用装配走`aarticle_sources/aget_article`，整个同步Milvus元数据查询迭代在有界线程池执行。
- 补偿工具直接await官方MCP SDK；会话按既有方式创建和关闭。同步ORM不涉及外部网络，Session仍在一次线程调用内完成。

锁定安装版本：langchain-openai 1.8.5、openai 3.62.2、dashscope 2.1.4、llama-index-embeddings-dashscope 0.7.0、pymilvus 2.6.17、httpx 0.29.0、mcp 1.30.0。本次没有修改依赖。

| 外部调用 | 原有情况 | 本次处理 / 生效位置 |
| --- | --- | --- |
| LLM | 使用SDK默认超时，没有Settings字段 | 新增CHAT_TIMEOUT=60秒；[workflow.py](../backend/app/service/workflow.py)创建ChatOpenAI时传timeout，同步/异步OpenAI根客户端均接收。三个聊天阶段全部复用 |
| Embedding | LlamaIndex构造参数没有传入底层请求；锁定版本的helper还把kwargs嵌套到模型参数中 | 新增EMBEDDING_TIMEOUT=30秒；[knowledge.py](../backend/app/service/knowledge.py)保留LlamaIndex批处理，仅覆盖三个同步文本请求钩子，直接调用官方TextEmbedding.call(request_timeout=...)。底层requests使用真实网络超时；Timeout转成既有DashScope APITimeoutError |
| Milvus | MILVUS_TIMEOUT=30已用于连接、检索、写入和query_iterator；构造参数不能代替后续RPC的timeout=None | 复用原值，补齐has_collection/create_collection/describe_collection/load_collection和异步load_collection的逐调用超时。原query_iterator把timeout保存在迭代器中，每次next传给RPC，close只清理本地缓存，无额外网络请求 |
| Rerank | RERANK_TIMEOUT=10已明确传给异步post和同步post | 保持实现；验证实际慢HTTP响应触发timeout，沿用RRF并记录原因 |
| MCP | SHEBAO_MCP_TIMEOUT=30已用于httpx、SDK read_timeout_seconds及整个asyncio.timeout会话 | 保持实现；真实官方SDK连接本地慢HTTP服务时返回timeout，既有工具service_error及不输出伪造金额的回归通过 |

API、入库CLI、评测和独立只读MCP继续读取同一Settings。Embedding使用DashScope SDK自己的地址，不由聊天Base URL推导。新增配置的校验方式与现有超时一致：大于0、不超过120秒。

HTTP客户端超时限制连接、读/写和连接池等待等阶段；同步requests限制连接与读取等待。Milvus为逐RPC deadline。这些不是整个图的总运行时限。OpenAI SDK原有默认2次重试没有调整，因此0.2秒的LLM读超时可能经历3次HTTP尝试及退避，整轮超过0.2秒；本次没有新增重试。MCP保留原有整会话异步时限。

## 失败与发布边界

必须成功的调用仍抛出异常，由现有HTTP或后台轮次处理。LLM/Embedding超时走原HTTP504；Milvus失败走KnowledgeServiceError及HTTP503，绝不返回`[]`伪装成无相关法条。SSE沿用`error(code=execution_failed, last_stage=...)`和`done(status=failed)`，前端显示“本轮分析未完成，已提交的历史结果仍可查看。”，失败轮次没有result事件。

图中的事实先写草稿Checkpoint；整轮成功、响应校验和提交事务后才移动case_commits指针。超时不改变已提交事实/分析，失败用户消息按既有规则保留。案件锁在异常后释放，新request_id的新消息可以继续。MCP是既有可降级工具，超时生成service_error而不是新增轮次状态。

## 自动测试

最终执行：**149 passed，92.28秒**。其中132项不连接真实Milvus，17项使用真实Docker Milvus；LLM/Embedding/Rerank供应商输出由mock或本地HTTP服务控制。前端`vue-tsc`与Vite构建通过。

新增13个测试参数实例，见[test_timeouts.py](../tests/test_timeouts.py)：

- 真实ChatOpenAI SDK + 本地HTTP慢响应：JSON、SSE两条多轮入口均在事实更新后的analyze阶段超时；旧结果/事实不变，失败后新轮成功，消息数2→3→5；SDK分析HTTP尝试3次，图只有一轮失败执行。锁已回收。
- 一次性分析使用同一模型配置，生成超时HTTP504。
- 查询Embedding和批量Embedding经过真实DashScope SDK及有界线程池，0.12秒超时在服务仍等待1秒时退出；随后新查询成功。验证超时没被作为模型参数发送。
- 同步Rerank真实HTTP超时回退；原生异步Rerank + 真实Milvus：超时后的输出顺序逐项等于本轮RRF基线，后续完整分析引用仍有效。
- 官方MCP SDK访问本地慢初始化HTTP，现有总/传输超时返回timeout；没有引入新MCP实现。
- 超时边界配置校验；真实Milvus同步初始化、异步load和query_iterator.next均观察到配置的RPC超时；另注入检索异常验证抛KnowledgeServiceError。

Milvus部分验证了真实服务与SDK的参数传递；没有把注入的检索异常冒称为真实服务器RPC超时。用户要求的“LLM或Milvus超时”场景以实际LLM HTTP超时完成。

回归中曾发现旧适配器测试尚未期待request_timeout字段，更新断言后完整复测通过。首次pytest的系统临时目录权限失败，使用仓库内唯一basetemp后解决，没有改动系统权限。

## 浏览器实测

最终验收使用真实Uvicorn `http://127.0.0.1:8003/`、正常构建的Vue页面、官方LLM/Embedding SDK、真实Milvus，以及延迟的本地供应商HTTP服务；没有浏览器路由拦截。它验证传输超时及产品处理，不代表真实千问模型的答案质量，也没有故意拖慢公网MCP。

测试服务使用临时SQLite、独立Milvus集合、8维固定测试Embedding、两条固定测试法条；退出时释放资源并删除自己的集合。测试控制端点只由[timeout_demo.py](../tests/timeout_demo.py)注册，生产app正常启动不包含它们。

案件：`a970319b-65d4-4444-a7bb-c58ca4d22b9f`。

| 阶段 | 实际结果 |
| --- | --- |
| 正常首轮“三年” | succeeded，已提交Checkpoint；2条消息，第四十条引用 |
| 改“两年半”，LLM读超时0.2秒，HTTP响应等待1秒 | 页面2467毫秒显示失败；状态failed、last_stage=analyze、checkpoint_id=null；旧“三年”事实及完整分析逐项相同，引用仍显示；3条消息 |
| 同案新消息，LLM正常、Rerank响应等待1秒且超时0.2秒 | 页面912毫秒完成；succeeded、已提交Checkpoint；新事实“两年半”，5条消息，第四十条引用卡片正常；日志rerank_fallback reason=timeout candidates=2 |

三轮的understand/choose_tools均各执行3次；analyze的HTTP次数为5（成功1+失败时SDK尝试3+成功1），不是5次图执行。原始轮次ID、request_id和计数见[验证数据](../evaluation/timeout_validation.json)。

另一次较早的网页代理预检未正确隔离首个初始化请求，在原8000实例新增测试案`cebed22f-1395-46c4-886b-4f1a0820482d`（request_id `2f7cea8a-d308-47b2-8f0c-ff739256246b`，内容“我被辞退了，工作三年，能拿多少钱？”）。该测试案保留供追溯，既有案件未修改。最终上述两个超时验收均在8003隔离库完成。第二个Vite进程启动曾被执行策略拦截，最终使用Uvicorn提供已构建的Vue页面完成独立复现。

## 本地网页复现

以下所有PowerShell命令的执行目录：`D:\work\labor_dispute_agent`。8003若已运行本测试服务，可以直接打开页面；重新启动时选空闲端口，并相应修改下面URL。

```powershell
Set-Location D:\work\labor_dispute_agent
docker compose -f deploy/milvus/compose.yaml up -d
uv sync --extra dev --locked
npm --prefix frontend run build
uv run python -m tests.timeout_demo --port 8003
```

在浏览器打开`http://127.0.0.1:8003/`。先正常发送“我被辞退了，工作三年，能拿多少钱？”，看到分析和第四十条引用。另开一个根目录PowerShell：

```powershell
Invoke-RestMethod 'http://127.0.0.1:8003/__test__/mode?value=llm'
```

同案发送“工龄说错了，其实是两年半”。看到“本轮未完成”，当前摘要仍为“三年”、上一轮分析和引用可读，输入框重新可用。随后：

```powershell
Invoke-RestMethod 'http://127.0.0.1:8003/__test__/mode?value=rerank'
```

再次发送同一句更正。看到“分析已保存”、事实“两年半”和第四十条引用；后端控制台出现`rerank_fallback reason=timeout`。可以点击第一轮“查看本轮完整分析”读取旧分析。恢复正常测试服务：

```powershell
Invoke-RestMethod 'http://127.0.0.1:8003/__test__/mode?value=normal'
```

测试服务用Ctrl+C退出。自动测试复现（basename每次选一个未使用的新目录）：

```powershell
uv run pytest tests/test_timeouts.py tests/test_mcp_client.py -q -p no:cacheprovider --basetemp .uv-cache/pytest-timeout-check-01
uv run pytest -q -p no:cacheprovider --basetemp .uv-cache/pytest-timeout-all-01
```

生产超时在[.env.example](../.env.example)所列环境变量中配置；修改后重启正常后端`uv run uvicorn backend.app.main:app --host 127.0.0.1 --port 8000`。原来已在运行的8000进程没有被本次代码修改自动重启。

## 本次修改文件

- [config.py](../backend/app/config.py)、[.env.example](../.env.example)：新增聊天/嵌入超时配置和校验。
- [workflow.py](../backend/app/service/workflow.py)：ChatOpenAI构造时传超时。
- [knowledge.py](../backend/app/service/knowledge.py)：SDK文本Embedding超时薄适配、Milvus初始化RPC超时。
- [test_flow.py](../tests/test_flow.py)：更新超时传参断言。
- [test_timeouts.py](../tests/test_timeouts.py)、[timeout_support.py](../tests/timeout_support.py)、[timeout_demo.py](../tests/timeout_demo.py)：自动慢HTTP验收与隔离网页复现。
- [README](../README.md)、[PROJECT_GUIDE](PROJECT_GUIDE.md)、本文和[验证数据](../evaluation/timeout_validation.json)：配置、生效位置及实测记录。

Rerank、MCP、API、案件事务、前端生产源码、依赖配置保持本轮开始时的实现。
