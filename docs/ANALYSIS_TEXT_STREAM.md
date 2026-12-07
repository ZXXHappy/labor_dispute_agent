> 第三阶段已退役依赖旧 SQLite 临时服务/文件入库的演示脚本。当前工程验证请运行 [回归测试](../tests/test_analysis_preview.py)；正式运行与真实端到端结果见 [第三阶段报告](KNOWLEDGE_UPGRADE_PHASE3.md)。以下保留历史实现审计记录。

# 多轮法律分析正文流式输出

日期：2026-12-07。沿用`POST /api/case-turns/stream`、七节点图、轮次去重及原发布事务。没有新增模型、重试、轮次状态或生产计算回退。

## 后续：使用pydantic-core简化预览解析

已实测锁定的`pydantic-core 2.50.5`支持`from_json(raw, allow_partial="trailing-strings")`。本次只修改[turn_events.py](../backend/app/service/turn_events.py)中的预览解析类、[边界测试](../tests/test_analysis_preview.py)及相关说明/验收数据，未改动workflow的同次`astream`、最终`LegalAnalysisDraft.model_validate_json()`、非数值解释保护、SSE、前端或案件发布机制，也未修改依赖配置与锁文件。

新实现累计原始JSON，交给pydantic-core解码，只读取根对象的analysis字符串，返回相对已发送正文的新增后缀。再次以`allow_partial=True`解析时，尚未结束的字符串不会进入结果，可据此冻结已结束的analysis。若后续快照不再以已发送正文开头、试图延长已结束的字符串，或改变已发送正文的类型，直接失败，不发送重复内容，也不静默替换正文。

pydantic-core本身对重复键采用后值覆盖，最终Pydantic校验也不能代替重复键检查。因此保留一个标准库补充：完整文档用`json.loads(..., object_pairs_hook=list)`保留对象键值对，仅检查根对象中是否有多个analysis（包含相同值和Unicode转义的键）。嵌套对象里的同名字段不被误认为根字段。这里没有自行扫描JSON字符、引号、转义或代理对。

规模按AST定位同一个类的首行至末行统计，包含注释、文档字符串和空行：**91→43行（减少48行，约52.7%）**；非空行86→40；实例状态11→3个字段。新增14项测试参数实例；现有正文/轮次测试加边界测试共35项通过。完整回归为**174 passed，101.76秒**（保留原160项，17项真实Milvus）；前端4项测试和类型检查/构建通过。

### 行为差异及成本

- 有效JSON的可见正文保持追加语义；跨块字段名、转义引号、反斜线、换行、Unicode及代理对交给成熟解析器处理。半个代理对不发送，重复feed空块不重复发字。
- **重复字段报错时机可能延后。** 旧状态机在第二个analysis字符串开始时拒绝；新实现的完整重复键检查在整个文档可解码时执行。若已发送值将被覆盖或延长，会先由前缀/冻结检查拒绝；若重复值相同，则到文档结束才报错。重复字段不会成为成功结果，失败仍清除预览并保留旧提交。
- 若一个分块已包含两个重复值而根对象尚未结束，库可能先返回最后那个值作为首份临时预览；根文档完成后仍会被拒绝。不会改写已经发送的前缀或提交该无效文档。本次未声称保留旧实现对所有重复键的逐字符即时发现能力。
- 新解析器可能更早拒绝其他字段的JSON语法错误；不完整JSON仍可预览，但最终严格校验未结束/缺字段的完整输出，禁止靠partial模式将它提交。
- 累计重解析比旧单遍状态机耗费更多CPU。固定2000字符正文、2432字符JSON、每块12字符、各20次的本机小样，中位耗时为**0.636→4.593ms/文档**。这是固定小样，不能推断长文本成本不变；理论上累计重解析随片段数增加有更高开销。本次没有通过截断、丢字或限制正文来换取速度。

新增覆盖还包括：相同值、前缀扩展、缩短、不同值及非字符串重复；空字符串冻结；同名嵌套字段；在真实轮次执行路径中注入重复analysis，验证error/done、无result、旧事实/结果不变；非数值预览保护和单次模型调用。原有断线去重、案件隔离、引用与试算卡片回归均通过。

