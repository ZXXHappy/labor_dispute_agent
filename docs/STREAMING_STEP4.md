# 第4步：SSE进度与断线恢复

## 实现

新增`POST /api/case-turns/stream`，请求使用原CaseTurnRequest；Vue首次提交前生成并保存request_id。JSON端点与流式端点共享CaseService的预留、去重和`_execute_turn`，继续使用案件级锁、七节点图与第3步发布事务。

流式入口的预留和执行由服务持有asyncio任务，HTTP等待使用shield；浏览器断开只取消观察，不取消轮次，握手前断开也一样。lifespan先等待后台任务，再排空同步工作、关闭模型/Saver等资源。服务进程重启仍将未完成轮次标failed/interrupted，不自动重放，仍使用单worker。

## 事件

StreamingResponse发送UTF-8 SSE，Cache-Control=no-cache、X-Accel-Buffering=no。每个数据事件包含turn_id/request_id/case_id。持久事件使用递增数值SSE id；正文预览使用`text:{turn_id}:{字符偏移}`，不参与持久游标：

| event | 含义 |
| --- | --- |
| start | 轮次身份；重连时可回放 |
| node_start | 实际进入图节点，含node/label |
| node_end | 对应节点实际正常返回；失败节点不冒充完成 |
| text_delta | analyze同次模型生成的analysis可见增量，text字段；仅内存预览，不写Checkpoint或事件表 |
| result | 与已保存响应一致的完整CaseTurnResponse |
| error | 安全提示、错误码及最后阶段 |
| done | succeeded或failed，结束观察 |

节点文案：understand=整理案情、retrieve=**检索与重排**、choose_tools=选择工具、tools=执行工具、collect_tools=整理工具结果、analyze=生成分析、record=保存对话。开始/结束来自官方AsyncCallbackHandler的运行ID配对，没有虚构单独的Rerank节点。

增量新增`turn_events(id,turn_id,event,data)`保存事件；result/done与成功轮次、完整响应及case_commits指针在**同一个事务**提交，因此结果保存之前不能读到result。失败状态与error/done也一同提交。空闲约200ms轮询、约10秒注释心跳；首版重连从头回放，不声明支持Last-Event-ID增量续传。旧轮次无事件时补最小start/result/done或start/error/done，不编造过去节点。

2026-12-07补充：正文增量只缓存在在执行的轮次内存中，结束即清理；失败时前端移除临时正文。JSON模式原始模型流在后端按根字段analysis增量解码，最终完整JSON严格通过Pydantic校验。LangChain当前include_raw组合存在缓冲，故该节点直接读取同一ChatOpenAI的JSON mode astream；其他结构化调用和一次性分析维持原入口。详见[正文流式报告](ANALYSIS_TEXT_STREAM.md)。

请求格式/冲突在响应头发送前返回422/409等；进入流后的执行失败通过error/done报告，不将已经发送的HTTP200改成502。原JSON端点保留原错误状态和格式。

## Vue与恢复

原输入框通过Fetch POST读取流。[sse.ts](../frontend/src/sse.ts)使用流式TextDecoder处理UTF-8，再按完整行/空行组帧，支持CR/LF/CRLF跨块、多个事件同块、多行data、注释和ID；不发布不完整结果。

任务按request_id维护，收到身份后绑定case_id/turn_id；进度、错误、结果只更新所属案件。loading按当前案件计算，切案不取消原任务；详情请求有版本检查。完整result直接用于已有分析/引用/试算卡片，并刷新持久化详情。

localStorage保存pending请求（完成后删除）：已知turn_id时断线/刷新后GET轮次查询；未知turn_id时以**原request_id、原消息、原case_id（新案继续null）**重发stream取得已有轮次。AbortController只停止页面卸载时的读取，不是后台取消按钮。

## 验证

原始数据见[stream_live_validation.json](../evaluation/stream_live_validation.json)。

### 自动测试

- 保留原126项；[test_stream.py](../tests/test_stream.py)新增10项，覆盖进度、握手前/后断线、跨端点去重、成功/错误回放、提交边界、停服等待及旧事件兼容。完整回归**136 passed in 78.57s**（121离线、15真实Milvus及mock模型）。
- 前端3项测试穷举字节分割位置（中文/emoji/CRLF/事件）、逐字节读取、多事件同块与截断结果；vue-tsc和Vite构建通过。本机Node22.14使用experimental-strip-types，无新增测试框架依赖。
- 一次完整回归暴露旧测试的异步时序假设：模型开始不保证Saver先前写入均已结束。失败隔离测试改为等待实际Checkpoint确实保存新事实，再检查未发布状态并注入生成失败，没有放宽业务断言。

