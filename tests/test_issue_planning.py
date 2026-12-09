"""真实图、Checkpoint 和业务账本下的规划、必要追问与可选建议契约。"""

import asyncio
import json

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from backend.app.config import Settings
from backend.app.dependencies import get_case_service
from backend.app.exceptions import ClarificationConflictError, ModelOutputError, RequestConflictError
from backend.app.main import app
from backend.app.model.case import CaseCommitRecord
from backend.app.model.workflow import TurnUnderstanding
from tests.planning_support import issue_draft
from tests.test_stream import frames
from tests.test_workflow import FakeKnowledge, ScriptedModel


def required_question(key="解除理由", **updates):
    return {"question": f"请补充{key}？", "fact_key": key, "reason": "影响当前解除条件判断", "issue_indexes": [0], **updates}


class PlanningModel(ScriptedModel):
    def __init__(self):
        super().__init__()
        self.outputs = {}
        self.understand_calls = []

    def with_structured_output(self, schema, *, method):
        if schema is not TurnUnderstanding:
            return super().with_structured_output(schema, method=method)
        owner = self

        class Runnable:
            async def ainvoke(self, prompt):
                payload = json.loads(prompt.split("\n", 1)[1])
                owner.understand_calls.append(payload)
                return TurnUnderstanding.model_validate({
                    "fact_updates": {}, "question": None, "search_query": "劳动合同解除程序",
                    "issues": [issue_draft("解除程序是否合法？")],
                    **owner.outputs.get(payload["本轮消息"], {}),
                })

        return Runnable()


@pytest.fixture
async def planning_case(tmp_path, analyzer_factory):
    settings = Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3")
    knowledge = FakeKnowledge()
    analyzer = await analyzer_factory(settings, knowledge)
    analyzer.model = PlanningModel()
    yield analyzer.case_service, analyzer.model, knowledge, settings
    await analyzer.case_service.aclose()


async def test_native_interrupt_repeated_answers_then_optional_suggestion(planning_case):
    service, model, knowledge, _ = planning_case
    model.outputs["公司通知解除，程序合法吗？"] = {
        "question": "解除程序是否合法？", "fact_updates": {"解除情况": "公司通知解除"},
        "required_questions": [required_question()],
    }
    model.outputs["说我不胜任"] = {
        "fact_updates": {"解除理由": "不胜任"}, "required_questions": [required_question("是否培训")],
    }
    model.outputs["没有培训"] = {"fact_updates": {"是否培训": "没有培训"}}
    model.outputs["收到书面通知"] = {"fact_updates": {"通知情况": "收到书面通知"}}
    first = await service.turn("公司通知解除，程序合法吗？", request_id="first")
    assert first["status"] == "waiting_input" and first["result"] is None
    case_id = first["case_id"]
    snapshot = await service.analyzer.conversation_snapshot(case_id)
    assert snapshot.next == ("await_input",) and snapshot.tasks[0].interrupts
    assert not knowledge.queries and not service._locks
    detail = await service.get_case(case_id)
    assert detail.pending_clarification == first["pending_clarification"] and detail.result is None
    assert [message.role for message in detail.messages] == ["user", "assistant"]
    assert detail.messages[-1].result is None
    second = await service.turn("说我不胜任", case_id, "answer-1", first["pending_clarification"]["clarification_id"])
    assert second["status"] == "waiting_input" and not knowledge.queries
    assert second["pending_clarification"]["clarification_id"] != first["pending_clarification"]["clarification_id"]
    final = await service.turn("没有培训", case_id, "answer-2", second["pending_clarification"]["clarification_id"])
    assert final["status"] == "succeeded" and final["suggestions"]
    assert len(knowledge.queries) == 1 and len(model.understand_calls) == 3
    assert len({response["issue_plans"][0]["issue_id"] for response in (first, second, final)}) == 1
    continued = await service.turn("收到书面通知", case_id, "optional-followup")
    assert continued["status"] == "succeeded" and continued["suggestions"] == []
    assert continued["facts"]["解除理由"] == "不胜任"
    detail = await service.get_case(case_id)
    assert len(detail.messages) == 8 and detail.pending_clarification is None
    assert [item["value"] for item in detail.fact_history] == ["公司通知解除", "不胜任", "没有培训", "收到书面通知"]


