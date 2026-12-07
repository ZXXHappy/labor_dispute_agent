from dataclasses import replace
import json
import os
from pathlib import Path
import sqlite3
import sys
from uuid import uuid4

from docx import Document as DocxDocument
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from langchain_core.messages import AIMessage
import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

from backend.app.config import Settings
from backend.app.service.knowledge import BailianEmbeddings, KnowledgeBase, split_source_articles
from backend.app.main import app
from backend.mcp_server import get_law_article


pytestmark = [pytest.mark.milvus, pytest.mark.usefixtures("fake_bailian")]


@pytest.fixture
def fake_bailian(monkeypatch):
    """Real isolated Milvus; embedding and chat are mocks, not model quality tests."""
    from backend.app.service import knowledge, workflow

    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key")
    collection = "test_labor_" + uuid4().hex
    monkeypatch.setenv("MILVUS_COLLECTION", collection)
    monkeypatch.setenv("EMBEDDING_DIMENSION", "8")
    monkeypatch.setenv("RETRIEVAL_STRATEGY", "dense")
    monkeypatch.setenv("RERANK_URL", "")
    from backend.mcp_server import knowledge as mcp_knowledge
    mcp_knowledge.cache_clear()

    class FakeEmbedding:
        def __init__(self, **kwargs):
            pass

        @staticmethod
        def _vector(text):
            import hashlib
            return [float(byte) for byte in hashlib.sha256(text.encode()).digest()[:8]]

        def get_text_embedding_batch(self, texts):
            return [self._vector(text) for text in texts]

        def get_query_embedding(self, text):
            return self._vector(text)

    class FakeChatModel:
        def __init__(self, **kwargs):
            pass

        def with_structured_output(self, schema, *, method):
            assert method == "json_mode"
            self.schema = schema
            return self

        def bind_tools(self, tools):
            class Runnable:
                async def ainvoke(self, messages):
                    return AIMessage(content="")
            return Runnable()

        async def ainvoke(self, prompt):
            if self.schema.__name__ == "TurnUnderstanding" and "本轮消息" in prompt:
                payload = json.loads(prompt.split("\n", 1)[1])
                message = payload["本轮消息"]
                updates = {
                    "我被辞退了，能拿多少钱？": {"解除情况": "被辞退"},
                    "公司说我不胜任，我在这家公司工作了三年": {"解除理由": "不胜任", "工作年限": "三年"},
                    "平均工资一万元": {"解除前十二个月平均工资": "一万元"},
                    "工龄说错了，其实是两年半": {"工作年限": "两年半"},
                    "另一位员工被辞退，没有给书面通知，想知道程序是否合法？": {"解除情况": "被辞退", "通知情况": "未收到书面通知"},
                    "我没有经过培训，可以直接解除吗？": {"培训调岗情况": "未经过培训"},
                }
                question = message if "？" in message else None
                result = {"fact_updates": updates.get(message, {}), "question": question, "search_query": message}
            else:
                payload = json.loads(prompt.split("\n", 1)[1])
                result = {
                    "issues": ["解除理由"],
                    "analysis": "当前案情：" + "；".join(payload["facts"]),
                    "citation_ids": [item["id"] for item in payload["retrieved_blocks"]],
                    "missing_information": [],
                    "suggestions": [],
                }
            return self.schema.model_validate(result)

    monkeypatch.setattr(knowledge, "DashScopeEmbedding", FakeEmbedding)
    monkeypatch.setattr(workflow, "ChatOpenAI", FakeChatModel)
    yield
    mcp_knowledge.cache_clear()
    from pymilvus import MilvusClient
    client = MilvusClient(uri=Settings().milvus_uri, timeout=5)
    try:
        if client.has_collection(collection):
            client.drop_collection(collection)
    finally:
        client.close()


def make_pdf(path: Path) -> None:
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = canvas.Canvas(str(path))
    pdf.setFont("STSong-Light", 12)
    pdf.drawString(60, 750, "第一条 用人单位解除劳动合同，应当说明理由。")
    pdf.drawString(60, 720, "依据第三条规定办理，不得省略通知。")
    pdf.showPage()
    pdf.setFont("STSong-Light", 12)
    pdf.drawString(60, 750, "跨页继续的解除通知应记载相关事实。")
    pdf.drawString(60, 710, "第二条 经济补偿按照工作年限计算。")
    pdf.save()


def make_docx(path: Path) -> None:
    document = DocxDocument()
    document.add_paragraph("长条示例")
    document.add_paragraph("第一条　" + "劳动合同解除应核对理由与程序。" * 12)
    document.add_paragraph("解除通知需要注明事实与证据。" * 12)
    document.add_paragraph("第二条规定的事项只是正文引用，不能分条。")
    document.add_paragraph("第二条　另一项规定。")
    document.add_paragraph("第三条之一　附加条文。")
    document.save(path)


