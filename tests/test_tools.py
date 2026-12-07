"""Tool contracts and the single execution round, without network calls."""

import json

import pytest

from langchain_core.messages import AIMessage, ToolMessage

from backend.app.config import Settings
from backend.app.model.workflow import LegalAnalysisDraft, TurnUnderstanding
from backend.app.service.knowledge import KnowledgeBase
from backend.app.service.mcp_client import ShebaoMCPClient
from backend.app.service.tools import create_tools
from tests.test_flow import fake_bailian, make_pdf


pytestmark = pytest.mark.milvus


async def test_lookup_normalization_full_text_pages_ambiguity_and_missing(tmp_path, fake_bailian, blocking_io):
    kb = KnowledgeBase(Settings())
    kb.workers = blocking_io
    path = tmp_path / "中华人民共和国劳动合同法_20121228.pdf"
    make_pdf(path)
    kb.ingest_file(path, max_chars=25)
    lookup = create_tools(kb, ShebaoMCPClient(Settings()))[0]
    result = (await lookup.ainvoke({"law_name": "《劳动合同法》", "article_number": "第１条"}))
    assert result["status"] == "ok"
    article = result["article"]
    assert article["pages"] == [1, 2]
    assert article["start_page"] == 1 and article["end_page"] == 2
    assert "跨页继续" in article["text"]
    assert article["source_file"] == path.name
    assert article["article_number"] == "一"
    assert (await lookup.ainvoke({"law_name": "劳动合同法", "article_number": "999"}))["status"] == "not_found"
    assert (await lookup.ainvoke({"law_name": "劳动法", "article_number": "1"}))["status"] == "not_found"
    other = tmp_path / "劳动合同法.txt"
    other.write_text("第一条 另一个来源。", encoding="utf-8")
    kb.ingest_file(other)
    ambiguous = (await lookup.ainvoke({"law_name": "劳动合同法", "article_number": "一"}))
    assert ambiguous["status"] == "ambiguous"
    assert {item["source_file"] for item in ambiguous["candidates"]} == {path.name, other.name}
    assert (await lookup.ainvoke({"law_name": "劳动合同法", "article_number": "一", "source_file": other.name}))["article"]["text"] == "第一条 另一个来源。"
    assert (await lookup.ainvoke({"law_name": "劳动合同法", "article_number": "一", "source_file": "不存在.txt"}))["status"] == "not_found"


class ToolModel:
    def __init__(self, calls, updates=None):
        self.selected_calls = calls
        self.updates = updates or {}
        self.selections = []
        self.final_messages = []

    def bind_tools(self, tools):
        assert "lookup_law_article" in [tool.name for tool in tools]
        owner = self

        class Runnable:
            async def ainvoke(self, messages):
                owner.selections.append(messages)
                return AIMessage(content="", tool_calls=owner.selected_calls)
        return Runnable()

    def with_structured_output(self, schema, *, method):
        owner = self

        class Runnable:
            async def ainvoke(self, prompt):
                if schema is TurnUnderstanding:
                    return TurnUnderstanding(fact_updates=owner.updates, question=None, search_query="精确查询")
                owner.final_messages.append(prompt)
                content = prompt[-1].content if isinstance(prompt, list) else prompt
                payload = json.loads(content.split("\n", 1)[1])
                return LegalAnalysisDraft(
                    issues=["法条查询"], analysis="依据本轮工具结果分析。",
                    citation_ids=[item["id"] for item in payload["retrieved_blocks"]] + ["捏造的来源::第1条"],
                    missing_information=[], suggestions=[],
                )
        return Runnable()


async def test_graph_executes_one_batch_and_returns_matching_messages_without_vector_hits(tmp_path, fake_bailian, analyzer_factory):
    kb = KnowledgeBase(Settings())
    path = tmp_path / "劳动合同法.txt"
    path.write_text("第四十七条 完整条文。", encoding="utf-8")
    kb.ingest_file(path)
    async def no_hits(query, limit):
        return []
    kb.asearch = no_hits
    analyzer = await analyzer_factory(Settings(api_key="test-key", case_db_path=tmp_path / "cases.sqlite3"), kb)
    calls = [
        {"id": "call-found", "name": "lookup_law_article", "args": {"law_name": "劳动合同法", "article_number": "47"}},
        {"id": "call-missing", "name": "lookup_law_article", "args": {"law_name": "劳动合同法", "article_number": "999"}},
    ]
    model = ToolModel(calls)
    analyzer.model = model
    state = (await analyzer.run_turn("case1", "查劳动合同法第47条和第999条"))
    result = state["result"]
    assert len(model.selections) == len(model.final_messages) == 1
    messages = model.final_messages[0]
    assert [item.tool_call_id for item in messages if isinstance(item, ToolMessage)] == ["call-found", "call-missing"]
    assert [item.tool_calls for item in messages if isinstance(item, AIMessage)] == [AIMessage(content="", tool_calls=calls).tool_calls]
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
