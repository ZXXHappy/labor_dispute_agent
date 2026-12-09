"""任务调度与故障注入；真实检索效果在独立集成测试中验证。"""

import asyncio
import json
from dataclasses import replace

import pytest
from langchain_core.messages import AIMessage

from backend.app.config import Settings
from backend.app.model.execution import IssueAnalysisDraft
from backend.app.model.workflow import TurnUnderstanding
from backend.app.service.execution import CONTEXT_CHARS, TOP_K
from tests.planning_support import issue_draft
from tests.test_severance import INPUTS, RemoteStub
from tests.test_workflow import FakeKnowledge, ScriptedModel


class ExecutionModel(ScriptedModel):
    def __init__(self, issues, *, facts=None, calculate=False):
        super().__init__()
        self.issues, self.facts, self.calculate = issues, facts or {}, calculate
        self.assessments, self.selections = [], []
        self.decide = lambda payload: {}
        self.understanding = {}
        self.calculation_inputs = INPUTS

    def with_structured_output(self, schema, *, method):
        if schema not in {TurnUnderstanding, IssueAnalysisDraft}:
            return super().with_structured_output(schema, method=method)
        owner = self

        class Runnable:
            async def ainvoke(self, prompt):
                payload = json.loads(prompt.split("\n", 1)[1])
                if schema is TurnUnderstanding:
                    return schema(fact_updates=owner.facts, question=payload.get("历史咨询目标") or "综合判断", search_query="劳动争议",
                                  issues=owner.issues, request_severance=owner.calculate, calculation_inputs=owner.calculation_inputs, **owner.understanding)
                owner.assessments.append(payload)
                return schema(issues=[payload["issue"]["title"]], analysis="已区分事实陈述、法律责任和条件试算。",
                              citation_ids=[row["id"] for row in payload["retrieved_blocks"]], missing_information=[], suggestions=[],
                              **{"calculation_basis": "explicit_scenario", **owner.decide(payload)})
        return Runnable()

    def bind_tools(self, tools):
        owner = self
        names = {tool.name for tool in tools}

        class Runnable:
            async def ainvoke(self, messages):
                payload = json.loads(messages[0].content.split("\n", 1)[1])
                item = payload["task"]
                assert item["kind"] in names
                owner.selections.append(item)
                return AIMessage(content="", tool_calls=[{"id": "controlled-call", "name": item["kind"],
                                                         "args": item["arguments"] if item["kind"] == "lookup_law_article" else {}}])
        return Runnable()


@pytest.fixture
async def agent(tmp_path, analyzer_factory):
    settings = Settings(api_key="test", checkpoint_db_path=tmp_path / "agent.sqlite3")
    remote, knowledge = RemoteStub(), FakeKnowledge()
    analyzer = await analyzer_factory(settings, knowledge, remote)
    analyzer.model = ExecutionModel([issue_draft("解除条件")])
    return analyzer.case_service, analyzer.model, knowledge, remote


async def test_single_issue_uses_one_query_and_existing_budget(agent):
    service, model, knowledge, _ = agent
    response = await service.turn("请判断解除条件")
    state = await service.analyzer.get_conversation(response["case_id"])
    assert response["status"] == "succeeded" and len(knowledge.queries) == 1
    assert len(model.assessments) == 1 and not model.selections
    assert all(task["status"] == "succeeded" for task in state["tasks"].values())
    assert sum(len(block["text"]) for block in state["retrieved"]) <= CONTEXT_CHARS
    assert state["retrieval_identity"]["top_k"] == TOP_K == 6
    merged = await service.analyzer._merge_retrieval({**state, "evidence_store": {**state["evidence_store"], "stale-parent": state["retrieved"][0]}})
    assert "stale-parent" not in merged["evidence_store"].value


