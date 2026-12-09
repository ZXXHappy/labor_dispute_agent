"""Case metadata, durable request ledger and publication of validated checkpoints."""

import asyncio
import hashlib
import json
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.types import Overwrite
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from ..database import Database
from ..exceptions import CaseNotFoundError, ClarificationConflictError, RequestConflictError, TurnNotFoundError
from ..model.case import CaseCommitRecord, CaseDetail, CaseMessage, CaseRecord, CaseSummary, TurnEventRecord, TurnRecord
from ..schema.case import CaseBlockedResponse, CaseClarificationResponse, CaseTurnResponse
from .workflow import Analyzer, guard_remote_explanation
from .blocking import BlockingIO
from .turn_events import NODE_LABELS, encode_event


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _case_message(item: dict | HumanMessage | AIMessage, index: int) -> CaseMessage:
    if isinstance(item, dict):
        result = guard_remote_explanation(item.get("result"))
        return CaseMessage(**{**item, "result": result, "content": result["analysis"] if result is not item.get("result") else item["content"]})
    details = item.additional_kwargs
    result = guard_remote_explanation(details.get("result"))
    return CaseMessage(
        id=int(item.id) if item.id and item.id.isdigit() else index,
        role="user" if isinstance(item, HumanMessage) else "assistant",
        content=result["analysis"] if result is not details.get("result") else str(item.content),
        created_at=details.get("created_at", ""),
        result=result,
        attachment_ids=details.get("attachment_ids", []),
    )


