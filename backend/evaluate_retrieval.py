"""Fixed, manually labelled retrieval evaluation against the real configured Milvus."""

import argparse
from dataclasses import replace
import hashlib
import json
from pathlib import Path
from statistics import mean, median

from backend.app.config import Settings
from backend.app.service.knowledge import KnowledgeBase, split_source_articles


def main() -> None:
    parser = argparse.ArgumentParser(description="Milvus三策略检索评测（真实Embedding/Rerank，有模型调用费用）")
    parser.add_argument("--queries", type=Path, default=Path("evaluation/queries.json"))
    parser.add_argument("--baseline", type=Path, default=Path("evaluation/chroma_baseline.json"))
    parser.add_argument("--output", type=Path, default=Path("evaluation/milvus_results.json"))
    args = parser.parse_args()
    settings = Settings()
    paths = sorted(p for folder in settings.document_dirs.values() for p in folder.iterdir()
                   if p.is_file() and p.suffix.lower() in settings.document_dirs)
    corpus = [{"file": p.name, "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
               "chunks": len(split_source_articles(p))} for p in paths]
    queries = json.loads(args.queries.read_text(encoding="utf-8"))["queries"]
    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    if corpus != baseline["corpus"] or queries != [{k: row[k] for k in ("id", "query", "expected")} for row in baseline["rows"]]:
        raise ValueError("语料或查询已改变，不能与保存的Chroma基线直接比较")
    report = {"corpus": corpus, "embedding_model": settings.embedding_model,
              "dimension": settings.embedding_dimension, "rerank_model": settings.rerank_model,
              "rerank_url": settings.rerank_url, "baseline": str(args.baseline), "strategies": {}}
    for strategy in ("dense", "hybrid", "hybrid_rerank"):
        kb = KnowledgeBase(replace(settings, retrieval_strategy=strategy))
        try:
            report["milvus_version"] = kb.client.get_server_version()
            actual_ids = {row["pk"] for row in kb._query("", ["pk"])}
            expected_ids = {hashlib.sha256(f"{p.name}:{i}:{doc.page_content}".encode()).hexdigest()
                            for p in paths for i, doc in enumerate(split_source_articles(p))}
            if actual_ids != expected_ids:
                raise ValueError("Milvus集合不是固定语料的完整重建，请检查重入库和旧块清理")
            rows = []
            for query in queries:
                limit = settings.dense_candidates if strategy == "dense" else settings.fusion_candidates
                items, trace = kb.search_with_trace(query["query"], limit=limit)
                top5 = list(dict.fromkeys(item["id"] for item in items))[:5]
                ranks = [top5.index(item) + 1 for item in query["expected"] if item in top5]
                rows.append({**query, "top5": top5, "recall": len(ranks) / len(query["expected"]),
                             "rr": 1 / min(ranks) if ranks else 0, "trace": trace})
            summary = {"recall_at_5": mean(row["recall"] for row in rows),
                       "mrr_at_5": mean(row["rr"] for row in rows),
                       "mean_latency_ms": mean(row["trace"]["latency_ms"] for row in rows),
                       "median_latency_ms": median(row["trace"]["latency_ms"] for row in rows),
                       "fallback_count": sum(bool(row["trace"]["fallback_reason"]) for row in rows), "rows": rows}
            report["strategies"][strategy] = summary
            print(strategy, {key: value for key, value in summary.items() if key != "rows"}, flush=True)
        finally:
            kb.close()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
