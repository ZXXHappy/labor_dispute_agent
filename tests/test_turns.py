"""Durable idempotent turns and publication of validated checkpoint results."""

import asyncio
from contextlib import suppress
import sqlite3

import pytest
from sqlalchemy import event, func, select

from backend.app.config import Settings
from backend.app.database import Database
from backend.app.dependencies import get_case_service
from backend.app.exceptions import ModelOutputError, RequestConflictError
from backend.app.main import app
from backend.app.model.case import CaseCommitRecord, CaseRecord, TurnRecord
from backend.app.service.cases import CaseRepository, CaseService
from tests.test_case_concurrency import GatedModel
from tests.test_workflow import FakeKnowledge


@pytest.fixture
async def turns(tmp_path, analyzer_factory, blocking_io, http_client_factory):
    settings = Settings(api_key="test", checkpoint_db_path=tmp_path / "cases.sqlite3")
    database = Database(settings.checkpoint_db_path)
    await database.initialize()
    knowledge = FakeKnowledge()
    analyzer = await analyzer_factory(settings, knowledge)
    analyzer.model = GatedModel()
    service = CaseService(CaseRepository(database), analyzer, blocking_io)
    calls = []
    original = analyzer.run_turn

    async def counted(*args, **kwargs):
        calls.append(args)
        return await original(*args, **kwargs)

    analyzer.run_turn = counted
    app.dependency_overrides[get_case_service] = lambda: service
    client = await http_client_factory()
    try:
        yield settings, service, client, calls, knowledge
    finally:
        app.dependency_overrides.clear()
        await database.engine.dispose()


@pytest.mark.parametrize("new_case", [False, True])
async def test_concurrent_duplicate_and_success_replay_execute_graph_once(turns, new_case):
    _, service, client, calls, _ = turns
    case_id = None if new_case else (await service.turn("我被辞退了，能拿多少钱？"))["case_id"]
    before_count = 0 if new_case else 2
    calls.clear()
    entered, release = asyncio.Event(), asyncio.Event()

    async def gate(payload):
        entered.set()
        await release.wait()

    service.analyzer.model.hooks["我工作了三年"] = gate
    body = {"case_id": case_id, "request_id": "same-request", "message": "我工作了三年"}
    first = asyncio.create_task(client.post("/api/case-turns", json=body))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        repeats = await asyncio.gather(*(client.post("/api/case-turns", json=body) for _ in range(5)))
        assert all(response.status_code == 202 for response in repeats)
        turn_ids = {response.json()["turn_id"] for response in repeats}
        assert len(turn_ids) == 1 and len(calls) == 1
        turn_id = turn_ids.pop()
        status = (await client.get(f"/api/turns/{turn_id}")).json()
        assert status["status"] == "running" and status["last_stage"] == "understand"
        assert status["response"] is None and status["checkpoint_id"] is None
        assert len((await client.get("/api/cases")).json()) == 1
        conflict = await client.post("/api/case-turns", json=body | {"message": "不同的内容"})
        assert conflict.status_code == 409
        conflict_case = await client.post("/api/case-turns", json=body | {"case_id": "another"})
        assert conflict_case.status_code == 409
        assert len(calls) == 1
        release.set()
        succeeded = await asyncio.wait_for(first, 3)
        assert succeeded.status_code == 200, succeeded.text
        result = succeeded.json()
        replay = await client.post("/api/case-turns", json=body)
        assert replay.status_code == 200 and replay.json() == result
        completed = (await client.get(f"/api/turns/{turn_id}")).json()
        assert completed["status"] == "succeeded" and completed["last_stage"] == "committed"
        assert completed["checkpoint_id"] and completed["facts_version"] == turn_id
        assert completed["response"] == result and len(calls) == 1
        raw = await service.analyzer.get_conversation(result["case_id"])
        detail = (await client.get("/api/cases/" + result["case_id"])).json()
        assert len(raw["messages"]) == len(detail["messages"]) == before_count + 2
        async with service.repository.database.session() as session:
            assert (await session.scalar(select(func.count()).select_from(TurnRecord).where(TurnRecord.request_id == "same-request"))) == 1
            assert (await session.scalar(select(func.count()).select_from(CaseRecord))) == 1
    finally:
        release.set()
        first.cancel()
        with suppress(asyncio.CancelledError):
            await first


