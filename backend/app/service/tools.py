"""Read-only LangChain tools bound to the Analyzer's existing knowledge base."""

from typing import Annotated

from langchain_core.tools import tool
from langgraph.prebuilt import InjectedState
from pydantic import ValidationError

from ..model.severance import SeveranceArguments, SeveranceInputs
from .knowledge import KnowledgeBase
from .mcp_client import MCPServiceError, ShebaoMCPClient
from .regions import case_region


def create_tools(knowledge: KnowledgeBase, mcp_client: ShebaoMCPClient) -> list:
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

    @tool
    async def calculate_severance_pay(inputs: Annotated[dict, InjectedState("severance_inputs")]) -> dict:
        """仅为解除/终止劳动合同的经济补偿或赔偿请求，通过 china-shebao-mcp 试算用户选择的 N/N+1/2N/N+2。不能计算欠薪、加班费、未签合同二倍工资或试用期工资。补充或更正该试算参数时重调；缺参数仅提示补充，不调用远程服务。使用注入的最新结构化参数，无需传参；不在本地计算，不认定解除是否合法。"""
        try:
            facts = SeveranceInputs.model_validate(inputs)
        except ValidationError:
            return {"status": "needs_input", "missing_fields": ["请提供明确的数值参数和试算方案"], "message": "计算参数格式无效，请核对后补充。"}
        labels = {
            "type": "明确选择试算方案 N、N+1、2N 或 N+2",
            "monthlySalary": "解除前平均应得月工资（元）", "workMonths": "计入工龄的总整月数",
            "remainderDays": "整月外剩余天数（整年整月为0）", "minimumWage": "适用的当地最低月工资（元）",
            "avgWage": "适用年度的当地职工月平均工资（元）", "taxFreeLimit": "当地税务公告免税额度（元，须单独提供）",
            "standardContext": "工资标准及免税额度的适用地区、年度或测试说明",
        }
        if facts.type in {"N+1", "N+2"}:
            labels["noticeSalary"] = "上一个月实际工资（用于额外月份，不默认取平均工资）"
        missing = [label for key, label in labels.items() if getattr(facts, key) is None or getattr(facts, key) == ""]
        if missing:
            return {"status": "needs_input", "missing_fields": missing, "message": "请补充或确认必要计算参数，地方标准和免税额度不能推算。"}
        reason = None
        if facts.requiresSpecialRules:
            reason = "涉及历史分段或特殊工龄认定，当前远程工具无法确认适用规则，停止自动试算。"
        elif facts.remainderDays or facts.workMonths == 0:
            reason = "远程工具只按整月处理工龄，不能确认余天或不足整月的结果，停止试算，请人工核定。"
        elif facts.monthlySalary < facts.minimumWage:
            reason = "远程工具未提供最低工资保护参数；应得月均工资低于当地最低工资，本项目不补算或展示未经保护的金额。"
        elif facts.minimumWage > facts.avgWage * 3:
            reason = "提供的地方工资标准相互冲突，请核对适用地区和年度后再试算。"
        elif facts.type in {"N+1", "N+2"} and facts.noticeSalary == 0:
            reason = "上月工资为零的额外月份计算口径尚未确认，请人工核定，不自动试算。"
        elif facts.type == "2N" and facts.workMonths > 144 and facts.monthlySalary > facts.avgWage * 3:
            reason = "远程工具对高工资2N也使用12年封顶；该特殊赔偿情形的适用口径未确认，停止自动试算，请人工核定。"
        if reason:
            return {"status": "unsupported", "message": reason}
        values = facts.model_dump(include=set(SeveranceArguments.model_fields), exclude_none=True)
        # An unused previous-month salary is not sent for N or 2N.
        if facts.type not in {"N+1", "N+2"}:
            values.pop("noticeSalary", None)
        arguments = SeveranceArguments.model_validate(values)
        try:
            remote = await mcp_client.acalculate(arguments)
        except MCPServiceError as exc:
            message = "计算服务超时，请稍后重试。" if exc.code == "timeout" else "计算服务异常或返回结构发生变化，请稍后重试；本轮没有可用试算金额。"
            return {"status": "service_error", "code": exc.code, "message": message}
        return {
            "status": "ok", "source": "china-shebao-mcp", "arguments": arguments.model_dump(exclude_none=True),
            **remote, "minimum_wage": facts.minimumWage, "standard_context": facts.standardContext,
            "limitations": ["按用户选择的方案试算，不代表解除性质或应赔方案已经认定。", "地方标准与免税额度由用户提供，未由城市名推算；不处理余天、历史分段及特殊工龄。"],
        }

    return [lookup_law_article, calculate_severance_pay]