class CaseRepository:
    def __init__(self, database: Database):
        self.database = database

    @staticmethod
    def _summary(record: CaseRecord) -> CaseSummary:
        return CaseSummary(
            id=record.id,
            title=record.title,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )

    async def list_cases(self) -> list[CaseSummary]:
        async with self.database.session() as session:
            records = (await session.scalars(
                select(CaseRecord).order_by(CaseRecord.updated_at.desc(), CaseRecord.created_at.desc())
            )).all()
            return [self._summary(record) for record in records]

    async def get_summary(self, case_id: str) -> CaseSummary | None:
        async with self.database.session() as session:
            record = await session.get(CaseRecord, case_id)
            return self._summary(record) if record else None

    async def save_turn(self, case_id: str, first_message: str, new_case: bool) -> None:
        now = _timestamp()
        async with self.database.session() as session:
            if new_case:
                session.add(
                    CaseRecord(
                        id=case_id,
                        title=first_message.replace("\n", " ").strip()[:40],
                        created_at=now,
                        updated_at=now,
                    )
                )
            else:
                record = await session.get(CaseRecord, case_id)
                if record is None:
                    raise CaseNotFoundError
                record.updated_at = now

    @staticmethod
    def _turn(record: TurnRecord) -> dict:
        result = {key: getattr(record, key) for key in (
            "turn_id", "request_id", "case_id", "status", "last_stage", "checkpoint_id",
            "facts_version", "response", "error_code", "created_at", "updated_at",
        )}
        if record.status == "succeeded" and record.response and record.response.get("status") in {"waiting_input", "blocked"}:
            result["status"] = record.response["status"]
        return result

    @staticmethod
    def _event(session, record: TurnRecord, event: str, **payload):
        session.add(TurnEventRecord(turn_id=record.turn_id, event=event, data={
            "turn_id": record.turn_id, "request_id": record.request_id, "case_id": record.case_id, **payload,
        }))

    def _terminal_events(self, session, record):
        if record.status == "succeeded":
            self._event(session, record, {"waiting_input": "clarification", "blocked": "blocked"}.get(record.response.get("status"), "result"), **record.response)
        else:
            self._event(session, record, "error", code=record.error_code,
                        message="待回答问题已更新，请刷新案件后重新提交。" if record.error_code == "clarification_conflict" else "本轮分析未完成，已提交的历史结果仍可查看。",
                        last_stage=record.last_stage)
        self._event(session, record, "done", status=self._turn(record)["status"])

    async def reserve_turn(self, request_id: str, message: str, case_id: str | None, clarification_id: str | None = None, attachment_ids: list[str] | None = None) -> tuple[dict, bool]:
        payload = {"case_id": case_id, "message": message}
        if clarification_id is not None:
            payload["clarification_id"] = clarification_id
        if attachment_ids is not None:
            payload["attachment_ids"] = sorted(attachment_ids)
        fingerprint = hashlib.sha256(json.dumps(
            payload, ensure_ascii=False, sort_keys=True,
        ).encode("utf-8")).hexdigest()
        now = _timestamp()
        async with self.database.session() as session:
            # The unique constraint is the arbiter, including across connections.
            candidate_id = str(uuid4())
            await session.execute(self.database.insert_ignore(TurnRecord, dict(
                turn_id=candidate_id, request_id=request_id, request_hash=fingerprint,
                case_id=case_id if case_id is not None else str(uuid4()),
                status="pending", last_stage="waiting_for_case", created_at=now, updated_at=now,
            ), "request_id"))
            record = await session.scalar(select(TurnRecord).where(TurnRecord.request_id == request_id))
            created = record.turn_id == candidate_id
            if record.request_hash != fingerprint:
                raise RequestConflictError
            if created or await session.scalar(select(TurnEventRecord.id).where(TurnEventRecord.turn_id == record.turn_id).limit(1)) is None:
                self._event(session, record, "start", status=record.status)
                if record.status in {"succeeded", "failed"}:
                    self._terminal_events(session, record)
            return self._turn(record), created

    async def events(self, turn_id: str, after: int) -> list[dict]:
        async with self.database.session() as session:
            restart = await session.scalar(select(TurnEventRecord.id).where(
                TurnEventRecord.turn_id == turn_id, TurnEventRecord.event == "start",
                TurnEventRecord.data["recovery"].as_boolean() == True,
            ).order_by(TurnEventRecord.id.desc()).limit(1))
            after = max(after, restart - 1) if restart else after
            return [{"id": item.id, "event": item.event, "data": item.data} for item in (await session.scalars(
                select(TurnEventRecord).where(TurnEventRecord.turn_id == turn_id, TurnEventRecord.id > after)
                .order_by(TurnEventRecord.id).limit(100)))]

    async def get_turn(self, turn_id: str) -> dict | None:
        async with self.database.session() as session:
            record = await session.get(TurnRecord, turn_id)
            return self._turn(record) if record else None

    async def get_request(self, request_id: str) -> dict | None:
        async with self.database.session() as session:
            record = await session.scalar(select(TurnRecord).where(TurnRecord.request_id == request_id))
            return self._turn(record) if record else None

    async def tool_receipt(self, execution_key: str) -> dict | None:
        """凭据不代替图任务状态，只封闭工具完成到 Checkpoint 的恢复窗口。"""
        async with self.database.session() as session:
            row = await session.scalar(select(TurnEventRecord).where(
                TurnEventRecord.event == "_tool_receipt", TurnEventRecord.data["execution_key"].as_string() == execution_key,
            ).order_by(TurnEventRecord.id.desc()).limit(1))
            return row.data if row else None

    async def save_tool_receipt(self, turn_id: str, execution_key: str, status: str, result=None):
        async with self.database.session() as session:
            record = await session.get(TurnRecord, turn_id)
            self._event(session, record, "_tool_receipt", execution_key=execution_key, status=status, result=result)

    async def reopen_turn(self, turn_id: str, request_id: str) -> bool:
        async with self.database.session() as session:
            previous = await session.scalar(select(TurnEventRecord.id).where(
                TurnEventRecord.turn_id == turn_id, TurnEventRecord.event == "_recovery",
                TurnEventRecord.data["request_id"].as_string() == request_id,
            ).limit(1))
            if previous:
                return False
            record = await session.get(TurnRecord, turn_id)
            if not (record.status == "failed" or record.response and record.response.get("status") == "blocked"):
                return False
            self._event(session, record, "_recovery", request_id=request_id)
            record.status, record.error_code, record.response = "running", None, None
            record.updated_at = _timestamp()
            self._event(session, record, "start", status="running", recovery=True)
            return True

    async def progress(self, turn_id: str, stage: str) -> None:
        async with self.database.session() as session:
            record = await session.get(TurnRecord, turn_id)
            if record.status in {"pending", "running"}:
                record.status, record.last_stage, record.updated_at = "running", stage, _timestamp()
                if stage in NODE_LABELS:
                    self._event(session, record, "node_start", node=stage, label=NODE_LABELS[stage])

    async def node_end(self, turn_id: str, node: str) -> None:
        async with self.database.session() as session:
            record = await session.get(TurnRecord, turn_id)
            self._event(session, record, "node_end", node=node, label=NODE_LABELS[node])

    async def fail_turn(self, turn_id: str, code: str) -> None:
        async with self.database.session() as session:
            record = await session.get(TurnRecord, turn_id)
            if record and record.status in {"pending", "running"}:
                record.status, record.error_code, record.updated_at = "failed", code, _timestamp()
                self._terminal_events(session, record)

    async def recover_incomplete_turns(self) -> None:
        # Single-process startup only: never replay an interrupted graph automatically.
        async with self.database.session() as session:
            for record in (await session.scalars(select(TurnRecord).where(TurnRecord.status.in_(["pending", "running"])))):
                if await session.scalar(select(TurnEventRecord.id).where(TurnEventRecord.turn_id == record.turn_id).limit(1)) is None:
                    self._event(session, record, "start", status=record.status)
                record.status, record.error_code, record.updated_at = "failed", "interrupted", _timestamp()
                self._terminal_events(session, record)

    async def view(self, case_id: str) -> tuple[CaseSummary | None, dict | None, set[str]]:
        async with self.database.session() as session:
            case = await session.get(CaseRecord, case_id)
            commit = await session.get(CaseCommitRecord, case_id)
            published = {"checkpoint_id": commit.checkpoint_id} if commit else None
            accepted = (await session.execute(select(TurnRecord.checkpoint_id, TurnRecord.last_stage).where(
                TurnRecord.case_id == case_id, TurnRecord.status == "succeeded",
            ).order_by(TurnRecord.updated_at.desc(), TurnRecord.turn_id.desc()).limit(1))).first()
            if published is not None and accepted and accepted.last_stage in {"await_input", "blocked"}:
                published["accepted_checkpoint_id"] = accepted.checkpoint_id
            approved = set(await session.scalars(select(TurnRecord.turn_id).where(
                TurnRecord.case_id == case_id, TurnRecord.status == "succeeded")))
            return self._summary(case) if case else None, published, approved

    async def ensure_commit(self, case_id: str, checkpoint_id: str | None) -> None:
        async with self.database.session() as session:
            await session.execute(self.database.insert_ignore(CaseCommitRecord, dict(
                case_id=case_id, checkpoint_id=checkpoint_id, facts_version=checkpoint_id,
            ), "case_id"))

    async def commit_turn(self, turn_id: str, checkpoint_id: str, response: dict) -> None:
        async with self.database.session() as session:
            record = await session.get(TurnRecord, turn_id)
            if record.status != "running":
                raise RuntimeError("Turn is not running")
            waiting = response["status"] in {"waiting_input", "blocked"}
            # 数据库 succeeded 表示本次请求已可靠接收并保存响应；公开状态区分等待与分析成功。
            # 复用既有响应 JSON 和 Checkpoint，无需改表或放宽历史 CHECK 约束。
            record.status, record.last_stage = "succeeded", ("await_input" if response["status"] == "waiting_input" else "blocked") if waiting else "committed"
            record.checkpoint_id, record.facts_version = checkpoint_id, turn_id
            record.response, record.updated_at = response, _timestamp()
            if not waiting:
                commit = await session.get(CaseCommitRecord, record.case_id)
                commit.checkpoint_id, commit.turn_id, commit.facts_version = checkpoint_id, turn_id, turn_id
            # Events become visible in the same commit as the saved response/pointer.
            self._terminal_events(session, record)


