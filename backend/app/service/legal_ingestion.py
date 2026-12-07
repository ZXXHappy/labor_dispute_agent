"""审核语料的 MySQL 持久化、受限异步向量化与独立全量验收。"""

import asyncio
from pathlib import Path
import time

import httpx
from sqlalchemy import select, text
from tenacity import AsyncRetrying, stop_after_attempt, wait_exponential_jitter

from ..config import Settings
from .blocking import BlockingIO
from .embedding_ingestion import EmbeddingCache, IngestionEmbedding, atomic_json
from .knowledge import V4KnowledgeBase, V4_FIELDS, V4_LENGTHS
from .legal_corpus import read_json
from .legal_storage import (
    initialize_parents,
    legal_engine,
    parent_document,
    provisions,
    upsert_parents,
    verified_corpus,
)


def pilot_selection(chunks):
    """复用已完成的 44 问实验完整法规，另覆盖非条文与部分废止单元。"""
    law_ids = set(read_json(Path("evaluation/chunk_size/protocol.json"))["law_ids"])
    chosen = {c["provision_id"] for c in chunks if c["law_id"] in law_ids}
    for predicate in [
        lambda c: c["unit_kind"] == "paragraph",
        lambda c: (
            c["law_id"] == "flk-ff80808177e75f88017800739d621b12"
            and c["locator"] == "article:32"
        ),
    ]:
        chosen.update(
            c["provision_id"] for c in [r for r in chunks if predicate(r)][:3]
        )
    return [c for c in chunks if c["provision_id"] in chosen]


def batches(rows):
    batch, size = [], 0
    for row in rows:
        length = len(row["text"].encode("utf-8"))
        if length > 7500:
            raise ValueError("单文本超过保守批次预算")
        if batch and (len(batch) >= 10 or size + length > 7500):
            yield batch
            batch, size = [], 0
        batch.append(row)
        size += length
    if batch:
        yield batch


async def ingest_corpus(root: Path, settings: Settings, *, pilot=False, workers=4):
    if settings.milvus_collection == "labor_law_v3_1024":
        raise ValueError("禁止新版流程写入 v3")
    if not 1 <= workers <= 4:
        raise ValueError("并发数必须为1至4")
    generation, catalog, parents, all_chunks = verified_corpus(root)
    state_path = root / "storage.json"
    identity = {
        "generation": generation,
        "collection": settings.milvus_collection,
        "dimension": settings.embedding_dimension,
        "model": settings.embedding_model,
        "parent_backend": "mysql",
        "database": settings.legal_mysql_database,
    }
    previous = read_json(state_path) if state_path.exists() else {}
    if previous and any(previous.get(k) != v for k, v in identity.items()):
        raise ValueError("持久化批次、数据库或集合不一致")
    if not pilot and previous.get("status") not in {
        "pilot_accepted",
        "building_full",
        "loaded",
        "accepted",
    }:
        raise ValueError("必须先完成本批次 MySQL+Milvus 演练验收")
    chunks = pilot_selection(all_chunks) if pilot else all_chunks
    ids = {c["provision_id"] for c in chunks}
    selected = [p for p in parents if p["provision_id"] in ids]
    for c in chunks:
        if any(len(c[k].encode("utf-8")) > n for k, n in V4_LENGTHS.items()):
            raise ValueError("子块超出 Milvus Schema 字节预算")
    state = {**identity, "status": "building_pilot" if pilot else "building_full"}
    atomic_json(state_path, state)
    started = time.perf_counter()
    engine = legal_engine(settings)
    try:
        await initialize_parents(engine, generation)
        await upsert_parents(engine, selected, generation)
    finally:
        await engine.dispose()
    pool = BlockingIO(workers)
    kb = None
    cache = EmbeddingCache(
        root / "embedding_cache_v2",
        settings.embedding_model,
        settings.embedding_dimension,
    )
    embedding = IngestionEmbedding(
        settings, cache, pool, root / "embedding_usage_v2.jsonl"
    )
    completed = 0
    try:
        kb = await pool.run(lambda: V4KnowledgeBase(settings, root, create=True))
        async with httpx.AsyncClient() as http:
            await kb.aopen(pool, http)
            try:
                existing = {
                    r["chunk_id"] for r in await pool.run(kb._query, "", ["chunk_id"])
                }
                expected = {c["chunk_id"] for c in chunks}
                if not existing.issubset(expected):
                    raise ValueError("集合含不属于本次语料的子块")
                todo = [c for c in chunks if c["chunk_id"] not in existing]
                jobs = iter(batches(todo))
                abort = asyncio.Event()

                async def worker():
                    nonlocal completed
                    while (
                        not abort.is_set() and (batch := next(jobs, None)) is not None
                    ):
                        try:
                            await process(batch)
                        except BaseException:
                            abort.set()
                            raise

                async def process(batch):
                    nonlocal completed
                    vectors = await embedding.embed([c["text"] for c in batch])
                    kb._check_vectors(vectors, len(batch))
                    rows = [
                        {**{k: c[k] for k in V4_FIELDS}, "dense": v}
                        for c, v in zip(batch, vectors)
                    ]
                    # 超时后服务端可能已写入，使用稳定主键 Upsert 重试不会增加逻辑实体。
                    async for attempt in AsyncRetrying(
                        stop=stop_after_attempt(3),
                        wait=wait_exponential_jitter(multiplier=1, max=8),
                        reraise=True,
                    ):
                        with attempt:
                            await kb.async_client.upsert(
                                collection_name=kb.collection,
                                data=rows,
                                timeout=settings.milvus_timeout,
                            )
                    completed += len(batch)
                    if completed % 500 < 10:
                        print(f"written {completed}/{len(todo)}", flush=True)

                # 单批失败时让已发出的付费请求完成并落缓存，不再派发新批次。
                results = await asyncio.gather(
                    *(worker() for _ in range(workers)), return_exceptions=True
                )
                for result in results:
                    if isinstance(result, BaseException):
                        raise result
                await pool.run(lambda: kb.client.flush(kb.collection, timeout=120))
            finally:
                await kb.aclose()
    finally:
        if kb:
            await pool.run(kb.close)
        await pool.aclose()
    state.update(
        status="pilot_loaded" if pilot else "loaded",
        parents=len(selected),
        chunks=len(chunks),
        last_run={
            "new_chunks": completed,
            "seconds": round(time.perf_counter() - started, 3),
            "embedding_retries": embedding.retries,
            "cache_corruptions_recovered": cache.corruptions,
        },
    )
    atomic_json(state_path, state)
    return state


