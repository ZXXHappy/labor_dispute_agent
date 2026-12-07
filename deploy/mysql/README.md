# MySQL 8.4 LTS 部署

与既有 Milvus 共用 [Compose 项目](../milvus/compose.yaml)，使用独立服务、端口和具名卷。当前锁定官方 `mysql:8.4` 镜像摘要，实测服务器 8.4.13；升级时显式更新摘要并验证，不自动跨 LTS 升级。

## 启动

项目根目录复制 [.env.example](../../.env.example) 为未跟踪的 `.env`，设置独立强密码：

```dotenv
MYSQL_ROOT_PASSWORD=自行设置
LEGAL_MYSQL_USER=legal_app
LEGAL_MYSQL_PASSWORD=自行设置
LEGAL_MYSQL_HOST=127.0.0.1
LEGAL_MYSQL_PORT=13306
LEGAL_MYSQL_DATABASE=legal_knowledge
LEGAL_MYSQL_TEST_DATABASE=legal_knowledge_test
LEGAL_MYSQL_POOL_SIZE=4
EMBEDDING_RPM=600
EMBEDDING_TPM=1200000
```

不要提交真实密码或打印带密码的 Compose 渲染配置。当前开发环境只绑定 `127.0.0.1:13306`；本机 3306 无法绑定，故选择独立端口。

```powershell
docker compose --env-file .env -f deploy/milvus/compose.yaml up -d --no-deps --wait mysql
docker compose --env-file .env -f deploy/milvus/compose.yaml ps
uv sync --extra dev --locked
```

只启动/重启 MySQL 不重建 Milvus、etcd 或 MinIO。原服务的卷及端口未改。MySQL 使用 InnoDB、utf8mb4、256M buffer pool、100 连接上限、16M 数据包上限、健康检查及 `unless-stopped`。独立卷为 `labor-dispute-milvus_mysql`。

官方入口首次初始化 `legal_knowledge` 和非 root 应用账号，附加 [初始化脚本](init-test-db.sh) 创建隔离的 `legal_knowledge_test` 并授予该账号测试库权限。账号仅具有这两个数据库的权限，未授予全局管理权限；root 密码仅用于初始化/管理。修改 `.env` **不会自动修改已有卷中的账号和密码**，后续应通过 MySQL 管理操作显式改密，不要删卷重建。

未来案件业务另建数据库、表和授权；MySQL 服务和连接配置可复用，本轮没有创建案件表，也没有迁移 SQLite 案件或 Checkpoint。

## 父文档与入库

[legal_storage.py](../../backend/app/service/legal_storage.py) 使用 SQLAlchemy 异步引擎和 `mysql+asyncmy`，原生连接池、事务、MySQL Upsert。父表 `legal_provisions` 以 provision_id 为主键；law_id 索引、法名+条号规范键复合索引服务法规及精确查条。完整正文为 TEXT，常用地域/来源/定位独立列，灵活字段为 JSON。

ID 使用 ASCII/`ascii_bin`，并拒绝空白、非 ASCII 标识，防止大小写折叠及 PAD SPACE 歧义。generation 仅绑定审核批次，不是历史法规版本系统。独立批次检查拒绝意外混写。

```powershell
# 使用已经生成、门禁通过的同一份标准化语料。
uv run python -m backend.ingest validate
uv run python -m backend.ingest ingest --pilot
uv run python -m backend.ingest audit --pilot
uv run python -m backend.evaluate_legal_v4 --output evaluation/mysql_v4/pilot_retrieval.json
uv run python -m backend.ingest ingest
uv run python -m backend.ingest audit
uv run python -m backend.evaluate_legal_v4 --output evaluation/mysql_v4/full_retrieval.json
```

`ingest` 会产生实际 Embedding 费用；上述小批量为 881 父文档/884 子块。不要把正式服务的 MILVUS_COLLECTION 改为 v4：本阶段仍未发布运行接入。CLI 默认只针对独立 v4，并拒绝写入 v3。

MySQL 每 250 父文档一事务 Upsert；Embedding 每批最多 10 文本及 7500 UTF-8 字节，1～4 个工作任务。RPM 按匀速请求约束，TPM 按输入 UTF-8 字节保守预留，重试同样计数；这比按中文字符粗估 Token 更保守，不是逐 Token 精确计量。429、超时及临时服务错误最多 4 次，指数退避加抖动；401 等永久错误不重试。

