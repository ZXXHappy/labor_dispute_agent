"""真实 MySQL 业务事务和 v4 运行接口；不调用付费 Embedding。"""


import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest
from sqlalchemy import text

from backend.app.config import Settings
from backend.app.database import Database
from backend.app.dependencies import get_analyzer
from backend.app.exceptions import RequestConflictError
from backend.app.main import app
from backend.app.model.case import Base, CaseCommitRecord
from backend.app.service.cases import CaseRepository, CaseService
from backend.app.service.knowledge import V4KnowledgeBase
from backend.app.service.regions import case_region
from backend.migrate_business import migrate
from tests.test_case_concurrency import GatedModel
from tests.test_workflow import FakeKnowledge
from tests.planning_support import issue_draft


@pytest.fixture
async def mysql_business():
    s = replace(
        Settings(),
        business_mysql_database="labor_business_test",
        business_mysql_user="labor_test",
        business_mysql_password=os.environ.get("BUSINESS_MYSQL_TEST_PASSWORD", ""),
    )
    assert (
        s.business_mysql_database.endswith("_test")
        and s.business_mysql_database != Settings().business_mysql_database
    )
    db = Database(s)
    await db.initialize()

    async def clear():
        async with db.engine.begin() as conn:
            for table in reversed(Base.metadata.sorted_tables):
                await conn.execute(table.delete())

    await clear()
    try:
        yield s, db
    finally:
        await clear()
        await db.engine.dispose()


@pytest.mark.mysql
async def test_native_business_clarification_checkpoint_restart_and_optional_followup(
    mysql_business, tmp_path, analyzer_factory, blocking_io,
):
    from tests.test_issue_planning import PlanningModel, required_question

    settings, database = mysql_business
    settings = replace(settings, checkpoint_db_path=tmp_path / "clarification.sqlite3")
    analyzer = await analyzer_factory(settings, FakeKnowledge())
    analyzer.model = PlanningModel()
    analyzer.model.outputs["需要确认解除理由"] = {"required_questions": [required_question()]}
    service = CaseService(CaseRepository(database), analyzer, blocking_io)
    first = await service.turn("需要确认解除理由", request_id="native-pause")
    assert first["status"] == "waiting_input"
    async with database.session() as session:
        commit = await session.get(CaseCommitRecord, first["case_id"])
        assert commit.checkpoint_id is None  # 追问不发布最终分析。
    await analyzer.checkpointer.conn.close()
    restored = await analyzer_factory(settings, FakeKnowledge())
    restored.model = PlanningModel()
    resumed = CaseService(CaseRepository(database), restored, blocking_io)
    await resumed.repository.recover_incomplete_turns()
    assert (await resumed.get_turn(first["turn_id"]))["status"] == "waiting_input"
    assert await resumed.turn("需要确认解除理由", request_id="native-pause") == first
    token = first["pending_clarification"]["clarification_id"]
    final = await resumed.turn("已经补充解除理由", first["case_id"], "native-answer", token)
    assert final["status"] == "succeeded"
    assert len((await resumed.get_case(first["case_id"])).messages) == 4
    followup = await resumed.turn("继续咨询程序", first["case_id"], "native-optional")
    assert followup["status"] == "succeeded"
    assert (await resumed.get_case(first["case_id"])).pending_clarification is None


