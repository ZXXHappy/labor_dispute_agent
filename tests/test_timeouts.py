"""Real socket delays exercise SDK deadlines, publication isolation and RRF fallback."""

from dataclasses import replace
import time

import dashscope
from dashscope.errors import APITimeoutError
import pytest

from backend.app.config import Settings
from backend.app.database import Database
from backend.app.dependencies import get_analyzer, get_case_service
from backend.app.main import app
from backend.app.service.cases import CaseRepository, CaseService
from backend.app.service.knowledge import BailianEmbeddings
from backend.app.service.mcp_client import MCPServiceError, WorkerRightsMCPClient
from backend.app.model.calculation import CalculationInputs
from backend.app.service.rerank import Reranker
from tests.test_stream import frames
from tests.test_workflow import FakeKnowledge
from tests.timeout_support import slow_provider


@pytest.fixture
def provider():
    with slow_provider() as value:
        yield value


@pytest.fixture
async def timeout_case(tmp_path, provider, analyzer_factory, blocking_io, http_client_factory):
    state, url = provider
    settings = Settings(api_key="test", base_url=url + "/v1", chat_timeout=.12,
                        checkpoint_db_path=tmp_path / "cases.sqlite3")
    analyzer = await analyzer_factory(settings, FakeKnowledge())
    database = Database(settings.checkpoint_db_path)
    await database.initialize()
    service = CaseService(CaseRepository(database), analyzer, blocking_io)
    app.dependency_overrides[get_case_service] = lambda: service
    app.dependency_overrides[get_analyzer] = lambda: analyzer
    try:
        yield state, service, await http_client_factory()
    finally:
        await service.aclose()
        app.dependency_overrides.clear()
        await database.engine.dispose()


@pytest.mark.parametrize("stream", [False, True])
async def test_real_llm_timeout_keeps_commit_and_allows_next_turn(timeout_case, stream):
    state, service, client = timeout_case
    first = await service.turn("我被辞退了，工作三年，能拿多少钱？", request_id="initial")
    old = await service.get_case(first["case_id"])
    checkpoint = (await service.get_turn(first["turn_id"]))["checkpoint_id"]
    assert service.analyzer.model.root_async_client.timeout == .12
    assert service.analyzer.model.root_client.timeout == .12
    state.mode = "llm"
    count = sum(stage == "analyze" for stage, _ in state.calls)
    body = {"case_id": first["case_id"], "message": "工龄说错了，其实是两年半", "request_id": "timeout"}
    response = await client.post("/api/case-turns/stream" if stream else "/api/case-turns", json=body)
    turn_id = response.headers["X-Turn-ID"]
    failed = await service.get_turn(turn_id)
    assert failed["status"] == "failed" and failed["last_stage"] == "analyze_issue"
    assert failed["response"] is None and failed["checkpoint_id"] is None
    if stream:
        events = frames(response.text)
        assert events[-2]["event"] == "error" and events[-1]["event"] == "done"
        assert events[-2]["data"]["code"] == "execution_failed"
        assert not any(event["event"] == "result" for event in events)
    else:
        assert response.status_code == 504 and response.json()["detail"] == "模型服务响应超时，请稍后重试"
    # Existing OpenAI SDK retry policy stays unchanged (2 retries); one graph execution.
    assert sum(stage == "analyze" for stage, _ in state.calls) - count == 3
    draft = await service.analyzer.get_conversation(first["case_id"])
    assert draft["facts_by_key"]["工作年限"] == "两年半"
    after = await service.get_case(first["case_id"])
    assert after.facts == old.facts and after.result == old.result and len(after.messages) == 3
    assert (await service.get_turn(first["turn_id"]))["checkpoint_id"] == checkpoint
    state.mode = "normal"
    next_turn = await client.post("/api/case-turns", json=body | {"request_id": "continue"})
    assert next_turn.status_code == 200 and next_turn.json()["facts"]["工作年限"] == "两年半"
    assert len((await service.get_case(first["case_id"])).messages) == 5
    assert not service._locks


async def test_one_shot_llm_timeout_uses_existing_http_error(timeout_case):
    state, _, client = timeout_case
    state.mode = "llm"
    response = await client.post("/api/analyze", json={"case": "我被辞退了，工作三年，能拿多少钱？"})
    assert response.status_code == 504
    assert response.json() == {"detail": "模型服务响应超时，请稍后重试"}


@pytest.mark.parametrize("batch", [False, True])
async def test_embedding_deadline_stops_sync_worker_request(provider, monkeypatch, blocking_io, batch):
    state, url = provider
    monkeypatch.setattr(dashscope, "base_http_api_url", url + "/api/v1")
    embedding = BailianEmbeddings("text-embedding-v3", "test", timeout=.12)
    state.mode = "embedding"
    started = time.perf_counter()
    with pytest.raises(APITimeoutError):
        await blocking_io.run(embedding.embed_documents if batch else embedding.embed_query, ["甲", "乙"] if batch else "甲")
    assert time.perf_counter() - started < .8  # Provider is still waiting for 1 second.
    assert len(state.calls) == 1
    assert "request_timeout" not in state.calls[0][1].get("parameters", {})
    assert state.calls[0][1]["parameters"]["text_type"] == ("document" if batch else "query")
    state.mode = "normal"
    assert len(await blocking_io.run(embedding.embed_query, "恢复")) == 8


async def test_existing_sync_rerank_timeout_uses_http_transport(provider, blocking_io):
    state, url = provider
    state.mode = "rerank"
    ranker = Reranker(Settings(rerank_url=url + "/reranks", rerank_timeout=.12))
    assert await blocking_io.run(ranker.rank, "查询", ["甲", "乙"]) == (None, "timeout")


async def test_existing_mcp_timeout_uses_real_official_sdk_and_stdio():
    import sys
    from mcp import StdioServerParameters
    from mcp.client.stdio import PROCESS_TERMINATION_TIMEOUT
    client = WorkerRightsMCPClient(Settings(worker_rights_mcp_timeout=.12))
    client.parameters = StdioServerParameters(command=sys.executable, args=["-c", "import time; time.sleep(5)"])
    started = time.perf_counter()
    with pytest.raises(MCPServiceError) as error:
        await client.acalculate("calculate_unpaid_wages", CalculationInputs(unpaid_wages=1))
    # 官方 stdio 传输在超时后先给子进程关闭 stdin 的退出宽限，再终止进程。
    # 必须早于 sleep(5) 返回，不能把这段必要清理时间当作调用未取消。
    assert error.value.code == "timeout" and time.perf_counter() - started < .12 + PROCESS_TERMINATION_TIMEOUT + 1


@pytest.mark.parametrize("key,value", [("chat_timeout", 0), ("embedding_timeout", -1),
                                        ("chat_timeout", float("inf")), ("embedding_timeout", float("nan"))])
def test_timeout_settings_validation(key, value):
    with pytest.raises(ValueError, match="CHAT_TIMEOUT"):
        replace(Settings(api_key="test"), **{key: value}).validate()
