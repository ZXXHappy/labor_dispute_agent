import json
import sqlite3

from langchain_core.messages import AIMessage
import pytest
from reportlab.pdfgen import canvas

from backend.app.config import Settings
from backend.app.service.knowledge import BailianEmbeddings
from backend.app.service.document_parser import read_source













async def test_file_errors(tmp_path):
    undecodable = tmp_path / "bad.txt"
    undecodable.write_bytes(b"\x81")
    with pytest.raises(ValueError, match="无法解码"):
        read_source(undecodable)
    no_articles = tmp_path / "no_articles.txt"
    no_articles.write_text("没有法条标题的正文", encoding="utf-8-sig")
    assert read_source(no_articles)[0] == "没有法条标题的正文"
    empty = tmp_path / "empty.pdf"
    pdf = canvas.Canvas(str(empty))
    pdf.drawString(60, 750, "")
    pdf.save()
    with pytest.raises(ValueError, match="提取不到正文"):
        read_source(empty)


async def test_api_key_is_required(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "")
    with pytest.raises(ValueError, match="DASHSCOPE_API_KEY"):
        Settings().validate()




async def test_legacy_python_entry_uses_case_service_and_persists_checkpoint(tmp_path, analyzer_factory):
    settings = Settings(api_key="test-key", checkpoint_db_path=tmp_path / "cases.sqlite3")
    from tests.test_workflow import FakeKnowledge
    knowledge = FakeKnowledge()
    analyzer = await analyzer_factory(settings, knowledge)

    class Model:
        prompts = []

        def bind_tools(self, tools):
            class Runnable:
                async def ainvoke(self, messages):
                    return AIMessage(content="")
            return Runnable()

        def with_structured_output(self, schema, *, method):
            self.schema = schema
            return self

        async def ainvoke(self, prompt):
            self.prompts.append(prompt)
            if "事实整理助手" in prompt:
                return self.schema.model_validate({
                    "fact_updates": {"解除情况": "公司解除合同", "工作年限": "三年"},
                    "question": "经济补偿",
                    "issues": [{"issue_type": "termination", "title": "consultation", "basis_facts": [], "retrieval_queries": ["law"], "analysis_goal": "consultation"}],
                    "search_query": "劳动合同解除 工作年限",
                })
            return self.schema.model_validate({
                "issues": ["经济补偿"],
                "analysis": "仍需核对解除理由。",
                "citation_ids": [],
                "missing_information": ["解除理由"],
                "suggestions": [],
            })

    model = Model()
    analyzer.model = model
    case = "公司解除我的劳动合同。我已经工作三年。"
    result = (await analyzer.run(case))
    payload = json.loads(model.prompts[0].split("\n", 1)[1])
    assert payload["本轮消息"] == case
    assert payload["最近历史"] == []
    assert (await analyzer.get_conversation("not-a-persisted-case")) == {}
    assert result["facts"] == ["解除情况：公司解除合同", "工作年限：三年"]
    with sqlite3.connect(settings.checkpoint_db_path) as connection:
        assert connection.execute("SELECT count(*) FROM checkpoints").fetchone()[0] > 0
    await analyzer.checkpointer.conn.close()


async def test_bailian_embedding_adapter_uses_dashscope(tmp_path, monkeypatch):
    from backend.app.service import knowledge

    calls = []

    class FakeDashScopeEmbedding:
        def __init__(self, **kwargs):
            calls.append(("init", kwargs))

        def get_text_embedding_batch(self, texts):
            calls.append(("documents", texts))
            return [[float(len(text)), 1.0] for text in texts]

        def get_query_embedding(self, text):
            calls.append(("query", text))
            return [float(len(text)), 1.0]

    monkeypatch.setattr(knowledge, "DashScopeEmbedding", FakeDashScopeEmbedding)
    embeddings = BailianEmbeddings("text-embedding-v3", "test-key")
    assert embeddings.embed_documents(["第一条", "第二条"]) == [[3.0, 1.0], [3.0, 1.0]]
    assert embeddings.embed_query("解除") == [2.0, 1.0]
    assert calls == [
        ("init", {"model_name": "text-embedding-v3", "api_key": "test-key", "embed_batch_size": 10, "request_timeout": 30}),
        ("documents", ["第一条", "第二条"]),
        ("query", "解除"),
    ]