@pytest.mark.mysql
async def test_native_tool_receipt_crash_restart_and_recovery_idempotence(mysql_business, tmp_path, analyzer_factory, blocking_io):
    from sqlalchemy import select
    from backend.app.model.case import TurnRecord
    from tests.test_agent_execution import ExecutionModel
    from tests.test_severance import RemoteStub

    settings, database = mysql_business
    settings = replace(settings, checkpoint_db_path=tmp_path / "tool-recovery.sqlite3")
    remote = RemoteStub()
    analyzer = await analyzer_factory(settings, FakeKnowledge(), remote)
    issues = [issue_draft("补偿", calculation_requirements=["calculate_severance_pay"])]
    analyzer.model = ExecutionModel(issues, calculate=True)
    service = CaseService(CaseRepository(database), analyzer, blocking_io)
    save = service.repository.save_tool_receipt
    async def save_then_crash(turn_id, key, status, result=None):
        await save(turn_id, key, status, result)
        if status == "finished":
            raise RuntimeError("simulate process loss after durable receipt")
    service.repository.save_tool_receipt = save_then_crash
    with pytest.raises(RuntimeError):
        await service.turn("按明确的N假设试算", request_id="native-tool-crash")
    async with database.session() as session:
        record = await session.scalar(select(TurnRecord).where(TurnRecord.request_id == "native-tool-crash"))
        turn_id = record.turn_id
    await analyzer.checkpointer.conn.close()
    restored = await analyzer_factory(settings, FakeKnowledge(), remote)
    restored.model = ExecutionModel(issues, calculate=True)
    recovered_service = CaseService(CaseRepository(database), restored, blocking_io)
    await recovered_service.repository.recover_incomplete_turns()
    recovered = await recovered_service.resume_turn(turn_id, "native-recovery-once")
    assert recovered["status"] == "succeeded" and len(remote.calls) == 1
    assert not restored.model.assessments or all(row["stage"] == "analysis" for row in restored.model.assessments)
    assert await recovered_service.resume_turn(turn_id, "native-recovery-once") == recovered
    events = [event async for event in recovered_service.stream_events(turn_id)]
    assert not any('_tool_receipt' in event or '_recovery' in event for event in events)
    assert any('event: result' in event for event in events)


@pytest.mark.mysql
async def test_native_business_idempotence_publication_concurrency_and_restart(
    mysql_business, tmp_path, analyzer_factory, blocking_io
):
    settings, db = mysql_business
    settings = replace(settings, checkpoint_db_path=tmp_path / "checkpoint.sqlite3")
    analyzer = await analyzer_factory(settings, FakeKnowledge())
    analyzer.model = GatedModel()
    repo = CaseRepository(db)
    service = CaseService(repo, analyzer, blocking_io)
    reservations = await asyncio.gather(
        *(repo.reserve_turn("race", "same", None) for _ in range(5))
    )
    assert sum(created for _, created in reservations) == 1
    with pytest.raises(RequestConflictError):
        await repo.reserve_turn("race", "different", None)
    # MySQL NO PAD 二进制排序规则保持 SQLite 的大小写和尾部空格区分语义。
    identifiers = await asyncio.gather(
        *(repo.reserve_turn(key, "same", None) for key in ("Case", "case", "case "))
    )
    assert all(created for _, created in identifiers)
    assert len({row["turn_id"] for row, _ in identifiers}) == 3
    await repo.recover_incomplete_turns()
    a = await service.turn("我被辞退了，工作三年，能拿多少钱？", request_id="first")
    b = await service.turn("我被辞退了", request_id="second")
    entered, release = asyncio.Event(), asyncio.Event()

    async def gate(payload):
        entered.set()
        await release.wait()

    analyzer.model.hooks["我工作了三年"] = gate
    one = asyncio.create_task(service.turn("我工作了三年", a["case_id"], "holder"))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        queued = asyncio.create_task(
            service.turn("工龄说错了，其实是两年半", a["case_id"], "queued")
        )
        other = await asyncio.wait_for(
            service.turn("平均工资一万元", b["case_id"], "cross-case"), 5
        )
        assert other["status"] == "succeeded" and not queued.done()
        release.set()
        await one
        corrected = await queued
        assert corrected["facts"]["工作年限"] == "两年半"
        assert (
            await service.turn("工龄说错了，其实是两年半", a["case_id"], "queued")
            == corrected
        )
        assert service._locks == {}
        async with db.session() as session:
            commit = await session.get(CaseCommitRecord, a["case_id"])
            assert commit.turn_id == corrected["turn_id"]
        events = await repo.events(corrected["turn_id"], 0)
        assert [e["event"] for e in events[-2:]] == ["result", "done"]
        await db.engine.dispose()
        reopened = Database(settings)
        await reopened.initialize()
        try:
            resumed = await analyzer_factory(settings, FakeKnowledge())
            restored = CaseService(CaseRepository(reopened), resumed, blocking_io)
            assert (await restored.get_case(a["case_id"])).facts == corrected["facts"]
        finally:
            await reopened.engine.dispose()
    finally:
        release.set()
        await service.aclose()


