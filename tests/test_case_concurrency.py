"""Case locks exercised with real LangGraph/SQLite and event-gated model calls."""

import asyncio
from contextlib import suppress
import json

import pytest

from backend.app.config import Settings
from backend.app.database import Database
from backend.app.exceptions import CaseNotFoundError, ModelOutputError
from backend.app.service.cases import CaseRepository, CaseService
from tests.test_workflow import FakeKnowledge, ScriptedModel


async def wait_for_users(service, case_id, count):
    async def registered():
        while case_id not in service._locks or service._locks[case_id].users < count:
            await asyncio.sleep(0)  # Yield until the durable reservation has completed.
    await asyncio.wait_for(registered(), 2)


class GatedModel(ScriptedModel):
    def __init__(self):
        super().__init__()
        self.hooks = {}
        self.inputs = []

    def with_structured_output(self, schema, *, method):
        delegate = super().with_structured_output(schema, method=method)
        owner = self

        class Runnable:
            async def ainvoke(self, prompt):
                if schema.__name__ == "TurnUnderstanding":
                    payload = json.loads(prompt.split("\n", 1)[1])
                    owner.inputs.append(payload)
                    hook = owner.hooks.get(payload["本轮消息"])
                    if hook:
                        await hook(payload)
                return await delegate.ainvoke(prompt)

        return Runnable()


@pytest.fixture
async def concurrent_cases(tmp_path, analyzer_factory, blocking_io):
    settings = Settings(api_key="test-key", checkpoint_db_path=tmp_path / "cases.sqlite3")
    database = Database(settings.checkpoint_db_path)
    await database.initialize()
    analyzer = await analyzer_factory(settings, FakeKnowledge())
    model = GatedModel()
    analyzer.model = model
    service = CaseService(CaseRepository(database), analyzer, blocking_io)
    tasks = []

    def start(message, case_id):
        started = asyncio.Event()

        async def turn():
            started.set()
            return await service.turn(message, case_id)

        task = asyncio.create_task(turn())
        tasks.append(task)
        return task, started

    try:
        yield service, model, start
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await database.engine.dispose()


async def test_different_cases_enter_model_and_finish_independently(concurrent_cases):
    service, model, start = concurrent_cases
    case_a = (await service.turn("我被辞退了，能拿多少钱？"))["case_id"]
    case_b = (await service.turn("我被辞退了，能拿多少钱？"))["case_id"]
    a_entered, b_entered = asyncio.Event(), asyncio.Event()
    release_a, release_b = asyncio.Event(), asyncio.Event()

    async def gate_a(payload):
        a_entered.set()
        await release_a.wait()

    async def gate_b(payload):
        b_entered.set()
        await release_b.wait()

    model.hooks.update({"我工作了三年": gate_a, "平均工资一万元": gate_b})
    first, _ = start("我工作了三年", case_a)
    await asyncio.wait_for(a_entered.wait(), 2)
    second, _ = start("平均工资一万元", case_b)
    await asyncio.wait_for(b_entered.wait(), 2)
    assert not first.done() and not second.done()
    assert set(service._locks) == {case_a, case_b}
    release_b.set()
    result_b = await asyncio.wait_for(second, 2)
    assert not first.done(), "B must finish while A is still waiting at its model"
    assert result_b["facts"] == {"解除情况": "被辞退", "解除前十二个月平均工资": "一万元"}
    assert set(service._locks) == {case_a}
    release_a.set()
    result_a = await asyncio.wait_for(first, 2)
    assert result_a["facts"] == {"解除情况": "被辞退", "工作年限": "三年"}
    assert service._locks == {}


async def test_same_case_waits_for_checkpoint_and_reads_updated_facts(concurrent_cases, monkeypatch):
    service, model, start = concurrent_cases
    case_id = (await service.turn("我被辞退了，能拿多少钱？"))["case_id"]
    first_entered, release_first, first_saved, second_entered = (asyncio.Event() for _ in range(4))
    original_run = service.analyzer.run_turn

    async def tracked_run(case_id, message, **kwargs):
        result = await original_run(case_id, message, **kwargs)
        if message == "我工作了三年":
            persisted = await service.analyzer.get_conversation(case_id)
            assert persisted["facts_by_key"]["工作年限"] == "三年"
            assert persisted["messages"][-1].type == "ai"
            first_saved.set()
        return result

    monkeypatch.setattr(service.analyzer, "run_turn", tracked_run)

    async def gate_first(payload):
        first_entered.set()
        await release_first.wait()

    async def inspect_second(payload):
        assert first_saved.is_set(), "The prior graph must finish saving before the next turn reads"
        assert payload["已有事实"]["工作年限"] == "三年"
        assert payload["最近历史"][-1]["role"] == "ai"
        second_entered.set()

    model.hooks.update({"我工作了三年": gate_first, "平均工资一万元": inspect_second})
    first, _ = start("我工作了三年", case_id)
    await asyncio.wait_for(first_entered.wait(), 2)
    second, second_started = start("平均工资一万元", case_id)
    await second_started.wait()
    await wait_for_users(service, case_id, 2)
    assert service._locks[case_id].users == 2
    assert not second_entered.is_set() and not second.done()
    release_first.set()
    first_result, second_result = await asyncio.wait_for(asyncio.gather(first, second), 3)
    assert first_result["facts"]["工作年限"] == "三年"
    assert "解除前十二个月平均工资" not in first_result["facts"]
    assert second_entered.is_set()
    assert second_result["facts"]["工作年限"] == "三年"
    assert second_result["facts"]["解除前十二个月平均工资"] == "一万元"
    detail = await service.get_case(case_id)
    assert len(detail.messages) == 6
    assert [m.content for m in detail.messages[2::2]] == ["我工作了三年", "平均工资一万元"]
    assert service._locks == {}


