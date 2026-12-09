"""Latest typed state, limited MCP payload, error guards and persisted history."""


from copy import deepcopy
import json

from langchain_core.messages import ToolMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
import pytest

from backend.app.config import Settings
from backend.app.database import Database
from backend.app.dependencies import get_analyzer, get_case_service
from backend.app.main import app
from backend.app.exceptions import ModelOutputError
from backend.app.model.calculation import CalculationInputs, CALCULATION_ISSUES, inputs_for_tool
from backend.app.service.worker_rights_server import calculate_capability
from backend.app.model.workflow import LegalAnalysisDraft, TurnUnderstanding
from backend.app.service.cases import CaseRepository, CaseService
from backend.app.service.mcp_client import MCPServiceError
from backend.app.service.tools import create_tools
from tests.test_tools import ToolModel
from tests.planning_support import issue_draft


INPUTS = {"scenario": "N", "average_monthly_wage": 9000, "start_date": "2023-01-01", "end_date": "2026-01-01",
          "local_average_monthly_wage": 10000, "minimum_monthly_wage": 2500,
          "standard_context": "固定测试标准，非真实地区年度数据"}


class RemoteStub:
    def __init__(self):
        self.calls = []
        self.error = None

    async def acalculate(self, name, arguments):
        self.calls.append(inputs_for_tool({"calculation_inputs": arguments.model_dump(mode="json")}, name))
        if self.error:
            raise MCPServiceError(self.error)
        result = calculate_capability(name, arguments)
        return {"data": result.model_dump(mode="json"), "content": []}


class EmptyKnowledge:
    def search(self, query, limit):
        return []


class SeveranceModel(ToolModel):
    def __init__(self, inputs):
        # Extra model-supplied hidden inputs must be overwritten by InjectedState.
        super().__init__([{"id": "mcp-call", "name": "calculate_severance_pay", "args": {"inputs": INPUTS | {"average_monthly_wage": 999999}}}])
        self.inputs = inputs

    def with_structured_output(self, schema, *, method):
        if schema is not TurnUnderstanding:
            return super().with_structured_output(schema, method=method)
        owner = self

        class Runnable:
            async def ainvoke(self, prompt):
                return TurnUnderstanding(issues=[issue_draft(calculation_requirements=["calculate_severance_pay"])], fact_updates=owner.updates, question=None, search_query="补偿试算",
                                         calculation_inputs=CalculationInputs(**owner.inputs), request_severance=True)
        return Runnable()


async def test_tool_schema_hides_all_state_and_old_calculator_is_not_registered():
    tools = create_tools(EmptyKnowledge(), RemoteStub())
    assert [tool.name for tool in tools] == ["lookup_law_article", *CALCULATION_ISSUES]
    schema = convert_to_openai_tool(tools[1])["function"]["parameters"]
    assert schema["properties"] == {}


@pytest.mark.parametrize("field", ["average_monthly_wage", "start_date", "end_date", "scenario", "local_average_monthly_wage", "minimum_monthly_wage", "standard_context"])
async def test_missing_parameters_do_not_infer_standards_or_call_remote(tmp_path, field, analyzer_factory):
    remote = RemoteStub()
    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3"), EmptyKnowledge(), remote)
    analyzer.model = SeveranceModel(INPUTS | {field: None})
    result = (await analyzer.run("请按我选择的方案试算，但还有参数未提供"))
    assert result["status"] == "waiting_input"
    assert result["pending_clarification"]["questions"]
    assert remote.calls == []
    assert analyzer.model.final_messages == []  # A model is never asked to fill in a missing amount.
    await analyzer.checkpointer.conn.close()


@pytest.mark.parametrize("changes", [
    {"average_monthly_wage": 2000}, {"end_date": "2026-01-02"}, {"start_date": "2007-01-01"},
    {"scenario": "2N", "average_monthly_wage": 40000, "start_date": "2009-01-01"}, {"requires_special_rules": True},
    {"minimum_monthly_wage": 35000, "average_monthly_wage": 40000},
])
async def test_unconfirmed_rules_are_blocked_without_amount_or_remote_call(tmp_path, changes, analyzer_factory):
    remote = RemoteStub()
    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3"), EmptyKnowledge(), remote)
    analyzer.model = SeveranceModel(INPUTS | changes)
    result = (await analyzer.run("请试算这一特殊情形的补偿金额"))
    assert result["status"] == "blocked"
    task = next(task for task in result["tasks"].values() if task["kind"] == "calculate_severance_pay")
    assert task["result"]["status"] == "unsupported" and "amount" not in task["result"]
    assert remote.calls == []
    assert analyzer.model.final_messages == []
    await analyzer.checkpointer.conn.close()