@pytest.mark.mysql
async def test_business_migration_repeat_is_full_content_identical(
    mysql_business, tmp_path
):
    settings, db = mysql_business
    source = Path("data/backups/phase3")
    original = sorted(source.glob("*.sqlite3"))[0]
    for part in (1, 2):
        await migrate(
            original,
            tmp_path / f"backup{part}.sqlite3",
            tmp_path / f"audit{part}.json",
            settings,
        )
    first = json.loads((tmp_path / "audit1.json").read_text("utf-8"))
    second = json.loads((tmp_path / "audit2.json").read_text("utf-8"))
    assert first["tables"] == second["tables"]
    async with db.engine.connect() as conn:
        assert len((await conn.execute(text("SHOW TABLES"))).all()) == 5


def test_region_is_from_work_facts_and_conflicts_never_guess():
    mapping = {"深圳市": "广东省", "广州市": "广东省", "杭州市": "浙江省"}
    assert case_region({}, mapping)["province"] is None
    assert (
        case_region({"公司注册地": "深圳市", "户籍": "浙江省"}, mapping)["province"]
        is None
    )
    assert case_region({"工作地点": "深圳"}, mapping) == {
        "province": "广东省",
        "city": "深圳市",
        "needs_clarification": False,
    }
    assert case_region({"工作地点": "广东省深圳市", "劳动合同履行地": "广州"}, mapping)[
        "needs_clarification"
    ]
    assert case_region({"工作城市": "上海"}, mapping)["province"] == "上海市"
    assert case_region({"工作地点": "无法确认"}, mapping)["province"] is None


async def test_conflicting_case_region_uses_existing_followup_without_local_law(tmp_path, analyzer_factory):
    from backend.app.model.workflow import TurnUnderstanding
    class RegionKnowledge(FakeKnowledge):
        city_provinces = {"深圳市": "广东省", "广州市": "广东省"}
        def search(self, query, limit, **scope):
            self.scope = scope
            return super().search(query, limit)
    kb = RegionKnowledge()
    analyzer = await analyzer_factory(Settings(api_key="test", checkpoint_db_path=tmp_path / "checkpoint.sqlite3"), kb)
    analyzer.model = GatedModel()
    async def understanding(*args, **kwargs):
        return TurnUnderstanding(issues=[issue_draft()], fact_updates={"工作地点": "深圳", "劳动合同履行地": "广州"},
                                 question="工资", search_query="拖欠工资")
    analyzer._understand_turn = understanding
    state = await analyzer.run_turn("conflicting", "工作及履行地点存在冲突")
    assert kb.scope == {"province": None, "city": None}
    assert any("实际工作地点" in item for item in state["result"]["missing_information"])
    assert any("实际工作地点" in item for item in state["result"]["suggestions"])


@pytest.mark.mysql
@pytest.mark.milvus
async def test_v4_source_api_and_exact_region_gate(blocking_io, http_client_factory):
    settings = replace(Settings(), milvus_collection="labor_law_v4_1024")
    kb = await blocking_io.run(V4KnowledgeBase, settings)
    try:
        async with httpx.AsyncClient() as http:
            await kb.aopen(blocking_io, http)
            try:
                await kb.check_ready()
                row = await kb.aget_article("劳动合同法", "47")
                assert row["id"] == row["provision_id"] and row[
                    "source_url"
                ].startswith("https://")
                app.dependency_overrides[get_analyzer] = lambda: SimpleNamespace(
                    knowledge=kb
                )
                client = await http_client_factory()
                assert (
                    await client.get("/api/law-provisions/" + row["provision_id"])
                ).json()["text"] == row["text"]
                local = await kb.aget_article(
                    "深圳市员工工资支付条例", "1", province="广东省", city="深圳市"
                )
                assert local and not await kb.aget_article(
                    "深圳市员工工资支付条例", "1"
                )
                assert not await kb.aget_article(
                    provision_id=local["provision_id"], province="广东省", city="广州市"
                )
                assert (await client.get("/api/documents/old.txt")).status_code == 410
                assert (
                    await client.get("/api/law-provisions/missing")
                ).status_code == 404
                partial = await kb.aget_article(
                    "最高人民法院关于审理劳动争议案件适用法律问题的解释（一）", "32"
                )
                assert partial and "劳动争议仲裁委员会" not in partial["text"]
            finally:
                app.dependency_overrides.clear()
                await kb.aclose()
    finally:
        await blocking_io.run(kb.close)


