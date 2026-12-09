"""Offline contracts for structured extraction/analysis and legacy checkpoints."""


import json
import sqlite3
from typing import TypedDict

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import START, StateGraph

from backend.app.config import Settings
from backend.app.database import Database
from backend.app.exceptions import ModelOutputError
from backend.app.model.workflow import LegalAnalysisDraft, TurnUnderstanding
from backend.app.service.cases import CaseRepository, CaseService
from tests.planning_support import issue_draft


ARTICLE_ID = "劳动合同法.txt::第四十条"


class FakeKnowledge:
    def __init__(self):
        self.queries = []

    def search(self, query, limit):
        self.queries.append(query)
        return [{
            "id": ARTICLE_ID, "law_name": "劳动合同法", "article_number": "四十",
            "article_label": "第四十条", "source_file": "劳动合同法.txt",
            "source_type": "txt", "pages": [], "text": "经培训或调整工作岗位仍不能胜任的，可以依法解除。",
        }]

    def get_article(self, law_name, article_number, source_file):
        assert (law_name, article_number, source_file) == ("劳动合同法", "四十", "劳动合同法.txt")
        return {
            "law_name": law_name, "article_number": article_number,
            "article_label": "第四十条", "source_file": source_file,
            "source_type": "txt", "pages": [], "text": "经培训或调整工作岗位仍不能胜任的，可以依法解除。",
        }


class ScriptedModel:
    """Simulate validated provider output while recording actual chat invocations."""

    def __init__(self):
        self.calls = []
        self.fail_schema = None

    def with_structured_output(self, schema, *, method):
        assert method == "json_mode"
        owner = self

        class Runnable:
            async def ainvoke(self, prompt):
                owner.calls.append((schema.__name__, prompt))
                if owner.fail_schema == schema.__name__:
                    return schema.model_validate({})
                content = prompt[-1].content if isinstance(prompt, list) else prompt
                payload = json.loads(content.split("\n", 1)[1])
                if schema.__name__ == "TurnUnderstanding":
                    message = payload["本轮消息"]
                    updates = {}
                    pending = []
                    for item in reversed(payload["最近历史"]):
                        if item["role"] in {"assistant", "ai"}:
                            break
                        if item["role"] in {"user", "human"}:
                            pending.insert(0, item["content"])
                    for content in [*pending, message]:
                        if "被辞退" in content:
                            updates["解除情况"] = "被辞退"
                        if "不胜任" in content:
                            updates["解除理由"] = "不胜任"
                        if "三年" in content:
                            updates["工龄"] = "三年"
                        if "两年半" in content:
                            updates["工作年限"] = "两年半"
                        if "一万元" in content:
                            updates["平均工资"] = "一万元"
                        if "收到书面通知" in content:
                            updates["通知情况"] = "收到书面通知"
                    question = None
                    if "程序" in message:
                        question = "解除程序是否合法？"
                    elif "多少钱" in message:
                        question = "能拿多少钱？"
                    elif payload["历史咨询目标"] is None and any("多少钱" in content for content in pending):
                        question = "能拿多少钱？"
                    goal = question or payload["历史咨询目标"] or message
                    return schema.model_validate({
                        "fact_updates": updates,
                        "question": question,
                        "search_query": goal, "issues": [issue_draft(goal)],
                    })
                goal = payload["当前咨询目标"]
                facts = payload["facts"]
                missing = []
                if "多少钱" in goal:
                    if not any("工作年限" in fact for fact in facts):
                        missing.append("在该单位工作多久？")
                    if not any("平均工资" in fact for fact in facts):
                        missing.append("解除前十二个月平均工资是多少？")
                elif "程序" in goal and not any("通知情况" in fact for fact in facts):
                    missing.append("公司是否发出书面通知？")
                analysis = f"目标：{goal}；事实：{'；'.join(facts)}。"
                if missing:
                    analysis += f"尚需核实：{'；'.join(missing)}。"
                return schema.model_validate({
                    "issues": [goal], "analysis": analysis,
                    "citation_ids": [ARTICLE_ID, "虚构法规.pdf::第一条"],
                    "missing_information": missing,
                    "suggestions": missing,
                })

        return Runnable()

    def bind_tools(self, tools):
        class Runnable:
            async def ainvoke(self, messages):
                return AIMessage(content="")
        return Runnable()

    def bind(self, *, response_format):
        assert response_format == {"type": "json_object"}
        owner = self

        class Runnable:
            async def astream(self, prompt):
                import asyncio
                result = await owner.with_structured_output(LegalAnalysisDraft, method="json_mode").ainvoke(prompt)
                raw = result.model_dump_json()
                for start in range(0, len(raw), 7):
                    yield AIMessageChunk(content=raw[start:start + 7])
                    await asyncio.sleep(0)

        return Runnable()


