"""Validated output contracts for the two chat model tasks."""

from pydantic import BaseModel, Field

from .severance import SeveranceInputs


class TurnUnderstanding(BaseModel):
    """Only facts explicitly supplied this turn, plus the active consultation goal."""

    fact_updates: dict[str, str] = Field(description="本轮新增或明确更正的事实；未涉及的事实不重复")
    question: str | None = Field(description="本轮新咨询目标；只是补充事实时为 null")
    search_query: str = Field(description="结合已知事实和当前咨询目标生成的法条检索查询")
    severance_inputs: SeveranceInputs = Field(default_factory=SeveranceInputs, description="根据已有事实与本轮更正形成的完整最新计算参数快照；缺失或撤回为null，禁止沿用已纠正的旧值或推算地方标准")
    request_severance: bool = Field(default=False, description="仅本轮请求解除/终止劳动合同的经济补偿或赔偿方案试算，或补充/纠正该试算参数时为true；其他工资、加班费、二倍工资、试用期或合同履行咨询为false")


class LegalAnalysisDraft(BaseModel):
    """Analysis grounded in retrieved law blocks; citations are checked in code."""

    issues: list[str] = Field(description="当前咨询目标相关的争议焦点")
    analysis: str = Field(description="基于事实与检索法条的阶段性法律分析及局限")
    citation_ids: list[str] = Field(description="实际检索块的 id")
    missing_information: list[str] = Field(description="影响当前结论的缺失事实")
    suggestions: list[str] = Field(description="零到两条可选补充建议")