### 真实Uvicorn与Vue

8000单worker后端及5173真实Vite页面，使用现有千问、Milvus、Rerank、官方MCP SDK。仅在浏览器Fetch读取处注入断线，未mock API、模型或计算结果。

1. 法条查询的node_start比result早约**5407ms**；MCP轮次早约**12269ms**，页面提前显示进度。两次观察不是性能基准。
2. 已知ID断线：`1fc1be64-7c61-4c82-a3ef-995a071a2284`在“整理案情”时断开，尚无result。前端只POST一次，后续轮次查询恢复；数据库仅一次understand，每轮两条消息。
3. 切案：A执行期间切到旧MCP案B，B没有A消息/进度。A完成后B仍16条消息及22500元旧卡片；回到A为4条消息（两次独立请求）和第四十七条来源，没有MCP测试消息。
4. 未收到ID断线：新案`460f419f-75d9-4c00-949d-de9439696651`在Response交给应用前断开。两次POST使用同一`c66825d3-6996-4cc1-9430-c4810dfc55be`；仅一个案件、一个轮次、一次understand、两条消息。
5. 真实MCP固定测试工资9000、36个月、N及用户明确标准，返回**27000元**；页面显示服务明细、来源及两条法条，原文请求200。该轮实际调用calculate_severance_pay；第四十七条引用来自本轮检索。另两轮实际lookup均成功。

首次人工断线时结果已完成，不计入断线验收；随后在同一Playwright执行中等待进度并立即断开，以第二轮为有效证据。

建表前备份：[cases-before-stream-20261205T161811Z.sqlite3](../data/backups/cases-before-stream-20261205T161811Z.sqlite3)。原7案及原Checkpoint/writes全部行保留。真实验证新建2个标记案件、3次独立请求，未修改旧案件；页面最后停在27000元新卡片。

最终再次停止/重启8000的操作被自动执行策略拒绝，未提供具体原因；没有重试停止进程。此前启动的真实服务继续运行，并已核对完成轮次再次连接仍回放result/done且understand只有一次。最后新增的旧轮次无事件兼容分支已通过自动测试，运行中的8000需下次按下方命令正常重启才加载这一最后修改；真实流式主链已在该服务验证。浏览器测试钩子已通过刷新移除。

## 修改文件

- 后端：[model/case.py](../backend/app/model/case.py)、[service/cases.py](../backend/app/service/cases.py)、[turn_events.py](../backend/app/service/turn_events.py)、[workflow.py](../backend/app/service/workflow.py)、[routes.py](../backend/app/api/routes.py)、[dependencies.py](../backend/app/dependencies.py)。
- 前端：[App.vue](../frontend/src/App.vue)、[sse.ts](../frontend/src/sse.ts)、[style.css](../frontend/src/style.css)、[package.json](../frontend/package.json)、[sse.test.mjs](../frontend/tests/sse.test.mjs)。
- 测试：[test_stream.py](../tests/test_stream.py)；[test_database.py](../tests/test_database.py)、[test_turns.py](../tests/test_turns.py)更新新增表断言及Saver同步点。README、PROJECT_GUIDE及本报告/实测JSON。

## 复现命令

每条命令执行目录均为`D:\work\labor_dispute_agent`，保留当前.env，无需重新入库。

```powershell
Set-Location D:\work\labor_dispute_agent
uv sync --extra dev --locked
docker compose -f deploy/milvus/compose.yaml up -d --wait --wait-timeout 120

# 后端终端
uv run uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --workers 1
# 前端终端
npm --prefix frontend run dev

# 完整回归；或仅新增10项（无外部模型/Milvus依赖）
uv run pytest -q -p no:cacheprovider --basetemp .uv-cache/pytest-stream-final-fixed --tb=short
uv run pytest -q tests/test_stream.py -p no:cacheprovider --basetemp .uv-cache/pytest-stream-unit
npm --prefix frontend test
npm --prefix frontend run build
```

网页：新案精确查条，发送后先看到节点；在浏览器Network切Offline再恢复，应查询原turn_id。握手前断开时确认重发request_id不变。分析期间切案，返回原案查看引用和试算卡片；用轮次事件确认understand只有一次。
