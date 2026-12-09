"""真实 stdio MCP 和原计算函数；任务场景使用确定性模型，不伪称真实 LLM 评测。"""

import asyncio
import hashlib

import pytest
from pydantic import ValidationError

from backend.app.config import Settings
from backend.app.model.calculation import CalculationInputs, CALCULATION_ISSUES, inputs_for_tool, calculation_model_view
from backend.app.model.workflow import TurnUnderstanding
from backend.app.service.calculations import prepare_calculation
from backend.app.service.mcp_client import WorkerRightsMCPClient, MCP_TOOLS, MCPServiceError
from tests.planning_support import issue_draft
from tests.test_agent_execution import ExecutionModel
from tests.test_severance import INPUTS, RemoteStub
from tests.test_workflow import FakeKnowledge


PAYROLL = "month,gross_wage\n2025-01,8000\n2025-02,10000\n"
ATTENDANCE = (
    "work_date,started_at,ended_at,break_minutes,day_type,compensatory_leave_minutes\n"
    "2025-01-02,2025-01-02T09:00,2025-01-02T20:00,60,workday,0\n"
    "2025-01-04,2025-01-04T09:00,2025-01-04T18:00,60,rest_day,120\n"
    "2025-01-01,2025-01-01T09:00,2025-01-01T18:00,60,statutory_holiday,0\n"
)
# 上游要求按时间排序；节假日类型来自显式输入，不由计算器推断。
ATTENDANCE = ATTENDANCE.splitlines()[0] + "\n" + "\n".join(sorted(ATTENDANCE.splitlines()[1:])) + "\n"
EXTRAS = {
    "unpaid_wages": 5000,
    "unsigned_contract_monthly_wage": 9000, "unsigned_contract_months_owed": 3,
    "annual_leave_monthly_wage": 8700, "unused_annual_leave_days": 3, "annual_leave_extra_multiplier": 2,
    "work_schedule_type": "standard", "overtime_monthly_wage_base": 8700, "attendance_csv": ATTENDANCE,
}


@pytest.fixture
def client():
    return WorkerRightsMCPClient(Settings())


async def test_real_stdio_starts_and_discovers_only_calculations_and_csv(client):
    tools = await client.adiscover()
    assert {tool["name"] for tool in tools} == {*MCP_TOOLS.values(), "worker_rights.parse_payroll_csv", "worker_rights.parse_attendance_csv"}
    assert all(tool.get("outputSchema") for tool in tools)


@pytest.mark.parametrize("changes,amount", [
    ({}, 27000), ({"scenario": "N+1", "previous_month_wage": 11000}, 38000),
    ({"scenario": "2N"}, 54000), ({"end_date": "2025-06-01"}, 22500),
    ({"end_date": "2025-07-01"}, 27000), ({"end_date": "2023-06-01"}, 4500),
    ({"end_date": "2023-07-01"}, 9000),
    ({"start_date": "2009-01-01", "average_monthly_wage": 40000}, 360000),
    ({"start_date": "2014-01-01", "average_monthly_wage": 40000, "scenario": "2N"}, 720000),
])
async def test_real_mcp_severance_matches_upstream_calculator(client, changes, amount):
    result = await client.acalculate("calculate_severance_pay", CalculationInputs(**(INPUTS | changes)))
    assert result["data"]["amount"] == amount
    assert "grossSeverance" not in result["data"] and "tax" not in result["data"]
    assert "source_anchors" not in result["data"] and result["data"]["upstream_source_anchors"]


@pytest.mark.parametrize("name,amount", [
    ("calculate_unpaid_wages", 5000), ("calculate_unsigned_contract_wages", 27000),
    ("calculate_annual_leave", 2400), ("calculate_overtime_pay", 1950),
])
async def test_real_mcp_other_capabilities_and_parallel_subprocesses(client, name, amount):
    # 综合快照中存在其他请求，服务必须只计算指定能力，不把附加请求累计进 N。
    result = await client.acalculate(name, CalculationInputs(**(INPUTS | EXTRAS)))
    assert result["data"]["amount"] == amount
    assert set(result["data"]["inputs"]) == set(inputs_for_tool({"calculation_inputs": INPUTS | EXTRAS}, name))


