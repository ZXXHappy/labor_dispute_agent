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
from backend.app.model.severance import SeveranceInputs
from backend.app.model.workflow import LegalAnalysisDraft, TurnUnderstanding
from backend.app.service.cases import CaseRepository, CaseService
from backend.app.service.mcp_client import MCPServiceError
from backend.app.service.tools import create_tools
from tests.test_mcp_client import PROBES
from tests.test_tools import ToolModel


INPUTS = {"type": "N", "monthlySalary": 9000, "workMonths": 36, "remainderDays": 0,
          "avgWage": 10000, "taxFreeLimit": 360000, "minimumWage": 2500,
          "standardContext": "固定测试标准，非真实地区年度数据"}


class RemoteStub:
    def __init__(self):
        self.calls = []
        self.error = None

    async def acalculate(self, arguments):
        self.calls.append(arguments.model_dump(exclude_none=True))
        if self.error:
            raise MCPServiceError(self.error)
        label = "29months" if arguments.workMonths == 29 else "base"
        result = deepcopy(PROBES[label]["result"])
        return {"data": result["structuredContent"], "content": [result["content"][0]["text"]]}


class EmptyKnowledge:
    def search(self, query, limit):
        return []


class SeveranceModel(ToolModel):
    def __init__(self, inputs):
        # Extra model-supplied hidden inputs must be overwritten by InjectedState.
        super().__init__([{"id": "mcp-call", "name": "calculate_severance_pay", "args": {"inputs": INPUTS | {"workMonths": 999}}}])
        self.inputs = inputs

    def with_structured_output(self, schema, *, method):
        if schema is not TurnUnderstanding:
            return super().with_structured_output(schema, method=method)
        owner = self

        class Runnable:
            async def ainvoke(self, prompt):
                return TurnUnderstanding(fact_updates=owner.updates, question=None, search_query="补偿试算",
                                         severance_inputs=SeveranceInputs(**owner.inputs), request_severance=True)
        return Runnable()


async def test_tool_schema_hides_all_state_and_old_calculator_is_not_registered():
    tools = create_tools(EmptyKnowledge(), RemoteStub())
    assert [tool.name for tool in tools] == ["lookup_law_article", "calculate_severance_pay"]
    schema = convert_to_openai_tool(tools[1])["function"]["parameters"]
    assert schema["properties"] == {}


@pytest.mark.parametrize("field", ["monthlySalary", "workMonths", "remainderDays", "type", "avgWage", "taxFreeLimit", "minimumWage", "standardContext"])
async def test_missing_parameters_do_not_infer_standards_or_call_remote(tmp_path, field, analyzer_factory):
    remote = RemoteStub()
    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3"), EmptyKnowledge(), remote)
    analyzer.model = SeveranceModel(INPUTS | {field: None, "city": "北京"})
    result = (await analyzer.run("请按我选择的方案试算，但还有参数未提供"))
    assert result["tool_results"][0]["result"]["status"] == "needs_input"
    assert result["missing_information"]
    assert remote.calls == []
    assert analyzer.model.final_messages == []  # A model is never asked to fill in a missing amount.
    await analyzer.checkpointer.conn.close()


@pytest.mark.parametrize("changes", [
    {"monthlySalary": 2000}, {"remainderDays": 1}, {"workMonths": 0},
    {"type": "2N", "monthlySalary": 40000, "workMonths": 180}, {"requiresSpecialRules": True},
    {"minimumWage": 35000, "monthlySalary": 40000}, {"type": "N+1", "noticeSalary": 0},
])
async def test_unconfirmed_rules_are_blocked_without_amount_or_remote_call(tmp_path, changes, analyzer_factory):
    remote = RemoteStub()
    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3"), EmptyKnowledge(), remote)
    analyzer.model = SeveranceModel(INPUTS | changes)
    result = (await analyzer.run("请试算这一特殊情形的补偿金额"))
    assert result["tool_results"][0]["result"]["status"] == "unsupported"
    assert "amount" not in result["tool_results"][0]["result"]
    assert remote.calls == []
    assert analyzer.model.final_messages == []
    await analyzer.checkpointer.conn.close()


@pytest.mark.parametrize("scenario", ["N+1", "N+2"])
async def test_notice_salary_must_be_provided_separately(tmp_path, scenario, analyzer_factory):
    remote = RemoteStub()
    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3"), EmptyKnowledge(), remote)
    analyzer.model = SeveranceModel(INPUTS | {"type": scenario})
    result = (await analyzer.run("请按所选额外月份方案试算"))
    assert any("上一个月" in field for field in result["missing_information"])
    assert remote.calls == []
    await analyzer.checkpointer.conn.close()