async def test_three_formats_retrieval_mcp_and_http(tmp_path, monkeypatch, analyzer_factory, http_client_factory):
    pdf_dir = tmp_path / "pdfs"
    docx_dir = tmp_path / "docxs"
    txt_dir = tmp_path / "txts"
    for folder in (pdf_dir, docx_dir, txt_dir):
        folder.mkdir()
    pdf_path = pdf_dir / "跨页示例.pdf"
    docx_path = docx_dir / "长条示例.docx"
    txt_path = txt_dir / "旧编码示例.txt"
    make_pdf(pdf_path)
    make_docx(docx_path)
    txt_path.write_bytes(
        "第一条旧编码文本应正确读取。\n\n第二条之一附加条号也应识别。".encode("gb18030")
    )
    monkeypatch.setenv("PDF_DIR", str(pdf_dir))
    monkeypatch.setenv("DOCX_DIR", str(docx_dir))
    monkeypatch.setenv("TXT_DIR", str(txt_dir))
    monkeypatch.setenv("CASE_DB_PATH", str(tmp_path / "cases.sqlite3"))
    settings = Settings()

    pdf_docs = split_source_articles(pdf_path)
    assert len(pdf_docs) == 2
    assert pdf_docs[0].metadata["pages"] == "1,2"
    assert pdf_docs[0].metadata["start_page"] == 1
    assert pdf_docs[0].metadata["end_page"] == 2
    assert "跨页继续" in pdf_docs[0].page_content
    assert "第三条规定" in pdf_docs[0].page_content

    docx_docs = split_source_articles(docx_path, max_chars=180)
    assert [doc.metadata["article_number"] for doc in docx_docs if doc.metadata["part"] == 1] == ["一", "二", "三之一"]
    assert len([doc for doc in docx_docs if doc.metadata["article_number"] == "一"]) > 1
    txt_docs = split_source_articles(txt_path)
    assert [doc.metadata["article_number"] for doc in txt_docs] == ["一", "二之一"]
    assert "旧编码文本" in txt_docs[0].page_content

    kb = KnowledgeBase(settings)
    expected_blocks = sum(len(split_source_articles(path, max_chars=180)) for path in (pdf_path, docx_path, txt_path))
    for path in (pdf_path, docx_path, txt_path):
        kb.ingest_file(path, max_chars=180)
    assert len(kb._query("", ["pk"])) == expected_blocks
    for path in (pdf_path, docx_path, txt_path):
        kb.ingest_file(path, max_chars=180)
    assert len(kb._query("", ["pk"])) == expected_blocks
    assert any(item["source_file"] == txt_path.name for item in kb.search("旧编码文本", limit=expected_blocks))

    pdf_article = kb.get_article("跨页示例", "第一条")
    assert pdf_article["pages"] == [1, 2]
    assert pdf_article["start_page"] == 1 and pdf_article["end_page"] == 2
    long_article = get_law_article("长条示例", "第一条")
    assert "第二条规定的事项只是正文引用" in long_article["text"]
    assert long_article["text"] == docx_docs[0].metadata["full_text"]
    assert long_article["pages"] == [] and long_article["source_file"] == docx_path.name
    assert get_law_article("长条示例", "第三条之一")["article_label"] == "第三条之一"
    assert get_law_article("旧编码示例", "第二条之一")["article_label"] == "第二条之一"

    class CapturingModel:
        prompt = ""

        def with_structured_output(self, schema, *, method):
            self.schema = schema
            return self

        async def ainvoke(self, prompt):
            self.prompt = prompt
            return self.schema.model_validate({
                "issues": ["解除理由"],
                "analysis": "需核对事实",
                "citation_ids": ["虚构法规.pdf::第一条", "长条示例.docx::第一条"],
                "missing_information": ["解除理由"],
                "suggestions": [],
            })

    model = CapturingModel()
    analyzer = await analyzer_factory(settings, kb)
    analyzer.model = model
    first_block = next(item for item in kb.search("劳动合同解除", limit=expected_blocks) if item["source_file"] == docx_path.name and item["article_number"] == "一" and "解除通知需要" not in item["text"])
    draft = (await analyzer._analyze({
        "question": "解除合同是否合法",
        "facts_by_key": {"解除情况": "解除合同"},
        "retrieved": [first_block],
    }))["result"]
    assert "解除通知需要" not in model.prompt
    assert [item["id"] for item in draft["articles"]] == ["长条示例.docx::第一条"]
    assert "解除通知需要" in draft["articles"][0]["text"]
    assert "解除理由" in draft["missing_information"]

    async def check_mcp_protocol():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "backend.mcp_server"],
            cwd=str(Path(__file__).resolve().parents[1]),
            env=os.environ.copy(),
        )
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                tools = await session.list_tools()
                assert [tool.name for tool in tools.tools] == ["get_law_article"]
                result = await session.call_tool(
                    "get_law_article", {"law_name": "长条示例", "article_number": "第一条"}
                )
                assert not result.isError
                assert any("第二条规定的事项只是正文引用" in block.text for block in result.content if hasattr(block, "text"))

    await check_mcp_protocol()

    client = await http_client_factory(startup=True)
    health = (await client.get("/api/health")).json()
    assert app.state.services[1] is app.state.services[2].knowledge
    assert health["status"] == "ok"
    assert "mode" not in health
    response = (await client.post("/api/analyze", json={"case": "公司解除我的劳动合同，未说明理由，也没有支付经济补偿。"}))
    assert response.status_code == 200, response.text
    assert response.json()["articles"]
    pdf_response = (await client.get(f"/api/documents/{pdf_path.name}"))
    assert pdf_response.status_code == 200
    assert pdf_response.headers["content-type"] == "application/pdf"
    assert pdf_response.content == pdf_path.read_bytes()
    docx_response = (await client.get(f"/api/documents/{docx_path.name}"))
    assert docx_response.status_code == 200
    assert docx_response.headers["content-type"] == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    assert docx_response.headers["content-disposition"].startswith("attachment;")
    assert docx_response.content == docx_path.read_bytes()
    txt_response = (await client.get(f"/api/documents/{txt_path.name}"))
    assert txt_response.status_code == 200
    assert txt_response.headers["content-type"] == "text/plain; charset=utf-8"
    assert "旧编码文本" in txt_response.text
    assert (await client.get(f"/api/documents/不存在.pdf")).status_code == 404
    assert (await client.get(f"/api/documents/不存在.docx")).status_code == 404
    assert (await client.get(f"/api/documents/不存在.txt")).status_code == 404
    (pdf_dir / "伪装.png").write_bytes(b"not a document")
    assert (await client.get("/api/documents/伪装.png")).status_code == 404
    (tmp_path / "secret.txt").write_text("目录外内容", encoding="utf-8")
    assert (await client.get("/api/documents/..%5Csecret.txt")).status_code == 404
    assert (await client.get("/api/documents/..%2Fsecret.txt")).status_code == 404
    (txt_dir / "敏感文件名.txt").write_bytes(b"\x81")
    invalid_text = (await client.get("/api/documents/敏感文件名.txt"))
    assert invalid_text.status_code == 422
    assert invalid_text.json() == {"detail": "文本文件无法解码"}
    assert "敏感文件名" not in invalid_text.text
    assert (await client.get(f"/api/pdfs/{pdf_path.name}")).status_code == 404


