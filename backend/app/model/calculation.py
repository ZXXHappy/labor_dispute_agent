"""Worker Rights CN 的确定性能力与输入；法律前提仍由 Agent 判断。"""

import hashlib
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator


CalculationName = Literal["calculate_severance_pay", "calculate_unpaid_wages", "calculate_unsigned_contract_wages", "calculate_annual_leave", "calculate_overtime_pay"]
CALCULATION_ISSUES = {
    "calculate_severance_pay": {"termination"},
    "calculate_unpaid_wages": {"unpaid_wages"},
    "calculate_unsigned_contract_wages": {"written_contract"},
    "calculate_annual_leave": {"annual_leave"},
    "calculate_overtime_pay": {"overtime"},
}
CALCULATION_LABELS = {
    "calculate_severance_pay": "经济补偿/赔偿", "calculate_unpaid_wages": "拖欠工资本金",
    "calculate_unsigned_contract_wages": "未签合同二倍工资差额", "calculate_annual_leave": "未休年假补付工资",
    "calculate_overtime_pay": "加班工资",
}
Money = Annotated[FiniteFloat, Field(strict=True, ge=0, le=1e12)]
PositiveMoney = Annotated[FiniteFloat, Field(strict=True, gt=0, le=1e12)]
CSVText = Annotated[str, Field(min_length=1, max_length=200000)]
UPSTREAM_REVISION = "1aca0e73818badd03ed2772312c6307fd49ef056"


class CalculationInputs(BaseModel):
    """完整最新事实快照，未知/撤回为 null；不猜日期、标准或计算适用条件。"""

    model_config = ConfigDict(extra="forbid")
    start_date: date | None = None
    end_date: date | None = None
    average_monthly_wage: Money | None = None
    local_average_monthly_wage: PositiveMoney | None = None
    previous_month_wage: Money | None = None
    scenario: Literal["N", "N+1", "2N"] | None = None
    minimum_monthly_wage: PositiveMoney | None = None
    standard_context: str | None = Field(default=None, max_length=240)
    requires_special_rules: bool = False
    unpaid_wages: Money | None = Field(default=None, description="用户已确认的拖欠工资本金合计，不从期间或底薪猜测")
    unsigned_contract_monthly_wage: Money | None = Field(default=None, description="未签合同二倍工资差额的已确认月工资基数，与补偿/年假工资分别记录")
    annual_leave_monthly_wage: Money | None = Field(default=None, description="未休年假工资的已确认月工资基数，与补偿/二倍工资分别记录")
    unsigned_contract_months_owed: Annotated[FiniteFloat, Field(strict=True, ge=0, le=11)] | None = Field(default=None, description="经法律判断确认的应补二倍工资差额月数，不能把全部在职月数直接代入")
    unused_annual_leave_days: Annotated[FiniteFloat, Field(strict=True, ge=0, le=366)] | None = None
    annual_leave_extra_multiplier: Annotated[FiniteFloat, Field(strict=True, ge=0, le=3)] | None = Field(default=None, description="扣除已付正常工资后的补付倍数，须确认，不能默认请求权成立")
    work_schedule_type: Literal["standard", "comprehensive", "flexible"] | None = None
    overtime_monthly_wage_base: Money | None = None
    payroll_csv: CSVText | None = Field(default=None, description="仅用户实际提交的 month,gross_wage CSV 文本；不可编造")
    attendance_csv: CSVText | None = Field(default=None, description="仅用户实际提交的上游标准考勤 CSV 文本；不可由模型编造")

    @model_validator(mode="after")
    def date_order(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("结束日期不得早于入职日期")
        return self


# 每项能力仅指纹化并传输真正使用的参数，避免无关事实纠正使其他计算失效。
COMMON = {"average_monthly_wage", "payroll_csv"}
CAPABILITY_FIELDS = {
    "calculate_severance_pay": COMMON | {"start_date", "end_date", "local_average_monthly_wage", "previous_month_wage", "scenario", "minimum_monthly_wage", "standard_context", "requires_special_rules"},
    "calculate_unpaid_wages": {"unpaid_wages"},
    "calculate_unsigned_contract_wages": {"payroll_csv", "unsigned_contract_monthly_wage", "unsigned_contract_months_owed"},
    "calculate_annual_leave": {"payroll_csv", "annual_leave_monthly_wage", "unused_annual_leave_days", "annual_leave_extra_multiplier"},
    "calculate_overtime_pay": {"work_schedule_type", "overtime_monthly_wage_base", "attendance_csv"},
}


def authorized_calculations(state: dict) -> set[str]:
    """本轮明确的计算意图；已保存参数本身不构成授权。兼容旧计划/补偿标志。"""
    names = set(state.get("requested_calculations", []))
    names.update(name for issue in state.get("issue_plans", []) for name in issue["calculation_requirements"])
    if state.get("request_severance"):
        names.add("calculate_severance_pay")
    return names & CALCULATION_ISSUES.keys()


def inputs_for_tool(state: dict, name: str) -> dict:
    current = state.get("calculation_inputs", {})
    # 老 Checkpoint 只迁移已知同义字段，绝不根据工龄伪造起止日期。
    if not current and state.get("severance_inputs"):
        old = state["severance_inputs"]
        current = {new: old[key] for key, new in {"type": "scenario", "monthlySalary": "average_monthly_wage", "avgWage": "local_average_monthly_wage", "noticeSalary": "previous_month_wage", "minimumWage": "minimum_monthly_wage", "standardContext": "standard_context", "requiresSpecialRules": "requires_special_rules"}.items() if key in old and (key != "type" or old[key] in {"N", "N+1", "2N"})}
    return CalculationInputs.model_validate(current).model_dump(mode="json", include=CAPABILITY_FIELDS[name], exclude_none=True)


def calculation_model_view(value: dict) -> dict:
    """Checkpoint/API 保留完整明细；模型只接收摘要，避免 CSV 行无限膨胀上下文。"""
    result = {}
    for key, item in value.items():
        if key.endswith("_csv") and isinstance(item, str):
            result[key] = {"sha256": hashlib.sha256(item.encode("utf-8")).hexdigest(), "bytes": len(item.encode("utf-8"))}
        elif key in {"records", "daily_calculations"} and isinstance(item, list):
            result[key + "_count"] = len(item)
        elif isinstance(item, dict):
            result[key] = calculation_model_view(item)
        else:
            result[key] = item
    return result


class CalculationData(BaseModel):
    """Server 的可验证结果契约；不包含任何本项目法律引用。"""

    model_config = ConfigDict(extra="forbid")
    capability: CalculationName
    amount: Money
    currency: Literal["CNY"] = "CNY"
    inputs: dict
    details: dict
    upstream_source_anchors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    upstream_revision: Literal[UPSTREAM_REVISION] = UPSTREAM_REVISION
