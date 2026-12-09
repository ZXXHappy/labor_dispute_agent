"""计算能力共享前置校验，供 Agent 调度和 stdio Server 使用。"""

from pydantic import ValidationError
from backend.vendor.worker_rights_cn.calculator import completed_months
from ..model.calculation import CalculationInputs


def prepare_calculation(name, inputs):
    """调度前及 MCP 端共用参数校验；不推算未知事实或法律适用条件。"""
    try:
        facts = CalculationInputs.model_validate(inputs)
    except ValidationError:
        return None, {"status": "needs_input", "missing_fields": ["请核对计算参数格式及日期先后"], "message": "计算参数无效，请补充明确事实。"}
    labels = {
        "calculate_severance_pay": {"start_date": "计入工龄的入职日期（YYYY-MM-DD）", "end_date": "解除或终止日期（YYYY-MM-DD）", "average_monthly_wage": "解除前平均应得月工资", "scenario": "明确选择 N、N+1 或 2N 假设试算方案", "local_average_monthly_wage": "适用年度当地职工月平均工资", "minimum_monthly_wage": "适用当地最低月工资", "standard_context": "地方工资标准的地区、年度及来源说明"},
        "calculate_unpaid_wages": {"unpaid_wages": "已确认的拖欠工资本金合计（元）"},
        "calculate_unsigned_contract_wages": {"unsigned_contract_monthly_wage": "适用二倍工资差额的已确认月工资基数", "unsigned_contract_months_owed": "已确认应补未签合同二倍工资差额月数（不超过11）"},
        "calculate_annual_leave": {"annual_leave_monthly_wage": "适用年休假工资的平均月工资", "unused_annual_leave_days": "已确认未休且应补付的年休假天数", "annual_leave_extra_multiplier": "扣除已付正常工资后的应补付倍数"},
        "calculate_overtime_pay": {"work_schedule_type": "适用的工时制度", "overtime_monthly_wage_base": "已确认的加班月工资基数", "attendance_csv": "实际考勤 CSV：work_date,started_at,ended_at,break_minutes,day_type,compensatory_leave_minutes"},
    }[name].copy()
    if name == "calculate_severance_pay" and facts.scenario == "N+1":
        labels["previous_month_wage"] = "上一个月实际工资（不能以平均工资代替）"
    wage_key = next((key for key in ("average_monthly_wage", "unsigned_contract_monthly_wage", "annual_leave_monthly_wage") if key in labels), None)
    if facts.payroll_csv and wage_key:
        try:
            from backend.vendor.worker_rights_cn.calculator import parse_payroll_csv, InputError
            payroll = parse_payroll_csv(facts.payroll_csv.lstrip("\ufeff"))
            if getattr(facts, wage_key) is not None and getattr(facts, wage_key) != payroll["average_monthly_wage"]:
                raise InputError("工资 CSV 与已确认平均工资冲突")
            facts = facts.model_copy(update={wage_key: payroll["average_monthly_wage"]})
        except ValueError:
            return None, {"status": "needs_input", "missing_fields": ["请核对工资 CSV 格式或与平均工资的冲突"], "message": "工资来源不能确认。"}
    missing = [label for key, label in labels.items() if getattr(facts, key) is None or getattr(facts, key) == ""]
    if missing:
        return None, {"status": "needs_input", "missing_fields": missing, "message": "请补充或确认必要计算参数，不能推算日期、工资标准或请求权适用条件。"}
    reason = None
    if name == "calculate_severance_pay":
        if facts.requires_special_rules or facts.start_date.year < 2008:
            reason = "历史分段或特殊工龄需要人工核定，当前上游基础计算器不支持。"
        elif facts.end_date <= facts.start_date:
            reason = "请确认有效的劳动关系起止日期。"
        elif facts.end_date.day != facts.start_date.day:
            reason = "上游工龄折算只使用已满整月，未处理整月外余天；本次日期需人工核定，停止自动试算。"
        elif facts.average_monthly_wage < facts.minimum_monthly_wage or facts.minimum_monthly_wage > facts.local_average_monthly_wage * 3:
            reason = "工资低于最低标准或地方工资标准冲突，不能使用未确认的计算基数。"
        elif facts.scenario == "2N" and facts.average_monthly_wage > facts.local_average_monthly_wage * 3 and completed_months(facts.start_date, facts.end_date) > 144:
            reason = "上游对高工资赔偿也按补偿封顶；长工龄的高工资违法解除赔偿须人工核定。"
    if name == "calculate_overtime_pay":
        if facts.work_schedule_type != "standard":
            reason = "上游加班计算仅支持标准工时制。"
        else:
            from backend.vendor.worker_rights_cn.calculator import parse_attendance_csv
            try:
                parse_attendance_csv(facts.attendance_csv.lstrip("\ufeff"))
            except ValueError:
                return None, {"status": "needs_input", "missing_fields": ["请核对实际考勤 CSV 的日期、时间段、日期类型、休息和补休分钟"], "message": "考勤 CSV 无效，不能计算。"}
    if reason:
        return None, {"status": "unsupported", "message": reason}
    return facts, None


