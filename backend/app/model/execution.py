"""受控执行契约；模型只能请求已注册能力，不能提供执行 DAG。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .calculation import CalculationName
from .workflow import LegalAnalysisDraft, PlanText, RequiredQuestion


TaskStatus = Literal["pending", "blocked", "ready", "running", "succeeded", "failed", "skipped"]


class LookupArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    law_name: PlanText
    article_number: PlanText
    source_file: PlanText | None = None


class LookupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Literal["lookup_law_article"]
    arguments: LookupArguments


class CalculationArguments(BaseModel):
    """只允许空对象，兼容常见 tool request 形状；计算参数仍由程序注入。"""

    model_config = ConfigDict(extra="forbid")


class CalculationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: CalculationName
    arguments: CalculationArguments = Field(default_factory=CalculationArguments)


class IssueAnalysisDraft(LegalAnalysisDraft):
    """争议点分析不会直接发布；金额始终由工具供给。"""

    fact_assessment: str = Field(default="用户陈述，尚需证据核实", max_length=1600)
    liability_status: Literal["established", "not_established", "conditional", "not_assessed"] = "conditional"
    liability_assessment: str = Field(default="需结合事实和法律要件判断", max_length=1600)
    calculation_applicable: bool = True
    calculation_basis: Literal["undetermined", "legal_conclusion", "explicit_scenario"] = "undetermined"
    tool_requests: list[Annotated[LookupRequest | CalculationRequest, Field(discriminator="name")]] = Field(default_factory=list, max_length=4)
    required_questions: list[RequiredQuestion] = Field(default_factory=list, max_length=6)
    analysis: str = Field(max_length=2400)


class ExecutionTask(BaseModel):
    task_id: str
    issue_id: str
    kind: Literal["retrieve", "assessment", "analysis", "calculate_severance_pay", "calculate_unpaid_wages", "calculate_unsigned_contract_wages", "calculate_annual_leave", "calculate_overtime_pay", "lookup_law_article"]
    status: TaskStatus = "pending"
    depends_on: list[str] = Field(default_factory=list)
    legal_depends_on: list[str] = Field(default_factory=list)
    fact_keys: list[str] = Field(default_factory=list)
    fingerprint: str
    facts_version: str
    origin_turn_id: str
    attempts: int = 0
    result: dict | None = None
    arguments: dict = Field(default_factory=dict)
    execution_key: str | None = None
    error: str | None = None
    blocked_reason: str | None = None
    required: bool = True
