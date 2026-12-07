"""法律父文档 MySQL 表与 SQLAlchemy 原生批量操作；与案件库隔离。"""

import json
from pathlib import Path

from langchain_core.documents import Document
from sqlalchemy import Column, Index, Integer, JSON, MetaData, Table, Text, select
from sqlalchemy.dialects.mysql import CHAR, VARCHAR, insert
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import create_async_engine

from ..exceptions import KnowledgeServiceError
from .legal_corpus import digest, read_json, validate_corpus, validate_evidence
from .law_parser import _number_key

STORE_BATCH = 250
metadata = MetaData()
provisions = Table(
    "legal_provisions",
    metadata,
    Column(
        "provision_id",
        CHAR(64, charset="ascii", collation="ascii_bin"),
        primary_key=True,
    ),
    Column(
        "law_id", VARCHAR(128, charset="ascii", collation="ascii_bin"), nullable=False
    ),
    Column(
        "generation", CHAR(64, charset="ascii", collation="ascii_bin"), nullable=False
    ),
    Column("text", Text, nullable=False),
    Column(
        "text_sha256", CHAR(64, charset="ascii", collation="ascii_bin"), nullable=False
    ),
    *[
        Column(name, VARCHAR(length), nullable=False)
        for name, length in {
            "law_name": 256,
            "short_title": 256,
            "article_number": 40,
            "number_key": 40,
            "unit_kind": 32,
            "locator": 128,
            "label": 128,
            "chapter": 512,
            "section": 512,
            "law_type": 64,
            "region_level": 16,
            "province": 64,
            "city": 64,
            "source_url": 2048,
            "source_file": 256,
        }.items()
    ],
    Column("article_index", Integer, nullable=False),
    Column("extra", JSON, nullable=False),
    Index("ix_legal_law", "law_id"),
    Index("ix_legal_exact_article", "law_name", "number_key"),
    mysql_engine="InnoDB",
    mysql_charset="utf8mb4",
    mysql_collate="utf8mb4_0900_as_cs",
)


def verified_corpus(root: Path):
    catalog = read_json(root / "catalog.json")
    parents = read_json(root / "provisions.json")
    chunks = [
        json.loads(line)
        for line in (root / "chunks.jsonl").read_text("utf-8").splitlines()
    ]
    validate_corpus(catalog, parents, chunks)
    validate_evidence(catalog, root)
    generation = digest(
        "".join(
            digest((root / name).read_bytes())
            for name in [
                "catalog.json",
                "provisions.json",
                "chunks.jsonl",
                "issues.jsonl",
            ]
        )
    )
    return generation, catalog, parents, chunks


def legal_engine(settings):
    if (
        not settings.legal_mysql_user
        or settings.legal_mysql_user == "root"
        or not settings.legal_mysql_password
    ):
        raise ValueError("法律库需要独立的非 root MySQL 应用账号")
    if not 1 <= settings.legal_mysql_pool_size <= 16:
        raise ValueError("法律库连接池大小必须在 1 到 16 之间")
    url = URL.create(
        "mysql+asyncmy",
        username=settings.legal_mysql_user,
        password=settings.legal_mysql_password,
        host=settings.legal_mysql_host,
        port=settings.legal_mysql_port,
        database=settings.legal_mysql_database,
        query={"charset": "utf8mb4"},
    )
    return create_async_engine(
        url,
        pool_size=settings.legal_mysql_pool_size,
        max_overflow=0,
        pool_pre_ping=True,
        pool_recycle=1800,
        pool_timeout=30,
        connect_args={"connect_timeout": 15},
        hide_parameters=True,
    )


async def initialize_parents(engine, generation):
    async with engine.begin() as conn:
        await conn.run_sync(metadata.create_all)
        actual = set(
            (await conn.execute(select(provisions.c.generation).distinct())).scalars()
        )
        if actual - {generation}:
            raise ValueError("MySQL 已有其他审核批次，禁止隐式覆盖")


async def upsert_parents(engine, parents, generation):
    # ascii_bin 区分大小写；标识只允许受控 ASCII 且无空白，避免 PAD SPACE 比较歧义。
    for parent in parents:
        for key in ("provision_id", "law_id"):
            value = parent[key]
            if (
                not value
                or not value.isascii()
                or any(char.isspace() for char in value)
            ):
                raise ValueError("法规标识必须为无空白 ASCII")
    columns = set(provisions.c.keys()) - {"generation", "extra", "number_key"}
    for start in range(0, len(parents), STORE_BATCH):
        rows = [
            {
                **{k: p[k] for k in columns},
                "generation": generation,
                "number_key": _number_key(p["article_number"]),
                "extra": {k: v for k, v in p.items() if k not in columns},
            }
            for p in parents[start : start + STORE_BATCH]
        ]
        statement = insert(provisions).values(rows)
        statement = statement.on_duplicate_key_update(
            **{
                c.name: statement.inserted[c.name]
                for c in provisions.c
                if c.name != "provision_id"
            }
        )
        async with engine.begin() as conn:
            await conn.execute(statement)


def parent_document(row):
    meta = {
        k: v
        for k, v in row.items()
        if k not in {"text", "generation", "number_key", "extra"}
    }
    return Document(page_content=row["text"], metadata={**row["extra"], **meta})


async def recover_parents(engine, ids, generation):
    """IN 批量查询后按检索顺序恢复；缺失父文档是完整性错误。"""
    ids = list(dict.fromkeys(ids))
    found = {}
    async with engine.connect() as conn:
        for start in range(0, len(ids), STORE_BATCH):
            rows = (
                await conn.execute(
                    select(provisions).where(
                        provisions.c.provision_id.in_(ids[start : start + STORE_BATCH]),
                        provisions.c.generation == generation,
                    )
                )
            ).mappings()
            found.update((r["provision_id"], parent_document(r)) for r in rows)
    if set(found) != set(ids):
        raise KnowledgeServiceError("MySQL 缺失本批次父文档")
    return [found[pid] for pid in ids]


def sql_region(province=None, city=None):
    from sqlalchemy import and_, or_
    from .knowledge import region_filter
    region_filter(province, city)
    clauses = [provisions.c.region_level == "national"]
    if province:
        clauses.append(and_(provisions.c.region_level == "provincial", provisions.c.province == province))
    if city:
        clauses.append(and_(provisions.c.region_level == "municipal", provisions.c.province == province,
                            provisions.c.city == city))
    return or_(*clauses)


async def exact_parents(engine, generation, title, number, source_file=None, *, province=None, city=None):
    query = select(provisions).where(
        provisions.c.generation == generation,
        provisions.c.law_name == title,
        provisions.c.number_key == _number_key(number),
        sql_region(province, city),
    )
    if source_file:
        query = query.where(provisions.c.source_file == source_file)
    async with engine.connect() as conn:
        return [
            parent_document(r)
            for r in (
                await conn.execute(query.order_by(provisions.c.provision_id))
            ).mappings()
        ]