async def test_sufficient_facts_skip_interrupt_and_preserve_correction_plan_ids(planning_case):
    service, model, _, _ = planning_case
    model.outputs["先分析"] = {"fact_updates": {"工龄": "三年"}}
    model.outputs["纠正工龄"] = {
        "fact_updates": {"工作年限": "两年"},
        "issues": [issue_draft("更正后的解除判断", basis_facts=["工作年限"], retrieval_queries=["最新工龄解除条件"])],
    }
    first = await service.turn("先分析")
    second = await service.turn("纠正工龄", first["case_id"])
    assert first["status"] == second["status"] == "succeeded"
    assert first["issue_plans"][0]["issue_id"] == second["issue_plans"][0]["issue_id"]
    assert first["issue_plans"][0]["task_id"] == second["issue_plans"][0]["task_id"]
    assert second["issue_plans"][0]["retrieval_queries"] == ["最新工龄解除条件"]
    state = await service.analyzer.get_conversation(first["case_id"])
    assert state["plan_revision"] == 2 and state["pending_clarification"] is None
    assert state["fact_history"][-1]["previous_value"] == "三年"
    assert state["fact_history"][-1]["value"] == "两年"


async def test_multiple_issues_have_program_ids_and_resolved_dependency_refs(planning_case):
    service, model, _, _ = planning_case
    model.outputs["复合案件"] = {"issues": [
        issue_draft("解除性质"),
        issue_draft("拖欠工资", issue_type="unpaid_wages", retrieval_queries=["工资支付义务", "工资支付举证"], second_query_reason="补充举证规则"),
        issue_draft("解除救济", depends_on=[0]),
    ]}
    response = await service.turn("复合案件")
    issues = response["issue_plans"]
    assert len({issue["issue_id"] for issue in issues}) == len({issue["task_id"] for issue in issues}) == 3
    assert issues[2]["depends_on"] == [issues[0]["issue_id"]]
    assert issues[1]["depends_on"] == [] and len(issues[1]["retrieval_queries"]) == 2


@pytest.mark.parametrize("issues", [
    [issue_draft(retrieval_queries=[])],
    [issue_draft(retrieval_queries=["a", "b", "c"], second_query_reason="更多")],
    [issue_draft(retrieval_queries=["a", "b"])],
    [issue_draft(retrieval_queries=["a", "a"], second_query_reason="重复")],
    [issue_draft(second_query_reason="只有一个查询")],
    [issue_draft(), issue_draft()],
    [issue_draft("a", analysis_goal="同一目标"), issue_draft("b", analysis_goal="同一目标")],
    [issue_draft(depends_on=[0])],
    [issue_draft(depends_on=[1])],
    [issue_draft(depends_on=[True])],
    [issue_draft("a", depends_on=[1]), issue_draft("b", depends_on=[0])],
    [issue_draft(calculation_requirements=["invented_tool"])],
    [issue_draft(calculation_requirements=["calculate_severance_pay"])],
    [issue_draft(issue_id="llm-generated-id")],
])
def test_invalid_plans_are_rejected(issues):
    with pytest.raises(ValidationError):
        TurnUnderstanding(fact_updates={}, question=None, search_query="法律", issues=issues)


@pytest.mark.parametrize("output", [
    {"issues": [issue_draft(basis_facts=["不存在的事实"])]},
    {"required_questions": [required_question(issue_indexes=[1])]},
])
async def test_bad_fact_or_question_refs_never_reach_retrieval(planning_case, output):
    service, model, knowledge, _ = planning_case
    model.outputs["非法规划"] = output
    with pytest.raises(ModelOutputError):
        await service.turn("非法规划")
    assert not knowledge.queries


