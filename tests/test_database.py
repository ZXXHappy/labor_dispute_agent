"""Compatibility and transaction checks for the business SQLite database."""

import sqlite3

import pytest
from sqlalchemy.exc import IntegrityError

from backend.app.database import Database
from backend.app.exceptions import CaseNotFoundError
from backend.app.service.cases import CaseRepository


async def test_legacy_case_database_is_reused_without_changing_other_tables(tmp_path):
    path = tmp_path / "cases.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.executescript("""
            CREATE TABLE cases (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX ix_cases_updated_at ON cases(updated_at DESC);
            CREATE TABLE messages (id INTEGER PRIMARY KEY, case_id TEXT, content TEXT);
            INSERT INTO messages(case_id, content) VALUES ('legacy', '旧消息');
            CREATE TABLE checkpoints (thread_id TEXT, payload TEXT);
            INSERT INTO checkpoints(thread_id, payload) VALUES ('legacy', '旧会话');
            INSERT INTO cases VALUES ('legacy', '旧案件', '2024-01-01', '2024-01-02');
        """)
        original_schema = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'cases'"
        ).fetchone()[0]

    database = Database(path)
    await database.initialize()
    repository = CaseRepository(database)
    assert (await repository.get_summary("legacy")).title == "旧案件"
    assert (await repository.get_summary("missing")) is None
    assert [case.id for case in (await repository.list_cases())] == ["legacy"]

    (await repository.save_turn("new", "新案件\n补充事实", new_case=True))
    assert (await repository.get_summary("new")).title == "新案件 补充事实"
    (await repository.save_turn("legacy", "不会改标题", new_case=False))
    assert (await repository.get_summary("legacy")).title == "旧案件"
    assert {c.id for c in await repository.list_cases()} == {"legacy", "new"}

    (await database.engine.dispose())
    reopened = CaseRepository(Database(path))
    await reopened.database.initialize()
    assert {case.id for case in (await reopened.list_cases())} == {"legacy", "new"}
    with sqlite3.connect(path) as connection:
        assert connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'cases'"
        ).fetchone()[0] == original_schema
        assert connection.execute(
            "SELECT count(*) FROM messages WHERE content = '旧消息'"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT count(*) FROM checkpoints WHERE payload = '旧会话'"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT count(*) FROM sqlite_master WHERE type = 'index' AND name = 'ix_cases_updated_at'"
        ).fetchone()[0] == 1


async def test_repository_rolls_back_failed_write_and_closes_session(tmp_path):
    repository = CaseRepository(Database(tmp_path / "cases.sqlite3"))
    await repository.database.initialize()
    (await repository.save_turn("one", "第一案", new_case=True))

    with pytest.raises(IntegrityError):
        (await repository.save_turn("one", "重复案", new_case=True))
    with pytest.raises(CaseNotFoundError):
        (await repository.save_turn("missing", "不存在", new_case=False))

    (await repository.save_turn("two", "第二案", new_case=True))
    assert {case.id for case in (await repository.list_cases())} == {"one", "two"}
    assert (await repository.get_summary("one")).title == "第一案"


async def test_new_database_creates_only_current_tables(tmp_path, analyzer_factory):
    from backend.app.config import Settings

    path = tmp_path / "cases.sqlite3"
    database = Database(path)
    await database.initialize()
    analyzer = await analyzer_factory(Settings(api_key="test-key", checkpoint_db_path=path), object())
    assert (await analyzer.get_conversation("empty")) == {}
    with sqlite3.connect(path) as connection:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables == {"cases", "case_turns", "case_commits", "turn_events", "case_attachments", "checkpoints", "writes"}
    await analyzer.checkpointer.conn.close()
    (await database.engine.dispose())


async def test_backed_up_empty_message_table_cleanup_preserves_graph_and_restart(tmp_path, analyzer_factory, blocking_io):
    from backend.app.config import Settings
    from backend.app.service.cases import CaseService
    from tests.test_workflow import FakeKnowledge, ScriptedModel

    path = tmp_path / "cases.sqlite3"
    settings = Settings(api_key="test-key", checkpoint_db_path=path)
    database = Database(path)
    await database.initialize()
    analyzer = await analyzer_factory(settings, FakeKnowledge())
    analyzer.model = ScriptedModel()
    service = CaseService(CaseRepository(database), analyzer, workers=blocking_io)
    turn = (await service.turn("我被辞退了，能拿多少钱？"))
    case_id = turn["case_id"]
    (await service.turn("我在这家公司工作了三年", case_id))
    before = (await service.get_case(case_id))
    await analyzer.checkpointer.conn.close()
    (await database.engine.dispose())

    backup_path = tmp_path / "before-cleanup.sqlite3"
    with sqlite3.connect(path) as connection, sqlite3.connect(backup_path) as backup:
        connection.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, content TEXT)")
        core_tables = ("cases", "checkpoints", "writes")
        rows = {name: connection.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall() for name in core_tables}
        schemas = connection.execute("SELECT name,sql FROM sqlite_master WHERE tbl_name IN ('cases','checkpoints','writes') ORDER BY name").fetchall()
        connection.backup(backup)
        assert backup.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert connection.execute("SELECT count(*) FROM messages").fetchone()[0] == 0
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("DROP TABLE messages")  # Explicit maintenance, never service initialization.
        connection.commit()
        for name in core_tables:
            assert connection.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall() == rows[name]
        assert connection.execute("SELECT name,sql FROM sqlite_master WHERE tbl_name IN ('cases','checkpoints','writes') ORDER BY name").fetchall() == schemas
        assert backup.execute("SELECT name FROM sqlite_master WHERE name='messages'").fetchone()
        assert connection.execute("SELECT * FROM sqlite_sequence").fetchall() == []

    restarted_database = Database(path)
    await restarted_database.initialize()
    restarted = await analyzer_factory(settings, FakeKnowledge())
    restarted.model = ScriptedModel()
    resumed = CaseService(CaseRepository(restarted_database), restarted, workers=blocking_io)
    assert (await resumed.get_case(case_id)) == before
    assert [item.id for item in (await resumed.list_cases())] == [case_id]
    corrected = (await resumed.turn("工龄说错了，其实是两年半", case_id))
    assert corrected["facts"]["工作年限"] == "两年半"
    assert corrected["articles"][0]["id"] == "劳动合同法.txt::第四十条"
    assert (await resumed.get_case(case_id)).messages[1].result == before.messages[1].result
    with sqlite3.connect(path) as connection:
        assert not connection.execute("SELECT name FROM sqlite_master WHERE name='messages'").fetchone()
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    await restarted.checkpointer.conn.close()
    (await restarted_database.engine.dispose())