@pytest.mark.mysql
@pytest.mark.milvus
async def test_real_stdio_mcp_uses_async_v4_parent_store():
    env = {
        **os.environ,
        "MILVUS_COLLECTION": "labor_law_v4_1024",
        "NO_PROXY": "localhost,127.0.0.1,::1",
    }
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "backend.mcp_server"], env=env
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(
                "get_law_article", {"law_name": "劳动合同法", "article_number": "47"}
            )
            assert not result.isError
            data = json.loads(result.content[0].text)
            assert data["status"] == "ok" and data["article"]["provision_id"]


@pytest.mark.mysql
@pytest.mark.milvus
async def test_actual_connection_failures_are_explicit_no_v3_fallback(
    blocking_io, http_client_factory
):
    from pymilvus import AsyncMilvusClient
    from sqlalchemy.ext.asyncio import create_async_engine
    from backend.app.service.embedding_ingestion import EmbeddingCache
    from backend.evaluate_legal_v4 import EvaluationQueryCache
    from backend.app.service.legal_corpus import read_json

    settings = replace(
        Settings(), milvus_collection="labor_law_v4_1024", milvus_timeout=0.3
    )
    kb = await blocking_io.run(V4KnowledgeBase, settings)
    try:
        async with httpx.AsyncClient() as http:
            await kb.aopen(blocking_io, http)
            native_engine, native_milvus = kb.parent_engine, kb.async_client
            query = read_json(Path("evaluation/chunk_size/gold.json"))[0]["query"]
            cache = EmbeddingCache(
                Path("data/legal_v4/embedding_cache_v2"), settings.embedding_model, 1024
            )
            assert cache.get(query, "query") is not None
            kb.embeddings = EvaluationQueryCache(cache, kb.embeddings)
            try:
                app.dependency_overrides[get_analyzer] = lambda: SimpleNamespace(
                    knowledge=kb
                )
                client = await http_client_factory()
                row = await kb.aget_article("劳动合同法", "47")
                broken = create_async_engine(
                    native_engine.url.set(port=9),
                    connect_args={"connect_timeout": 1},
                    hide_parameters=True,
                )
                kb.parent_engine = broken
                try:
                    response = await client.get(
                        "/api/law-provisions/" + row["provision_id"]
                    )
                    assert (
                        response.status_code == 500
                        and "数据库" in response.json()["detail"]
                    )
                finally:
                    kb.parent_engine = native_engine
                    await broken.dispose()
                broken_milvus = AsyncMilvusClient(uri="http://127.0.0.1:9", timeout=0.3)
                kb.async_client = broken_milvus
                try:
                    from backend.app.exceptions import KnowledgeServiceError

                    with pytest.raises(KnowledgeServiceError):
                        await kb.asearch(query)
                finally:
                    kb.async_client = native_milvus
                    await broken_milvus.close()
                original_status = kb.build["status"]
                kb.build["status"] = "loaded"
                try:
                    with pytest.raises(KnowledgeServiceError):
                        await kb.check_ready()
                finally:
                    kb.build["status"] = original_status
            finally:
                app.dependency_overrides.clear()
                await kb.aclose()
    finally:
        await blocking_io.run(kb.close)
