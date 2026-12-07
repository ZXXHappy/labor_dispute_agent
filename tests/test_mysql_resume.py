"""真实库部分提交及进程硬退出后，重跑入库恢复且无重复实体。"""

from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

from sqlalchemy import delete, func, select
from pymilvus import MilvusClient
import pytest

from backend.app.config import Settings
from backend.app.service.embedding_ingestion import EmbeddingCache
from backend.app.service.legal_corpus import read_json, write_json
from backend.app.service.legal_ingestion import audit_persistence
from backend.app.service.legal_storage import legal_engine, provisions, verified_corpus


@pytest.mark.mysql
@pytest.mark.milvus
async def test_process_hard_exit_after_mysql_and_milvus_recovers(tmp_path):
    source = Path("data/legal_v4")
    catalog = read_json(source / "catalog.json")
    law = next(
        r
        for r in catalog["laws"]
        if r["law_id"] == "flk-2c909fdd678bf17901678bf74d7106b3"
    )
    catalog["laws"] = [law]
    parents = [
        p for p in read_json(source / "provisions.json") if p["law_id"] == law["law_id"]
    ]
    chunks = [
        json.loads(s)
        for s in (source / "chunks.jsonl").read_text("utf-8").splitlines()
        if json.loads(s)["law_id"] == law["law_id"]
    ]
    write_json(tmp_path / "catalog.json", catalog)
    write_json(tmp_path / "provisions.json", parents)
    (tmp_path / "chunks.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in chunks), "utf-8"
    )
    (tmp_path / "issues.jsonl").write_text("", "utf-8")
    for filename in [law["evidence_file"], *law["review"].get("evidence_files", {})]:
        (tmp_path / filename).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / filename, tmp_path / filename)
    generation, *_ = verified_corpus(tmp_path)
    settings = replace(
        Settings(),
        legal_mysql_database=os.getenv(
            "LEGAL_MYSQL_TEST_DATABASE", "legal_knowledge_test"
        ),
        milvus_collection="test_mysql_resume_" + uuid4().hex,
    )
    cache = EmbeddingCache(
        tmp_path / "embedding_cache_v2",
        settings.embedding_model,
        settings.embedding_dimension,
    )
    original_cache = EmbeddingCache(
        source / "embedding_cache_v2",
        settings.embedding_model,
        settings.embedding_dimension,
    )
    for row in chunks:
        vector = original_cache.get(row["text"])
        assert vector is not None, "测试必须复用已验证的真实向量，不额外调用付费接口"
        cache.put(row["text"], vector)
    engine = legal_engine(settings)
    client = MilvusClient(uri=settings.milvus_uri, token=settings.milvus_token)

    def child(mode):
        process = subprocess.run(
            [
                sys.executable,
                "-m",
                "tests.mysql_resume_process",
                str(tmp_path),
                settings.milvus_collection,
                mode,
            ],
            capture_output=True,
            timeout=120,
            env=dict(os.environ),
        )
        return process

    try:
        first = child("after_mysql")
        assert first.returncode == 86, first.stderr.decode(errors="replace")
        async with engine.connect() as conn:
            assert await conn.scalar(
                select(func.count()).select_from(provisions)
            ) == len(parents)
        assert not client.has_collection(settings.milvus_collection)
        assert read_json(tmp_path / "storage.json")["status"] == "building_pilot"
        second = child("after_milvus")
        assert second.returncode == 87, second.stderr.decode(errors="replace")
        assert (
            0
            < len(
                client.query(
                    settings.milvus_collection,
                    filter="",
                    output_fields=["chunk_id"],
                    limit=1000,
                    consistency_level="Strong",
                )
            )
            < len(chunks)
        )
        resumed = child("none")
        assert resumed.returncode == 0, resumed.stderr.decode(errors="replace")
        audit = await audit_persistence(tmp_path, settings, pilot=True)
        assert audit["all_records_equal"] and audit["chunks"] == len(chunks)
        # 再入库及验收均不追加逻辑实体、也不追加付费回执。
        assert child("none").returncode == 0
        assert (await audit_persistence(tmp_path, settings, pilot=True))[
            "chunks"
        ] == len(chunks)
        assert not (tmp_path / "embedding_usage_v2.jsonl").exists()
        write_json(
            Path("evaluation/mysql_v4/hard_resume.json"),
            {
                "mysql_exit_code": first.returncode,
                "milvus_exit_code": second.returncode,
                "parents": len(parents),
                "chunks": len(chunks),
                "independent_audit": True,
                "repeat_ingestion_no_duplicates": True,
                "extra_paid_requests": 0,
            },
        )
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                delete(provisions).where(provisions.c.generation == generation)
            )
        await engine.dispose()
        if client.has_collection(settings.milvus_collection):
            client.drop_collection(settings.milvus_collection)
        client.close()
