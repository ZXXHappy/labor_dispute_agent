"""公共法律知识库入口；prepare/validate 离线，ingest/audit 必须显式选择。"""
import argparse
import asyncio
from datetime import date
import json
from pathlib import Path

from backend.app.service.legal_corpus import prepare_corpus, read_json, validate_corpus, validate_evidence


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["prepare", "validate", "ingest", "audit"])
    parser.add_argument("--source", type=Path, help="固定提交的 labor-law-cn 克隆目录")
    parser.add_argument("--output", type=Path, default=Path("data/legal_v4"))
    parser.add_argument("--as-of", type=date.fromisoformat, default=date.today())
    parser.add_argument("--collection", default="labor_law_v4_1024")
    parser.add_argument("--pilot", action="store_true")
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=4)
    args = parser.parse_args()
    if args.command == "prepare":
        if not args.source:
            parser.error("prepare 必须指定 --source")
        print(json.dumps(prepare_corpus(args.source, args.output, args.as_of), ensure_ascii=False, indent=2))
    elif args.command == "validate":
        catalog = read_json(args.output / "catalog.json")
        parents = read_json(args.output / "provisions.json")
        chunks = [json.loads(line) for line in (args.output / "chunks.jsonl").read_text("utf-8").splitlines()]
        validate_corpus(catalog, parents, chunks)
        validate_evidence(catalog, args.output)
        print(f"门禁通过：{len(parents)} 父文档，{len(chunks)} 子块；未连接 Milvus 或 Embedding")
    else:
        from dataclasses import replace
        from backend.app.config import Settings
        from backend.app.service.legal_ingestion import ingest_corpus, audit_persistence
        settings = replace(Settings(), milvus_collection=args.collection)
        if args.command == "ingest":
            result = asyncio.run(ingest_corpus(args.output, settings, pilot=args.pilot, workers=args.workers))
        else:
            result = asyncio.run(audit_persistence(args.output, settings, pilot=args.pilot))
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
