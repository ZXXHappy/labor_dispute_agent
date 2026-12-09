"""Async test resources share one loop and close every saver/client explicitly."""

from contextlib import AsyncExitStack

import httpx
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
import pytest

from backend.app.main import app
from backend.app.service.blocking import BlockingIO
from backend.app.service.knowledge import KnowledgeBase
from backend.app.service.workflow import Analyzer


@pytest.fixture(autouse=True)
async def close_business_engines(monkeypatch):
    from backend.app.database import Database
    created = []
    original = Database.__init__
    def tracked(self, *args, **kwargs):
        original(self, *args, **kwargs)
        created.append(self.engine)
    monkeypatch.setattr(Database, "__init__", tracked)
    yield
    for engine in created:
        await engine.dispose()


@pytest.fixture
async def blocking_io():
    pool = BlockingIO(4)
    try:
        yield pool
    finally:
        await pool.aclose()


@pytest.fixture
async def analyzer_factory(blocking_io):
    async with AsyncExitStack() as stack:
        async def create(settings, knowledge, mcp_client=None):
            settings.checkpoint_db_path.parent.mkdir(parents=True, exist_ok=True)
            saver = await stack.enter_async_context(AsyncSqliteSaver.from_conn_string(str(settings.checkpoint_db_path)))
            await saver.setup()
            if isinstance(knowledge, KnowledgeBase):
                http = await stack.enter_async_context(httpx.AsyncClient())
                stack.push_async_callback(blocking_io.run, knowledge.close)
                await knowledge.aopen(blocking_io, http)
                stack.push_async_callback(knowledge.aclose)
            else:
                # Test doubles retain simple sync metadata fixtures; production never uses this adapter.
                for name in ("search", "get_article", "article_sources"):
                    if hasattr(knowledge, name):
                        async def adapted(*args, _name=name, **kwargs):
                            return await blocking_io.run(getattr(knowledge, _name), *args, **kwargs)
                        setattr(knowledge, "a" + name, adapted)
            analyzer = Analyzer(settings, knowledge, mcp_client, checkpointer=saver, workers=blocking_io)
            from backend.app.database import Database
            from backend.app.service.cases import CaseRepository, CaseService
            database = Database(settings.checkpoint_db_path)
            await database.initialize()
            CaseService(CaseRepository(database), analyzer, blocking_io)
            stack.push_async_callback(analyzer.aclose)
            return analyzer
        yield create


@pytest.fixture
async def http_client_factory():
    async with AsyncExitStack() as clients:
        lifespan = None
        class Clients:
            async def restart(self):
                nonlocal lifespan
                if lifespan:
                    await lifespan.__aexit__(None, None, None)
                lifespan = app.router.lifespan_context(app)
                await lifespan.__aenter__()

            async def __call__(self, startup=False):
                if startup:
                    await self.restart()
                return await clients.enter_async_context(httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://testserver"))
        try:
            yield Clients()
        finally:
            if lifespan:
                await lifespan.__aexit__(None, None, None)
