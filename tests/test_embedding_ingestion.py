"""限流、429 有限重试及原子缓存故障测试；不产生付费调用。"""

from dataclasses import replace
import time

import pytest
from backend.app.config import Settings
from backend.app.exceptions import EmbeddingServiceError
from backend.app.service.blocking import BlockingIO
from backend.app.service.embedding_ingestion import (
    EmbeddingCache,
    IngestionEmbedding,
    atomic_json,
)


def test_cache_detects_damage_and_ignores_uncommitted_temp_files(tmp_path):
    cache = EmbeddingCache(tmp_path, "test", 2)
    cache.put("文本", [1, 2])
    assert cache.get("文本") == [1, 2]
    cache.path("文本").write_bytes(b"interrupted write")
    assert cache.get("文本") is None and cache.corruptions == 1
    cache.put("文本", [3, 4])
    (tmp_path / "interrupted.tmp").write_bytes(b"partial")
    assert cache.get("文本") == [3, 4]
    assert cache.get("另一文本") is None
    atomic_json(tmp_path / "state.json", {"status": "building"})
    assert "building" in (tmp_path / "state.json").read_text("utf-8")


async def test_real_limiter_and_retry_429_and_corrupt_cache_recovery(
    tmp_path, monkeypatch
):
    from backend.app.service import embedding_ingestion as module

    calls = []

    class ControlledEmbedding:
        def __init__(self, *args):
            self.client = type("Client", (), {"_usage": []})()

        def embed_documents(self, texts):
            calls.append(time.monotonic())
            if len(calls) == 1:
                error = EmbeddingServiceError()
                error.status_code = 429
                raise error
            return [[1, 2] for _ in texts]

    monkeypatch.setattr(module, "BailianEmbeddings", ControlledEmbedding)
    # 仅缩短失败退避；实际 aiolimiter 仍按真实时钟约束请求。
    monkeypatch.setattr(
        module,
        "wait_exponential_jitter",
        lambda **kwargs: __import__("tenacity").wait_none(),
    )
    pool = BlockingIO(2)
    settings = replace(
        Settings(), embedding_dimension=2, embedding_rpm=300, embedding_tpm=7500
    )
    cache = EmbeddingCache(tmp_path / "cache", "test", 2)
    service = IngestionEmbedding(settings, cache, pool, tmp_path / "usage.jsonl")
    try:
        assert await service.embed(["first"]) == [[1, 2]]
        assert service.retries == 1 and calls[1] - calls[0] >= 0.18
        assert await service.embed(["first"]) == [[1, 2]] and len(calls) == 2
        cache.path("first").write_bytes(b"broken cache")
        assert await service.embed(["first"]) == [[1, 2]] and len(calls) == 3
        # TPM 直接验证真实限流器等待，不等待一整分钟。
        service.tpm._rate_per_sec = 750000
        await service.tpm.acquire(7500)
        started = time.monotonic()
        await service.tpm.acquire(7500)
        assert time.monotonic() - started >= 0.005
    finally:
        await pool.aclose()


async def test_unauthorized_embedding_is_not_retried(tmp_path, monkeypatch):
    from backend.app.service import embedding_ingestion as module

    calls = []

    class Denied:
        def __init__(self, *args):
            pass

        def embed_documents(self, texts):
            calls.append(1)
            error = EmbeddingServiceError()
            error.status_code = 401
            raise error

    monkeypatch.setattr(module, "BailianEmbeddings", Denied)
    pool = BlockingIO(1)
    try:
        service = IngestionEmbedding(
            Settings(),
            EmbeddingCache(tmp_path / "cache", "test", 1024),
            pool,
            tmp_path / "usage.jsonl",
        )
        with pytest.raises(EmbeddingServiceError):
            await service.embed(["text"])
        assert len(calls) == 1
    finally:
        await pool.aclose()


async def test_real_sdk_http_429_has_bounded_retry(tmp_path, monkeypatch):
    """使用本地真实 HTTP 429 和官方 DashScope SDK，验证状态码传递及重试上限。"""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import json
    import threading
    import dashscope
    from backend.app.service import embedding_ingestion as module

    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            calls.append(1)
            self.send_response(429)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "code": "Throttling",
                        "message": "local integration probe",
                        "request_id": "local",
                    }
                ).encode()
            )

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(
        dashscope, "base_http_api_url", f"http://127.0.0.1:{server.server_port}/api/v1"
    )
    monkeypatch.setattr(
        module,
        "wait_exponential_jitter",
        lambda **kwargs: __import__("tenacity").wait_none(),
    )
    pool = BlockingIO(1)
    settings = replace(Settings(), api_key="local-test-key", embedding_rpm=60000)
    service = IngestionEmbedding(
        settings,
        EmbeddingCache(tmp_path / "cache", settings.embedding_model, 1024),
        pool,
        tmp_path / "usage.jsonl",
    )
    try:
        with pytest.raises(EmbeddingServiceError) as exc:
            await service.embed(["local test"])
        assert exc.value.status_code == 429 and len(calls) == 4 and service.retries == 3
    finally:
        await pool.aclose()
        server.shutdown()
        server.server_close()
        thread.join()