@pytest.mark.parametrize("label,changes", [
    ("notice", {"type": "N+1", "monthlySalary": 40000, "noticeSalary": 50000}),
    ("N+2", {"type": "N+2", "noticeSalary": 11000}),
    ("2N", {"type": "2N"}),
])
async def test_selected_scenarios_use_remote_results_and_explicit_notice_salary(tmp_path, label, changes, analyzer_factory):
    class Replay(RemoteStub):
        async def acalculate(self, arguments):
            self.calls.append(arguments.model_dump(exclude_none=True))
            result = PROBES[label]["result"]
            return {"data": result["structuredContent"], "content": [result["content"][0]["text"]]}

    remote = Replay()
    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3"), EmptyKnowledge(), remote)
    analyzer.model = SeveranceModel(INPUTS | changes)
    result = (await analyzer.run("请按明确选择的试算方案调用远程计算工具"))
    data = result["tool_results"][0]["result"]["data"]
    assert data == PROBES[label]["result"]["structuredContent"]
    assert remote.calls[-1]["type"] == changes["type"]
    if "noticeSalary" in changes:
        assert remote.calls[-1]["noticeSalary"] == changes["noticeSalary"]
    else:
        assert "noticeSalary" not in remote.calls[-1]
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
                    return LegalAnalysisDraft(analysis=unsupported_text, issues=[unsupported_text], citation_ids=[],
                                              suggestions=[unsupported_text], missing_information=[unsupported_text])
            return Runnable()

    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3"), EmptyKnowledge(), RemoteStub())
    analyzer.model = IncorrectExplanation(INPUTS | {"workMonths": 29})
    result = (await analyzer.run("请按最新工龄试算，不要推演其他数值"))
    assert "应发22500" in result["analysis"]
    assert unsupported_text not in json.dumps(result, ensure_ascii=False)
    assert result["suggestions"] == result["missing_information"] == []
    assert (await analyzer.get_conversation("empty")) == {}
    await analyzer.checkpointer.conn.close()


async def test_historical_remote_explanation_is_guarded_without_rewriting_checkpoint(tmp_path, analyzer_factory, blocking_io):
    settings = Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3")
    analyzer = await analyzer_factory(settings, EmptyKnowledge(), RemoteStub())
    analyzer.model = SeveranceModel(INPUTS | {"workMonths": 29})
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
    assert "应发22500" in detail.messages[-1].content
    assert (await analyzer.get_conversation(case_id))["result"]["analysis"] == bad_result["analysis"]
    await analyzer.checkpointer.conn.close()
    (await database.engine.dispose())


async def test_multiturn_corrections_payload_tool_message_error_and_restart(tmp_path, analyzer_factory, blocking_io, http_client_factory):
    settings = Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3")
    remote = RemoteStub()
    analyzer = await analyzer_factory(settings, EmptyKnowledge(), remote)
    model = SeveranceModel(INPUTS | {"monthlySalary": None})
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
        assert first["result"]["tool_results"][0]["result"]["status"] == "needs_input"
        model.inputs = INPUTS
        second = (await client.post("/api/case-turns", json={"case_id": case_id, "message": "补充平均应得工资9000元"})).json()
        assert second["result"]["tool_results"][0]["result"]["data"]["grossSeverance"] == 27000
        model.inputs = INPUTS | {"workMonths": 29}
        corrected = (await client.post("/api/case-turns", json={"case_id": case_id, "message": "工龄更正为两年五个月"})).json()
        result = corrected["result"]["tool_results"][0]["result"]
        assert result["data"]["grossSeverance"] == 22500
        assert corrected["facts"]["税务免税额度"] == "360000.0"
        assert not {"税务公告免税额度", "最低月工资", "适用补偿社平月工资"} & corrected["facts"].keys()
        assert remote.calls[-1]["workMonths"] == 29
        assert set(remote.calls[-1]) == {"monthlySalary", "workMonths", "type", "avgWage", "taxFreeLimit"}
        assert "standardContext" not in remote.calls[-1]
        matching = [item for item in model.final_messages[-1] if isinstance(item, ToolMessage)]
        assert len(matching) == 1 and matching[0].tool_call_id == "mcp-call"
        assert json.loads(matching[0].content)["data"]["grossSeverance"] == 22500
        assert (await client.get(f"/api/cases/{case_id}")).json()["result"] == corrected["result"]
        remote.error = "timeout"
        failed = (await client.post("/api/case-turns", json={"case_id": case_id, "message": "重新试算"})).json()
        assert failed["result"]["tool_results"][0]["result"]["status"] == "service_error"
        assert "超时" in failed["analysis"] and "22500" not in failed["analysis"]
        # The successful earlier result remains separately readable.
        assert (await client.get(f"/api/cases/{case_id}")).json()["messages"][5]["result"] == corrected["result"]
        await analyzer.checkpointer.conn.close()
        (await database.engine.dispose())
        restarted = await analyzer_factory(settings, EmptyKnowledge(), remote)
        restored_db = Database(settings.checkpoint_db_path)
        await restored_db.initialize()
        restored = (await CaseService(CaseRepository(restored_db), restarted, workers=blocking_io).get_case(case_id))
        assert restored.messages[5].result["tool_results"][0]["result"]["data"]["grossSeverance"] == 22500
        assert restored.result["tool_results"][0]["result"]["status"] == "service_error"
        await restarted.checkpointer.conn.close()
        (await restored_db.engine.dispose())
    finally:
        app.dependency_overrides.clear()
