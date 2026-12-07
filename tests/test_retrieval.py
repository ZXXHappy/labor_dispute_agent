"""Real Milvus persistence/search contracts and independent rerank validation."""

from dataclasses import replace

import httpx
import pytest

from backend.app.config import Settings
from backend.app.dependencies import get_analyzer
from backend.app.exceptions import EmbeddingServiceError, KnowledgeServiceError
from backend.app.main import app
from backend.app.service.knowledge import KnowledgeBase
from backend.app.service.rerank import Reranker
from tests.test_flow import fake_bailian


def make_long_pdf(path):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    pdf = canvas.Canvas(str(path))
    for page in (1, 2):
        pdf.setFont("STSong-Light", 10)
        if page == 1:
            pdf.drawString(45, 780, "第一条 以下仅为迁移测试文本。")
        for line in range(30):
            pdf.drawString(45, 755 - line * 22, "  劳动合同解除必须核对通知程序及送达记录。" * 2)
        if page == 2:
            pdf.drawString(45, 70, "第二条 另一条测试文本。")
        pdf.showPage()
    pdf.save()


@pytest.mark.milvus
async def test_update_is_upsert_then_cleanup_and_embedding_failure_preserves_old_data(tmp_path, fake_bailian, monkeypatch):
    kb = KnowledgeBase(Settings())
    path = tmp_path / "版本试验.txt"
    path.write_text("第一条 旧版标记甲。\n\n第二条 旧版独有删除条款。", encoding="utf-8")
    kb.ingest_file(path)
    old_ids = {row["pk"] for row in kb._query("", ["pk"])}
    kb.ingest_file(path)
    assert {row["pk"] for row in kb._query("", ["pk"])} == old_ids
    path.write_text("第一条 新版标记乙。", encoding="utf-8")
    original = kb.embeddings.embed_documents
    monkeypatch.setattr(kb.embeddings, "embed_documents", lambda texts: (_ for _ in ()).throw(EmbeddingServiceError()))
    with pytest.raises(EmbeddingServiceError):
        kb.ingest_file(path)
    assert {row["pk"] for row in kb._query("", ["pk"])} == old_ids
    assert kb.get_article(path.stem, "第二条") is not None
    monkeypatch.setattr(kb.embeddings, "embed_documents", original)
    kb.ingest_file(path)
    assert len(kb._query("", ["pk"])) == 1
    assert kb.get_article(path.stem, "第二条") is None
    assert "新版" in kb.get_article(path.stem, "第一条")["text"]
    for strategy in ("dense", "hybrid", "hybrid_rerank"):
        kb.settings = replace(kb.settings, retrieval_strategy=strategy)
        results = kb.search("旧版独有删除条款", limit=10)
        assert all("旧版" not in result["text"] for result in results)
    kb.close()


@pytest.mark.milvus
async def test_full_text_fallback_unicode_bytes_and_schema_dimension_guards(tmp_path, fake_bailian, monkeypatch):
    kb = KnowledgeBase(Settings())
    path = tmp_path / "跨页长条.pdf"
    make_long_pdf(path)
    kb.ingest_file(path, max_chars=25)
    original = kb.get_article(path.stem, "第一条")
    assert original["pages"] == [1, 2]
    assert len(original["text"]) > 2200
    rows = kb._query("", kb.OUTPUT_FIELDS + ["dense", "law_key", "number_key"])
    assert sum(row["article_number"] == "一" for row in rows) > 1
    expected = "\n\n".join(row["text"] for row in sorted(rows, key=lambda r: r["part"]) if row["article_number"] == "一")
    for row in rows:
        row["full_text"] = ""
    kb.client.upsert(kb.collection, rows)
    fallback = kb.get_article(path.stem, "第一条")
    assert fallback["text"] == expected and fallback["pages"] == [1, 2]
    assert kb.article_sources('" or law_key != "', "1") == []
    with pytest.raises(KnowledgeServiceError, match="不匹配"):
        KnowledgeBase(replace(kb.settings, embedding_model="other-model"))
    with pytest.raises(KnowledgeServiceError, match="不匹配"):
        KnowledgeBase(replace(kb.settings, embedding_dimension=16))
    monkeypatch.setattr(kb.embeddings, "embed_query", lambda text: [1.0, 2.0])
    with pytest.raises(EmbeddingServiceError):
        kb.search("维度错误")
    oversized = tmp_path / "中文长度.txt"
    oversized.write_text("第一条 " + "中" * 22000, encoding="utf-8")
    with pytest.raises(ValueError, match="UTF-8字节"):
        kb.ingest_file(oversized)
    assert len(kb._query("", ["pk"])) == len(rows)
    kb.close()


