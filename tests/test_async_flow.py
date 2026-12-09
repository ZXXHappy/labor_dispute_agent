"""Async admission, cancellation, waiting requests and resource ownership."""

import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
import threading

import httpx
import pytest

from backend.app.config import Settings
from backend.app.database import Database
from backend.app.dependencies import get_analyzer, get_case_service, get_settings
from backend.app.main import app
from backend.app.model.workflow import TurnUnderstanding
from backend.app.service.blocking import BlockingIO
from backend.app.service.cases import CaseRepository, CaseService
from backend.app.service.rerank import Reranker
from tests.test_severance import EmptyKnowledge, INPUTS, RemoteStub, SeveranceModel


@pytest.mark.parametrize("path", ["/api/analyze", "/api/case-turns"])
@pytest.mark.parametrize("wait_at", ["model", "tool"])
async def test_waiting_analysis_keeps_health_list_and_detail_responsive(
    tmp_path, analyzer_factory, blocking_io, http_client_factory, path, wait_at,
):
    entered, release = asyncio.Event(), asyncio.Event()
    settings = Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3")

    class SlowTool(RemoteStub):
        async def acalculate(self, name, arguments):
            if wait_at == "tool":
                entered.set()
                await release.wait()
            return await super().acalculate(name, arguments)

    class SlowModel(SeveranceModel):
        def with_structured_output(self, schema, *, method):
            runnable = super().with_structured_output(schema, method=method)
            class AsyncRunnable:
                async def ainvoke(self, prompt):
                    if wait_at == "model" and schema is TurnUnderstanding:
                        entered.set()
                        await release.wait()
                    return await runnable.ainvoke(prompt)
                def invoke(self, prompt):
                    raise AssertionError("The request must use native ainvoke")
            return AsyncRunnable()

    analyzer = await analyzer_factory(settings, EmptyKnowledge(), SlowTool())
    analyzer.model = SlowModel(INPUTS)
    database = Database(settings.checkpoint_db_path)
    await database.initialize()
    cases = CaseService(CaseRepository(database), analyzer, blocking_io)
    app.dependency_overrides.update({get_settings: lambda: settings, get_analyzer: lambda: analyzer,
                                     get_case_service: lambda: cases})
    client = await http_client_factory()
    payload = {"case" if path == "/api/analyze" else "message": "固定测试参数已提供，请按明确选择的N试算"}
    task = asyncio.create_task(client.post(path, json=payload))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        health, listed = await asyncio.wait_for(asyncio.gather(client.get("/api/health"), client.get("/api/cases")), 1)
        assert health.status_code == listed.status_code == 200
        assert not task.done(), "Probe requests must finish before the slow stage is released"
        if path.endswith("case-turns"):
            detail = await asyncio.wait_for(client.get("/api/cases/" + listed.json()[0]["id"]), 1)
            assert detail.status_code == 200 and detail.json()["messages"][0]["role"] == "user"
        release.set()
        response = await task
        assert response.status_code == 200, response.text
        assert response.json().get("result", response.json())["tool_results"][0]["result"]["data"]["amount"] == 27000
    finally:
        release.set()
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        app.dependency_overrides.clear()
        await database.engine.dispose()


async def test_blocking_pool_is_bounded_even_after_cancellation():
    pool = BlockingIO(1)
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    calls = []
    def slow():
        calls.append(threading.get_ident())
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(3)
    first = asyncio.create_task(pool.run(slow))
    await entered.wait()
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    second = asyncio.create_task(pool.run(lambda: calls.append(threading.get_ident())))
    try:
        await asyncio.sleep(.02)
        assert len(calls) == 1 and not second.done()
        release.set()
        await second
        assert calls[0] == calls[1] != threading.get_ident()
    finally:
        release.set()
        await pool.aclose()
    with pytest.raises(RuntimeError, match="closed"):
        await pool.run(lambda: None)