async def test_failed_turn_releases_case_to_already_waiting_next_turn(concurrent_cases):
    service, model, start = concurrent_cases
    case_id = (await service.turn("我被辞退了，能拿多少钱？"))["case_id"]
    entered, fail = asyncio.Event(), asyncio.Event()

    async def failing_model(payload):
        entered.set()
        await fail.wait()
        raise ModelOutputError("controlled model failure")

    model.hooks["我工作了三年"] = failing_model
    first, _ = start("我工作了三年", case_id)
    await asyncio.wait_for(entered.wait(), 2)
    second, second_started = start("工龄说错了，其实是两年半", case_id)
    await second_started.wait()
    await wait_for_users(service, case_id, 2)
    assert service._locks[case_id].users == 2 and not second.done()
    fail.set()
    with pytest.raises(ModelOutputError):
        await first
    result = await asyncio.wait_for(second, 2)
    assert result["facts"]["工作年限"] == "两年半"
    assert len((await service.get_case(case_id)).messages) == 5  # Failed user message is retained.
    assert service._locks == {}


async def test_cancelled_waiter_keeps_holder_and_surviving_waiter_on_same_lock(concurrent_cases):
    service, model, start = concurrent_cases
    case_id = (await service.turn("我被辞退了，能拿多少钱？"))["case_id"]
    entered, release = asyncio.Event(), asyncio.Event()

    async def gate(payload):
        entered.set()
        await release.wait()

    model.hooks["我工作了三年"] = gate
    holder, _ = start("我工作了三年", case_id)
    await asyncio.wait_for(entered.wait(), 2)
    cancelled, cancelled_started = start("取消的消息", case_id)
    await cancelled_started.wait()
    survivor, survivor_started = start("平均工资一万元", case_id)
    await survivor_started.wait()
    await wait_for_users(service, case_id, 3)
    entry = service._locks[case_id]
    assert entry.users == 3
    cancelled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await cancelled
    assert service._locks[case_id] is entry and entry.users == 2 and entry.lock.locked()
    assert not survivor.done()
    release.set()
    await asyncio.wait_for(asyncio.gather(holder, survivor), 3)
    assert "取消的消息" not in [m.content for m in (await service.get_case(case_id)).messages]
    assert service._locks == {}


async def test_cancelled_holder_allows_next_turn_and_reclaims_lock(concurrent_cases):
    service, model, start = concurrent_cases
    case_id = (await service.turn("我被辞退了，能拿多少钱？"))["case_id"]
    entered = asyncio.Event()

    async def gate(payload):
        entered.set()
        await asyncio.Event().wait()

    model.hooks["我工作了三年"] = gate
    holder, _ = start("我工作了三年", case_id)
    await asyncio.wait_for(entered.wait(), 2)
    next_turn, next_started = start("工龄说错了，其实是两年半", case_id)
    await next_started.wait()
    await wait_for_users(service, case_id, 2)
    holder.cancel()
    with pytest.raises(asyncio.CancelledError):
        await holder
    result = await asyncio.wait_for(next_turn, 2)
    assert result["facts"]["工作年限"] == "两年半"
    assert service._locks == {}


@pytest.mark.parametrize("fail_save", [False, True])
async def test_cancelled_commit_retains_case_lock_until_worker_finishes(concurrent_cases, monkeypatch, fail_save):
    service, _, start = concurrent_cases
    case_id = (await service.turn("我被辞退了，能拿多少钱？"))["case_id"]
    loop = asyncio.get_running_loop()
    entered, committed = asyncio.Event(), asyncio.Event()
    release = asyncio.Event()
    original = service.repository.save_turn
    writes = []

    async def gated_save(case_id, message, new_case):
        writes.append(message)
        if message == "第一轮":
            loop.call_soon_threadsafe(entered.set)
            await asyncio.wait_for(release.wait(), 5)
            if fail_save:
                raise RuntimeError("controlled commit failure")
        await original(case_id, message, new_case)
        if message == "第一轮":
            loop.call_soon_threadsafe(committed.set)

    monkeypatch.setattr(service.repository, "save_turn", gated_save)
    holder, _ = start("第一轮", case_id)
    try:
        await asyncio.wait_for(entered.wait(), 2)
        holder.cancel()
        second, second_started = start("我工作了三年", case_id)
        await second_started.wait()
        await wait_for_users(service, case_id, 2)
        entry = service._locks[case_id]
        assert entry.users == 2 and entry.lock.locked()
        holder.cancel()  # Repeated cancellation must not abandon an in-flight commit.
        cancelled_again = asyncio.Event()
        loop.call_soon(cancelled_again.set)
        await cancelled_again.wait()
        assert not holder.done() and not second.done()
        assert writes == ["第一轮"]
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(holder, 2)
        result = await asyncio.wait_for(second, 2)
        assert committed.is_set() is (not fail_save)
        assert result["facts"]["工作年限"] == "三年"
        assert service._locks == {}
    finally:
        release.set()
        holder.cancel()
        with suppress(asyncio.CancelledError):
            await holder


async def test_missing_cases_release_and_reclaim_registry_entries(concurrent_cases):
    service, _, _ = concurrent_cases
    for number in range(10):
        with pytest.raises(CaseNotFoundError):
            await service.turn("不存在的案件", f"missing-{number}")
        assert service._locks == {}