文本缓存为原子替换的 NPZ，身份包含模型、维度、文本类型和完整输入，另验证向量校验和、维度及有限值。损坏文件删除后重新计算。重跑读取 Milvus 已存在的稳定 chunk_id，MySQL 原生 Upsert 保证逻辑无重复；远端提交后网络失败也能恢复。两库没有分布式事务，批次状态必须经独立全量验收才能变为 accepted。

## 测试与重启

```powershell
$env:NO_PROXY='localhost,127.0.0.1,::1'
uv run pytest -q -m 'not milvus and not mysql'
uv run pytest -q -m 'mysql or milvus'
docker compose --env-file .env -f deploy/milvus/compose.yaml restart mysql
```

测试数据库名称必须与正式法律库不同且以 `_test` 结尾。硬中断测试依赖之前验证过的真实文本向量缓存，不额外付费。常规模型调用测试使用本地受控服务；真实效果由 44 问回归提供。

停止服务保留卷：`docker compose --env-file .env -f deploy/milvus/compose.yaml stop mysql`。**不要用 `down -v` 代替重启**，它会删除持久化数据。

接口依据：[SQLAlchemy asyncmy](https://docs.sqlalchemy.org/en/20/dialects/mysql.html#asyncmy)、[MySQL 原生 Upsert](https://docs.sqlalchemy.org/en/20/dialects/mysql.html#insert-on-duplicate-key-update-upsert)、[MySQL 官方 Docker 说明](https://dev.mysql.com/doc/refman/8.4/en/docker-mysql-more-topics.html)。

## MySQL 业务库（第三阶段）

同一 MySQL 服务中新建 `labor_business`，非 root 账号 `labor_app` 仅获该库 SELECT/INSERT/UPDATE/DELETE。应用不执行 DDL、不复用法律库账号，不迁移 Checkpoint 内部表。

在项目根目录 `.env` 设置独立密码及配置：

```dotenv
BUSINESS_MYSQL_DATABASE=labor_business
BUSINESS_MYSQL_USER=labor_app
BUSINESS_MYSQL_PASSWORD=
BUSINESS_MYSQL_POOL_SIZE=4
CHECKPOINT_DB_PATH=./data/cases.sqlite3
```

已有部署先停止业务写入，再执行：

```powershell
uv run python -m backend.migrate_business --bootstrap --source data/cases.sqlite3
```

`--bootstrap` 使用 Docker 容器内管理连接执行 SQLAlchemy 原生 MySQL DDL、必要索引及限定授权。全新空部署使用 `--bootstrap-only`，不需要伪造旧 SQLite 文件。迁移在单个目标事务中 Upsert，不覆盖已有主键内容，随后比较全部表规范 JSON 摘要；任何数量或字段不同均回滚。发布后不要将陈旧 SQLite 表当增量同步源覆盖 MySQL。

业务 ID/幂等键使用 `utf8mb4_0900_bin`（NO PAD），保留大小写和尾随空格差异；时间戳保留原 ISO 字符串。消息、事实、事实纠正及历史分析原本位于 LangGraph State，继续由同一 SQLite Checkpoint 恢复，未重复建立消息/事实表。

服务使用一个 worker。每个进程生命周期创建自己的 AsyncEngine；每个异步 ORM Session 有独立事务，退出提交/回滚；停机 await dispose。不要跨 `asyncio.run` 共享 asyncmy 引擎，不在线程池中执行数据库协程。

业务测试使用独立 `labor_business_test/labor_test`。在本地 `.env` 设置 `BUSINESS_MYSQL_TEST_PASSWORD` 后初始化：

```powershell
@'
from dataclasses import replace
import os
from backend.app.config import Settings
from backend.migrate_business import bootstrap
bootstrap(replace(Settings(), business_mysql_database="labor_business_test", business_mysql_user="labor_test", business_mysql_password=os.environ["BUSINESS_MYSQL_TEST_PASSWORD"]))
'@ | uv run python -
uv run pytest tests/test_phase3.py -q -p no:cacheprovider --basetemp=data/test-local-phase3
```

测试只清理限定 `_test` 业务库的四张表，不删除正式数据。备份位于 Git 忽略的 `data/backups/phase3/`。不要删除具名卷或仍活动的 SQLite Checkpoint。实际发布结果见 [第三阶段报告](../../docs/KNOWLEDGE_UPGRADE_PHASE3.md)。