async def test_async_orm_session_lifetime_stays_on_owning_loop(tmp_path, blocking_io, monkeypatch):
    db = Database(tmp_path / "cases.sqlite3")
    await db.initialize()
    repository = CaseRepository(db)
    original = db.session
    sessions = []
    @asynccontextmanager
    async def tracked():
        ids = [threading.get_ident()]
        async with original() as session:
            yield session
            ids.append(threading.get_ident())
        ids.append(threading.get_ident())
        sessions.append(ids)
    monkeypatch.setattr(db, "session", tracked)
    try:
        await repository.save_turn("one", "案件", True)
        await repository.get_summary("one")
        await repository.list_cases()
        assert len(sessions) == 3
        assert all(len(set(ids)) == 1 and ids[0] == threading.get_ident() for ids in sessions)
    finally:
        await db.engine.dispose()


@pytest.mark.parametrize("response_kind,reason", [("timeout", "timeout"), ("bad_index", "invalid_indexes"), ("ok", None)])
async def test_reusable_async_rerank_client_preserves_validation_and_fallback(response_kind, reason):
    seen = []
    async def handler(request):
        seen.append(request.url)
        if response_kind == "timeout":
            raise httpx.ReadTimeout("private upstream detail")
        index = 0 if response_kind == "bad_index" else 1
        return httpx.Response(200, json={"results": [
            {"index": index, "relevance_score": .9}, {"index": 0, "relevance_score": .1}]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        ranker = Reranker(replace(Settings(), rerank_url="https://rank.test/reranks"))
        ranker.async_client = client
        first = await ranker.arank("查询", ["甲", "乙"])
        second = await ranker.arank("查询", ["甲", "乙"])
        assert first == second == (([1, 0], None) if reason is None else (None, reason))
        assert len(seen) == 2 and ranker.async_client is client and not client.is_closed
    assert client.is_closed


@pytest.mark.parametrize("fail_open", [False, True])
async def test_lifespan_owns_resources_and_cleans_partial_startup(tmp_path, monkeypatch, fail_open):
    from backend.app import dependencies
    state = {}
    loop_thread = threading.get_ident()
    class Knowledge:
        def __init__(self, settings):
            state["open_thread"] = threading.get_ident()
        async def aopen(self, workers, http):
            state.update(pool=workers, http=http)
            if fail_open:
                raise RuntimeError("test startup failure")
        async def check_ready(self):
            pass
        async def aclose(self):
            state["async_closed"] = True
        def close(self):
            state["close_thread"] = threading.get_ident()
    class Graph:
        def __init__(self, settings, knowledge, *, checkpointer, workers):
            self.knowledge = knowledge
            state["saver"] = checkpointer
        async def aclose(self):
            state["graph_closed"] = True
    database_type = dependencies.Database
    from sqlalchemy.ext.asyncio import AsyncEngine
    original_dispose = AsyncEngine.dispose
    async def close(engine, *args, **kwargs):
        if engine is state.get("business_engine"):
            state["orm_closed"] = threading.get_ident()
        await original_dispose(engine, *args, **kwargs)
    monkeypatch.setattr(AsyncEngine, "dispose", close)
    def database(settings):
        db = database_type(tmp_path / "cases.sqlite3")
        state["business_engine"] = db.engine
        return db
    monkeypatch.setattr(dependencies, "V4KnowledgeBase", Knowledge)
    monkeypatch.setattr(dependencies, "Analyzer", Graph)
    monkeypatch.setattr(dependencies, "Database", database)
    settings = Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3")
    if fail_open:
        with pytest.raises(RuntimeError, match="startup failure"):
            async with dependencies.services(settings):
                pytest.fail("Startup must fail")
    else:
        async with dependencies.services(settings) as resources:
            assert resources[1] is resources[2].knowledge
            await state["saver"].conn.execute("SELECT 1")
            assert not state["http"].is_closed
        with pytest.raises(ValueError):
            await state["saver"].conn.execute("SELECT 1")
        assert state["async_closed"] and state["graph_closed"]
    assert state["http"].is_closed and state["pool"].closed
    assert state["open_thread"] != loop_thread and state["close_thread"] != loop_thread
    assert state["orm_closed"] == loop_thread
