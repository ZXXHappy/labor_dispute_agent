"""MySQL 父文档真实集成与地域过滤回归；不触碰案件 SQLite。"""

from copy import deepcopy
from dataclasses import replace
import os
from pathlib import Path

from sqlalchemy import delete, event, func, select
import pytest

from backend.app.config import Settings
from backend.app.exceptions import KnowledgeServiceError
from backend.app.service.legal_corpus import read_json
from backend.app.service.legal_storage import (
    initialize_parents,
    legal_engine,
    provisions,
    recover_parents,
    upsert_parents,
    exact_parents,
)
from backend.app.service.knowledge import region_filter


@pytest.mark.mysql
async def test_mysql_upsert_order_batch_query_binary_ids_transaction_and_pool():
    settings = replace(
        Settings(),
        legal_mysql_database=os.getenv(
            "LEGAL_MYSQL_TEST_DATABASE", "legal_knowledge_test"
        ),
    )
    assert settings.legal_mysql_database.endswith("_test")
    assert settings.legal_mysql_database != Settings().legal_mysql_database
    engine = legal_engine(settings)
    generation = "a" * 64
    parents = read_json(Path("data/legal_v4/provisions.json"))[:300]
    try:
        await initialize_parents(engine, generation)
        await upsert_parents(engine, parents, generation)
        await upsert_parents(engine, parents, generation)
        invalid_id = deepcopy(parents[0])
        invalid_id["law_id"] += " "
        with pytest.raises(ValueError, match="ASCII"):
            await upsert_parents(engine, [invalid_id], generation)
        async with engine.connect() as conn:
            assert await conn.scalar(
                select(func.count()).select_from(provisions)
            ) == len(parents)
        calls = []

        def count_query(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                calls.append(statement)

        event.listen(engine.sync_engine, "before_cursor_execute", count_query)
        ids = [
            parents[9]["provision_id"],
            parents[2]["provision_id"],
            parents[9]["provision_id"],
        ]
        docs = await recover_parents(engine, ids, generation)
        assert [d.metadata["provision_id"] for d in docs] == [ids[0], ids[1]] and len(
            calls
        ) == 1
        event.remove(engine.sync_engine, "before_cursor_execute", count_query)
        with pytest.raises(KnowledgeServiceError):
            await recover_parents(engine, ["0" * 64], generation)
        variant = deepcopy(parents[0])
        variant["provision_id"] = variant["provision_id"].upper()
        await upsert_parents(engine, [variant], generation)
        assert (
            len(
                await recover_parents(
                    engine,
                    [parents[0]["provision_id"], variant["provision_id"]],
                    generation,
                )
            )
            == 2
        )
        with pytest.raises(RuntimeError):
            async with engine.begin() as conn:
                await conn.execute(delete(provisions))
                raise RuntimeError("transaction rollback probe")
        await engine.dispose()
        # 重新建立连接池后恢复，验证不依赖内存对象。
        assert (
            await recover_parents(engine, [parents[0]["provision_id"]], generation)
        )[0].page_content == parents[0]["text"]
        article = next(p for p in parents if p["unit_kind"] == "article")
        assert await exact_parents(
            engine, generation, article["law_name"], article["article_number"]
        )
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                delete(provisions).where(provisions.c.generation == generation)
            )
        await engine.dispose()
        assert engine.pool.checkedout() == 0


def test_region_filter_is_explicit_and_request_local():
    national = region_filter()
    assert national == 'region_level == "national"'
    assert "municipal" not in region_filter("广东省")
    assert "municipal" in region_filter("广东省", "深圳市")
    assert region_filter() == national
    with pytest.raises(ValueError):
        region_filter(city="深圳市")
    with pytest.raises(ValueError):
        region_filter("广东")


@pytest.mark.mysql
@pytest.mark.milvus
async def test_v4_real_rerank_failure_restores_mysql_parents_and_keeps_region(
    blocking_io,
):
    import httpx
    from backend.app.service.embedding_ingestion import EmbeddingCache
    from backend.app.service.knowledge import V4KnowledgeBase
    from backend.evaluate_legal_v4 import EvaluationQueryCache

    root = Path("data/legal_v4")
    if (
        not (root / "storage.json").exists()
        or read_json(root / "storage.json").get("status") != "accepted"
    ):
        pytest.skip("需要已完成独立验收的 v4；测试不创建正式集合")
    settings = replace(
        Settings(),
        milvus_collection="labor_law_v4_1024",
        rerank_url="http://127.0.0.1:9/reranks",
        rerank_timeout=0.3,
    )
    query = read_json(Path("evaluation/chunk_size/gold.json"))[0]["query"]
    cache = EmbeddingCache(
        root / "embedding_cache_v2",
        settings.embedding_model,
        settings.embedding_dimension,
    )
    assert cache.get(query, "query") is not None
    parents = {p["provision_id"]: p for p in read_json(root / "provisions.json")}
    kb = await blocking_io.run(V4KnowledgeBase, settings, root)
    try:
        async with httpx.AsyncClient() as http:
            await kb.aopen(blocking_io, http)
            kb.embeddings = EvaluationQueryCache(cache, kb.embeddings)
            try:
                hits, trace = await kb.asearch_with_trace(
                    query, province="广东省", city="深圳市"
                )
                assert trace["fallback_reason"] in {"network_error", "timeout"}
                assert hits and len({h["provision_id"] for h in hits}) == len(hits)
                for hit in hits:
                    assert hit["text"] == parents[hit["provision_id"]]["text"]
                    assert (
                        hit["region_level"] == "national"
                        or hit["province"] == "广东省"
                        and (
                            hit["region_level"] == "provincial"
                            or hit["city"] == "深圳市"
                        )
                    )
            finally:
                await kb.aclose()
    finally:
        await blocking_io.run(kb.close)