@pytest.mark.parametrize("scenario", ["N+1"])
async def test_notice_salary_must_be_provided_separately(tmp_path, scenario, analyzer_factory):
    remote = RemoteStub()
    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3"), EmptyKnowledge(), remote)
    analyzer.model = SeveranceModel(INPUTS | {"scenario": scenario})
    result = (await analyzer.run("请按所选额外月份方案试算"))
    assert result["status"] == "waiting_input"
    assert any("上一个月" in field["question"] for field in result["pending_clarification"]["questions"])
    assert remote.calls == []
    await analyzer.checkpointer.conn.close()


@pytest.mark.parametrize("expected,changes", [
    (140000, {"scenario": "N+1", "average_monthly_wage": 40000, "previous_month_wage": 50000}),
    (54000, {"scenario": "2N"}),
    (27000, {}),
])
async def test_selected_scenarios_use_remote_results_and_explicit_notice_salary(tmp_path, expected, changes, analyzer_factory):
    remote = RemoteStub()
    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3"), EmptyKnowledge(), remote)
    analyzer.model = SeveranceModel(INPUTS | changes)
    result = await analyzer.run("请按明确选择的试算方案调用计算工具")
    data = result["tool_results"][0]["result"]["data"]
    assert data["amount"] == expected
    assert remote.calls[-1]["scenario"] == changes.get("scenario", "N")
    if "previous_month_wage" in changes:
        assert remote.calls[-1]["previous_month_wage"] == changes["previous_month_wage"]
    await analyzer.checkpointer.conn.close()


async def test_required_calculation_without_tool_call_cannot_fall_back_to_model(tmp_path, analyzer_factory):
    remote = RemoteStub()
    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3"), EmptyKnowledge(), remote)
    model = SeveranceModel(INPUTS)
    model.selected_calls = []
    analyzer.model = model
    with pytest.raises(ModelOutputError):
        (await analyzer.run("请试算经济补偿N，参数已明确提供"))
    assert remote.calls == [] and model.final_messages == []
    await analyzer.checkpointer.conn.close()


@pytest.mark.parametrize("unsupported_text", ["如果工龄三年应为36,000元。", "补偿可调整为三万六千元。"])
async def test_model_cannot_add_unreturned_hypothetical_amounts(tmp_path, unsupported_text, analyzer_factory):
    class IncorrectExplanation(SeveranceModel):
        def with_structured_output(self, schema, *, method):
            if schema is TurnUnderstanding:
                return super().with_structured_output(schema, method=method)

            class Runnable:
                async def ainvoke(self, prompt):
                    return schema(analysis=unsupported_text, issues=[unsupported_text], citation_ids=[],
                                  suggestions=[unsupported_text], missing_information=[unsupported_text],
                                  **({"calculation_basis": "explicit_scenario"} if schema.__name__ == "IssueAnalysisDraft" else {}))
            return Runnable()

    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3"), EmptyKnowledge(), RemoteStub())
    analyzer.model = IncorrectExplanation(INPUTS | {"end_date": "2025-06-01"})
    result = (await analyzer.run("请按最新工龄试算，不要推演其他数值"))
    assert "22500.0元" in result["analysis"]
    assert unsupported_text not in json.dumps(result, ensure_ascii=False)
    assert result["suggestions"] == result["missing_information"] == []
    assert (await analyzer.get_conversation("empty")) == {}
    await analyzer.checkpointer.conn.close()


