"""Tool contracts and the single execution round, without network calls."""


import json

import pytest

from langchain_core.messages import AIMessage, ToolMessage

from backend.app.config import Settings
from backend.app.model.workflow import LegalAnalysisDraft, TurnUnderstanding
from backend.app.model.execution import IssueAnalysisDraft
from tests.planning_support import issue_draft


pytestmark = pytest.mark.milvus




class ToolModel:
    def __init__(self, calls, updates=None):
        self.selected_calls = calls
        self.updates = updates or {}
        self.selections = []
        self.final_messages = []

    def bind_tools(self, tools):
        owner = self
        names = {tool.name for tool in tools}

        class Runnable:
            async def ainvoke(self, messages):
                owner.selections.append(messages)
                payload = json.loads(messages[0].content.split("\n", 1)[1])
                task = payload.get("task")
                calls = [call for call in owner.selected_calls if call["name"] in names]
                if task and task["kind"] == "lookup_law_article":
                    calls = [call for call in calls if call["args"] == task["arguments"]]
                return AIMessage(content="", tool_calls=calls)
        return Runnable()

    def with_structured_output(self, schema, *, method):
        owner = self

        class Runnable:
            async def ainvoke(self, prompt):
                if schema is TurnUnderstanding:
                    payload = json.loads(prompt.split("\n", 1)[1])
                    return TurnUnderstanding(issues=[issue_draft()], fact_updates=owner.updates, question=payload["本轮消息"], search_query="精确查询")
                content = prompt[-1].content if isinstance(prompt, list) else prompt
                payload = json.loads(content.split("\n", 1)[1])
                requests = [{"name": call["name"], **({"arguments": call["args"]} if call["name"] == "lookup_law_article" else {})} for call in owner.selected_calls]
                if schema is LegalAnalysisDraft:
                    owner.final_messages.append(prompt)
                return schema(
                    issues=["法条查询"], analysis="依据本轮工具结果分析。",
                    citation_ids=[item["id"] for item in payload["retrieved_blocks"]] + ["捏造的来源::第1条"],
                    missing_information=[], suggestions=[],
                    **({"tool_requests": requests, "calculation_basis": "explicit_scenario"} if schema is IssueAnalysisDraft else {}),
                )
        return Runnable()


async def test_graph_executes_one_batch_and_returns_matching_messages_without_vector_hits(tmp_path, analyzer_factory):
    class ExactKnowledge:
        def article_sources(self, law_name, article_number, source_file=None):
            return [{"law_name": "劳动合同法", "article_number": "四十七", "source_file": "劳动合同法.txt"}] if article_number in {"47", "四十七"} else []
        def get_article(self, law_name, article_number, source_file):
            return {"law_name": law_name, "article_number": article_number, "source_file": source_file,
                    "article_label": "第四十七条", "source_type": "txt", "pages": [], "text": "完整条文。"}
    kb = ExactKnowledge()
    async def no_hits(query, limit):
        return []
    kb.asearch = no_hits
    analyzer = await analyzer_factory(Settings(api_key="test-key", checkpoint_db_path=tmp_path / "cases.sqlite3"), kb)
    calls = [
        {"id": "call-found", "name": "lookup_law_article", "args": {"law_name": "劳动合同法", "article_number": "47"}},
        {"id": "call-missing", "name": "lookup_law_article", "args": {"law_name": "劳动合同法", "article_number": "999"}},
    ]
    model = ToolModel(calls)
    analyzer.model = model
    state = (await analyzer.run_turn("case1", "查劳动合同法第47条和第999条"))
    result = state["result"]
    assert len(model.selections) == 2 and len(model.final_messages) == 1
    messages = model.final_messages[0]
    assert [item.tool_call_id for item in messages if isinstance(item, ToolMessage)] == ["call-found", "call-missing"]
    assert [call for item in messages if isinstance(item, AIMessage) for call in item.tool_calls] == AIMessage(content="", tool_calls=calls).tool_calls
    assert [item["result"]["status"] for item in result["tool_results"]] == ["ok", "not_found"]
    assert len(result["articles"]) == 1
    assert result["articles"][0]["id"] == "劳动合同法.txt::第四十七条"
    assert len(state["messages"]) == 2  # Internal tool messages do not become user-visible conversation turns.
    model.selected_calls = []
    next_state = (await analyzer.run_turn("case1", "普通案情分析"))
    assert next_state["result"]["tool_results"] == []
    assert next_state["result"]["articles"] == []
    assert not isinstance(model.final_messages[-1], list)
    await analyzer.checkpointer.conn.close()