本次没有重跑公网百炼或浏览器；下方真实模型/页面时间与160项数据是正文流式初版记录，不是本次简化的新联调。当前简化数据见[analysis_preview_simplification.json](../evaluation/analysis_preview_simplification.json)。复测命令（执行目录均为项目根目录，basetemp选择新目录）：

```powershell
$env:NO_PROXY='127.0.0.1,localhost'
uv run pytest tests/test_analysis_preview.py tests/test_stream.py -q -p no:cacheprovider --basetemp .uv-cache/pytest-core-preview-check-01
uv run pytest -q -p no:cacheprovider --basetemp .uv-cache/pytest-core-preview-all-01
npm --prefix frontend test
npm --prefix frontend run build
```

## 增量来源与真实模型探针

当前本地Settings的模型为`qwen3.8-flash`。先直接测试锁定客户端的实际行为：

- `with_structured_output(LegalAnalysisDraft, method="json_mode", include_raw=True).astream`在本次探针仅返回1个完整raw块，首块约8.443秒；模型结果有效，但该Runnable组合把预览缓冲到最后。
- 同一ChatOpenAI改为`bind(response_format={"type":"json_object"}).astream`后，实际返回100个原始消息块（含空元数据块），首个非空块约1.601秒，结束约4.592秒；拼接JSON通过LegalAnalysisDraft校验。这是另一次能力探针，时间不能当成严格性能对照。

生产实现只在SSE创建的案件轮次中，让analyze使用后一种入口。它使用原来的客户端、prompt和Schema；理解与工具选择仍使用原异步调用。每轮正文预览与最终分析共享**一次**生成，没有第二次LLM请求来重写正文，没有把完整文本切字模拟流。

`workflow.py`的`_stream_analysis`读取AIMessageChunk中的text内容，忽略非可见内容。`AnalysisJSONPreview`只解码根对象的analysis字符串，支持分块边界上的引号、反斜线、换行、Unicode转义和UTF-16代理对；不把issues、citation_ids、工具参数或嵌套analysis字段送到页面。末尾用`LegalAnalysisDraft.model_validate_json`严格校验完整JSON，不把未结束的JSON自动补齐后提交。流异常时关闭异步生成器并沿用现有失败处理。

保留远程试算的数值解释保护：成功MCP试算的预览若出现已有规则不允许的数字/单位，就停止追加该不合规解释；最终继续由原guard装配真实工具金额及定性说明。最终正文可因原guard或“无可引用法条”提示而与预览不同，页面按最终analysis替换。

## 状态与发布

- 回调使用ContextVar绑定本次run_turn，在finally复位，并不存入图State、Checkpoint或Analyzer共享可变字段。
- CaseService按turn_id保存仅在执行期间存在的文本缓冲，身份包含request_id/turn_id/case_id；原SSE轮询约200ms合并当前真实增量。后台任务不依赖浏览器消费速度或连接寿命。
- `text_delta`数据为`{request_id, turn_id, case_id, text}`，预览SSE id为`text:{turn_id}:{字符偏移}`，与持久数值事件ID分开。预览不写turn_events，不回放已结束轮次的正文增量；结束/失败即回收。生成很快时可能直接到完整result，不人为拖慢输出。
- 只有完整JSON、引用装配、CaseTurnResponse校验及发布事务均成功，才保存并发送result。_record只保存这一份最终助手消息。
- 前端Fetch继续使用原[sse.ts](../frontend/src/sse.ts)字节解析器；它本身已经支持新事件，不必改实现。检索/工具时显示一行状态；收到正文后按Job追加助手气泡，CSS原有pre-wrap保留换行。相同request_id的临时/最终气泡使用同一key。
- result用最终analysis替换同一气泡，再展示原引用、追问和试算卡片。error移除预览；断线清除预览后按turn_id轮询，未知ID继续按原request_id重连。预览没有写入localStorage。切案仅渲染所属Job。
- `/api/analyze`及原JSON轮次调用仍返回原结构；路由没有改地址或Schema。

## 自动测试

最终完整回归：**160 passed，98.28秒**。其中17项使用真实Milvus，其他143项使用mock或本地受控服务；不把这些结果称为真实百炼质量评测。前端4项字节解析测试、vue-tsc及Vite构建通过。