@pytest.fixture
async def case_system(tmp_path, analyzer_factory, blocking_io):
    settings = Settings(api_key="test-key", checkpoint_db_path=tmp_path / "cases.sqlite3")
    knowledge = FakeKnowledge()
    analyzer = await analyzer_factory(settings, knowledge)
    model = ScriptedModel()
    analyzer.model = model
    repository = CaseRepository(Database(settings.checkpoint_db_path))
    await repository.database.initialize()
    return settings, CaseService(repository, analyzer, workers=blocking_io), analyzer, model, knowledge


async def test_facts_goals_dynamic_questions_and_citations(case_system):
    _, service, analyzer, model, knowledge = case_system
    first = (await service.turn("我被辞退了，能拿多少钱？"))
    case_id = first["case_id"]
    assert len(model.calls) == 3
    assert [name for name, _ in model.calls] == ["TurnUnderstanding", "IssueAnalysisDraft", "LegalAnalysisDraft"]
    assert first["articles"][0]["id"] == ARTICLE_ID
    assert len(first["articles"]) == 1
    assert first["suggestions"] == ["在该单位工作多久？", "解除前十二个月平均工资是多少？"]
    assert isinstance((await analyzer.get_conversation(case_id))["messages"][0], HumanMessage)
    assert isinstance((await analyzer.get_conversation(case_id))["messages"][1], AIMessage)

    second = (await service.turn("公司说我不胜任，我在这家公司工作了三年", case_id))
    assert len(model.calls) == 6
    assert second["facts"]["工作年限"] == "三年"
    assert "工龄" not in second["facts"]
    assert second["facts"]["解除情况"] == "被辞退"
    assert knowledge.queries[-1] == second["issue_plans"][0]["retrieval_queries"][0]
    assert second["suggestions"] == []  # A previously skipped question is not repeated mechanically.
    assert "平均工资" in second["result"]["missing_information"][0]
    assert "平均工资" in second["analysis"]

    third = (await service.turn("平均工资一万元", case_id))
    assert third["facts"]["解除前十二个月平均工资"] == "一万元"
    assert third["suggestions"] == []
    assert third["result"]["missing_information"] == []
    corrected = (await service.turn("工龄说错了，其实是两年半", case_id))
    assert corrected["facts"]["工作年限"] == "两年半"
    assert "三年" not in corrected["analysis"]
    assert knowledge.queries[-1] == corrected["issue_plans"][0]["retrieval_queries"][0]
    assert corrected["suggestions"] == []

    changed = (await service.turn("我想问解除程序是否合法？", case_id))
    assert changed["question"] == "解除程序是否合法？"
    assert changed["suggestions"] == ["公司是否发出书面通知？"]
    assert "解除程序" in knowledge.queries[-1]
    answered = (await service.turn("我已经收到书面通知", case_id))
    assert answered["suggestions"] == []
    assert answered["facts"]["通知情况"] == "收到书面通知"
    assert len(model.calls) == 18
    assert len((await service.get_case(case_id)).messages) == 12
    assert all(message.result is not None for message in (await service.get_case(case_id)).messages[1::2])


async def test_cases_isolated_restarted_and_one_shot(case_system, analyzer_factory, blocking_io):
    settings, service, analyzer, model, _ = case_system
    first = (await service.turn("我被辞退了，能拿多少钱？"))
    second = (await service.turn("我想问解除程序是否合法？"))
    assert first["case_id"] != second["case_id"]
    assert (await service.get_case(second["case_id"])).facts == {}
    one_shot = (await analyzer.run("我被辞退了，能拿多少钱？"))
    assert len(model.calls) == 9
    assert one_shot["articles"][0]["id"] == ARTICLE_ID
    assert len((await service.list_cases())) == 3

    await analyzer.checkpointer.conn.close()
    restored_analyzer = await analyzer_factory(settings, FakeKnowledge())
    restored_analyzer.model = ScriptedModel()
    restored = CaseService(service.repository, restored_analyzer, workers=blocking_io)
    detail = (await restored.get_case(first["case_id"]))
    assert len(detail.messages) == 2
    assert detail.messages[1].result == first["result"]
    assert detail.messages[0].created_at
    assert detail.messages[1].created_at
    continued = (await restored.turn("我在这家公司工作了三年", first["case_id"]))
    assert continued["facts"]["工作年限"] == "三年"
    assert len((await restored.get_case(first["case_id"])).messages) == 4
    assert (await restored.get_case(first["case_id"])).messages[1].result == first["result"]
    assert len((await restored.get_case(second["case_id"])).messages) == 2