async def test_parallel_queries_share_parent_and_keep_issue_links(agent):
    service, model, knowledge, _ = agent
    model.issues = [issue_draft("解除", retrieval_queries=["解除条件", "解除程序"], second_query_reason="补充程序"),
                    issue_draft("工资", issue_type="unpaid_wages", retrieval_queries=["工资支付"])]
    current, peak = 0, 0
    original = knowledge.asearch
    entered = asyncio.Event()

    async def concurrent(*args, **kwargs):
        nonlocal current, peak
        current += 1
        peak = max(peak, current)
        if current >= 2:
            entered.set()
        await asyncio.wait_for(entered.wait(), 2)
        result = await original(*args, **kwargs)
        current -= 1
        return result

    knowledge.asearch = concurrent
    response = await service.turn("多争议点")
    state = await service.analyzer.get_conversation(response["case_id"])
    assert 2 <= peak <= service.analyzer.settings.agent_concurrency
    assert len(state["retrieved"]) == 1
    assert [len(rows) for rows in state["issue_evidence"].values()] == [2, 1]
    assert len({row["provision_id"] for rows in state["issue_evidence"].values() for row in rows}) == 1


async def test_legal_dependency_precedes_calculation_and_final_analysis(agent):
    service, model, _, remote = agent
    model.calculate = True
    model.issues = [issue_draft("解除性质"), issue_draft("经济补偿", depends_on=[0], calculation_requirements=["calculate_severance_pay"])]
    response = await service.turn("按明确选择的N试算，并先判断解除性质")
    state = await service.analyzer.get_conversation(response["case_id"])
    assert response["status"] == "succeeded" and len(remote.calls) == 1
    titles = [row["issue"]["title"] for row in model.assessments]
    assert titles == ["解除性质", "经济补偿", "经济补偿"]
    assert model.assessments[1]["prerequisite_analyses"]
    assert model.assessments[-1]["tool_results"][0]["result"]["data"]["amount"] == 27000
    task = next(row for row in state["tasks"].values() if row["kind"] == "calculate_severance_pay")
    assert task["depends_on"] and task["facts_version"]
    assert response["result"]["tool_results"][0]["task_id"] == task["task_id"]


async def test_new_calculation_request_enters_chooser_and_distinct_execution_identity(agent):
    service, model, _, remote = agent
    model.calculate = True
    model.issues = [issue_draft("既定试算", calculation_requirements=["calculate_severance_pay"]), issue_draft("补充试算")]
    model.decide = lambda payload: {"tool_requests": [{"name": "calculate_severance_pay"}]} if payload["issue"]["title"] == "补充试算" else {}
    response = await service.turn("按N分别完成两个争议目标的试算")
    assert response["status"] == "succeeded" and len(remote.calls) == 2
    assert len(model.selections) == 2
    results = response["result"]["tool_results"]
    assert len({row["execution_key"] for row in results}) == len({row["issue_id"] for row in results}) == 2


async def test_failed_tool_blocks_downstream_but_preserves_independent_success(agent):
    service, model, knowledge, remote = agent
    model.calculate = True
    model.issues = [issue_draft("独立试算", calculation_requirements=["calculate_severance_pay"]),
                    issue_draft("前置原文", issue_type="law_lookup"), issue_draft("后续判断", depends_on=[1])]
    model.decide = lambda payload: {"tool_requests": [{"name": "lookup_law_article", "arguments": {"law_name": "劳动合同法", "article_number": "999"}}]} if payload["issue"]["title"] == "前置原文" else {}

    async def unavailable(*args, **kwargs):
        raise TimeoutError
    knowledge.aarticle_sources = unavailable
    response = await service.turn("请先查劳动合同法第999条，另按N独立试算")
    assert response["status"] == "blocked" and response["result"] is None
    detail = await service.get_case(response["case_id"])
    assert detail.execution_turn_id == response["turn_id"] and detail.execution_outcome == "blocked"
    assert len(remote.calls) == 1
    assert any(row["status"] == "failed" for row in response["tasks"].values())
    dependent = next(issue for issue in response["issue_plans"] if issue["title"] == "后续判断")
    assert response["tasks"][dependent["task_id"]]["status"] == "blocked"
    assert "后续判断" not in [row["issue"]["title"] for row in model.assessments]

    async def not_found(*args, **kwargs):
        return []
    knowledge.aarticle_sources = not_found
    recovered = await service.resume_turn(response["turn_id"], "retry-once")
    assert recovered["status"] == "succeeded" and len(remote.calls) == 1
    assert await service.resume_turn(response["turn_id"], "retry-once") == recovered


