"""Read-only LangChain tools bound to the Analyzer's existing knowledge base."""

from typing import Annotated

from langchain_core.tools import tool
from langgraph.prebuilt import InjectedState

from ..model.calculation import CALCULATION_ISSUES, CALCULATION_LABELS, inputs_for_tool
from .knowledge import KnowledgeBase
from .mcp_client import MCPServiceError, WorkerRightsMCPClient
from .regions import case_region
from .calculations import prepare_calculation


def create_tools(knowledge: KnowledgeBase, mcp_client: WorkerRightsMCPClient) -> list:
    @tool
    async def lookup_law_article(law_name: str, article_number: str, source_file: str | None = None,
                                 facts: Annotated[dict | None, InjectedState("facts_by_key")] = None) -> dict:
        """精确查询入库法规完整条文。提供法规名、条号，可指定来源文件。无结果返回 not_found，多来源返回 ambiguous，请用户选择来源。"""
        scope = {}
        if hasattr(knowledge, "city_provinces"):
            region = case_region(facts or {}, knowledge.city_provinces)
            scope = {key: region[key] for key in ("province", "city")}
        sources = await knowledge.aarticle_sources(law_name, article_number, source_file, **scope)
        if not sources:
            return {"status": "not_found", "law_name": law_name, "article_number": article_number}
        if len(sources) > 1:
            return {"status": "ambiguous", "candidates": sources}
        article = sources[0] if sources[0].get("source_type") == "legal" else await knowledge.aget_article(**sources[0])
        if not article:
            return {"status": "not_found", "law_name": law_name, "article_number": article_number}
        if article.get("source_type") != "legal":
            article = {**article, "id": f"{article['source_file']}::{article['article_label']}"}
        return {"status": "ok", "article": article}

    def make_calculation(name):
        async def calculate(inputs: Annotated[dict, InjectedState("calculation_inputs")]) -> dict:
            facts, problem = prepare_calculation(name, inputs)
            if problem:
                return problem
            try:
                remote = await mcp_client.acalculate(name, facts)
            except MCPServiceError as exc:
                return {"status": "service_error", "code": exc.code, "message": "计算服务超时，请稍后重试。" if exc.code == "timeout" else "计算服务异常或返回结构发生变化，本轮没有可用金额。"}
            return {"status": "ok", "source": "worker-rights-cn", "arguments": inputs_for_tool({"calculation_inputs": facts.model_dump(mode="json")}, name),
                    **remote, "limitations": ["金额仅是已确认输入下的计算结果，法律责任由案件事实和 v4 法律证据判断。", "上游来源锚点仅为软件溯源，不能作为本项目 provision_id 引用；不计算税费。"]}
        return tool(name, description="按确认的案件事实调用 Worker Rights CN 计算" + CALCULATION_LABELS[name] + "；参数由程序注入，不能认定法律责任或自行计算。")(calculate)

    return [lookup_law_article, *[make_calculation(name) for name in CALCULATION_ISSUES]]