新增11个参数化实例，见[test_analysis_preview.py](../tests/test_analysis_preview.py)：

- 对所有分块边界及逐字符流测试中文、引号、反斜线、换行、emoji、转义字段名；忽略其他字段和嵌套analysis，拒绝非法转义/代理对及重复analysis。
- 受控Event停在第一段正文后，证明text_delta先于发布；事件表没有text_delta/result，详情没有临时结果；断线再用原request_id接入只执行一轮，最后只有一条助手消息。
- 部分正文后抛异常，或结束时JSON缺闭括号：均失败，旧事实/分析不变，历史只多保留用户消息，临时正文不进历史。
- 两个案件并行生成，缓冲及身份互相隔离。
- 同次流式结果保留通过InjectedState调用的MCP捕获响应、27000元结构化金额和有效引用；工具及最终生成各一次。

测试中系统HTTP代理把loopback HTTP送到了代理并返回502；对测试进程设置`NO_PROXY=127.0.0.1,localhost`后正常。不修改系统代理、生产客户端或超时策略。

## 真实百炼浏览器验收

真实Uvicorn提供正常构建的Vue页面；使用现有百炼配置、真实Embedding、真实Milvus和原法规文件。案件SQLite位于独立临时目录，没有写入生产案件库，也没有重建法规集合。浏览器监测包装只观察真实Fetch响应与DOM，未替换服务器响应。

### 正常正文及引用

地址`http://127.0.0.1:8010/`；案件`86bd9022-35e0-4135-a4d4-3ede61cfa7ff`，首轮`28af9fd1-332a-415a-8a55-9f2c677df73d`。

- 请求内容：公司以不胜任工作为由解除、未培训调岗，请结合第四十条分析。
- Network响应体收到8个非空text_delta。首个时间121481.3ms，result时间125379.7ms（同一浏览器performance时钟），**提前3898.4ms**。
- MutationObserver在121482.1ms记录第一段正文，result尚未收到。
- 拼接收到的预览文字等于最终analysis；最终DOM只有1个助手气泡，预览时设置的节点标记仍在，证明同一气泡被替换。
- 4条来源引用正常（第四十条、实施条例第十九/二十条、第四十三条），追问正常。图执行及正文生成各一次。

### 切换案件

下一轮`d7a045fc-8ae0-426f-ac2c-bde43cf42a44`在第一段真实文字后由测试Event暂停。切到另一案件时，preview节点数为0，页面没有原案正文；释放Event后原案成功保存，图执行一次。切回后4条消息、2条助手消息，没有额外预览消息。

### 正文中断线

轮次`dae68492-e7ac-4a86-b1b3-a9f61acb37b8`：在第一条text_delta后取消浏览器的流读取，Network记录POST `net::ERR_ABORTED`。后台停在测试Event，前端显示断线恢复提示并查询同一个turn_id。释放Event后状态succeeded，只有1次POST、1次图执行，原案最终6条消息（3条助手），没有重新生成正文。观察时轮询24次；后续查看状态使最终累计轮询31次，不代表执行次数。

### 部分输出失败

轮次`77b2c9ad-9ba6-42a2-9296-03fa16d4768b`：真实百炼发出一段文字后，测试包装注入异常。浏览器顺序为text_delta→error→done，没有result。临时正文确实短暂进入DOM，失败后已移除；详情事实及完整result与上一成功轮逐项一致，失败checkpoint_id为空。历史7条消息、仍只有3条助手消息，新增的只是失败轮用户消息。

### 经济补偿卡片及公网服务边界

本轮真实MCP在两次页面试算中均达到既有30秒超时，页面正确显示计算服务超时，并按原逻辑跳过LLM分析生成。独立官方SDK探针有一次成功（5.89秒、27000元），另一次仍30.02秒超时。因此**不将本轮卡片验证宣称为稳定的真实MCP端到端成功**。

为检查正文流式没有破坏成功卡片，另启动测试专用`--mcp-fixture`进程：仍使用真实百炼/Embedding/Milvus，仅MCP重放仓库已有捕获响应。这不是生产回退，正常入口没有此选项或行为。

