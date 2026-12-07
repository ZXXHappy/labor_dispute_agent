# 持久化轮次、请求去重与结果发布

## 数据与执行边界

在同一个CASE_DB_PATH增量新增两张SQLAlchemy业务表，不ALTER旧表，不修改LangGraph内部表：

- `case_turns`：turn_id主键；request_id唯一；规范化请求的SHA256指纹；case_id；pending/running/succeeded/failed；last_stage；成功的checkpoint_id、facts_version；校验后的完整响应；安全错误码与时间。
- `case_commits`：每案一行，指向可见的checkpoint_id及其turn_id/facts_version。facts_version使用成功turn_id作为版本标识；接入旧案时用原checkpoint_id作为初始版本。

ORM每次操作使用独立短事务与有界线程池。案件级锁仍覆盖整轮编排；图、模型、工具等待不持有ORM事务。七节点图与单次analyze契约保留。

### 去重

先以SQLite唯一约束和INSERT ON CONFLICT DO NOTHING预留轮次，之后才创建新案件、执行图。同request_id的并发提交只有预留成功者执行图。预留事务可跨连接去重，不依赖内存请求缓存。请求指纹包括原请求case_id（省略/null为None）与strip后的message；显式case_id不同也视为不同请求。首次新案重发应继续省略case_id，不把新生成的case_id补回同一请求。

不提供request_id的旧客户端仍可调用，每次生成新ID并持久化；不会把两个有意发送的相同消息自动合并。需要重试保证的客户端应在首次提交前生成并保存request_id。

### 草稿与提交

1. pending等待案件锁；取得锁后running/prepare。
2. 先保存案件元数据，采用已发布状态作为本轮事实/目标/计算参数的基线；历史用户消息保留，未发布助手草稿不作为历史输入。
3. 使用官方Runnable异步回调，持久化实际进入的understand/retrieve/choose_tools/tools/collect_tools/analyze/record阶段。Checkpoint仍可逐步写入草稿事实和结果。
4. 图结束后取实际Checkpoint ID，进入validate_response，用CaseTurnResponse校验本轮消息、分析、工具和引用的完整响应。
5. 校验成功后进入commit_result，在**同一个ORM事务**中保存成功响应、将轮次标为succeeded/committed，并更新case_commits指针。发布失败时事务回滚，旧指针保持不变。
6. 案件详情从已发布Checkpoint读取facts/question/result；失败用户消息可见，带turn_id的助手消息只有对应轮次succeeded才可见。下一轮先恢复已发布事实，再由理解模型处理用户尚未回复的陈述，避免直接继承失败草稿。

失败保存last_stage与execution_failed，不记录原始异常文本；取消为cancelled。同步写入已开始时，等本次短写结束再放锁，包括预留期间取消。启动时将遗留pending/running标为failed/interrupted，不自动重放。失败后重发相同request_id只查询原失败轮；若用户明确重试执行，应生成新request_id。

旧案无case_commits时只采用未带新turn_id、且图已完成并有结果的旧Checkpoint；旧字典消息兼容保留。首次续聊在图执行前固定该指针。旧状态若已发生“新事实配旧结果”，读取最近一次完成结果，不直接公开其部分更新。

发布事务与Checkpoint存储不是跨连接原子事务：图可能已完成而发布未成功，但此时结果仍是草稿，不会冒充成功结果。当前仍限单进程、单worker；没有自动任务恢复、跨进程案件锁或前端重试队列。

## HTTP契约

`POST /api/case-turns`增加可选request_id（1–200字符，不能全空白）：

```json
{"message":"我工作三年，被辞退了，能拿多少钱？","request_id":"client-generated-uuid"}
```

- 首次调用等待执行；成功200，原case_id/messages/facts/question/result/analysis/articles/suggestions字段保留，增加turn_id/request_id/status=succeeded。
- 相同ID、相同输入：pending/running返回202及已有轮次；succeeded返回200及保存的原成功响应；failed返回200及已有失败状态，不再执行。
- 相同ID、不同输入：409，`{"detail":"request_id 已用于不同的请求"}`。
- 首次执行失败保留原502/504/500等错误格式，通过`X-Turn-ID`响应头查询轮次；不会把原错误响应变成成功。

`GET /api/turns/{turn_id}`返回200：turn_id、request_id、case_id、status、last_stage、checkpoint_id、facts_version、error_code、created_at、updated_at、response。仅成功轮次有response及提交版本；不存在返回404。

## 验收结果

完整回归：**126 passed in 75.80s**，保留原115项，新增[test_turns.py](../tests/test_turns.py)的11项；111项离线，15项连接真实Milvus，模型/embedding/rerank使用mock。新验收使用真实LangGraph、AsyncSqliteSaver、SQLAlchemy与ASGI接口，模型在Event处可控暂停；本轮不重复真实千问或MCP计算联调。