async def test_generation_failure_keeps_committed_facts_analysis_and_checkpoint(turns):
    _, service, client, calls, _ = turns
    first = await service.turn("我被辞退了，工作三年，能拿多少钱？", request_id="good")
    case_id = first["case_id"]
    old = (await client.get(f"/api/cases/{case_id}")).json()
    old_checkpoint = (await service.get_turn(first["turn_id"]))["checkpoint_id"]
    entered, release = asyncio.Event(), asyncio.Event()
    model = service.analyzer.model
    original = model.with_structured_output

    def failing_output(schema, *, method):
        delegate = original(schema, method=method)

        class Runnable:
            async def ainvoke(self, prompt):
                if schema.__name__ == "LegalAnalysisDraft":
                    entered.set()
                    await release.wait()
                    raise ModelOutputError("injected generation failure after facts were updated")
                return await delegate.ainvoke(prompt)
        return Runnable()

    model.with_structured_output = failing_output
    body = {"case_id": case_id, "request_id": "failed-generation", "message": "工龄说错了，其实是两年半"}
    task = asyncio.create_task(client.post("/api/case-turns", json=body))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        async def updated_draft():
            # Saver writes may still be finishing after the next model starts.
            # Observe the real persisted update before testing publication isolation.
            while True:
                snapshot = await service.analyzer.get_conversation(case_id)
                if snapshot.get("facts_by_key", {}).get("工作年限") == "两年半":
                    return snapshot
        draft = await asyncio.wait_for(updated_draft(), 2)
        assert draft["facts_by_key"]["工作年限"] == "两年半"
        during = (await client.get(f"/api/cases/{case_id}")).json()
        assert during["facts"] == old["facts"] and during["result"] == old["result"]
        assert during["facts"]["工作年限"] == "三年"
        assert len(during["messages"]) == 3
        release.set()
        failure = await asyncio.wait_for(task, 3)
        assert failure.status_code == 502
        turn_id = failure.headers["X-Turn-ID"]
        status = (await client.get(f"/api/turns/{turn_id}")).json()
        assert status["status"] == "failed" and status["last_stage"] == "synthesize"
        assert status["checkpoint_id"] is None and status["response"] is None
        after = (await client.get(f"/api/cases/{case_id}")).json()
        assert after["facts"] == old["facts"] and after["result"] == old["result"]
        count = len(calls)
        retry = await client.post("/api/case-turns", json=body)
        assert retry.status_code == 200 and retry.json()["status"] == "failed" and len(calls) == count
        async with service.repository.database.session() as session:
            assert (await session.get(CaseCommitRecord, case_id)).checkpoint_id == old_checkpoint
        model.with_structured_output = original
        recovered = await client.post("/api/case-turns", json=body | {"request_id": "new-attempt"})
        assert recovered.status_code == 200 and recovered.json()["facts"]["工作年限"] == "两年半"
        assert len(calls) == 3  # Initial success, one failed graph, one explicit new attempt.
        assert len((await service.analyzer.get_conversation(case_id))["messages"]) == 5
    finally:
        release.set()
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def test_response_validation_failure_does_not_publish_draft_assistant(turns):
    _, service, client, calls, knowledge = turns
    first = await service.turn("我被辞退了，工作三年，能拿多少钱？")
    case_id = first["case_id"]
    article = knowledge.get_article

    def invalid_article(*args):
        return article(*args) | {"pages": ["not-a-page"]}

    knowledge.get_article = invalid_article
    failed = await client.post("/api/case-turns", json={
        "case_id": case_id, "request_id": "invalid-response", "message": "工龄说错了，其实是两年半",
    })
    assert failed.status_code == 500
    status = (await client.get("/api/turns/" + failed.headers["X-Turn-ID"])).json()
    assert status["status"] == "failed" and status["last_stage"] == "validate_response"
    raw = await service.analyzer.get_conversation(case_id)
    assert len(raw["messages"]) == 4 and raw["facts_by_key"]["工作年限"] == "两年半"
    visible = await client.get(f"/api/cases/{case_id}")
    assert visible.status_code == 200
    assert visible.json()["facts"]["工作年限"] == "三年"
    assert len(visible.json()["messages"]) == 3  # Invalid AI remains a draft, never visible.
    knowledge.get_article = article
    success = await service.turn("工龄说错了，其实是两年半", case_id, "after-invalid")
    assert success["facts"]["工作年限"] == "两年半" and len(calls) == 3
    assert len((await service.get_case(case_id)).messages) == 5


