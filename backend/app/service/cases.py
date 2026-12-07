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
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from ..database import Database
from ..exceptions import CaseNotFoundError, RequestConflictError, TurnNotFoundError
from ..model.case import CaseCommitRecord, CaseDetail, CaseMessage, CaseRecord, CaseSummary, TurnEventRecord, TurnRecord
from ..schema.case import CaseTurnResponse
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
        return {key: getattr(record, key) for key in (
            "turn_id", "request_id", "case_id", "status", "last_stage", "checkpoint_id",
            "facts_version", "response", "error_code", "created_at", "updated_at",
        )}

    @staticmethod
    def _event(session, record: TurnRecord, event: str, **payload):
        session.add(TurnEventRecord(turn_id=record.turn_id, event=event, data={
            "turn_id": record.turn_id, "request_id": record.request_id, "case_id": record.case_id, **payload,
        }))

    def _terminal_events(self, session, record):
        if record.status == "succeeded":
            self._event(session, record, "result", **record.response)
        else:
            self._event(session, record, "error", code=record.error_code,
                        message="本轮分析未完成，已提交的历史结果仍可查看。", last_stage=record.last_stage)
        self._event(session, record, "done", status=record.status)

    async def reserve_turn(self, request_id: str, message: str, case_id: str | None) -> tuple[dict, bool]:
        fingerprint = hashlib.sha256(json.dumps(
            {"case_id": case_id, "message": message}, ensure_ascii=False, sort_keys=True,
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
            return [{"id": item.id, "event": item.event, "data": item.data} for item in (await session.scalars(
                select(TurnEventRecord).where(TurnEventRecord.turn_id == turn_id, TurnEventRecord.id > after)
                .order_by(TurnEventRecord.id).limit(100)))]

    async def get_turn(self, turn_id: str) -> dict | None:
        async with self.database.session() as session:
            record = await session.get(TurnRecord, turn_id)
            return self._turn(record) if record else None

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
            record.status, record.last_stage = "succeeded", "committed"
            record.checkpoint_id, record.facts_version = checkpoint_id, turn_id
            record.response, record.updated_at = response, _timestamp()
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
        )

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

    async def _reserve(self, message: str, case_id: str | None, request_id: str | None):
        message = message.strip()
        request_id = request_id if request_id is not None else str(uuid4())
        reserved = []

        async def reserve():
            reservation = await self.repository.reserve_turn(request_id, message, case_id)
            reserved.append(reservation)
            return reservation

        try:
            turn, created = await self._write(reserve)
        except asyncio.CancelledError:
            if reserved and reserved[0][1]:
                await self._write(self.repository.fail_turn, reserved[0][0]["turn_id"], "cancelled")
            raise
        return turn, created

    async def turn(self, message: str, case_id: str | None = None, request_id: str | None = None) -> dict:
        turn, created = await self._reserve(message, case_id, request_id)
        if not created:
            return turn["response"] if turn["status"] == "succeeded" else turn
        return await self._execute_turn(turn, message.strip(), case_id is None)

    async def start_turn(self, message: str, case_id: str | None = None, request_id: str | None = None) -> dict:
        """Admission and execution survive cancellation of the HTTP connection."""
        if self._closing:
            raise RuntimeError("Case service is closing")

        async def admit():
            turn, created = await self._reserve(message, case_id, request_id)
            if created:
                self._own(self._background_turn(turn, message.strip(), case_id is None))
            return turn

        return await asyncio.shield(self._own(admit()))

    async def _background_turn(self, turn, message, new_case):
        try:
            await self._execute_turn(turn, message, new_case, stream_text=True)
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

    async def _execute_turn(self, turn: dict, message: str, new_case: bool, *, stream_text=False) -> dict:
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
                )
                snapshot = await self.analyzer.conversation_snapshot(case_id)
                checkpoint_id = snapshot.config["configurable"]["checkpoint_id"]
                await progress("validate_response")
                result = guard_remote_explanation(state["result"])
                response = CaseTurnResponse.model_validate({
                    "case_id": case_id, "turn_id": turn_id, "request_id": turn["request_id"], "status": "succeeded",
                    "messages": [_case_message(item, index).__dict__ for index, item in
                                 enumerate(state["messages"], 1)][-2:],
                    "facts": state["facts_by_key"], "question": state["question"], "result": result,
                    "analysis": result["analysis"], "articles": result["articles"], "suggestions": result["suggestions"],
                }).model_dump(mode="json", exclude_unset=True)
                await progress("commit_result")
                await self._write(self.repository.commit_turn, turn_id, checkpoint_id, response)
                return response
        except BaseException as exc:
            try:
                await self._write(self.repository.fail_turn, turn_id, "cancelled" if isinstance(exc, asyncio.CancelledError) else "execution_failed")
            except SQLAlchemyError:
                # 数据库失联时不能覆盖原异常；待下次启动将未完成 Turn 标为 interrupted。
                logging.getLogger(__name__).error("turn_failure_persistence_unavailable")
            exc.turn_id, exc.request_id = turn_id, turn["request_id"]
            raise
        finally:
            self._previews.pop(turn_id, None)