def test_existing_calculator_requirement_is_validated_without_executing_it():
    plan = TurnUnderstanding(
        fact_updates={}, question=None, search_query="补偿试算", request_severance=True,
        issues=[issue_draft(calculation_requirements=["calculate_severance_pay"])],
    )
    assert plan.issues[0].calculation_requirements == ["calculate_severance_pay"]
    with pytest.raises(ValidationError):
        TurnUnderstanding(
            fact_updates={}, question=None, search_query="工资", request_severance=True,
            issues=[issue_draft(issue_type="unpaid_wages", calculation_requirements=["calculate_severance_pay"])],
        )


async def test_retracted_fact_keeps_old_value_and_legacy_history_remains_readable(planning_case):
    service, model, _, _ = planning_case
    model.outputs["工资已知"] = {"fact_updates": {"约定月工资": "8000"}}
    first = await service.turn("工资已知")
    model.outputs["撤回工资"] = {
        "fact_updates": {"约定月工资": "未知"}, "required_questions": [required_question("约定月工资")],
    }
    second = await service.turn("撤回工资", first["case_id"])
    detail = await service.get_case(first["case_id"])
    assert second["status"] == "waiting_input" and detail.facts["约定月工资"] == "未知"
    assert detail.fact_history[-1]["previous_value"] == "8000"
    assert detail.fact_history[-1]["value"] == "未知"
    assert detail.messages[1].result == first["result"]
    assert "工资已知" in detail.messages[0].content


async def test_waiting_request_replay_and_stale_concurrent_answers(planning_case):
    service, model, knowledge, _ = planning_case
    model.outputs["需要确认"] = {"required_questions": [required_question()]}
    responses = await asyncio.gather(*(service.turn("需要确认", request_id="same") for _ in range(5)))
    first = next(response for response in responses if response["status"] == "waiting_input")
    assert len(model.understand_calls) == 1
    assert await service.turn("需要确认", request_id="same") == first
    assert (await service.get_turn(first["turn_id"]))["status"] == "waiting_input"
    token = first["pending_clarification"]["clarification_id"]
    results = await asyncio.gather(*(
        service.turn("已经补充", first["case_id"], request_id, token) for request_id in ("reply-a", "reply-b")
    ), return_exceptions=True)
    assert sum(isinstance(result, ClarificationConflictError) for result in results) == 1
    assert len(model.understand_calls) == 2 and len(knowledge.queries) == 1
    with pytest.raises(RequestConflictError):
        await service.turn("需要确认", first["case_id"], "same", token)


async def test_pause_survives_restart_without_being_failed(planning_case, analyzer_factory):
    service, model, _, settings = planning_case
    model.outputs["等待回答"] = {"required_questions": [required_question()]}
    first = await service.turn("等待回答", request_id="pause")
    await service.analyzer.checkpointer.conn.close()
    restored = await analyzer_factory(settings, FakeKnowledge())
    restored.model = PlanningModel()
    await restored.case_service.repository.recover_incomplete_turns()
    assert (await restored.case_service.get_turn(first["turn_id"]))["status"] == "waiting_input"
    assert (await restored.case_service.get_case(first["case_id"])).pending_clarification == first["pending_clarification"]
    final = await restored.case_service.turn("补充回答", first["case_id"], "after-restart", first["pending_clarification"]["clarification_id"])
    assert final["status"] == "succeeded" and len(restored.model.understand_calls) == 1
    assert len((await restored.case_service.get_case(first["case_id"])).messages) == 4