async def audit_persistence(root: Path, settings: Settings, *, pilot=False):
    """独立遍历 MySQL 全表及 Milvus 实际可见实体，逐字段比对后才标记可用。"""
    generation, catalog, parents, chunks = verified_corpus(root)
    if pilot:
        chunks = pilot_selection(chunks)
        ids = {c["provision_id"] for c in chunks}
        parents = [p for p in parents if p["provision_id"] in ids]
    expected = {p["provision_id"]: p for p in parents}
    engine = legal_engine(settings)
    try:
        async with engine.connect() as conn:
            rows = (await conn.execute(select(provisions))).mappings().all()
            if len(rows) != len(expected) or {r["provision_id"] for r in rows} != set(
                expected
            ):
                raise ValueError("MySQL 父文档集合与审核目录不一致")
            for row in rows:
                doc = parent_document(row)
                p = expected[row["provision_id"]]
                if (
                    row["generation"] != generation
                    or doc.page_content != p["text"]
                    or doc.metadata != {k: v for k, v in p.items() if k != "text"}
                ):
                    raise ValueError("MySQL 正文、地域或批次不一致")
            resources = (
                (
                    await conn.execute(
                        text(
                            "SELECT DATA_LENGTH,INDEX_LENGTH FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_NAME=:name"
                        ),
                        {"name": provisions.name},
                    )
                )
                .mappings()
                .one()
            )
    finally:
        await engine.dispose()
    pool = BlockingIO(2)
    kb = None
    try:
        kb = await pool.run(lambda: V4KnowledgeBase(settings, root))
        actual = await pool.run(kb._query, "")
        expected_chunks = {c["chunk_id"]: {k: c[k] for k in V4_FIELDS} for c in chunks}
        if len(actual) != len(expected_chunks) or {
            r["chunk_id"] for r in actual
        } != set(expected_chunks):
            raise ValueError("Milvus 实体集合与审核目录不一致")
        if any(
            row != expected_chunks[row["chunk_id"]]
            or row["provision_id"] not in expected
            for row in actual
        ):
            raise ValueError("Milvus 正文/地域不一致或孤立子块")
        indexes = {
            name: kb.client.describe_index(kb.collection, name)
            for name in kb.client.list_indexes(kb.collection)
        }
        if any(
            i.get("state") != "Finished" or i.get("pending_index_rows")
            for i in indexes.values()
        ):
            raise ValueError("Milvus 索引尚未就绪")
        result = {
            "generation": generation,
            "pilot": pilot,
            "parents": len(parents),
            "chunks": len(actual),
            "mysql_table_bytes": dict(resources),
            "indexes": indexes,
            "collection_stats": kb.client.get_collection_stats(kb.collection),
            "all_records_equal": True,
        }
    finally:
        if kb:
            await pool.run(kb.close)
        await pool.aclose()
    state = read_json(root / "storage.json")
    state["status"] = "pilot_accepted" if pilot else "accepted"
    atomic_json(root / "storage.json", state)
    atomic_json(
        root / ("pilot_audit.json" if pilot else "persistence_audit.json"), result
    )
    return result