@pytest.mark.milvus
async def test_real_hybrid_rrf_and_rerank_index_mapping_fallback(tmp_path, fake_bailian, monkeypatch, caplog):
    kb = KnowledgeBase(replace(Settings(), retrieval_strategy="hybrid"))
    path = tmp_path / "检索测试.txt"
    path.write_text("第一条 解除通知必须书面送达。\n第二条 经济补偿按工作年限。\n第三条 带薪年休假。", encoding="utf-8")
    kb.ingest_file(path)
    hybrid, hybrid_trace = kb.search_with_trace("书面解除通知", limit=3)
    assert hybrid_trace["dense"] and hybrid_trace["bm25"] and hybrid_trace["rrf"]
    kb.settings = replace(kb.settings, retrieval_strategy="hybrid_rerank")
    captured = []
    def reverse(query, documents):
        captured.extend(documents)
        return list(reversed(range(len(documents)))), None
    monkeypatch.setattr(kb.reranker, "rank", reverse)
    reranked, trace = kb.search_with_trace("书面解除通知", limit=3)
    assert [item["id"] for item in reranked] == list(reversed([item["id"] for item in hybrid]))
    assert all(path.stem in document and "条" in document for document in captured)
    assert trace["executed_strategy"] == "hybrid_rerank"
    for reason in ("not_configured", "timeout", "invalid_indexes"):
        monkeypatch.setattr(kb.reranker, "rank", lambda q, docs: (None, reason))
        fallback, trace = kb.search_with_trace("书面解除通知", limit=3)
        assert fallback == hybrid and trace["fallback_reason"] == reason
        assert trace["executed_strategy"] == "hybrid" and reason in caplog.text
    assert kb.search("", 5) == [] and kb.search("解除", 0) == []
    kb.close()


@pytest.mark.parametrize("payload,reason", [
    ({"results": [{"index": 0, "relevance_score": .8}, {"index": 0, "relevance_score": .7}]}, "invalid_indexes"),
    ({"results": [{"index": -1, "relevance_score": .8}, {"index": 1, "relevance_score": .7}]}, "invalid_indexes"),
    ({"results": [{"index": 2, "relevance_score": .8}, {"index": 1, "relevance_score": .7}]}, "invalid_indexes"),
    ({"results": []}, "invalid_indexes"),
    ({"results": [{"index": True, "relevance_score": .8}]}, "invalid_response"),
    ({"results": [{"index": 0, "relevance_score": .1}, {"index": 1, "relevance_score": .8}]}, "invalid_scores"),
])
async def test_rerank_validates_complete_unique_indexes(monkeypatch, payload, reason):
    import backend.app.service.rerank as module
    request = httpx.Request("POST", "https://rank.example/reranks")
    monkeypatch.setattr(module.httpx, "post", lambda *a, **kw: httpx.Response(200, json=payload, request=request))
    assert Reranker(Settings(rerank_url=str(request.url))).rank("查询", ["甲", "乙"]) == (None, reason)


async def test_rerank_timeout_not_configured_and_valid_response(monkeypatch):
    import backend.app.service.rerank as module
    assert Reranker(Settings(rerank_url="")).rank("查询", ["甲"]) == (None, "not_configured")
    ranker = Reranker(Settings(rerank_url="https://rank.example/reranks", rerank_timeout=.1))
    def timeout(*args, **kwargs):
        raise httpx.ReadTimeout("sensitive upstream")
    monkeypatch.setattr(module.httpx, "post", timeout)
    assert ranker.rank("查询", ["甲"]) == (None, "timeout")
    def success(url, **kwargs):
        assert url == ranker.settings.rerank_url and kwargs["timeout"] == .1
        assert kwargs["json"]["documents"] == ["甲", "乙"]
        return httpx.Response(200, request=httpx.Request("POST", url), json={"results": [
            {"index": 1, "relevance_score": .8}, {"index": 0, "relevance_score": .2}]})
    monkeypatch.setattr(module.httpx, "post", success)
    assert ranker.rank("查询", ["甲", "乙"]) == ([1, 0], None)


async def test_milvus_failure_is_503_instead_of_empty_hits(http_client_factory):
    class FailedAnalyzer:
        async def run(self, case):
            raise KnowledgeServiceError("sensitive transport detail")
    app.dependency_overrides[get_analyzer] = lambda: FailedAnalyzer()
    try:
        client = await http_client_factory()
        response = (await client.post("/api/analyze", json={"case": "公司解除劳动合同，想知道是否合法"}))
        assert response.status_code == 503 and "Milvus" in response.json()["detail"]
        assert "sensitive" not in response.text
    finally:
        app.dependency_overrides.clear()
