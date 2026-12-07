"""复用已锁定44问，对 MySQL 父文档链路做真实检索回归；不再搜索切分参数。"""

import argparse
import asyncio
from dataclasses import replace
from pathlib import Path
import statistics

import httpx
import numpy as np

from backend.app.config import Settings
from backend.app.service.blocking import BlockingIO
from backend.app.service.embedding_ingestion import EmbeddingCache, atomic_json
from backend.app.service.knowledge import V4KnowledgeBase, region_filter
from backend.app.service.legal_corpus import digest, read_json
from backend.app.service.legal_storage import verified_corpus


def reuse_experiment_vectors(cache, texts, kind):
    """只复用有真实供应商回执且文本哈希对应的已完成实验向量。"""
    import json

    root = Path("evaluation/chunk_size")
    receipts = [
        json.loads(line)
        for line in (root / "embedding_receipts.jsonl").read_text("utf-8").splitlines()
    ]
    known = {
        h
        for r in receipts
        if r["kind"] == kind and r["requests"]
        for h in r["text_hashes"]
    }
    imported = 0
    for text in dict.fromkeys(texts):
        path = root / "embedding_cache" / (cache.key(text, kind) + ".npy")
        if cache.get(text, kind) is None and digest(text) in known and path.is_file():
            cache.put(text, np.load(path, allow_pickle=False), kind)
            imported += 1
    return imported


class EvaluationQueryCache:
    def __init__(self, cache, delegate):
        self.cache, self.delegate = cache, delegate

    def embed_query(self, query):
        vector = self.cache.get(query, "query")
        if vector is None:
            vector = self.delegate.embed_query(query)
            self.cache.put(query, vector, "query")
        return vector


async def evaluate(root, output, collection):
    settings = replace(Settings(), milvus_collection=collection)
    generation, catalog, parents, chunks = verified_corpus(root)
    parent_map = {p["provision_id"]: p for p in parents}
    gold = read_json(Path("evaluation/chunk_size/gold.json"))
    cache = EmbeddingCache(
        root / "embedding_cache_v2",
        settings.embedding_model,
        settings.embedding_dimension,
    )
    reuse_experiment_vectors(cache, [q["query"] for q in gold], "query")
    pool = BlockingIO(4)
    kb = await pool.run(lambda: V4KnowledgeBase(settings, root))
    results = []
    try:
        async with httpx.AsyncClient() as http:
            await kb.aopen(pool, http)
            kb.embeddings = EvaluationQueryCache(cache, kb.embeddings)
            try:
                for q in gold:
                    hits, trace = await kb.asearch_with_trace(
                        q["query"],
                        5,
                        province=q["province"],
                        city=q["city"],
                        context_chars=30000,
                    )
                    ids = [h["provision_id"] for h in hits]
                    if (
                        trace.get("fallback_reason")
                        or trace.get("rerank_indexes") is None
                    ):
                        raise ValueError("真实 Rerank 未生效，不能当作完整链路验收")
                    assert len(ids) == len(set(ids))
                    for hit in hits:
                        p = parent_map[hit["provision_id"]]
                        assert hit["text"] == p["text"] and hit["law_id"] == p["law_id"]
                        if hit["region_level"] != "national":
                            assert hit["province"] == q["province"]
                            if hit["region_level"] == "municipal":
                                assert hit["city"] == q["city"]
                    rank = (
                        ids.index(q["expected_provision_id"]) + 1
                        if q["expected_provision_id"] in ids
                        else None
                    )
                    results.append(
                        {
                            "question_id": q["id"],
                            "rank": rank,
                            "parents": ids,
                            "trace": trace,
                        }
                    )
                    if len(results) % 10 == 0:
                        print(f"evaluated {len(results)}/44", flush=True)
                # 原生 Dense/BM25 与同省不同城市的真实过滤探针。
                scopes = {}
                for name, province, city in [
                    ("national", None, None),
                    ("provincial", "广东省", None),
                    ("shenzhen", "广东省", "深圳市"),
                    ("guangzhou", "广东省", "广州市"),
                ]:
                    records = await pool.run(kb._query, region_filter(province, city))
                    actual = set(
                        (r["region_level"], r["province"], r["city"]) for r in records
                    )
                    expected = {("national", "", "")}
                    if province:
                        expected.add(("provincial", province, ""))
                    if city:
                        expected.add(("municipal", province, city))
                    assert actual == expected
                    scopes[name] = sorted(actual)
                exact = await kb.aget_article("劳动合同法", "第四十七条")
                assert exact and "十二" in exact["text"]
                corrected = await kb.aget_article(
                    "最高人民法院关于审理劳动争议案件适用法律问题的解释（一）",
                    "第三十二条",
                )
                assert corrected and len(corrected["text"]) < 200
                query = gold[0]["query"]
                vector = await pool.run(kb.embeddings.embed_query, query)
                probes = {}
                for field, data, metric in [
                    ("dense", [vector], "COSINE"),
                    ("sparse", [query], "BM25"),
                ]:
                    rows = await kb.async_client.search(
                        collection_name=collection,
                        data=data,
                        anns_field=field,
                        search_params={"metric_type": metric},
                        filter=region_filter("广东省", "深圳市"),
                        limit=10,
                        output_fields=kb.OUTPUT_FIELDS,
                        consistency_level="Strong",
                    )
                    assert rows[0]
                    probes[field] = [h["entity"]["chunk_id"] for h in rows[0]]
            finally:
                await kb.aclose()
    finally:
        await pool.run(kb.close)
        await pool.aclose()
    latencies = sorted(r["trace"]["latency_ms"] for r in results)
    summary = {
        "generation": generation,
        "collection": collection,
        "questions": len(results),
        "recall_at_5": sum(r["rank"] is not None for r in results) / len(results),
        "mrr_at_5": sum(1 / r["rank"] if r["rank"] else 0 for r in results)
        / len(results),
        "mean_ms": statistics.mean(latencies),
        "p95_ms": latencies[int(len(latencies) * 0.95)],
        "parent_recovery_and_dedup": True,
        "region_scopes": scopes,
        "native_index_probes": probes,
        "exact_article_and_partial_repeal": True,
        "results": results,
        "timing_note": "复用真实Query向量缓存；计时包含实际Rerank、Milvus及MySQL父文档恢复。",
    }
    atomic_json(output, summary)
    return {k: v for k, v in summary.items() if k != "results"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("data/legal_v4"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--collection", default="labor_law_v4_1024")
    args = parser.parse_args()
    import json

    print(
        json.dumps(
            asyncio.run(evaluate(args.root, args.output, args.collection)),
            ensure_ascii=False,
        )
    )