| 场景 | 实际图执行与消息数 | 结果 |
| --- | --- | --- |
| 已有案件并发重复提交5次，再成功重发 | 本轮图只执行1次；消息2→4，成功后重发不增加 | 通过 |
| 首次无case_id并发重复提交5次，再成功重发 | 只有1个案件、1个轮次、1次图执行、2条消息 | 通过 |
| 同ID不同内容/不同case_id | 409；图执行数不增加 | 通过 |
| 事实已更新、生成失败 | 草稿工龄两年半，详情仍三年及旧分析；基线成功+失败共2次图、3条消息；同ID失败重发不增加；新ID明确重试后累计3次图、5条消息 | 通过 |
| 图完成但响应校验失败 | 草稿4条消息，详情只显示旧成功消息及新用户共3条；旧事实/分析保持；新ID成功后5条消息，非法AI草稿不进入新历史 | 通过 |
| 发布事务失败 | 已flush的轮次成功字段与发布指针一同回滚；轮次随后标failed，详情仍旧事实与分析 | 通过 |
| 跨连接同时预留 | 4个竞争者仅1个预留成功，尚未创建案件、未执行图 | 通过 |
| 服务重建后重发 | 保存的成功响应一致；禁止执行图的替身未被调用，消息仍2条 | 通过 |
| 排队/预留期间取消及启动恢复 | 不遗留本进程孤立pending；中断轮次标failed/interrupted，保留最后阶段，不自动执行图 | 通过 |
| 旧库增量采用 | 原表及Checkpoint数据不变；旧部分更新不会覆盖最近已完成结果 | 通过 |

事务故障测试最初在before_commit观察TurnRecord.dirty未触发（查询发布指针时它已被autoflush）；改为在发布指针提交处注入异常后，确认事务内已flush的成功字段也被回滚。正式完整回归结果如上。

### 当前实际数据库

先备份到[data/backups/cases-before-turns-20261205T153727Z.sqlite3](../data/backups/cases-before-turns-20261205T153727Z.sqlite3)。实测见[turn_persistence_validation.json](../evaluation/turn_persistence_validation.json)：

- 之前：cases、checkpoints、writes及SQLite内部sqlite_sequence。
- 之后：增加case_turns、case_commits，保留上述所有表；两张新表当前为空，不伪造旧轮次记录。
- 原7个案件、162条Checkpoint、376条writes的全部行/BLOB指纹与原表结构、索引不变。
- 新应用实例的7案HTTP详情与切换前完全一致；integrity_check=ok、foreign_key_check为空。
- 实际8000后端已重启加载新代码，7案详情可读，新轮次查询入口可访问；未向真实案件追加消息，没有发送模型或MCP请求。

## 修改文件

- [model/case.py](../backend/app/model/case.py)：两张新增业务表。
- [schema/case.py](../backend/app/schema/case.py)：可选request_id、成功响应新增字段及轮次状态响应。
- [service/cases.py](../backend/app/service/cases.py)：预留、冲突、状态阶段、事务发布、草稿隔离、取消与历史恢复。
- [service/workflow.py](../backend/app/service/workflow.py)：阶段异步回调、消息turn_id、已提交事实基线、指定Checkpoint读取与旧完成状态采用。
- [dependencies.py](../backend/app/dependencies.py)：启动时标记中断轮次。
- [routes.py](../backend/app/api/routes.py)、[exceptions.py](../backend/app/exceptions.py)：查询端点、202/409/404及失败轮次响应头。
- [test_turns.py](../tests/test_turns.py)：11项新增验收；[test_case_concurrency.py](../tests/test_case_concurrency.py)、[test_database.py](../tests/test_database.py)、[test_exceptions.py](../tests/test_exceptions.py)适配持久化预留和新增表，保留原业务断言。
- [README.md](../README.md)、[PROJECT_GUIDE.md](PROJECT_GUIDE.md)、本文及数据库验证JSON。

## 本地复现

以下每条命令执行目录均为`D:\work\labor_dispute_agent`：

```powershell
Set-Location D:\work\labor_dispute_agent
uv sync --extra dev --locked

# 新增11项，不需要Milvus或远程模型
uv run pytest -q tests/test_turns.py -p no:cacheprovider --basetemp .uv-cache/pytest-turns

# 完整126项，需要Milvus；真实模型使用mock
docker compose -f deploy/milvus/compose.yaml up -d --wait --wait-timeout 120
uv run pytest -q -p no:cacheprovider --basetemp .uv-cache/pytest-turns-final --tb=short

# 单worker启动；首次启动只增量建表，不需要重新入库
uv run uvicorn backend.app.main:app --host 127.0.0.1 --port 8000 --workers 1

# 使用固定request_id演示成功后重发；只在明确需要真实模型试调用时执行
$turnPayload = @{ message = '我工作三年，被辞退了，能拿多少钱？'; request_id = 'manual-turn-example-001' } | ConvertTo-Json
$savedTurn = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/case-turns -ContentType 'application/json; charset=utf-8' -Body ([System.Text.Encoding]::UTF8.GetBytes($turnPayload))
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/turns/$($savedTurn.turn_id)"
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/case-turns -ContentType 'application/json; charset=utf-8' -Body ([System.Text.Encoding]::UTF8.GetBytes($turnPayload))
```