@dataclass
class _CaseLock:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0  # Holder plus waiters, including waiters not yet scheduled to acquire.


class CaseService:
    def __init__(self, repository: CaseRepository, analyzer: Analyzer, workers: BlockingIO):
        self.repository = repository
        self.analyzer = analyzer
        self.workers = workers
        self._locks: dict[str, _CaseLock] = {}
        self._tasks: set[asyncio.Task] = set()
        self._previews: dict[str, dict] = {}
        self._closing = False
        if isinstance(analyzer, Analyzer):
            analyzer.case_service = self

    def _own(self, coroutine):
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)

        def finished(result):
            self._tasks.discard(result)
            if not result.cancelled():
                result.exception()

        task.add_done_callback(finished)
        return task

    async def aclose(self):
        self._closing = True
        while self._tasks:
            await asyncio.gather(*tuple(self._tasks), return_exceptions=True)

    @asynccontextmanager
    async def _case_lock(self, case_id: str):
        # Registry changes contain no await: one event loop cannot interleave them.
        entry = self._locks.setdefault(case_id, _CaseLock())
        entry.users += 1
        try:
            async with entry.lock:
                yield
        finally:
            entry.users -= 1
            if entry.users == 0:
                del self._locks[case_id]

    async def _write(self, operation, *args):
        # A running ORM commit cannot be cancelled. Retain the case lock until it
        # finishes, so cancellation cannot let the next turn race that commit.
        save = asyncio.create_task(operation(*args))
        try:
            return await asyncio.shield(save)
        except asyncio.CancelledError:
            while not save.done():
                try:
                    await asyncio.shield(save)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not save.cancelled():
                save.exception()
            raise

    async def list_cases(self) -> list[CaseSummary]:
        return await self.repository.list_cases()

    async def get_case(self, case_id: str) -> CaseDetail | None:
        summary, state, history = await self._case_state(case_id)
        if summary is None:
            return None
        return CaseDetail(
            summary=summary,
            messages=[_case_message(item, index) for index, item in enumerate(history, 1)],
            facts=state.get("facts_by_key", {}),
            question=state.get("question", ""),
            result=guard_remote_explanation(state.get("result")),
            pending_clarification=state.get("pending_clarification"),
            issue_plans=state.get("issue_plans", []), fact_history=state.get("fact_history", []),
            tasks=state.get("tasks", {}), issue_evidence=state.get("issue_evidence", {}), execution_outcome=state.get("execution_outcome"),
            execution_turn_id=state.get("turn_id"),
            attachments=await self.attachments.list(case_id), attachment_ids=state.get("attachment_ids", []),
            fact_sources=state.get("fact_sources", {}),
        )

    @property
    def attachments(self):
        from .attachments import AttachmentService
        return AttachmentService(self)

    async def _materials(self, case_id, state, attachment_ids=None):
        """删除材料不重放历史；下一轮或技术恢复必须重新核对当前来源。"""
        ids = attachment_ids if attachment_ids is not None else state.get("attachment_ids", [])
        if attachment_ids is None:
            active = {row["attachment_id"] for row in await self.attachments.list(case_id) if not row["deleted_at"]}
            ids = [key for key in ids if key in active]
        return await self.attachments.sources(case_id, ids)

    async def _case_state(self, case_id: str):
        summary, published, approved = await self.repository.view(case_id)
        if summary is None:
            return None, {}, []
        draft = await self.analyzer.get_conversation(case_id)
        if published is None:
            snapshot = await self.analyzer.completed_snapshot(case_id)
            state = snapshot.values if snapshot else {}
        elif published["checkpoint_id"]:
            state = await self.analyzer.get_conversation(case_id, published["checkpoint_id"])
        else:
            state = {}
        if published and published.get("accepted_checkpoint_id"):
            working = await self.analyzer.get_conversation(case_id, published["accepted_checkpoint_id"])
            state = {**working, "result": state.get("result")}
            if working.get("pending_clarification"):
                state["_resume_checkpoint_id"] = published["accepted_checkpoint_id"]
        # 失败草稿不改变当前事实，但已经提取的纠正事件仍保留用于追溯。
        state["fact_history"] = list({item["event_id"]: item for item in [
            *state.get("fact_history", []), *draft.get("fact_history", []),
        ]}.values())
        history = []
        for item in draft.get("messages", []):
            details = item if isinstance(item, dict) else item.additional_kwargs
            role = item.get("role") if isinstance(item, dict) else item.type
            if role in {"user", "human"} or not details.get("turn_id") or details["turn_id"] in approved:
                history.append(item)
        return summary, state, history

    async def get_turn(self, turn_id: str) -> dict:
        turn = await self.repository.get_turn(turn_id)
        if turn is None:
            raise TurnNotFoundError
        return turn

    async def resume_turn(self, turn_id: str, request_id: str | None = None):
        """显式技术恢复不追加消息；重复恢复请求只读取现状。"""
        turn = await self.get_turn(turn_id)
        async with self._case_lock(turn["case_id"]):
            turn = await self.get_turn(turn_id)
            if turn["status"] not in {"failed", "blocked"}:
                return turn.get("response") or turn
            snapshot = await self.analyzer.conversation_snapshot(turn["case_id"])
            if snapshot.values.get("turn_id") != turn_id:
                raise RequestConflictError
            if not await self.repository.reopen_turn(turn_id, request_id or str(uuid4())):
                return await self.get_turn(turn_id)
            try:
                config = snapshot.config
                sources = await self._materials(turn["case_id"], snapshot.values)
                material_changed = [(row["attachment_id"], row["source_sha256"]) for row in sources] != [(row["attachment_id"], row["source_sha256"]) for row in snapshot.values.get("attachment_sources", [])]
                migrated = bool(snapshot.values.get("tasks")) and snapshot.values.get("retrieval_identity") != self.analyzer._retrieval_identity()
                if migrated or material_changed:
                    # 工具能力升级后不能重放旧服务参数、凭据或中间结论；沿既有边重入 Understand。
                    # 已发布历史保持原样，缺少新服务所需日期时走原生 interrupt。
                    config = await self.analyzer.conversation_graph.aupdate_state(config, {
                        "pending_clarification": None, "execution_outcome": "running",
                        "attachment_sources": sources, "attachment_ids": [row["attachment_id"] for row in sources],
                    }, as_node="await_input")
                elif turn["status"] == "blocked":
                    tasks = {key: dict(item) for key, item in snapshot.values["tasks"].items()}
                    for item in tasks.values():
                        if item["status"] == "failed" and item.get("error") != "outcome_unknown":
                            item.update(status="pending", error=None, result=None, attempts=0, blocked_reason=None)
                            if item.get("execution_key"):
                                await self.repository.save_tool_receipt(turn_id, item["execution_key"], "retryable")
                        elif item["status"] == "blocked":
                            item.update(status="pending", blocked_reason=None)
                    config = await self.analyzer.conversation_graph.aupdate_state(config, {
                        "tasks": Overwrite(tasks), "cycle_count": 0, "tool_call_count": 0, "execution_outcome": "running",
                    }, as_node="prepare_execution")
                if migrated or material_changed or snapshot.next or turn["status"] == "blocked":
                    state = await self.analyzer.conversation_graph.ainvoke(None, {**config, "recursion_limit": self.analyzer.settings.agent_max_cycles * 4 + 32}, durability="sync")
                else:
                    state = snapshot.values  # 图已完成但发布失败，仅重试发布。
                return await self._publish_state(turn, state)
            except BaseException:
                await self._write(self.repository.fail_turn, turn_id, "execution_failed")
                raise

    async def _reserve(self, message: str, case_id: str | None, request_id: str | None, clarification_id: str | None = None, attachment_ids=None):
        message = message.strip()
        request_id = request_id if request_id is not None else str(uuid4())
        reserved = []

        async def reserve():
            if attachment_ids is not None:
                if case_id is None:
                    raise RequestConflictError
                # 已完成请求的重放只核对原始请求指纹；之后删除文件不改变既有响应。
                if await self.repository.get_request(request_id) is None:
                    await self._materials(case_id, {}, attachment_ids)
                reservation = await self.repository.reserve_turn(request_id, message, case_id, clarification_id, attachment_ids)
            elif clarification_id is None:
                reservation = await self.repository.reserve_turn(request_id, message, case_id)
            else:
                reservation = await self.repository.reserve_turn(request_id, message, case_id, clarification_id)
            reserved.append(reservation)
            return reservation

        try:
            turn, created = await self._write(reserve)
        except asyncio.CancelledError:
            if reserved and reserved[0][1]:
                await self._write(self.repository.fail_turn, reserved[0][0]["turn_id"], "cancelled")
            raise
        return turn, created

    async def turn(self, message: str, case_id: str | None = None, request_id: str | None = None, clarification_id: str | None = None, *, attachment_ids=None) -> dict:
        turn, created = await self._reserve(message, case_id, request_id, clarification_id, attachment_ids)
        if not created:
            return turn["response"] if turn["status"] in {"succeeded", "waiting_input", "blocked"} else turn
        return await self._execute_turn(turn, message.strip(), case_id is None, clarification_id=clarification_id, attachment_ids=attachment_ids)

    async def start_turn(self, message: str, case_id: str | None = None, request_id: str | None = None, clarification_id: str | None = None, *, attachment_ids=None) -> dict:
        """Admission and execution survive cancellation of the HTTP connection."""
        if self._closing:
            raise RuntimeError("Case service is closing")

        async def admit():
            turn, created = await self._reserve(message, case_id, request_id, clarification_id, attachment_ids)
            if created:
                self._own(self._background_turn(turn, message.strip(), case_id is None, clarification_id, attachment_ids))
            return turn

        return await asyncio.shield(self._own(admit()))

    async def _background_turn(self, turn, message, new_case, clarification_id=None, attachment_ids=None):
        try:
            await self._execute_turn(turn, message, new_case, stream_text=True, clarification_id=clarification_id, attachment_ids=attachment_ids)
        except Exception:
            # _execute_turn persists the failure and sanitized error/done events.
            # Never forward raw upstream exceptions into an SSE data frame.
            return

    async def stream_events(self, turn_id: str, after: int = 0):
        idle = 0
        text_offset = 0
        while True:
            events = await self.repository.events(turn_id, after)
            for event in events:
                after = event["id"]
                if event["event"].startswith("_"):
                    continue
                yield encode_event(event)
                if event["event"] == "done":
                    return
            preview = self._previews.get(turn_id)
            if preview and len(preview["text"]) > text_offset:
                delta = preview["text"][text_offset:]
                text_offset = len(preview["text"])
                yield encode_event({
                    "id": f"text:{turn_id}:{text_offset}", "event": "text_delta",
                    "data": {**preview["identity"], "text": delta},
                })
            if not events:
                idle += 1
                if idle >= 50:
                    yield ": keepalive\n\n"
                    idle = 0
                await asyncio.sleep(.2)
            else:
                idle = 0

    async def _execute_turn(self, turn: dict, message: str, new_case: bool, *, stream_text=False, clarification_id=None, attachment_ids=None) -> dict:
        case_id, turn_id = turn["case_id"], turn["turn_id"]
        try:
            async with self._case_lock(case_id):
                if not new_case and await self.repository.get_summary(case_id) is None:
                    raise CaseNotFoundError
                await self._write(self.repository.progress, turn_id, "prepare")
                await self._write(self.repository.save_turn, case_id, message, new_case)
                _, published, _ = await self.repository.view(case_id)
                if published is None:
                    baseline = await self.analyzer.completed_snapshot(case_id)
                    checkpoint = baseline.config["configurable"]["checkpoint_id"] if baseline else None
                    await self._write(self.repository.ensure_commit, case_id, checkpoint)
                _, base, history = await self._case_state(case_id)
                sources = await self._materials(case_id, base, attachment_ids)
                base["attachment_sources"] = sources
                base["attachment_ids"] = [row["attachment_id"] for row in sources]
                if clarification_id is not None and clarification_id != (base.get("pending_clarification") or {}).get("clarification_id"):
                    raise ClarificationConflictError

                async def progress(stage):
                    await self._write(self.repository.progress, turn_id, stage)

                async def node_end(node):
                    await self._write(self.repository.node_end, turn_id, node)

                async def text_delta(text):
                    # In-memory preview only: no ORM event or graph state write.
                    self._previews[turn_id]["text"] += text

                if stream_text:
                    self._previews[turn_id] = {"text": "", "identity": {
                        key: turn[key] for key in ("turn_id", "request_id", "case_id")
                    }}
                state = await self.analyzer.run_turn(
                    case_id, message, turn_id=turn_id, base_state=base, history=history,
                    on_stage=progress, on_node_end=node_end,
                    **({"on_text": text_delta} if stream_text else {}),
                    **({"resume_checkpoint_id": base["_resume_checkpoint_id"]} if base.get("_resume_checkpoint_id") else {}),
                )
                return await self._publish_state(turn, state)
        except BaseException as exc:
            try:
                code = "cancelled" if isinstance(exc, asyncio.CancelledError) else "clarification_conflict" if isinstance(exc, ClarificationConflictError) else "execution_failed"
                await self._write(self.repository.fail_turn, turn_id, code)
            except SQLAlchemyError:
                # 数据库失联时不能覆盖原异常；待下次启动将未完成 Turn 标为 interrupted。
                logging.getLogger(__name__).error("turn_failure_persistence_unavailable")
            exc.turn_id, exc.request_id = turn_id, turn["request_id"]
            raise
        finally:
            self._previews.pop(turn_id, None)

    async def _publish_state(self, turn, state):
        case_id, turn_id = turn["case_id"], turn["turn_id"]
        snapshot = await self.analyzer.conversation_snapshot(case_id)
        checkpoint_id = snapshot.config["configurable"]["checkpoint_id"]
        await self._write(self.repository.progress, turn_id, "validate_response")
        if any(task.interrupts for task in snapshot.tasks):
            if not state.get("pending_clarification"):
                raise RuntimeError("Interrupted graph missing clarification")
            response = CaseClarificationResponse.model_validate({
                "case_id": case_id, "turn_id": turn_id, "request_id": turn["request_id"],
                "messages": [_case_message(item, index).__dict__ for index, item in enumerate(state["messages"], 1)][-2:],
                "facts": state["facts_by_key"], "question": state["question"],
                "pending_clarification": state["pending_clarification"], "issue_plans": state["issue_plans"],
            }).model_dump(mode="json")
            await self._write(self.repository.commit_turn, turn_id, checkpoint_id, response)
            return response
        if snapshot.next or state.get("pending_clarification"):
            raise RuntimeError("Graph has not completed")
        if state.get("execution_outcome") == "blocked":
            response = CaseBlockedResponse.model_validate({
                "case_id": case_id, "turn_id": turn_id, "request_id": turn["request_id"],
                "messages": [_case_message(item, index).__dict__ for index, item in enumerate(state["messages"], 1) if getattr(item, "additional_kwargs", {}).get("turn_id") == turn_id],
                "facts": state["facts_by_key"], "question": state["question"], "issue_plans": state["issue_plans"], "tasks": state["tasks"],
                "reasons": list(dict.fromkeys([(state.get("execution_error") or "required_tasks_incomplete"), *[item.get("error") or item.get("blocked_reason") or "任务受阻" for item in state["tasks"].values() if item["status"] in {"failed", "blocked"}]])),
            }).model_dump(mode="json")
            await self._write(self.repository.commit_turn, turn_id, checkpoint_id, response)
            return response
        result = guard_remote_explanation(state["result"])
        response = CaseTurnResponse.model_validate({
            "case_id": case_id, "turn_id": turn_id, "request_id": turn["request_id"], "status": "succeeded",
            "messages": [_case_message(item, index).__dict__ for index, item in
                         enumerate(state["messages"], 1)][-2:],
            "facts": state["facts_by_key"], "question": state["question"], "result": result,
            "analysis": result["analysis"], "articles": result["articles"], "suggestions": result["suggestions"],
            "issue_plans": state.get("issue_plans", []),
        }).model_dump(mode="json", exclude_unset=True)
        await self._write(self.repository.progress, turn_id, "commit_result")
        await self._write(self.repository.commit_turn, turn_id, checkpoint_id, response)
        return response