async def test_file_errors(tmp_path):
    undecodable = tmp_path / "bad.txt"
    undecodable.write_bytes(b"\x81")
    with pytest.raises(ValueError, match="无法解码"):
        split_source_articles(undecodable)
    no_articles = tmp_path / "no_articles.txt"
    no_articles.write_text("没有法条标题的正文", encoding="utf-8-sig")
    with pytest.raises(ValueError, match="未识别到法条"):
        split_source_articles(no_articles)
    empty = tmp_path / "empty.pdf"
    pdf = canvas.Canvas(str(empty))
    pdf.drawString(60, 750, "")
    pdf.save()
    with pytest.raises(ValueError, match="提取不到正文"):
        split_source_articles(empty)


async def test_api_key_is_required(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "")
    with pytest.raises(ValueError, match="DASHSCOPE_API_KEY"):
        Settings().validate()


async def test_case_history_and_followup_persist(tmp_path, monkeypatch, http_client_factory):
    txt_dir = tmp_path / "txts"
    txt_dir.mkdir()
    source = txt_dir / "测试法规.txt"
    source.write_text("第一条 劳动合同解除应说明理由。", encoding="utf-8")
    monkeypatch.setenv("TXT_DIR", str(txt_dir))
    monkeypatch.setenv("CASE_DB_PATH", str(tmp_path / "cases.sqlite3"))
    KnowledgeBase(Settings()).ingest_file(source)
    client = await http_client_factory(startup=True)

    assert (await client.get("/api/cases")).json() == []
    initial = "我被辞退了，能拿多少钱？"
    created = (await client.post("/api/case-turns", json={"message": initial}))
    assert created.status_code == 200, created.text
    case_id = created.json()["case_id"]
    assert [item["role"] for item in created.json()["messages"]] == ["user", "assistant"]
    assert created.json()["articles"]
    assert len(created.json()["suggestions"]) <= 2
    assert created.json()["question"] == "我被辞退了，能拿多少钱？"

    for message in ("公司说我不胜任，我在这家公司工作了三年", "平均工资一万元"):
        replied = (await client.post("/api/case-turns", json={"case_id": case_id, "message": message}))
        assert replied.status_code == 200, replied.text
    assert replied.json()["facts"]["工作年限"] == "三年"
    assert replied.json()["facts"]["解除前十二个月平均工资"] == "一万元"
    assert replied.json()["question"] == created.json()["question"]
    corrected = (await client.post("/api/case-turns", json={"case_id": case_id, "message": "工龄说错了，其实是两年半"}))
    assert corrected.status_code == 200, corrected.text
    assert corrected.json()["facts"]["工作年限"] == "两年半"
    assert "三年" not in corrected.json()["analysis"]
    assert "两年半" in corrected.json()["analysis"]
    assert corrected.json()["articles"]

    second = (await client.post("/api/case-turns", json={"message": "另一位员工被辞退，没有给书面通知，想知道程序是否合法？"}))
    assert second.status_code == 200
    second_id = second.json()["case_id"]
    assert second_id != case_id
    assert "工作年限" not in second.json()["facts"]
    assert second.json()["facts"]["通知情况"] == "未收到书面通知"
    assert (await client.get("/api/cases")).json()[0]["id"] == second_id
    await http_client_factory.restart()
    reopened = (await client.get(f"/api/cases/{case_id}"))
    assert reopened.status_code == 200, reopened.text
    assert len(reopened.json()["messages"]) == 8
    assert reopened.json()["facts"]["工作年限"] == "两年半"
    assert reopened.json()["result"]["articles"] == corrected.json()["articles"]
    assert (await client.get(f"/api/cases/{second_id}")).json()["facts"] != reopened.json()["facts"]
    mixed = (await client.post("/api/case-turns", json={"case_id": case_id, "message": "我没有经过培训，可以直接解除吗？"}))
    assert mixed.status_code == 200, mixed.text
    assert mixed.json()["facts"]["培训调岗情况"] == "未经过培训"
    assert mixed.json()["facts"]["工作年限"] == "两年半"
    assert mixed.json()["question"] == "我没有经过培训，可以直接解除吗？"
    assert (await client.get("/api/cases/missing")).status_code == 404
    assert (await client.post("/api/case-turns", json={"case_id": "missing", "message": "补充信息"})).status_code == 404
    with sqlite3.connect(tmp_path / "cases.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM checkpoints WHERE thread_id = ?", (case_id,)).fetchone()[0] > 0
    assert len((await client.get("/api/cases")).json()) == 2