async def test_failed_resume_keeps_pause_and_last_published_analysis(planning_case):
    service, model, _, _ = planning_case
    initial = await service.turn("完整咨询")
    case_id = initial["case_id"]
    model.outputs["新目标缺事实"] = {"required_questions": [required_question()]}
    pause = await service.turn("新目标缺事实", case_id)
    async with service.repository.database.session() as session:
        published = (await session.get(CaseCommitRecord, case_id)).checkpoint_id
    assert published == (await service.get_turn(initial["turn_id"]))["checkpoint_id"]
    token = pause["pending_clarification"]["clarification_id"]
    model.fail_schema = "LegalAnalysisDraft"
    model.outputs["纠正并回答"] = {"fact_updates": {"工作年限": "两年"}}
    with pytest.raises(ModelOutputError):
        await service.turn("纠正并回答", case_id, "failed-resume", token)
    detail = await service.get_case(case_id)
    assert detail.pending_clarification == pause["pending_clarification"]
    assert detail.result == initial["result"] and "工作年限" not in detail.facts
    assert detail.fact_history[-1]["value"] == "两年"
    model.fail_schema = None
    final = await service.turn("纠正并回答", case_id, "retry-resume", token)
    assert final["status"] == "succeeded" and final["facts"]["工作年限"] == "两年"
    assert (await service.analyzer.get_conversation(case_id))["turn_id"] == final["turn_id"]
    assert len((await service.get_case(case_id)).messages) == 7


async def test_sse_clarification_replay_and_legacy_api_delegate(planning_case, http_client_factory):
    service, model, _, _ = planning_case
    model.outputs["我的解除案件需要判断"] = {"required_questions": [required_question()]}
    app.dependency_overrides[get_case_service] = lambda: service
    try:
        client = await http_client_factory()
        body = {"message": "我的解除案件需要判断", "request_id": "sse-pause"}
        response = await client.post("/api/case-turns/stream", json=body)
        events = frames(response.text)
        assert [event["event"] for event in events][-2:] == ["clarification", "done"]
        assert events[-1]["data"]["status"] == "waiting_input"
        assert not any(event["event"] in {"result", "text_delta", "error"} for event in events)
        replay = await client.post("/api/case-turns/stream", json=body)
        assert frames(replay.text) == events and len(model.understand_calls) == 1
        waiting = events[-2]["data"]
        status = await client.get(f"/api/turns/{waiting['turn_id']}")
        assert status.json()["response"]["status"] == "waiting_input"
        detail = await client.get(f"/api/cases/{waiting['case_id']}")
        assert detail.json()["pending_clarification"] == waiting["pending_clarification"]
        finished = await client.post("/api/case-turns/stream", json={
            "message": "提供明确解除理由", "case_id": waiting["case_id"], "request_id": "sse-resume",
            "clarification_id": waiting["pending_clarification"]["clarification_id"],
        })
        assert frames(finished.text)[-2]["event"] == "result"
        stale_body = {
            "message": "过期回答", "case_id": waiting["case_id"], "request_id": "stale-answer",
            "clarification_id": waiting["pending_clarification"]["clarification_id"],
        }
        assert (await client.post("/api/case-turns", json=stale_body)).status_code == 409
        stale_stream = await client.post("/api/case-turns/stream", json={**stale_body, "request_id": "stale-stream"})
        assert frames(stale_stream.text)[-2]["data"]["code"] == "clarification_conflict"
        legacy = await client.post("/api/analyze", json={"case": "我的解除案件需要判断", "request_id": "legacy-pause"})
        assert legacy.status_code == 200 and legacy.json()["status"] == "waiting_input"
        legacy_body = {"case": "现在补充完整案件信息", "case_id": legacy.json()["case_id"], "request_id": "legacy-resume",
                       "clarification_id": legacy.json()["pending_clarification"]["clarification_id"]}
        final = await client.post("/api/analyze", json=legacy_body)
        assert final.json()["status"] == "succeeded" and "analysis" in final.json()
        assert (await client.post("/api/analyze", json=legacy_body)).json() == final.json()
    finally:
        app.dependency_overrides.clear()