async def test_checkpoint_receipt_prevents_duplicate_remote_after_worker_crash(agent):
    service, model, _, remote = agent
    model.calculate = True
    model.issues = [issue_draft("补偿", calculation_requirements=["calculate_severance_pay"])]
    crashed = False
    # 图的节点绑定在初始化时完成，故在 ToolNode 内模拟结果落盘后出错。
    original_save = service.repository.save_tool_receipt
    async def save_then_crash(*args, **kwargs):
        nonlocal crashed
        await original_save(*args, **kwargs)
        if args[2] == "finished" and not crashed:
            crashed = True
            raise RuntimeError("receipt persisted before checkpoint")
    service.repository.save_tool_receipt = save_then_crash
    with pytest.raises(RuntimeError):
        await service.turn("按确认的N方案试算", request_id="crash")
    from sqlalchemy import select
    from backend.app.model.case import TurnRecord
    async with service.repository.database.session() as session:
        turn = await session.scalar(select(TurnRecord).where(TurnRecord.request_id == "crash"))
        turn_id = turn.turn_id
    recovered = await service.resume_turn(turn_id, "resume-crash")
    assert recovered["status"] == "succeeded" and len(remote.calls) == 1


async def test_correction_invalidates_related_results_and_reuses_other_issue(agent):
    service, model, knowledge, _ = agent
    model.facts = {"工资支付情况": "拖欠", "加班记录": "有"}
    model.issues = [issue_draft("工资", issue_type="unpaid_wages", basis_facts=["工资支付情况"], retrieval_queries=["工资支付"]),
                    issue_draft("加班", issue_type="overtime", basis_facts=["加班记录"], retrieval_queries=["加班举证"])]
    first = await service.turn("两个独立争议")
    assert len(model.assessments) == len(knowledge.queries) == 2
    model.facts = {"工资支付情况": "已补发"}
    second = await service.turn("更正工资已补发", first["case_id"])
    assert second["status"] == "succeeded"
    assert len(model.assessments) == len(knowledge.queries) == 3
    assert model.assessments[-1]["issue"]["title"] == "工资"
    state = await service.analyzer.get_conversation(first["case_id"])
    assert state["task_history"] and state["fact_history"][-1]["previous_value"] == "拖欠"


async def test_cycle_budget_stops_repeated_new_requests_without_final_publication(agent):
    service, model, _, _ = agent
    service.analyzer.settings = replace(service.analyzer.settings, agent_max_cycles=2)
    model.calculate = True
    model.issues = [issue_draft("补偿", calculation_requirements=["calculate_severance_pay"])]
    response = await service.turn("限定执行预算")
    assert response["status"] == "blocked" and response["result"] is None
    assert "execution_budget_exhausted" in response["reasons"]


async def test_unresolved_legal_precondition_interrupts_before_any_tool(agent):
    service, model, _, remote = agent
    model.calculate = True
    model.issues = [issue_draft("解除性质"), issue_draft("经济补偿", depends_on=[0], calculation_requirements=["calculate_severance_pay"])]
    model.decide = lambda payload: {"calculation_basis": "legal_conclusion", "liability_status": "conditional"}
    waiting = await service.turn("请判断是否应当赔偿")
    assert waiting["status"] == "waiting_input" and not remote.calls and not model.selections
    snapshot = await service.analyzer.conversation_snapshot(waiting["case_id"])
    assert snapshot.next == ("await_input",)
    model.decide = lambda payload: {"calculation_basis": "explicit_scenario"}
    resumed = await service.turn("改为仅按明确的N假设试算", waiting["case_id"], clarification_id=waiting["pending_clarification"]["clarification_id"])
    assert resumed["status"] == "succeeded" and len(remote.calls) == 1


async def test_known_failure_retries_within_limit_and_tool_budget_allows_completion(agent):
    service, model, _, remote = agent
    service.analyzer.settings = replace(service.analyzer.settings, agent_max_tool_calls=2)
    model.calculate = True
    model.issues = [issue_draft("补偿", calculation_requirements=["calculate_severance_pay"])]
    original = remote.acalculate
    attempts = 0

    async def transient(name, arguments):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            from backend.app.service.mcp_client import MCPServiceError
            raise MCPServiceError("network_error")
        return await original(name, arguments)
    remote.acalculate = transient
    response = await service.turn("按N试算")
    assert response["status"] == "succeeded" and attempts == 2 and len(remote.calls) == 1


