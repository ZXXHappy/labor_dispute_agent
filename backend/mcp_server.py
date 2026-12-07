"""只读 MCP 服务，与 HTTP 分析共用相同的持久化知识库。"""

from contextlib import AsyncExitStack, asynccontextmanager

import httpx
from mcp.server.fastmcp import Context, FastMCP

from backend.app.config import Settings
from backend.app.service.knowledge import V4KnowledgeBase
from backend.app.service.blocking import BlockingIO


@asynccontextmanager
async def lifespan(server):
    settings = Settings()
    workers = BlockingIO(settings.blocking_io_workers)
    async with AsyncExitStack() as stack:
        stack.push_async_callback(workers.aclose)
        knowledge = await workers.run(V4KnowledgeBase, settings)
        stack.push_async_callback(workers.run, knowledge.close)
        http = await stack.enter_async_context(httpx.AsyncClient())
        await knowledge.aopen(workers, http)
        stack.push_async_callback(knowledge.aclose)
        await knowledge.check_ready()
        yield knowledge


mcp = FastMCP("labor-law-lookup", lifespan=lifespan)


@mcp.tool()
async def get_law_article(law_name: str, article_number: str, ctx: Context,
                          province: str | None = None, city: str | None = None) -> dict:
    """只读查询完整有效法条及官方来源。地域必须来自实际工作/合同履行事实；未知时仅查询全国法规。"""
    knowledge = ctx.request_context.lifespan_context
    sources = await knowledge.aarticle_sources(law_name, article_number, province=province, city=city)
    if len(sources) > 1:
        return {"status": "ambiguous", "candidates": sources}
    return {"status": "ok", "article": sources[0]} if sources else {"status": "not_found"}


if __name__ == "__main__":
    mcp.run(transport="stdio")
