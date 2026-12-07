"""Disposable browser demo: real Uvicorn/Milvus/SDKs and a delayed local provider.

Run from the repository root: uv run python -m tests.timeout_demo --port 8002
This never opens the normal case database or production Milvus collection.
"""

import argparse
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import dashscope
from fastapi import HTTPException
from fastapi.staticfiles import StaticFiles
import uvicorn

from backend.app.config import Settings
from backend.app.dependencies import services
from backend.app.main import app
from tests.timeout_support import slow_provider


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8002)
    args = parser.parse_args()
    Path(".uv-cache").mkdir(exist_ok=True)

    with TemporaryDirectory(prefix="timeout-demo-", dir=".uv-cache") as folder, slow_provider() as (provider, url):
        root = Path(folder).resolve()
        original_embedding_url = dashscope.base_http_api_url
        dashscope.base_http_api_url = url + "/api/v1"
        settings = Settings(
            api_key="local-test-only", base_url=url + "/v1", chat_timeout=.2,
            embedding_timeout=.2, embedding_dimension=8,
            milvus_collection="timeout_demo_" + uuid4().hex, milvus_timeout=3,
            retrieval_strategy="hybrid_rerank", rerank_url=url + "/reranks", rerank_timeout=.2,
            case_db_path=root / "cases.sqlite3", pdf_dir=root / "pdfs", docx_dir=root / "docxs", txt_dir=root / "txts",
        )

        @asynccontextmanager
        async def lifespan(application):
            async with services(settings) as resources:
                application.state.services = resources
                _, kb, analyzer, cases = resources
                source = settings.txt_dir / "劳动合同法.txt"
                source.write_text("第四十条 经培训或调整工作岗位仍不能胜任的，可以依法解除。\n第四十七条 经济补偿按工作年限计算。", encoding="utf-8")
                await analyzer.workers.run(kb.ingest_file, source)
                try:
                    yield
                finally:
                    provider.release.set()
                    await cases.aclose()
                    await analyzer.workers.run(kb.client.drop_collection, kb.collection, timeout=3)
                    del application.state.services

        @app.get("/__test__/mode", include_in_schema=False)
        async def mode(value: str | None = None):
            if value is not None:
                if value not in {"normal", "llm", "rerank", "embedding"}:
                    raise HTTPException(400)
                provider.mode = value
            return {"mode": provider.mode, "timeout_seconds": .2, "provider_delay_seconds": provider.delay,
                    "calls": {stage: sum(name == stage for name, _ in provider.calls)
                              for stage in ("understand", "choose_tools", "analyze", "embedding", "rerank")}}

        # Use the ordinary compiled Vue page with same-origin API calls.
        # Test controls are available only in this disposable test process.
        app.mount("/", StaticFiles(directory="frontend/dist", html=True), name="timeout-demo-ui")
        app.router.lifespan_context = lifespan
        try:
            uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="info")
        finally:
            dashscope.base_http_api_url = original_embedding_url


if __name__ == "__main__":
    main()