async def test_one_shot_uses_current_input_without_persisting_history(tmp_path, analyzer_factory):
    settings = Settings(api_key="test-key", case_db_path=tmp_path / "cases.sqlite3")
    knowledge = KnowledgeBase(settings)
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
    with sqlite3.connect(settings.case_db_path) as connection:
        assert connection.execute("SELECT count(*) FROM checkpoints").fetchone()[0] == 0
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

    source = tmp_path / "示例.txt"
    source.write_text("第一条 劳动合同解除应说明理由。", encoding="utf-8")
    settings = Settings(
        api_key="test-key",
        embedding_model="text-embedding-v3",
    )
    settings = replace(settings, embedding_dimension=2)
    knowledge_base = KnowledgeBase(settings)
    assert knowledge_base.ingest_file(source) == 1
    assert knowledge_base.search("解除")[0]["source_file"] == source.name
    assert knowledge_base.client.has_collection(settings.milvus_collection)
    assert any(kind == "documents" for kind, _ in calls)
    assert calls[-1] == ("query", "解除")


async def test_ingest_cli_reports_errors_and_continues(tmp_path, monkeypatch, capsys):
    from backend import ingest
    pdf_dir = tmp_path / "pdfs"
    txt_dir = tmp_path / "txts"
    docx_dir = tmp_path / "docxs"
    for folder in (pdf_dir, txt_dir, docx_dir):
        folder.mkdir()
    (txt_dir / "bad.txt").write_bytes(b"\x81")
    (txt_dir / "no_articles.txt").write_text("没有法条标题的正文", encoding="utf-8")
    (txt_dir / "good.txt").write_text("第一条 合法条文。", encoding="utf-8-sig")
    empty = pdf_dir / "empty.pdf"
    canvas.Canvas(str(empty)).save()
    monkeypatch.setenv("PDF_DIR", str(pdf_dir))
    monkeypatch.setenv("DOCX_DIR", str(docx_dir))
    monkeypatch.setenv("TXT_DIR", str(txt_dir))
    monkeypatch.setattr("sys.argv", ["backend.ingest"])
    with pytest.raises(SystemExit) as exc:
        ingest.main()
    assert exc.value.code == 1
    output = capsys.readouterr()
    assert "good.txt: 1 个检索块已入库" in output.out
    assert "无法解码" in output.err
    assert "未识别到法条" in output.err
    assert "提取不到正文" in output.err