async def test_request_reservation_is_atomic_across_repository_connections(turns):
    _, service, _, calls, _ = turns
    other = CaseRepository(service.repository.database)
    results = await asyncio.gather(*(
        repo.reserve_turn("race", "同一请求", None)
        for repo in (service.repository, other, service.repository, other)
    ))
    assert sum(created for _, created in results) == 1
    assert len({record["turn_id"] for record, _ in results}) == 1
    assert len({record["case_id"] for record, _ in results}) == 1
    assert await service.list_cases() == [] and calls == []  # Dedup precedes case creation.
    with pytest.raises(RequestConflictError):
        await other.reserve_turn("race", "另一个请求", None)


async def test_turn_result_and_dedup_survive_restart(turns, analyzer_factory):
    settings, service, client, calls, _ = turns
    body = {"message": "我被辞退了，工作三年，能拿多少钱？", "request_id": "restart-id"}
    first = (await client.post("/api/case-turns", json=body)).json()
    analyzer = await analyzer_factory(settings, FakeKnowledge())

    async def forbidden(*args, **kwargs):
        pytest.fail("A successful request replay must not execute the graph after restart")

    analyzer.run_turn = forbidden
    restored = CaseService(service.repository, analyzer, service.workers)
    await restored.repository.recover_incomplete_turns()
    app.dependency_overrides[get_case_service] = lambda: restored
    assert (await client.post("/api/case-turns", json=body)).json() == first
    status = (await client.get("/api/turns/" + first["turn_id"])).json()
    assert status["response"] == first and status["status"] == "succeeded"
    detail = (await client.get("/api/cases/" + first["case_id"])).json()
    assert detail["facts"] == first["facts"] and detail["result"] == first["result"]
    assert len(detail["messages"]) == 2 and len(calls) == 1


async def test_pending_turn_cancel_and_startup_recovery_are_durable(turns):
    _, service, client, _, _ = turns
    case_id = (await service.turn("我被辞退了，能拿多少钱？"))["case_id"]
    entered, release = asyncio.Event(), asyncio.Event()

    async def gate(payload):
        entered.set()
        await release.wait()

    service.analyzer.model.hooks["我工作了三年"] = gate
    holder = asyncio.create_task(service.turn("我工作了三年", case_id, "holder"))
    queued = None
    try:
        await asyncio.wait_for(entered.wait(), 2)
        body = {"case_id": case_id, "message": "平均工资一万元", "request_id": "queued"}
        reserved = asyncio.Event()
        original = service.repository.reserve_turn

        async def tracked(*args):
            result = await original(*args)
            if args[0] == "queued":
                loop.call_soon_threadsafe(reserved.set)
            return result

        loop = asyncio.get_running_loop()
        service.repository.reserve_turn = tracked
        queued = asyncio.create_task(client.post("/api/case-turns", json=body))
        await asyncio.wait_for(reserved.wait(), 2)
        duplicate = await client.post("/api/case-turns", json=body)
        status = duplicate.json()
        assert duplicate.status_code == 202 and status["status"] == "pending"
        assert status["last_stage"] == "waiting_for_case"
        queued.cancel()
        with pytest.raises(asyncio.CancelledError):
            await queued
        cancelled = await service.get_turn(status["turn_id"])
        assert cancelled["status"] == "failed" and cancelled["error_code"] == "cancelled"
        release.set()
        await holder
        pending, _ = await original("abandoned", "未执行", None)
        running, _ = await original("interrupted", "中断", None)
        await service.repository.progress(running["turn_id"], "retrieve")
        await service.repository.recover_incomplete_turns()
        for record in (pending, running):
            restored = await service.get_turn(record["turn_id"])
            assert restored["status"] == "failed" and restored["error_code"] == "interrupted"
        assert (await service.get_turn(running["turn_id"]))["last_stage"] == "retrieve"
    finally:
        release.set()
        for task in (holder, queued):
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task


async def test_turn_endpoint_missing_and_legacy_request_without_id(turns):
    _, _, client, calls, _ = turns
    missing = await client.get("/api/turns/missing")
    assert missing.status_code == 404 and missing.json() == {"detail": "轮次不存在"}
    for invalid in ("", "   "):
        response = await client.post("/api/case-turns", json={"message": "我的案件", "request_id": invalid})
        assert response.status_code == 422
    response = await client.post("/api/case-turns", json={"message": "我被辞退了，能拿多少钱？"})
    assert response.status_code == 200 and response.json()["request_id"] and response.json()["turn_id"]
    assert len(calls) == 1


