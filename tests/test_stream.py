"""Streaming observers never own/cancel the persisted turn execution."""

import asyncio
import json

import pytest
from tests.test_turns import turns as turns
from sqlalchemy import delete

from backend.app.exceptions import ModelOutputError
from backend.app.model.case import TurnEventRecord


def frames(text):
    result = []
    for frame in text.split("\n\n"):
        if not frame or frame.startswith(":"):
            continue
        fields = dict(line.split(": ", 1) for line in frame.splitlines())
        result.append({"event": fields["event"], "id": int(fields["id"]) if fields["id"].isdigit() else fields["id"], "data": json.loads(fields["data"])})
    return result


@pytest.fixture
async def streaming(turns):
    yield turns
    await turns[1].aclose()


async def test_progress_precedes_result_and_disconnected_observer_does_not_cancel(streaming):
    _, service, _, calls, _ = streaming
    entered, release = asyncio.Event(), asyncio.Event()

    async def gate(payload):
        entered.set()
        await release.wait()

    service.analyzer.model.hooks["我工作三年"] = gate
    try:
        turn = await service.start_turn("我工作三年", request_id="stream-once")
        await asyncio.wait_for(entered.wait(), 2)
        observer = service.stream_events(turn["turn_id"])
        assert frames(await anext(observer))[0]["event"] == "start"
        assert frames(await anext(observer))[0]["event"] == "node_start"
        await observer.aclose()  # Socket reader disconnects; owner is a separate task.
        repeat = await service.start_turn("我工作三年", request_id="stream-once")
        assert repeat["turn_id"] == turn["turn_id"] and len(calls) == 1
        assert (await service.get_turn(turn["turn_id"]))["status"] == "running"
        release.set()
        await service.aclose()
        events = frames("".join([part async for part in service.stream_events(turn["turn_id"])]))
        starts = [event["data"]["node"] for event in events if event["event"] == "node_start"]
        ends = [event["data"]["node"] for event in events if event["event"] == "node_end"]
        assert starts == ends == ["understand", "prepare_execution", "retrieve", "retrieve_query", "merge_retrieval", "analyze", "analyze_issue", "analyze", "synthesize", "record"]
        assert next(event["data"]["label"] for event in events if event["data"].get("node") == "retrieve") == "检索与重排"
        assert events[-2]["event"] == "result" and events[-1]["event"] == "done"
        stored = await service.get_turn(turn["turn_id"])
        assert events[-2]["data"] == stored["response"] and stored["status"] == "succeeded"
        assert len(calls) == 1 and len((await service.get_case(turn["case_id"])).messages) == 2
    finally:
        release.set()


async def test_disconnect_before_turn_id_keeps_admission_and_request_dedup(streaming):
    _, service, _, calls, _ = streaming
    loop = asyncio.get_running_loop()
    reserved, release = asyncio.Event(), asyncio.Event()
    original = service.repository.reserve_turn

    async def slow_admission(*args):
        record = await original(*args)
        loop.call_soon_threadsafe(reserved.set)
        await asyncio.wait_for(release.wait(), 5)
        return record

    service.repository.reserve_turn = slow_admission
    initial = asyncio.create_task(service.start_turn("我工作三年", request_id="lost-handshake"))
    try:
        await asyncio.wait_for(reserved.wait(), 2)
        initial.cancel()
        with pytest.raises(asyncio.CancelledError):
            await initial
        release.set()
        attached = await service.start_turn("我工作三年", request_id="lost-handshake")
        await service.aclose()
        stored = await service.get_turn(attached["turn_id"])
        assert stored["status"] == "succeeded" and len(calls) == 1
        assert len(await service.list_cases()) == 1
        assert len((await service.get_case(attached["case_id"])).messages) == 2
    finally:
        release.set()


@pytest.mark.parametrize("fail", [False, True])
async def test_http_stream_replays_success_or_safe_error_and_conflict(streaming, fail):
    _, service, client, calls, _ = streaming
    body = {"message": "我工作三年", "request_id": "http-replay"}
    if fail:
        service.analyzer.model.fail_schema = "LegalAnalysisDraft"
        with pytest.raises(ModelOutputError):
            await service.turn(body["message"], request_id=body["request_id"])
    else:
        await service.turn(body["message"], request_id=body["request_id"])
    response = await client.post("/api/case-turns/stream", json=body)
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["x-accel-buffering"] == "no"
    events = frames(response.text)
    assert events[0]["event"] == "start" and events[-1]["event"] == "done"
    assert events[-2]["event"] == ("error" if fail else "result")
    assert events[-1]["data"]["status"] == ("failed" if fail else "succeeded")
    assert all(event["data"]["turn_id"] == response.headers["x-turn-id"] for event in events)
    assert len(calls) == 1
    conflict = await client.post("/api/case-turns/stream", json=body | {"message": "不同内容"})
    assert conflict.status_code == 409 and len(calls) == 1