该地址`http://127.0.0.1:8011/`、轮次`d665c57c-e421-4ad6-bc2b-36a62cdb009e`：正文生成一次、助手气泡一个、同一DOM节点替换；1个非空预览事件早于result约5029.6ms；27000元卡片、参数/明细及3条引用正常。既有数字解释保护命中后采用原定性说明，金额仍完全来自结构化工具响应。

原始验收摘要见[analysis_text_stream_validation.json](../evaluation/analysis_text_stream_validation.json)。

## 复现

所有PowerShell命令执行目录：`D:\work\labor_dispute_agent`。正常运行的后端进程须重启才能加载后端修改；本次没有停止或替换原8000实例。

```powershell
Set-Location D:\work\labor_dispute_agent
$env:NO_PROXY='127.0.0.1,localhost'
docker compose -f deploy/milvus/compose.yaml up -d
npm --prefix frontend run build
uv run python -m tests.analysis_stream_demo --port 8010
```

打开8010页面，DevTools Network选择`case-turns/stream`，检查text_delta和result的先后。输入：“公司以不胜任工作为由解除劳动合同，但没有安排培训或调岗。请结合劳动合同法第四十条分析解除是否合法，并说明需要补充的事实。”

另开同目录PowerShell，测试暂停/失败（这些端点只在demo中注册）：

```powershell
Invoke-RestMethod 'http://127.0.0.1:8010/__test__/stream?mode=pause'
# 页面发送新一轮，首段文字出现后切案，或在DevTools离线/关闭标签页。
Invoke-RestMethod 'http://127.0.0.1:8010/__test__/stream?mode=normal'
# 恢复网络后沿用原轮次查询最终结果；不要重新提交不同request_id来模拟重连。
Invoke-RestMethod 'http://127.0.0.1:8010/__test__/stream?mode=fail'
# 页面再发新消息，首段后注入失败；检查旧事实/分析与临时正文清除。
Invoke-RestMethod 'http://127.0.0.1:8010/__test__/stream?mode=normal'
```

公网MCP不稳定时，成功卡片的确定性界面回归：

```powershell
uv run python -m tests.analysis_stream_demo --port 8011 --mcp-fixture
```

只在8011测试页输入明确的N方案及固定参数：36个月、余天0、平均应得工资9000、最低月工资2500、社平月工资10000、免税额度360000；声明固定测试标准。该命令仍会访问真实百炼，测试库与生产库隔离。退出demo用Ctrl+C。

自动测试（basetemp使用新的目录名）：

```powershell
$env:NO_PROXY='127.0.0.1,localhost'
uv run pytest -q -p no:cacheprovider --basetemp .uv-cache/pytest-text-check-01
npm --prefix frontend test
npm --prefix frontend run build
```

## 修改文件

- [workflow.py](../backend/app/service/workflow.py)：SSE轮次上下文、同次JSON模式生成、严格最终校验、流关闭与数值预览保护。
- [cases.py](../backend/app/service/cases.py)：按轮次的内存预览及text_delta，结束清理；保留原提交边界。
- [turn_events.py](../backend/app/service/turn_events.py)：正文JSON增量解码及上下文回调定义，原SSE编码继续复用。
- [App.vue](../frontend/src/App.vue)：按案件预览、同气泡替换、一行状态、失败/断线清除及当前用户消息展示。
- [test_analysis_preview.py](../tests/test_analysis_preview.py)：11项新增参数实例；[test_workflow.py](../tests/test_workflow.py)给模型替身加原始流；[test_stream.py](../tests/test_stream.py)测试解码器兼容预览ID；[sse.test.mjs](../frontend/tests/sse.test.mjs)新增增量字节边界测试。
- [analysis_stream_demo.py](../tests/analysis_stream_demo.py)：隔离的真实服务验收与测试专用暂停、失败、MCP捕获响应模式。
- [README](../README.md)、[PROJECT_GUIDE](PROJECT_GUIDE.md)、[STREAMING_STEP4](STREAMING_STEP4.md)、本文及[验收数据](../evaluation/analysis_text_stream_validation.json)。

[routes.py](../backend/app/api/routes.py)、[sse.ts](../frontend/src/sse.ts)、数据库Schema、依赖、生产MCP和Rerank代码无需修改。
