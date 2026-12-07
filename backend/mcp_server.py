"""只读 MCP 服务，与 HTTP 分析共用相同的持久化知识库。"""

from functools import lru_cache

from mcp.server.fastmcp import FastMCP

from backend.app.config import Settings
from backend.app.service.knowledge import KnowledgeBase


mcp = FastMCP("labor-law-lookup")


@lru_cache
def knowledge() -> KnowledgeBase:
    return KnowledgeBase(Settings())


@mcp.tool()
def get_law_article(law_name: str, article_number: str) -> dict:
    """根据法规名称和条号查询完整条文，返回正文、来源文件及 PDF 页码（如适用）。只读。"""
    result = knowledge().get_article(law_name, article_number)
    return result or {"error": "本地知识库未找到该法规条文"}


if __name__ == "__main__":
    mcp.run(transport="stdio")