async def test_real_csv_parsers_and_imported_wage_use_original_functions(client):
    payroll, attendance = await asyncio.gather(
        client.acall("worker_rights.parse_payroll_csv", {"csv_text": "\ufeff" + PAYROLL}),
        client.acall("worker_rights.parse_attendance_csv", {"csv_text": ATTENDANCE}),
    )
    assert payroll["average_monthly_wage"] == 9000 and payroll["record_count"] == 2
    assert payroll["source_sha256"] == hashlib.sha256(("\ufeff" + PAYROLL).encode()).hexdigest()
    assert attendance["total_overtime_minutes"] == 960
    result = await client.acalculate("calculate_severance_pay", CalculationInputs(**(INPUTS | {"average_monthly_wage": None, "payroll_csv": PAYROLL})))
    assert result["data"]["amount"] == 27000
    assert result["data"]["details"]["payroll"]["source_sha256"] == hashlib.sha256(PAYROLL.encode()).hexdigest()


@pytest.mark.parametrize("name,values", [
    ("calculate_unsigned_contract_wages", {"unsigned_contract_months_owed": 2}),
    ("calculate_annual_leave", {"unused_annual_leave_days": 2, "annual_leave_extra_multiplier": 2}),
])
async def test_payroll_import_applies_to_explicit_capability_base(client, name, values):
    result = await client.acalculate(name, CalculationInputs(**values, payroll_csv=PAYROLL))
    assert result["data"]["amount"] > 0
    assert result["data"]["details"]["payroll"]["average_monthly_wage"] == 9000


@pytest.mark.parametrize("name,values", [
    ("calculate_severance_pay", INPUTS | {"average_monthly_wage": 1, "payroll_csv": PAYROLL}),
    ("calculate_overtime_pay", EXTRAS | {"work_schedule_type": "flexible"}),
    ("calculate_overtime_pay", EXTRAS | {"attendance_csv": ATTENDANCE + ATTENDANCE.splitlines()[1] + "\n"}),
])
def test_conflicting_or_unsupported_inputs_stop_before_execution(name, values):
    _, problem = prepare_calculation(name, values)
    assert problem["status"] in {"needs_input", "unsupported"}


def test_legacy_checkpoint_migration_does_not_invent_dates_or_retain_tax_parameters():
    arguments = inputs_for_tool({"severance_inputs": {"type": "N", "monthlySalary": 9000, "workMonths": 36, "taxFreeLimit": 360000}}, "calculate_severance_pay")
    assert arguments["average_monthly_wage"] == 9000
    assert not {"start_date", "end_date", "taxFreeLimit", "workMonths"} & arguments.keys()
    _, problem = prepare_calculation("calculate_severance_pay", arguments)
    assert problem["status"] == "needs_input"


@pytest.mark.parametrize("name", list(CALCULATION_ISSUES))
def test_planner_validates_capabilities_against_issue_type(name):
    issue_type = next(iter(CALCULATION_ISSUES[name]))
    payload = dict(fact_updates={}, question=None, search_query="计算", request_severance=name == "calculate_severance_pay")
    TurnUnderstanding(**payload, issues=[issue_draft(issue_type=issue_type, calculation_requirements=[name])])
    with pytest.raises(ValidationError):
        TurnUnderstanding(**payload, issues=[issue_draft(issue_type="scope_boundary", calculation_requirements=[name])])


async def test_all_five_tasks_use_real_mcp_and_reuse_results_after_checkpoint(tmp_path, analyzer_factory):
    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "real-mcp.sqlite3"), FakeKnowledge())
    issues = [issue_draft(name, issue_type=next(iter(types)), basis_facts=["咨询条件"], calculation_requirements=[name]) for name, types in CALCULATION_ISSUES.items()]
    model = ExecutionModel(issues, facts={"咨询条件": "明确的假设条件"}, calculate=True)
    model.calculation_inputs = INPUTS | EXTRAS
    analyzer.model = model
    first = await analyzer.case_service.turn("按明确假设分别试算所有金额，考勤数据如下：\n" + ATTENDANCE, request_id="all-real-mcp")
    assert first["status"] == "succeeded"
    assert len(first["result"]["tool_results"]) == 5
    assert all(row["result"]["source"] == "worker-rights-cn" for row in first["result"]["tool_results"])
    state = await analyzer.get_conversation(first["case_id"])
    assert all(task["status"] == "succeeded" for task in state["tasks"].values())
    assert len({row["execution_key"] for row in first["result"]["tool_results"]}) == 5
    second = await analyzer.case_service.turn("确认相同条件", first["case_id"])
    assert second["status"] == "succeeded" and len(model.selections) == 5
    assert second["result"]["tool_results"] == first["result"]["tool_results"]
    # 仅年假基数纠正；另外四项计算的输入指纹和成功结果应保持有效。
    model.calculation_inputs = model.calculation_inputs | {"annual_leave_monthly_wage": 9000}
    third = await analyzer.case_service.turn("年假工资基数更正为9000", first["case_id"])
    assert third["status"] == "succeeded" and len(model.selections) == 6
    assert model.selections[-1]["kind"] == "calculate_annual_leave"


