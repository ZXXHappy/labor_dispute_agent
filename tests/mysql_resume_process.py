"""仅由集成测试启动的硬中断子进程；使用真实 MySQL、Milvus 和已付费缓存。"""

import asyncio
from dataclasses import replace
import os
from pathlib import Path
import sys

from backend.app.config import Settings
from backend.app.service import legal_ingestion
from pymilvus import AsyncMilvusClient

root, collection, fault = sys.argv[1:]
settings = replace(
    Settings(),
    legal_mysql_database=os.getenv("LEGAL_MYSQL_TEST_DATABASE", "legal_knowledge_test"),
    milvus_collection=collection,
)
if (
    settings.legal_mysql_database == Settings().legal_mysql_database
    or not settings.legal_mysql_database.endswith("_test")
    or not collection.startswith("test_mysql_resume_")
):
    raise ValueError("只允许隔离集成测试资源")
if fault == "after_mysql":

    def stop_after_mysql(*args, **kwargs):
        os._exit(86)

    legal_ingestion.V4KnowledgeBase = stop_after_mysql
elif fault == "after_milvus":
    original = AsyncMilvusClient.upsert

    async def stop_after_milvus(self, *args, **kwargs):
        await original(self, *args, **kwargs)
        os._exit(87)

    AsyncMilvusClient.upsert = stop_after_milvus

asyncio.run(legal_ingestion.ingest_corpus(Path(root), settings, pilot=True, workers=1))
