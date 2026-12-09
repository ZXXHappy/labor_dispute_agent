"""HTTP status mapping and privacy of error responses and logs."""

import logging

from dashscope.errors import APITimeoutError as DashScopeTimeoutError
from dashscope.errors import DashScopeError
import httpx
from openai import APIConnectionError, APITimeoutError
import pytest

from backend.app.database import Database
from backend.app.config import Settings
from backend.app.dependencies import get_case_service
from backend.app.exceptions import EmbeddingServiceError, ModelOutputError
from backend.app.main import app
from backend.app.service.cases import CaseRepository, CaseService


SECRET = "sk-private-key-敏感案情"
REQUEST = httpx.Request("POST", "https://model.example.test/chat")


@pytest.fixture
async def client(http_client_factory):
    test_client = await http_client_factory()
    yield test_client
    app.dependency_overrides.clear()


class FailingCaseService:
    def __init__(self, failure: Exception):
        self.failure = failure

    async def turn(self, _case: str, *args) -> dict:
        raise self.failure


async def test_case_not_found_is_the_only_case_404(client, tmp_path, blocking_io):
    repository = CaseRepository(Database(tmp_path / "cases.sqlite3"))
    await repository.database.initialize()
    app.dependency_overrides[get_case_service] = lambda: CaseService(repository, object(), workers=blocking_io)

    missing_turn = (await client.post("/api/case-turns", json={"case_id": "missing", "message": "补充信息"}))
    missing_detail = (await client.get("/api/cases/missing"))
    assert missing_turn.status_code == missing_detail.status_code == 404
    assert missing_turn.json() == missing_detail.json() == {"detail": "案件不存在"}


async def test_workflow_key_error_is_internal_and_redacted(client, tmp_path, caplog, blocking_io, analyzer_factory):
    settings = Settings(api_key="test-key", checkpoint_db_path=tmp_path / "cases.sqlite3")
    repository = CaseRepository(Database(settings.checkpoint_db_path))
    await repository.database.initialize()
    analyzer = await analyzer_factory(settings, object())

    async def run_turn(_case_id, _message, **kwargs):
        raise KeyError(SECRET)

    analyzer.run_turn = run_turn
    app.dependency_overrides[get_case_service] = lambda: CaseService(repository, analyzer, workers=blocking_io)
    with caplog.at_level(logging.ERROR, logger="backend.app.exceptions"):
        response = (await client.post("/api/case-turns", json={"message": "我的案件需要分析"}))
    assert response.status_code == 500
    assert response.json() == {"detail": "服务发生错误，请稍后重试"}
    assert "KeyError" in caplog.text and "route=/api/case-turns" in caplog.text
    assert "in run_turn" in caplog.text
    assert SECRET not in response.text and SECRET not in caplog.text


@pytest.mark.parametrize("failure", [
    APIConnectionError(message=SECRET, request=REQUEST),
    DashScopeError(message=SECRET),
    EmbeddingServiceError(SECRET),
    ModelOutputError(SECRET),
])
async def test_upstream_model_failure_is_502_and_redacted(client, caplog, failure):
    app.dependency_overrides[get_case_service] = lambda: FailingCaseService(failure)
    with caplog.at_level(logging.ERROR, logger="backend.app.exceptions"):
        response = (await client.post("/api/analyze", json={"case": "我被公司辞退，想知道能否获得经济补偿"}))
    assert response.status_code == 502
    assert response.json() == {"detail": "模型服务暂时不可用，请稍后重试"}
    assert type(failure).__name__ in caplog.text and "route=/api/analyze" in caplog.text
    assert SECRET not in response.text and SECRET not in caplog.text
    assert "我被公司辞退" not in caplog.text


@pytest.mark.parametrize("failure", [
    APITimeoutError(request=REQUEST),
    DashScopeTimeoutError(message=SECRET),
])
async def test_upstream_timeout_is_504(client, caplog, failure):
    app.dependency_overrides[get_case_service] = lambda: FailingCaseService(failure)
    with caplog.at_level(logging.ERROR, logger="backend.app.exceptions"):
        response = (await client.post("/api/analyze", json={"case": "我被公司辞退，想知道能否获得经济补偿"}))
    assert response.status_code == 504
    assert response.json() == {"detail": "模型服务响应超时，请稍后重试"}
    assert SECRET not in response.text and SECRET not in caplog.text


async def test_llm_error_propagates_through_langgraph_to_http_handler(client, tmp_path, analyzer_factory):
    settings = Settings(api_key="test-key", checkpoint_db_path=tmp_path / "cases.sqlite3")
    analyzer = await analyzer_factory(settings, object())

    class FailingModel:
        def with_structured_output(self, _schema, *, method):
            return self

        async def ainvoke(self, _prompt):
            raise APIConnectionError(message=SECRET, request=REQUEST)

    analyzer.model = FailingModel()
    app.dependency_overrides[get_case_service] = lambda: analyzer.case_service
    response = (await client.post("/api/analyze", json={"case": "我被公司辞退，想知道能否获得经济补偿"}))
    assert response.status_code == 502
    assert SECRET not in response.text


async def test_database_error_is_500(client, tmp_path, caplog, blocking_io):
    database = Database(tmp_path / "cases.sqlite3")
    await database.initialize()
    repository = CaseRepository(database)
    async with database.engine.begin() as connection:
        await connection.exec_driver_sql("DROP TABLE cases")
    app.dependency_overrides[get_case_service] = lambda: CaseService(repository, object(), workers=blocking_io)

    with caplog.at_level(logging.ERROR, logger="backend.app.exceptions"):
        response = (await client.get("/api/cases"))
    assert response.status_code == 500
    assert response.json() == {"detail": "数据库暂时不可用，请稍后重试"}
    assert "OperationalError" in caplog.text and "category=database" in caplog.text


async def test_invalid_request_is_422_without_echoing_input(client, caplog):
    app.dependency_overrides[get_case_service] = lambda: FailingCaseService(AssertionError("must not run"))
    with caplog.at_level(logging.WARNING, logger="backend.app.exceptions"):
        response = (await client.post("/api/analyze", json={"case": {"private": SECRET}}))
    assert response.status_code == 422
    assert response.json() == {"detail": "请求参数无效"}
    assert SECRET not in response.text
    assert SECRET not in caplog.text

    whitespace = (await client.post("/api/analyze", json={"case": " " * 10}))
    assert whitespace.status_code == 422
    assert whitespace.json() == {"detail": "案情不能为空"}

    app.dependency_overrides[get_case_service] = lambda: object()
    blank = (await client.post("/api/case-turns", json={"message": "  "}))
    assert blank.status_code == 422
    assert blank.json() == {"detail": "消息不能为空"}


async def test_embedding_provider_log_omits_raw_response(caplog):
    provider_logger = logging.getLogger("llama_index.embeddings.dashscope.base")
    with caplog.at_level(logging.ERROR, logger=provider_logger.name):
        provider_logger.error("Calling TextEmbedding failed, details: %s", SECRET)
    assert "DashScope embedding request failed" in caplog.text
    assert SECRET not in caplog.text
