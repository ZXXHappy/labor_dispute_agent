# 第2步：单进程案件级并发

执行目录：`D:\work\labor_dispute_agent`。范围到案件级锁与回归验收；保持现有API、七节点图、数据库结构、参数校验、工具结果和引用契约。

## 1. 第1步收尾

先查看git状态、[ASYNC_STEP1.md](ASYNC_STEP1.md)、[async_live_validation.json](../evaluation/async_live_validation.json)及当前源码。工作目录已有多项暂存和未跟踪修改，未重置、暂存或提交这些工作。

已有结果完整，直接引用：

- 第1步完整回归107项通过，59.60秒；最终分类为92项离线、15项真实Milvus及mock模型。
- 7个旧案首次切换恢复一致；另起实际服务实例后，7案消息、分析、工具历史仍与最新快照一致，正常退出时Saver、Milvus、HTTP、模型客户端及线程池全部关闭。
- 真实千问分析等待期间，health/list分别7.28/10.15ms返回200；真实异步MCP先返回27000元，修正工龄后返回22500元。
- 浏览器恢复旧案、新增轮次和22500元远程卡片、参数、来源的检查已记在第1步报告第4节。JSON记录真实服务和重启结果，浏览器描述以该报告为准。

本轮没有缺少结果的第1步检查，因此未重复真实模型、MCP或浏览器联调；以下新增验收使用可控模型、真实LangGraph和临时SQLite，不向有效旧案追加消息。

## 2. 锁范围与回收

改动前[CaseService.turn](../backend/app/service/cases.py)用一把全局asyncio.Lock保护所有案件，模型等待时其他案件也等待。

当前CaseService在同一事件循环内维护`dict[case_id, _CaseLock]`，每项包含asyncio.Lock与使用者计数。计数包含持锁者和等待者；登记、增减计数和删除都没有await，不会在事件循环中交叉执行。新案在进入锁之前生成独立UUID，随后与续案遵循同一锁流程。

每个案件锁保护以下完整范围：

1. 续案存在性检查（ORM短读）。
2. 保存案件元数据（ORM短写，仍在模型前提交）。
3. `await Analyzer.run_turn`：图读取该案原状态，执行七节点，等待图与Checkpoint保存结束。
4. `await get_case`：再次读取元数据、最新图状态，恢复消息和工具历史。
5. 组装本轮响应后释放锁。

不同case_id可同时执行上述流程。同案第二轮只有在第一轮读写和响应组装全部完成后才能进入，避免返回第一轮时读到第二轮状态。独立的详情、列表及单次无状态analyze不获取案件锁。

`_case_lock`在finally里减少计数；正常返回、异常和等待者取消都走相同清理。当还有等待者时保留同一锁，计数为零才移除，不永久累积已访问的case_id。

`_save_turn`单独处理同步ORM无法中止的边界：短写在线程池中开始后，即使请求取消或重复取消，也等该次写入完成或失败再释放案件锁，并向调用方保留CancelledError。这样下一轮不会与尚未完成的提交交叉。模型处取消仍由LangGraph取消并清理当前执行，再退出锁。

数据库事务仍是原来的每个仓储方法一个Session/事务，在线程调用内创建、使用、提交/回滚、关闭；模型、工具和排队等待不持有ORM事务。Saver继续按图步骤短暂访问连接，没有新增整轮数据库事务，也没有承诺失败整轮回滚。

仅保证单进程、同一lifespan创建的CaseService实例内的案件顺序。未增加跨进程锁、队列或幂等机制。

## 3. 实际验收

新增[test_case_concurrency.py](../tests/test_case_concurrency.py)，7个测试函数、参数展开8个用例。使用asyncio.Event控制模型暂停，使用真实七节点图、AsyncSqliteSaver及ORM临时库；没有用固定sleep判断三项业务验收。

| 验收 | 测试与观察 | 结果 |
| --- | --- | --- |
| A暂停时B也执行 | `test_different_cases_enter_model_and_finish_independently`：A进入模型后停在Event；B也进入模型并完成响应，此时A仍未释放；两案事实互不混入 | 通过 |
| 同案第二轮等待保存并继承事实 | `test_same_case_waits_for_checkpoint_and_reads_updated_facts`：第一轮暂停，第二轮已登记为等待者但未进模型；释放后实际读取Checkpoint确认第一轮AI消息和“三年”已保存；第二轮的结构化模型输入实际包含“三年”，最终同时保留一万元工资，历史为6条消息且顺序正确 | 通过 |
| 失败后同案可继续 | `test_failed_turn_releases_case_to_already_waiting_next_turn`：第一轮在模型处可控失败；已排队第二轮执行成功，事实更新为“两年半”，失败用户消息仍保存，锁表最终为空 | 通过 |
| 等待者取消 | 三个同案轮次，一个持锁、两个等待；取消其中等待者后计数3→2，持锁者与幸存等待者仍使用同一锁；取消消息未入历史，全部结束后回收 | 通过 |
| 持锁者取消 | 模型处取消当前轮；排队下一轮仍成功并更新事实，锁回收 | 通过 |
| 提交中重复取消 | 同步写停在threading.Event；重复取消持锁任务，下一轮仍不能写；释放后分别验证写成功/写失败两种情况，取消继续向外传播，下一轮可执行 | 2项通过 |
| 缺失案件 | 连续10个不存在的case_id均返回原CaseNotFoundError，锁表每次归零 | 通过 |

首轮定向执行7项通过，1项测试错误地把LangChain原生消息角色`ai`断言为`assistant`；修正该测试断言后，完整回归 **115 passed in 70.17s**。其中原107项全部通过，新增8项全部通过；按现有标记为100项离线、15项真实Milvus（聊天、embedding、排序使用mock）。没有把这些测试称为本轮真实千问/MCP联调。

## 4. 修改文件

- [cases.py](../backend/app/service/cases.py)：以case_id登记/等待/回收案件锁，短ORM写取消时等待完成；其余业务顺序保留。
- [test_case_concurrency.py](../tests/test_case_concurrency.py)：三项验收与取消、异常、回收测试。
- [ASYNC_STEP1.md](ASYNC_STEP1.md)：第1步收尾核对，保留原实测记录及历史锁描述。
- [README.md](../README.md)、[PROJECT_GUIDE.md](PROJECT_GUIDE.md)、本文：当前锁范围、测试统计、限制与命令。

## 5. 本地复现

以下每条命令执行目录均为`D:\work\labor_dispute_agent`。

```powershell
Set-Location D:\work\labor_dispute_agent

# 依赖未变化；新环境同步已有锁文件
uv sync --extra dev --locked

# 仅复现三个业务验收（不需要Milvus或远程模型）
uv run pytest -q tests/test_case_concurrency.py -k "different_cases or same_case or failed_turn" -p no:cacheprovider --basetemp .uv-cache/pytest-case-concurrency-core

# 全部8项案件锁测试（不需要Milvus或远程模型）
uv run pytest -q tests/test_case_concurrency.py -p no:cacheprovider --basetemp .uv-cache/pytest-case-concurrency

# 完整回归需要现有Milvus；此次已运行并通过115项
docker compose -f deploy/milvus/compose.yaml up -d --wait --wait-timeout 120
uv run pytest -q -p no:cacheprovider --basetemp .uv-cache/pytest-case-concurrency-all --tb=short

# 启动后端；已有未启用reload的后端需在原终端停止后重启以加载新代码
# 使用单worker；本轮案件锁不跨进程
uv run uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

不需要重新入库或迁移SQLite。当前实际服务未在本轮重复重启，重启恢复和浏览器结论沿用已核对的第1步记录。