async def test_legacy_dict_checkpoint_is_readable_and_continuable(tmp_path, analyzer_factory, blocking_io):
    path = tmp_path / "cases.sqlite3"
    case_id = "legacy-case"
    old_result = {
        "facts": ["工龄：三年"], "issues": ["经济补偿"], "articles": [],
        "analysis": "历史分析", "missing_information": [], "suggestions": [],
    }

    class OldState(TypedDict, total=False):
        messages: list[dict]
        facts_by_key: dict[str, str]
        question: str
        result: dict

    old_graph = StateGraph(OldState)
    old_graph.add_node("process_turn", lambda state: state)
    old_graph.add_edge(START, "process_turn")
    connection = sqlite3.connect(path, check_same_thread=False)
    old_graph.compile(checkpointer=SqliteSaver(connection)).invoke({
        "messages": [
            {"id": 1, "role": "user", "content": "我工作三年", "created_at": "2025-01-01", "result": None},
            {"id": 2, "role": "assistant", "content": "历史分析", "created_at": "2025-01-01", "result": old_result},
        ],
        "facts_by_key": {"工龄": "三年"}, "question": "能拿多少钱？", "result": old_result,
    }, {"configurable": {"thread_id": case_id}})
    connection.close()

    settings = Settings(api_key="test-key", checkpoint_db_path=path)
    analyzer = await analyzer_factory(settings, FakeKnowledge())
    analyzer.model = ScriptedModel()
    repository = CaseRepository(Database(path))
    await repository.database.initialize()
    (await repository.save_turn(case_id, "我工作三年", True))
    service = CaseService(repository, analyzer, workers=blocking_io)
    before = (await service.get_case(case_id))
    assert before.messages[1].result == old_result
    assert before.facts == {"工龄": "三年"}
    updated = (await service.turn("工龄说错了，其实是两年半", case_id))
    assert updated["facts"] == {"工作年限": "两年半"}
    after = (await service.get_case(case_id))
    assert len(after.messages) == 4
    assert after.messages[1].result == old_result
    assert after.messages[2].id == 3 and after.messages[3].id == 4


async def test_structured_output_failure_is_explicit_and_prior_state_survives(case_system):
    _, service, analyzer, model, _ = case_system
    created = (await service.turn("我被辞退了，能拿多少钱？"))
    case_id = created["case_id"]
    model.fail_schema = "TurnUnderstanding"
    with pytest.raises(ModelOutputError):
        (await service.turn("工龄说错了，其实是两年半", case_id))
    assert (await service.get_case(case_id)).messages[1].result == created["result"]
    model.fail_schema = None
    resumed = (await service.turn("工龄说错了，其实是两年半", case_id))
    assert resumed["facts"]["工作年限"] == "两年半"


async def test_first_turn_failure_keeps_user_message_and_can_resume(case_system):
    _, service, _, model, _ = case_system
    model.fail_schema = "TurnUnderstanding"
    with pytest.raises(ModelOutputError):
        (await service.turn("我被辞退了，能拿多少钱？"))
    summary = (await service.list_cases())[0]
    failed = (await service.get_case(summary.id))
    assert len(failed.messages) == 1
    assert failed.messages[0].content == "我被辞退了，能拿多少钱？"
    assert failed.result is None

    model.fail_schema = None
    resumed = (await service.turn("我在这家公司工作了三年", summary.id))
    assert resumed["facts"]["解除情况"] == "被辞退"
    assert resumed["facts"]["工作年限"] == "三年"
    assert resumed["question"] == "能拿多少钱？"
    assert len((await service.get_case(summary.id)).messages) == 3


async def test_analysis_output_failure_does_not_erase_prior_turn(case_system):
    _, service, _, model, _ = case_system
    created = (await service.turn("我被辞退了，能拿多少钱？"))
    model.fail_schema = "LegalAnalysisDraft"
    with pytest.raises(ModelOutputError):
        (await service.turn("我工作三年", created["case_id"]))
    assert (await service.get_case(created["case_id"])).messages[1].result == created["result"]


async def test_no_retrieval_limits_citations_and_deduplicates_suggestions(tmp_path, analyzer_factory):
    class EmptyKnowledge:
        def search(self, _query, limit):
            return []

    analyzer = await analyzer_factory(Settings(api_key="test-key", checkpoint_db_path=tmp_path / "cases.sqlite3"), EmptyKnowledge())

    async def structured(schema, _prompt, *, validate=None):
        if schema is TurnUnderstanding:
            result = TurnUnderstanding(issues=[issue_draft()], fact_updates={}, question="能否索赔？", search_query="经济补偿")
        else:
            result = schema(
                issues=["经济补偿"], analysis="目前缺少事实依据。",
                citation_ids=[ARTICLE_ID], missing_information=["工作年限", "工作年限"],
                suggestions=["工作年限是多少？", "工作年限是多少?", "工资是多少？", "通知方式是什么？"],
            )
        if validate:
            validate(result)
        return result

    analyzer._structured = structured
    analyzer.model = ScriptedModel()
    result = (await analyzer.run("我想了解被辞退后能否索赔"))
    assert result["articles"] == []
    assert "无可引用的入库法条" in result["analysis"]
    assert result["missing_information"] == ["工作年限"]
    assert result["suggestions"] == ["工作年限是多少？", "工资是多少？"]