async def test_new_calculation_discovered_during_analysis_enters_chooser_and_native_interrupt(tmp_path, analyzer_factory):
    remote = RemoteStub()
    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "new-task.sqlite3"), FakeKnowledge(), remote)
    model = ExecutionModel([issue_draft("年休假", issue_type="annual_leave")])
    model.calculation_inputs = {"unused_annual_leave_days": 3}
    model.understanding = {"requested_calculations": ["calculate_annual_leave"]}
    model.decide = lambda payload: {"tool_requests": [{"name": "calculate_annual_leave"}]}
    analyzer.model = model
    first = await analyzer.case_service.turn("仅按明确条件试算年假补付")
    assert first["status"] == "waiting_input" and not remote.calls
    model.calculation_inputs |= {"annual_leave_monthly_wage": 8700, "annual_leave_extra_multiplier": 2}
    second = await analyzer.case_service.turn("已确认月工资8700，补付倍数2", first["case_id"], clarification_id=first["pending_clarification"]["clarification_id"])
    assert second["status"] == "succeeded" and len(model.selections) == len(remote.calls) == 1
    assert model.selections[0]["kind"] == "calculate_annual_leave"


async def test_failed_new_capability_can_resume_without_repeating_independent_success(tmp_path, analyzer_factory):
    remote = RemoteStub()
    original = remote.acalculate
    fail = True
    async def calculate(name, arguments):
        if name == "calculate_annual_leave" and fail:
            raise MCPServiceError("timeout")
        return await original(name, arguments)
    remote.acalculate = calculate
    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "resume.sqlite3"), FakeKnowledge(), remote)
    model = ExecutionModel([issue_draft("欠薪", issue_type="unpaid_wages", calculation_requirements=["calculate_unpaid_wages"]),
                            issue_draft("年假", issue_type="annual_leave", calculation_requirements=["calculate_annual_leave"])])
    model.calculation_inputs = {key: value for key, value in EXTRAS.items() if key != "attendance_csv"}
    analyzer.model = model
    first = await analyzer.case_service.turn("按明确假设计算欠薪和年假")
    assert first["status"] == "blocked" and len(remote.calls) == 1
    fail = False
    second = await analyzer.case_service.resume_turn(first["turn_id"], "resume-new-capability")
    assert second["status"] == "succeeded" and len(remote.calls) == 2
    assert await analyzer.case_service.resume_turn(first["turn_id"], "resume-new-capability") == second


async def test_recovery_from_old_service_checkpoint_reenters_understand(tmp_path, analyzer_factory):
    remote = RemoteStub()
    remote.error = "timeout"
    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "migration.sqlite3"), FakeKnowledge(), remote)
    model = ExecutionModel([issue_draft("补偿", calculation_requirements=["calculate_severance_pay"])], calculate=True)
    analyzer.model = model
    first = await analyzer.case_service.turn("明确按N试算")
    snapshot = await analyzer.conversation_snapshot(first["case_id"])
    await analyzer.conversation_graph.aupdate_state(snapshot.config, {"retrieval_identity": {"execution_schema": 2, "tool_endpoint": "retired-service"}})
    remote.error = None
    model.calculation_inputs = INPUTS | {"start_date": None, "end_date": None}
    recovered = await analyzer.case_service.resume_turn(first["turn_id"], "upgrade-recovery")
    assert recovered["status"] == "waiting_input"
    assert len(remote.calls) == 2  # 之前的有限重试，没有重放旧参数。


def test_model_context_contains_csv_digest_and_totals_without_raw_rows():
    result = {"inputs": {"attendance_csv": ATTENDANCE}, "details": {"records": [{"private": "row"}], "daily_calculations": [{}], "overtime_pay_total": 1950}}
    view = calculation_model_view(result)
    assert view["inputs"]["attendance_csv"]["sha256"] == hashlib.sha256(ATTENDANCE.encode()).hexdigest()
    assert view["details"] == {"records_count": 1, "daily_calculations_count": 1, "overtime_pay_total": 1950}
    assert result["details"]["records"] == [{"private": "row"}]