async def test_unknown_receipt_is_not_replayed_even_after_prior_retry(agent):
    service, model, _, remote = agent
    model.calculate = True
    model.issues = [issue_draft("补偿", calculation_requirements=["calculate_severance_pay"])]
    original = service.repository.tool_receipt
    async def unknown(key):
        return {"status": "started", "execution_key": key}
    service.repository.tool_receipt = unknown
    response = await service.turn("按N试算")
    assert response["status"] == "blocked" and not remote.calls
    assert any(row.get("error") == "outcome_unknown" for row in response["tasks"].values())
    again = await service.resume_turn(response["turn_id"], "explicit-recovery")
    assert again["status"] == "blocked" and not remote.calls
    state = await service.analyzer.get_conversation(response["case_id"])
    task = next(row for row in state["tasks"].values() if row["kind"] == "calculate_severance_pay")
    repeated = await service.analyzer._execute_tool({**state, "current_task": {**task, "attempts": 2}}, {})
    assert repeated["tasks"][task["task_id"]]["error"] == "outcome_unknown" and not remote.calls
    service.repository.tool_receipt = original


async def test_scheduler_rejects_cycle_even_when_one_task_is_skipped():
    from graphlib import CycleError
    from backend.app.service.execution import refresh_tasks
    with pytest.raises(CycleError):
        refresh_tasks({"a": {"status": "skipped", "depends_on": ["b"]}, "b": {"status": "pending", "depends_on": ["a"]}})


async def test_lookup_is_reviewed_before_planned_calculation(agent):
    service, model, knowledge, remote = agent
    model.calculate = True
    async def no_match(*args, **kwargs):
        return []
    knowledge.aarticle_sources = no_match
    model.issues = [issue_draft("补偿", calculation_requirements=["calculate_severance_pay"])]
    def decide(payload):
        if not payload["tool_results"]:
            return {"calculation_basis": "undetermined", "tool_requests": [{"name": "lookup_law_article", "arguments": {"law_name": "劳动合同法", "article_number": "47"}}]}
        if payload["stage"] == "assessment":
            assert not remote.calls
        return {"calculation_basis": "legal_conclusion", "liability_status": "established"}
    model.decide = decide
    response = await service.turn("查劳动合同法第47条并按N试算")
    assert response["status"] == "succeeded" and len(remote.calls) == 1
    assert [row["kind"] for row in model.selections] == ["lookup_law_article", "calculate_severance_pay"]
    assert [row["stage"] for row in model.assessments] == ["assessment", "assessment", "analysis"]


async def test_discovered_calculation_reused_only_while_its_parameters_are_valid(agent):
    service, model, knowledge, remote = agent
    model.calculate = True
    model.facts = {"解除性质": "假设协商解除"}
    model.issues = [issue_draft("既定试算", basis_facts=["解除性质"], calculation_requirements=["calculate_severance_pay"]),
                    issue_draft("补充试算", basis_facts=["解除性质"])]
    model.decide = lambda payload: {"tool_requests": [{"name": "calculate_severance_pay"}]} if payload["issue"]["title"] == "补充试算" else {}
    first = await service.turn("按N试算")
    model.calculation_inputs = {**INPUTS, "average_monthly_wage": 9100}
    second = await service.turn("更正平均工资为9100", first["case_id"])
    third = await service.turn("再次确认", first["case_id"])
    assert third["status"] == second["status"] == "succeeded" and len(remote.calls) == 4
    assert remote.calls[-1]["average_monthly_wage"] == 9100
    assert len(knowledge.queries) == 2
    assert len(model.selections) == 4


async def test_legally_inapplicable_calculation_stays_skipped_on_unchanged_followup(agent):
    service, model, _, remote = agent
    model.calculate = True
    model.issues = [issue_draft("补偿", calculation_requirements=["calculate_severance_pay"])]
    model.decide = lambda payload: {"calculation_applicable": False, "liability_status": "not_established",
                                    "liability_assessment": "本假设不满足给付前提"}
    first = await service.turn("先判断是否需要试算")
    second = await service.turn("确认同一分析", first["case_id"])
    assert first["status"] == second["status"] == "succeeded" and not remote.calls and not model.selections
    state = await service.analyzer.get_conversation(first["case_id"])
    assert next(task for task in state["tasks"].values() if task["kind"] == "calculate_severance_pay")["status"] == "skipped"
    assert len(model.assessments) == 1
