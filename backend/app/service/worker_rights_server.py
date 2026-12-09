"""计算专用 stdio MCP；直接复用 Apache-2.0 上游函数，不加载其法库/案件系统。"""

import hashlib

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict

from backend.vendor.worker_rights_cn import calculator
from ..model.calculation import CalculationData, CalculationInputs, CalculationName, CAPABILITY_FIELDS


mcp = FastMCP("worker-rights-cn-calculations")


class CSVParseResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    schema_version: str
    source_sha256: str
    record_count: int
    period_start: str
    period_end: str
    records: list[dict]


def calculate_capability(name: CalculationName, inputs: CalculationInputs) -> CalculationData:
    values = inputs.model_dump(mode="json", include=CAPABILITY_FIELDS[name], exclude_none=True)
    data = dict(values)
    wage_key = {"calculate_unsigned_contract_wages": "unsigned_contract_monthly_wage", "calculate_annual_leave": "annual_leave_monthly_wage"}.get(name, "average_monthly_wage")
    if wage_key in values:
        data["average_monthly_wage"] = values[wage_key]
    payroll = calculator.parse_payroll_csv(inputs.payroll_csv.lstrip("\ufeff"), source_sha256=hashlib.sha256(inputs.payroll_csv.encode("utf-8")).hexdigest()) if inputs.payroll_csv else None
    if payroll:
        if getattr(inputs, wage_key) is not None and getattr(inputs, wage_key) != payroll["average_monthly_wage"]:
            raise calculator.InputError("工资 CSV 平均值与已确认平均工资冲突，请先核对")
        data["average_monthly_wage"] = payroll["average_monthly_wage"]
    if name == "calculate_overtime_pay":
        attendance = calculator.parse_attendance_csv(inputs.attendance_csv.lstrip("\ufeff"), source_sha256=hashlib.sha256(inputs.attendance_csv.encode("utf-8")).hexdigest())
        details = calculator.calculate_overtime(data, attendance)
        amount = details["overtime_pay_total"]
        anchors = details.pop("source_anchors", [])
        warnings = ["仅支持标准工时制；日期类型、安排加班、补休和工资基数须由案件分析确认。"]
    else:
        # 综合计算器要求工龄和工资。独立附加项目不使用工龄，以固定零工龄隔离其无关 N 路径，
        # 不把该内部占位值写入案件事实或返回输入，也不向 Agent 返回综合请求权/总额。
        if name != "calculate_severance_pay":
            data.update(start_date="2000-01-01", end_date="2000-01-01")
            data.setdefault("average_monthly_wage", 0)
        data["termination_type"] = "n_plus_one" if inputs.scenario == "N+1" else "unknown"
        calculated = calculator.calculate(data)
        if name == "calculate_severance_pay":
            path = {"N": "economic_compensation_n", "N+1": "n_plus_one", "2N": "unlawful_termination_2n"}[inputs.scenario]
            amount = calculated["claim_paths"][path]
            details = {"service_period": calculated["service_period"], "base_amounts": calculated["base_amounts"], "scenario": inputs.scenario}
        else:
            path = {"calculate_unpaid_wages": "unpaid_wages", "calculate_unsigned_contract_wages": "unsigned_contract_double_wage", "calculate_annual_leave": "unused_annual_leave_extra"}[name]
            amount = calculated["additional_claims"][path]
            details = {path: amount}
            if name == "calculate_unpaid_wages":
                details["calculation"] = "已确认拖欠工资本金；不推算应付期间、利息或额外赔偿"
            else:
                details["average_monthly_wage"] = data["average_monthly_wage"]
        anchors = calculated["source_anchors"][path]
        warnings = calculated["warnings"][:2]
        if name == "calculate_annual_leave":
            warnings.append("金额是按确认补付倍数计算的差额，不含已支付的正常工资。")
    if payroll:
        details["payroll"] = payroll
    return CalculationData(capability=name, amount=amount, inputs=values, details=details,
                           upstream_source_anchors=anchors, warnings=warnings)


@mcp.tool(name="worker_rights.calculate_compensation")
def calculate_compensation(input: CalculationInputs) -> CalculationData:
    """经济补偿 N/N+1/2N 假设试算；不判断法律责任，不计算税费。"""
    return _calculate("calculate_severance_pay", input)


def _calculate(name, inputs):
    # 服务端也执行与 Agent 相同的校验，直接 MCP 调用不能绕过必要参数/能力边界。
    from .calculations import prepare_calculation
    prepared, problem = prepare_calculation(name, inputs.model_dump(mode="json", include=CAPABILITY_FIELDS[name], exclude_none=True))
    if problem:
        raise ValueError(problem["message"] + "；" + "、".join(problem.get("missing_fields", [])))
    return calculate_capability(name, prepared)


def _register(name, description):
    def run(input: CalculationInputs) -> CalculationData:
        return _calculate(name, input)
    mcp.add_tool(run, name="worker_rights." + name.removeprefix("calculate_"), description=description)


_register("calculate_unpaid_wages", "整理已确认的拖欠工资本金，不确定责任或另加赔偿")
_register("calculate_unsigned_contract_wages", "计算未签合同二倍工资差额，计赔月数须已确认，不重复计算正常工资")
_register("calculate_annual_leave", "计算未休年休假补付工资，天数、基数及补付倍数须已确认")
_register("calculate_overtime_pay", "用实际考勤 CSV 计算标准工时制加班工资；日期类型和工资基数由用户确认")


@mcp.tool(name="worker_rights.parse_payroll_csv")
def parse_payroll_csv(csv_text: str) -> CSVParseResult:
    """解析用户提交的 UTF-8 工资 CSV，不读取本地路径或保存文件。"""
    if len(csv_text) > 200000:
        raise ValueError("CSV 过大")
    return CSVParseResult.model_validate(calculator.parse_payroll_csv(csv_text.lstrip("\ufeff"), source_sha256=hashlib.sha256(csv_text.encode("utf-8")).hexdigest()))


@mcp.tool(name="worker_rights.parse_attendance_csv")
def parse_attendance_csv(csv_text: str) -> CSVParseResult:
    """解析实际考勤 CSV，返回逐日加班分钟；不认定加班安排或日期类型。"""
    if len(csv_text) > 200000:
        raise ValueError("CSV 过大")
    return CSVParseResult.model_validate(calculator.parse_attendance_csv(csv_text.lstrip("\ufeff"), source_sha256=hashlib.sha256(csv_text.encode("utf-8")).hexdigest()))


if __name__ == "__main__":
    mcp.run(transport="stdio")