async def test_result_event_is_not_readable_until_publication_transaction_commits(streaming):
    _, service, _, _, _ = streaming
    loop = asyncio.get_running_loop()
    saving, release = asyncio.Event(), asyncio.Event()
    original = service.repository.commit_turn

    async def gated(*args):
        loop.call_soon_threadsafe(saving.set)
        await asyncio.wait_for(release.wait(), 5)
        await original(*args)

    service.repository.commit_turn = gated
    try:
        turn = await service.start_turn("我工作三年", request_id="publish-first")
        await asyncio.wait_for(saving.wait(), 3)
        before = await service.repository.events(turn["turn_id"], 0)
        assert "node_end" in [item["event"] for item in before]
        assert not {"result", "done"} & {item["event"] for item in before}
        assert (await service.get_turn(turn["turn_id"]))["response"] is None
        release.set()
        await service.aclose()
        after = await service.repository.events(turn["turn_id"], 0)
        assert after[-2]["event"] == "result" and after[-1]["event"] == "done"
        assert (await service.get_turn(turn["turn_id"]))["response"] == after[-2]["data"]
    finally:
        release.set()


@pytest.mark.parametrize("owner", ["rest", "stream"])
async def test_rest_and_stream_share_execution_entry_and_request_id(streaming, owner):
    _, service, _, calls, _ = streaming
    entered, release = asyncio.Event(), asyncio.Event()

    async def gate(payload):
        entered.set()
        await release.wait()

    service.analyzer.model.hooks["我工作三年"] = gate
    rest = None
    try:
        if owner == "rest":
            rest = asyncio.create_task(service.turn("我工作三年", request_id="shared"))
            await asyncio.wait_for(entered.wait(), 2)
            turn = await service.start_turn("我工作三年", request_id="shared")
        else:
            turn = await service.start_turn("我工作三年", request_id="shared")
            await asyncio.wait_for(entered.wait(), 2)
            assert (await service.turn("我工作三年", request_id="shared"))["turn_id"] == turn["turn_id"]
        assert len(calls) == 1
        release.set()
        if rest:
            await rest
        await service.aclose()
        assert (await service.get_turn(turn["turn_id"]))["status"] == "succeeded"
        assert len((await service.get_case(turn["case_id"])).messages) == 2
    finally:
        release.set()


async def test_lifespan_drain_waits_for_detached_turn(streaming):
    _, service, _, _, _ = streaming
    entered, release = asyncio.Event(), asyncio.Event()

    async def gate(payload):
        entered.set()
        await release.wait()

    service.analyzer.model.hooks["我工作三年"] = gate
    turn = await service.start_turn("我工作三年", request_id="shutdown")
    try:
        await asyncio.wait_for(entered.wait(), 2)
        close = asyncio.create_task(service.aclose())
        await asyncio.sleep(0)
        assert not close.done()
        with pytest.raises(RuntimeError):
            await service.start_turn("不能新建", request_id="closed")
        release.set()
        await asyncio.wait_for(close, 3)
        assert (await service.get_turn(turn["turn_id"]))["status"] == "succeeded"
        assert not service._tasks
    finally:
        release.set()


@pytest.mark.parametrize("succeeded", [False, True])
async def test_old_turn_without_events_can_be_queried_after_upgrade(streaming, succeeded):
    _, service, client, calls, _ = streaming
    body = {"message": "我工作三年", "request_id": "before-sse-upgrade"}
    if succeeded:
        turn = await service.turn(body["message"], request_id=body["request_id"])
    else:
        turn, _ = await service.repository.reserve_turn(body["request_id"], body["message"], None)
    async with service.repository.database.session() as session:
        (await session.execute(delete(TurnEventRecord).where(TurnEventRecord.turn_id == turn["turn_id"])))
    await service.repository.recover_incomplete_turns()
    response = await client.post("/api/case-turns/stream", json=body)
    events = frames(response.text)
    assert [event["event"] for event in events] == ["start", "result" if succeeded else "error", "done"]
    assert events[-1]["data"]["status"] == ("succeeded" if succeeded else "failed")
    assert len(calls) == int(succeeded)
