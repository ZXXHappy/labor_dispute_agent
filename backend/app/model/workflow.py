"""Validated output contracts for the two chat model tasks."""

from graphlib import CycleError, TopologicalSorter
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .calculation import CalculationInputs, CalculationName, CALCULATION_ISSUES
from .material import MaterialFact


PlanText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1200)]
IssueType = Literal["termination", "written_contract", "probation", "unpaid_wages", "overtime", "annual_leave", "job_change", "law_lookup", "scope_boundary"]


class IssueDraft(BaseModel):
    """模型只引用本轮列表下标；持久 ID 统一由程序生成。"""

    model_config = ConfigDict(extra="forbid")
    issue_type: IssueType
    title: PlanText
    basis_facts: list[PlanText] = Field(max_length=40, description="引用已有事实或本轮 fact_updates 的事实键，不填写推断事实")
    retrieval_queries: list[PlanText] = Field(min_length=1, max_length=2)
    second_query_reason: PlanText | None = None
    analysis_goal: PlanText
    depends_on: list[Annotated[int, Field(strict=True, ge=0)]] = Field(default_factory=list, max_length=12, description="所依赖争议点在本轮 issues 中的零基下标，不是 ID")
    calculation_requirements: list[CalculationName] = Field(default_factory=list, max_length=5)

    @model_validator(mode="after")
    def validate_queries(self):
        if len({query.casefold() for query in self.retrieval_queries}) != len(self.retrieval_queries):
            raise ValueError("检索 Query 不能重复")
        if (len(self.retrieval_queries) == 2) != bool(self.second_query_reason):
            raise ValueError("仅第二个 Query 必须提供补充检索理由")
        if len(set(self.depends_on)) != len(self.depends_on):
            raise ValueError("依赖不能重复")
        return self


class IssuePlan(BaseModel):
    """经过代码校验并分配稳定标识的案件规划，不代表任务已执行。"""

    issue_id: str
    task_id: str
    issue_type: IssueType
    title: str
    basis_facts: list[str]
    retrieval_queries: list[str]
    second_query_reason: str | None
    analysis_goal: str
    depends_on: list[str]
    calculation_requirements: list[CalculationName]


class RequiredQuestion(BaseModel):
    """只记录阻止当前判断的缺项，分析后的可选建议使用原契约。"""

    model_config = ConfigDict(extra="forbid")
    question: PlanText
    reason: PlanText
    fact_key: PlanText
    issue_indexes: list[Annotated[int, Field(strict=True, ge=0)]] = Field(min_length=1, max_length=12)


class TurnUnderstanding(BaseModel):
    """一次结构化理解同时输出事实变化、争议点计划和必要追问。"""

    model_config = ConfigDict(extra="forbid")

    fact_updates: dict[str, str] = Field(description="本轮新增或明确更正的事实；未涉及的事实不重复")
    material_facts: list[MaterialFact] = Field(default_factory=list, max_length=40, description="材料记载的相关事实及逐字引文；不是已证实事实，与用户陈述冲突必须标记")
    payroll_attachment_id: str | None = Field(default=None, description="本轮使用的已校验工资附件 ID，不能生成 CSV 原文")
    attendance_attachment_id: str | None = Field(default=None, description="本轮使用的已校验考勤附件 ID，不能生成 CSV 原文")
    question: str | None = Field(description="本轮新咨询目标；只是补充事实时为 null")
    search_query: str = Field(description="结合已知事实和当前咨询目标生成的法条检索查询")
    calculation_inputs: CalculationInputs = Field(default_factory=CalculationInputs, description="根据已有事实与本轮更正形成的完整最新计算参数快照；缺失或撤回为null，禁止沿用已纠正的旧值或推算地方标准")
    request_severance: bool = Field(default=False, description="仅本轮请求解除/终止劳动合同的经济补偿或赔偿方案试算，或补充/纠正该试算参数时为true；其他工资、加班费、二倍工资、试用期或合同履行咨询为false")
    requested_calculations: list[CalculationName] = Field(default_factory=list, max_length=5, description="本轮真正请求或持续补充参数的计算能力；一般规则咨询及取消计算时为空。可先声明意图，由 Analyze 补充尚未规划的必要计算，不因历史参数已齐就授权新计算。")
    issues: list[IssueDraft] = Field(min_length=1, max_length=12, description="独立法律争议点；简单问题只规划一个，不按普通事实拆点")
    required_questions: list[RequiredQuestion] = Field(default_factory=list, max_length=6, description="仅无法可靠判断时追问必要事实；信息充分或仅属可选补充时为空")

    @model_validator(mode="after")
    def validate_plan(self):
        if len(set(self.requested_calculations)) != len(self.requested_calculations):
            raise ValueError("计算意图重复")
        if "calculate_severance_pay" in self.requested_calculations and not self.request_severance:
            raise ValueError("补偿试算意图与旧兼容标志不一致")
        identities = [(issue.issue_type, "".join(issue.title.split()).casefold()) for issue in self.issues]
        if len(set(identities)) != len(identities):
            raise ValueError("争议点重复")
        goals = [(issue.issue_type, "".join(issue.analysis_goal.split()).casefold()) for issue in self.issues]
        if len(set(goals)) != len(goals):
            raise ValueError("争议点分析目标重复")
        graph = {}
        for index, issue in enumerate(self.issues):
            if any(dependency >= len(self.issues) or dependency == index for dependency in issue.depends_on):
                raise ValueError("争议点依赖无效")
            graph[index] = issue.depends_on
            if "calculate_severance_pay" in issue.calculation_requirements and not self.request_severance:
                raise ValueError("当前请求未授权补偿试算")
            if len(set(issue.calculation_requirements)) != len(issue.calculation_requirements):
                raise ValueError("计算需求重复")
            if any(issue.issue_type not in CALCULATION_ISSUES[name] for name in issue.calculation_requirements):
                raise ValueError("计算工具与争议类型不匹配")
        if self.request_severance and not any("calculate_severance_pay" in issue.calculation_requirements for issue in self.issues):
            raise ValueError("请求补偿试算时计划必须包含相应工具需求")
        try:
            TopologicalSorter(graph).prepare()
        except CycleError as exc:
            raise ValueError("争议点存在循环依赖") from exc
        for question in self.required_questions:
            if len(set(question.issue_indexes)) != len(question.issue_indexes) or any(index >= len(self.issues) for index in question.issue_indexes):
                raise ValueError("追问引用的争议点无效")
        return self


class Clarification(BaseModel):
    clarification_id: str
    questions: list[RequiredQuestion]


class LegalAnalysisDraft(BaseModel):
    """Analysis grounded in retrieved law blocks; citations are checked in code."""

    issues: list[str] = Field(description="当前咨询目标相关的争议焦点")
    analysis: str = Field(description="基于事实与检索法条的阶段性法律分析及局限")
    citation_ids: list[str] = Field(description="实际检索块的 id")
    missing_information: list[str] = Field(description="影响当前结论的缺失事实")
    suggestions: list[str] = Field(description="零到两条可选补充建议")
