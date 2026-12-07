"""Application-owned resources; requests share lifespan instances."""

from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI, Request
import httpx
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from .config import Settings
from .database import Database
from .service.cases import CaseRepository, CaseService
from .service.knowledge import V4KnowledgeBase
from .service.workflow import Analyzer
from .service.blocking import BlockingIO


@asynccontextmanager
async def services(settings: Settings | None = None):
    settings = settings or Settings()
    workers = BlockingIO(settings.blocking_io_workers)
    async with AsyncExitStack() as stack:
        stack.push_async_callback(workers.aclose)
        await workers.run(settings.validate)
        knowledge = await workers.run(V4KnowledgeBase, settings)
        stack.push_async_callback(workers.run, knowledge.close)
        database = Database(settings)
        stack.push_async_callback(database.engine.dispose)
        await database.initialize()
        repository = CaseRepository(database)
        settings.checkpoint_db_path.parent.mkdir(parents=True, exist_ok=True)
        saver = await stack.enter_async_context(AsyncSqliteSaver.from_conn_string(str(settings.checkpoint_db_path)))
        await saver.setup()
        http_client = await stack.enter_async_context(httpx.AsyncClient())
        await knowledge.aopen(workers, http_client)
        stack.push_async_callback(knowledge.aclose)
        await knowledge.check_ready()
        await repository.recover_incomplete_turns()
        analyzer = Analyzer(settings, knowledge, checkpointer=saver, workers=workers)
        stack.push_async_callback(analyzer.aclose)
        cases = CaseService(repository, analyzer, workers)
        try:
            yield settings, knowledge, analyzer, cases
        finally:
            await cases.aclose()
            # Cancelled requests can leave bounded synchronous SDK work in flight.
            await workers.drain()


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with services() as resources:
        app.state.services = resources
        try:
            yield
        finally:
            del app.state.services


async def get_settings(request: Request) -> Settings:
    return request.app.state.services[0]


async def get_analyzer(request: Request) -> Analyzer:
    return request.app.state.services[2]


async def get_case_service(request: Request) -> CaseService:
    return request.app.state.services[3]