async def test_historical_remote_explanation_is_guarded_without_rewriting_checkpoint(tmp_path, analyzer_factory, blocking_io):
    settings = Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3")
    analyzer = await analyzer_factory(settings, EmptyKnowledge(), RemoteStub())
    analyzer.model = SeveranceModel(INPUTS | {"end_date": "2025-06-01"})
    database = Database(settings.checkpoint_db_path)
    await database.initialize()
    service = CaseService(CaseRepository(database), analyzer, workers=blocking_io)
    turn = (await service.turn("请试算N，工龄两年五个月整"))
    case_id = turn["case_id"]
    state = (await analyzer.get_conversation(case_id))
    bad_result = deepcopy(turn["result"])
    bad_result["analysis"] = "旧解释额外推演36,000元。"
    last = state["messages"][-1]
    bad_message = last.model_copy(update={"content": bad_result["analysis"], "additional_kwargs": {**last.additional_kwargs, "result": bad_result}})
    (await analyzer.conversation_graph.aupdate_state({"configurable": {"thread_id": case_id}}, {"result": bad_result, "messages": [bad_message]}))
    detail = (await service.get_case(case_id))
    assert "36,000" not in detail.result["analysis"]
    assert "22500.0元" in detail.messages[-1].content
    assert (await analyzer.get_conversation(case_id))["result"]["analysis"] == bad_result["analysis"]
    await analyzer.checkpointer.conn.close()
    (await database.engine.dispose())


async def test_multiturn_corrections_payload_tool_message_error_and_restart(tmp_path, analyzer_factory, blocking_io, http_client_factory):
    settings = Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3")
    remote = RemoteStub()
    analyzer = await analyzer_factory(settings, EmptyKnowledge(), remote)
    model = SeveranceModel(INPUTS | {"average_monthly_wage": None})
    model.updates = {"税务公告免税额度": "360000", "最低月工资": "2500", "适用补偿社平月工资": "10000"}
    analyzer.model = model
    database = Database(settings.checkpoint_db_path)
    await database.initialize()
    service = CaseService(CaseRepository(database), analyzer, workers=blocking_io)
    app.dependency_overrides[get_case_service] = lambda: service
    app.dependency_overrides[get_analyzer] = lambda: analyzer
    try:
        client = await http_client_factory()
        first = (await client.post("/api/case-turns", json={"message": "我选择N，工资尚未提供"})).json()
        case_id = first["case_id"]
        assert first["status"] == "waiting_input"
        model.inputs = INPUTS
        second = (await client.post("/api/case-turns", json={"case_id": case_id, "message": "补充平均应得工资9000元"})).json()
        assert second["result"]["tool_results"][0]["result"]["data"]["amount"] == 27000
        model.inputs = INPUTS | {"end_date": "2025-06-01"}
        corrected = (await client.post("/api/case-turns", json={"case_id": case_id, "message": "工龄更正为两年五个月"})).json()
        result = corrected["result"]["tool_results"][0]["result"]
        assert result["data"]["amount"] == 22500
        assert corrected["facts"]["当地最低月工资"] == "2500.0"
        assert not {"税务公告免税额度", "最低月工资", "适用补偿社平月工资"} & corrected["facts"].keys()
        assert remote.calls[-1]["end_date"] == "2025-06-01"
        assert set(remote.calls[-1]) == set(INPUTS) | {"requires_special_rules"}
        assert "taxFreeLimit" not in remote.calls[-1]
        matching = [item for item in model.final_messages[-1] if isinstance(item, ToolMessage)]
        assert len(matching) == 1 and matching[0].tool_call_id == "mcp-call"
        assert json.loads(matching[0].content)["data"]["amount"] == 22500
        assert (await client.get(f"/api/cases/{case_id}")).json()["result"] == corrected["result"]
        remote.error = "timeout"
        model.inputs = INPUTS | {"end_date": "2025-06-01", "average_monthly_wage": 9100}
        failed = (await client.post("/api/case-turns", json={"case_id": case_id, "message": "重新试算"})).json()
        assert failed["status"] == "blocked" and failed["result"] is None
        # The successful earlier result remains separately readable.
        assert (await client.get(f"/api/cases/{case_id}")).json()["messages"][5]["result"] == corrected["result"]
        await analyzer.checkpointer.conn.close()
        (await database.engine.dispose())
        restarted = await analyzer_factory(settings, EmptyKnowledge(), remote)
        restored_db = Database(settings.checkpoint_db_path)
        await restored_db.initialize()
        restored = (await CaseService(CaseRepository(restored_db), restarted, workers=blocking_io).get_case(case_id))
        assert restored.messages[5].result["tool_results"][0]["result"]["data"]["amount"] == 22500
        from backend.app.schema.case import AnalysisResponse
        assert AnalysisResponse.model_validate(restored.result).model_dump(mode="json") == corrected["result"]
        assert restored.execution_outcome == "blocked"
        await restarted.checkpointer.conn.close()
        (await restored_db.engine.dispose())
    finally:
        app.dependency_overrides.clear()