def test_model_calculation_request_only_accepts_empty_argument_object():
    from backend.app.model.execution import CalculationRequest
    assert CalculationRequest(name="calculate_annual_leave", arguments={}).arguments.model_dump() == {}
    with pytest.raises(ValidationError):
        CalculationRequest(name="calculate_annual_leave", arguments={"annual_leave_monthly_wage": 999999})


async def test_generated_csv_is_rejected_before_tool_execution(tmp_path, analyzer_factory):
    from backend.app.exceptions import ModelOutputError
    remote = RemoteStub()
    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "csv-origin.sqlite3"), FakeKnowledge(), remote)
    model = ExecutionModel([issue_draft("加班", issue_type="overtime", calculation_requirements=["calculate_overtime_pay"])])
    model.calculation_inputs = {key: value for key, value in EXTRAS.items() if key in {"attendance_csv", "work_schedule_type", "overtime_monthly_wage_base"}}
    analyzer.model = model
    with pytest.raises(ModelOutputError, match="CSV input"):
        await analyzer.case_service.turn("我没有提供任何实际考勤记录")
    assert not remote.calls and not model.selections


async def test_upstream_anchors_cannot_become_analysis_citations(tmp_path, analyzer_factory):
    from backend.app.model.workflow import LegalAnalysisDraft
    from backend.app.model.execution import IssueAnalysisDraft
    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "anchors.sqlite3"), FakeKnowledge(), RemoteStub())
    class CitationModel(ExecutionModel):
        def with_structured_output(self, schema, *, method):
            delegate = super().with_structured_output(schema, method=method)
            class Runnable:
                async def ainvoke(self, prompt):
                    result = await delegate.ainvoke(prompt)
                    if schema in {LegalAnalysisDraft, IssueAnalysisDraft}:
                        result.citation_ids.append("LCL-2012#art47")
                    return result
            return Runnable()
    analyzer.model = CitationModel([issue_draft("补偿", calculation_requirements=["calculate_severance_pay"])], calculate=True)
    response = await analyzer.case_service.turn("明确按N假设试算")
    assert response["status"] == "succeeded"
    assert "LCL-2012#art47" not in {row["id"] for row in response["result"]["articles"]}
    assert response["result"]["tool_results"][0]["result"]["data"]["upstream_source_anchors"]


async def test_saved_inputs_do_not_authorize_an_unrequested_calculation(tmp_path, analyzer_factory):
    from backend.app.exceptions import ModelOutputError
    remote = RemoteStub()
    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "intent.sqlite3"), FakeKnowledge(), remote)
    model = ExecutionModel([issue_draft("工资规则", issue_type="unpaid_wages")])
    model.calculation_inputs = {"unpaid_wages": 5000}
    model.decide = lambda payload: {"tool_requests": [{"name": "calculate_unpaid_wages"}]}
    analyzer.model = model
    with pytest.raises(ModelOutputError, match="not allowed"):
        await analyzer.case_service.turn("仅咨询工资支付规则，不需要计算金额")
    assert not remote.calls and len(model.assessments) == 2  # 最多一次契约纠正。


async def test_cancelled_calculation_invalidates_its_analysis_without_erasing_history(tmp_path, analyzer_factory):
    remote = RemoteStub()
    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "cancel.sqlite3"), FakeKnowledge(), remote)
    model = ExecutionModel([issue_draft("欠薪", issue_type="unpaid_wages", basis_facts=["工资情况"], calculation_requirements=["calculate_unpaid_wages"])], facts={"工资情况": "已确认拖欠"})
    model.calculation_inputs = {"unpaid_wages": 5000}
    analyzer.model = model
    first = await analyzer.case_service.turn("明确按已确认本金计算欠薪")
    model.issues = [issue_draft("欠薪", issue_type="unpaid_wages", basis_facts=["工资情况"])]
    second = await analyzer.case_service.turn("取消金额试算，继续咨询法律规则", first["case_id"])
    assert second["status"] == "succeeded" and second["result"]["tool_results"] == []
    assert len(model.assessments) == 3 and len(remote.calls) == 1
    detail = await analyzer.case_service.get_case(first["case_id"])
    assert detail.messages[1].result["tool_results"][0]["result"]["data"]["amount"] == 5000