async def test_incremental_tables_preserve_legacy_checkpoints_and_adopt_completed_result(
    tmp_path, analyzer_factory, blocking_io,
):
    from tests.test_workflow import ScriptedModel

    path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.executescript("""
            CREATE TABLE cases (id TEXT PRIMARY KEY, title TEXT NOT NULL,
                                created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
            INSERT INTO cases VALUES ('legacy', 'legacy', '2024-01-01', '2024-01-01');
        """)
    settings = Settings(api_key="test", checkpoint_db_path=path)
    analyzer = await analyzer_factory(settings, FakeKnowledge())
    analyzer.model = ScriptedModel()
    await analyzer.run_turn("legacy", "我被辞退了，工作三年，能拿多少钱？")
    # Simulate a pre-migration partial checkpoint: facts changed, old analysis remains.
    analyzer.model.fail_schema = "LegalAnalysisDraft"
    with pytest.raises(ModelOutputError):
        await analyzer.run_turn("legacy", "工龄说错了，其实是两年半")
    assert (await analyzer.get_conversation("legacy"))["facts_by_key"]["工作年限"] == "两年半"
    with sqlite3.connect(path) as connection:
        tables = ("cases", "checkpoints", "writes")
        before = {table: connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall() for table in tables}
        schemas = connection.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()
    database = Database(path)
    await database.initialize()
    try:
        with sqlite3.connect(path) as connection:
            for table in tables:
                assert connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall() == before[table]
            current = dict(connection.execute("SELECT name,sql FROM sqlite_master WHERE type='table'"))
            assert set(current) == {*tables, "case_turns", "case_commits", "turn_events", "case_attachments"}
            assert all(current[name] == sql for name, sql in schemas)
        service = CaseService(CaseRepository(database), analyzer, blocking_io)
        visible = await service.get_case("legacy")
        assert visible.facts["工作年限"] == "三年"
        assert "两年半" not in visible.result["analysis"]
        with pytest.raises(ModelOutputError):
            await service.turn("工龄说错了，其实是两年半", "legacy", "adopt-legacy")
        after = await service.get_case("legacy")
        assert after.facts == visible.facts and after.result == visible.result
    finally:
        await database.engine.dispose()


async def test_publication_transaction_failure_rolls_back_success_and_pointer(turns):
    _, service, client, _, _ = turns
    first = await service.turn("我被辞退了，工作三年，能拿多少钱？")
    old_checkpoint = (await service.get_turn(first["turn_id"]))["checkpoint_id"]
    factory = service.repository.database.session_factory.class_.sync_session_class

    def fail_commit(session):
        if any(isinstance(item, CaseCommitRecord) and item.turn_id != first["turn_id"] for item in session.dirty):
            raise RuntimeError("injected publication transaction failure")

    event.listen(factory, "before_commit", fail_commit)
    try:
        response = await client.post("/api/case-turns", json={
            "case_id": first["case_id"], "message": "工龄说错了，其实是两年半", "request_id": "commit-failure",
        })
        assert response.status_code == 500
        failed = await service.get_turn(response.headers["X-Turn-ID"])
        assert failed["status"] == "failed" and failed["last_stage"] == "commit_result"
        assert failed["response"] is None and failed["checkpoint_id"] is None
        visible = await service.get_case(first["case_id"])
        assert visible.facts == first["facts"] and visible.result == first["result"]
        async with service.repository.database.session() as session:
            assert (await session.get(CaseCommitRecord, first["case_id"])).checkpoint_id == old_checkpoint
    finally:
        event.remove(factory, "before_commit", fail_commit)


async def test_cancellation_during_reservation_leaves_no_orphan_pending_turn(turns):
    _, service, _, calls, _ = turns
    loop = asyncio.get_running_loop()
    reserved, release = asyncio.Event(), asyncio.Event()
    original = service.repository.reserve_turn
    record = []

    async def gated(*args):
        value = await original(*args)
        record.append(value[0])
        loop.call_soon_threadsafe(reserved.set)
        await asyncio.wait_for(release.wait(), 5)
        return value

    service.repository.reserve_turn = gated
    task = asyncio.create_task(service.turn("我被辞退了", request_id="cancel-reservation"))
    try:
        await asyncio.wait_for(reserved.wait(), 2)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        turn = await service.get_turn(record[0]["turn_id"])
        assert turn["status"] == "failed" and turn["error_code"] == "cancelled"
        assert calls == [] and await service.list_cases() == []
    finally:
        release.set()
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
