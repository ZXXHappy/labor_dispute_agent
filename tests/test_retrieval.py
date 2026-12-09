"""Real Milvus persistence/search contracts and independent rerank validation."""


import httpx
import pytest

from backend.app.config import Settings
from backend.app.dependencies import get_case_service
from backend.app.exceptions import KnowledgeServiceError
from backend.app.main import app
from backend.app.service.rerank import Reranker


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
    class FailedCaseService:
        async def turn(self, case, *args):
            raise KnowledgeServiceError("sensitive transport detail")
    app.dependency_overrides[get_case_service] = lambda: FailedCaseService()
    try:
        client = await http_client_factory()
        response = (await client.post("/api/analyze", json={"case": "公司解除劳动合同，想知道是否合法"}))
        assert response.status_code == 503 and "Milvus" in response.json()["detail"]
        assert "sensitive" not in response.text
    finally:
        app.dependency_overrides.clear()
