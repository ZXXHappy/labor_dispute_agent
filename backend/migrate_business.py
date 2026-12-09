"""停止业务写入后备份、幂等迁移并逐字段核对；不迁移 LangGraph 内部表。"""

import argparse
import asyncio
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess

from sqlalchemy import select
from sqlalchemy.dialects import mysql
from sqlalchemy.dialects.mysql import insert
from sqlalchemy.schema import CreateIndex, CreateTable

from backend.app.config import Settings
from backend.app.database import Database
from backend.app.model.case import Base
from backend.app.service.embedding_ingestion import atomic_json


def bootstrap(settings):
    """仅部署命令使用容器内 root；应用账号仅限指定业务库 CRUD。"""
    name, user = settings.business_mysql_database, settings.business_mysql_user
    if (
        not all(re.fullmatch(r"[a-zA-Z0-9_]+", value) for value in (name, user))
        or user == "root"
    ):
        raise ValueError("数据库名及应用账号无效")
    if (
        not settings.business_mysql_password
        or name == settings.legal_mysql_database
        or user == settings.legal_mysql_user
    ):
        raise ValueError("业务库需要独立数据库、独立账号及非空密码")
    password = settings.business_mysql_password.replace("\\", "\\\\").replace("'", "''")
    grant_name = name.replace("_", "\\_")
    sql = [
        f"CREATE DATABASE IF NOT EXISTS `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_as_cs;",
        f"CREATE USER IF NOT EXISTS '{user}'@'%' IDENTIFIED BY '{password}';",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON `{grant_name}`.* TO '{user}'@'%';",
        f"USE `{name}`;",
    ]
    for table in Base.metadata.sorted_tables:
        sql.append(
            str(CreateTable(table, if_not_exists=True).compile(dialect=mysql.dialect()))
            + ";"
        )
    # 已有库的索引不重复创建；迁移核验还会检查实际数据。
    sql.append(
        "SELECT TABLE_NAME FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE();"
    )
    run = subprocess.run(
        [
            "docker",
            "exec",
            "-i",
            "labor-dispute-milvus-mysql-1",
            "sh",
            "-c",
            'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql -uroot --default-character-set=utf8mb4',
        ],
        input="\n".join(sql).encode(),
        capture_output=True,
    )
    if run.returncode:
        raise RuntimeError("MySQL 业务库部署失败（已隐藏连接信息）")
    query = f"SELECT TABLE_NAME,INDEX_NAME FROM information_schema.STATISTICS WHERE TABLE_SCHEMA='{name}';"
    existing = subprocess.run(
        [
            "docker",
            "exec",
            "-i",
            "labor-dispute-milvus-mysql-1",
            "sh",
            "-c",
            'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql -uroot -N -B',
        ],
        input=query.encode(),
        capture_output=True,
    )
    if existing.returncode:
        raise RuntimeError("业务索引检查失败")
    indexes = {
        tuple(line.split("\t")) for line in existing.stdout.decode().splitlines()
    }
    additions = [
        str(CreateIndex(index).compile(dialect=mysql.dialect())) + ";"
        for table in Base.metadata.sorted_tables
        for index in table.indexes
        if (table.name, index.name) not in indexes
    ]
    if additions:
        result = subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                "labor-dispute-milvus-mysql-1",
                "sh",
                "-c",
                'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql -uroot',
            ],
            input=(f"USE `{name}`;\n" + "\n".join(additions)).encode(),
            capture_output=True,
        )
        if result.returncode:
            raise RuntimeError("业务索引初始化失败")


def snapshot(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise ValueError("备份已存在，拒绝覆盖")
    with closing(
        sqlite3.connect(f"file:{source.resolve().as_posix()}?mode=ro", uri=True)
    ) as src:
        with closing(sqlite3.connect(destination)) as dst:
            src.backup(dst)
            if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("SQLite 备份完整性校验失败")


def source_rows(path):
    result = {}
    with closing(
        sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    ) as conn:
        conn.row_factory = sqlite3.Row
        actual = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if (
            actual
            - set(Base.metadata.tables)
            - {"checkpoints", "writes", "sqlite_sequence"}
        ):
            raise ValueError("发现未评估的业务表，停止迁移")
        for table in Base.metadata.sorted_tables:
            if table.name not in actual:
                result[table.name] = []
                continue
            rows = [dict(r) for r in conn.execute(f'SELECT * FROM "{table.name}"')]
            for row in rows:
                for col in table.c:
                    if col.type.__class__.__name__ == "JSON" and isinstance(
                        row[col.name], str
                    ):
                        row[col.name] = json.loads(row[col.name])
            result[table.name] = rows
    return result


def digest(rows):
    return hashlib.sha256(
        json.dumps(
            sorted(rows, key=lambda r: json.dumps(r, sort_keys=True)),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


async def migrate(source, backup, output, settings):
    snapshot(source, backup)
    rows = source_rows(backup)
    db = Database(settings)
    try:
        await db.initialize()
        async with db.engine.begin() as conn:
            for table in Base.metadata.sorted_tables:
                # 索引使用 ORM 原生定义，应用运行不需要 CREATE 权限。
                for start in range(0, len(rows[table.name]), 100):
                    statement = insert(table).values(
                        rows[table.name][start : start + 100]
                    )
                    pk = next(iter(table.primary_key)).name
                    await conn.execute(
                        statement.on_duplicate_key_update(
                            **{pk: getattr(statement.inserted, pk)}
                        )
                    )
            report = {}
            for table in Base.metadata.sorted_tables:
                actual = [
                    dict(r) for r in (await conn.execute(select(table))).mappings()
                ]
                if digest(actual) != digest(rows[table.name]):
                    raise ValueError(f"迁移内容不一致：{table.name}，全部回滚")
                report[table.name] = {"count": len(actual), "sha256": digest(actual)}
        atomic_json(
            output,
            {
                "status": "verified",
                "database": settings.business_mysql_database,
                "backup": str(backup),
                "tables": report,
                "checkpoint": "retained_sqlite",
            },
        )
    finally:
        await db.engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("data/cases.sqlite3"))
    parser.add_argument("--backup", type=Path)
    parser.add_argument(
        "--output", type=Path, default=Path("evaluation/phase3/business_migration.json")
    )
    parser.add_argument("--bootstrap", action="store_true")
    parser.add_argument(
        "--bootstrap-only",
        action="store_true",
        help="仅为新部署建库建表，不迁移 SQLite",
    )
    args = parser.parse_args()
    settings = Settings()
    if args.bootstrap or args.bootstrap_only:
        bootstrap(settings)
    if args.bootstrap_only:
        print("业务库 Schema 已初始化，未迁移或删除任何数据")
        raise SystemExit(0)
    backup = args.backup or Path("data/backups/phase3") / (
        datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f") + ".sqlite3"
    )
    asyncio.run(migrate(args.source, backup, args.output, settings))
