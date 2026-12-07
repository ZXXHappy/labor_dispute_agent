"""Internal case records, independent of HTTP request and response shapes."""

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import JSON, CheckConstraint, Index, Integer, String, Text
from sqlalchemy.dialects.mysql import LONGTEXT
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class CaseRecord(Base):
    __tablename__ = "cases"

    id: Mapped[str] = mapped_column(String(200).with_variant(String(200, collation="utf8mb4_0900_bin"), "mysql"), primary_key=True)
    title: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT(), "mysql"), nullable=False)
    created_at: Mapped[str] = mapped_column(String(40).with_variant(String(40, collation="utf8mb4_0900_bin"), "mysql"), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(40).with_variant(String(40, collation="utf8mb4_0900_bin"), "mysql"), nullable=False)


Index("ix_cases_updated_at", CaseRecord.updated_at.desc())


class TurnRecord(Base):
    __tablename__ = "case_turns"
    __table_args__ = (CheckConstraint("status IN ('pending','running','succeeded','failed')"),)

    turn_id: Mapped[str] = mapped_column(String(200).with_variant(String(200, collation="utf8mb4_0900_bin"), "mysql"), primary_key=True)
    request_id: Mapped[str] = mapped_column(String(200).with_variant(String(200, collation="utf8mb4_0900_bin"), "mysql"), unique=True, nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64).with_variant(String(64, collation="utf8mb4_0900_bin"), "mysql"), nullable=False)
    case_id: Mapped[str] = mapped_column(String(200).with_variant(String(200, collation="utf8mb4_0900_bin"), "mysql"), index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(16).with_variant(String(16, collation="utf8mb4_0900_bin"), "mysql"), nullable=False)
    last_stage: Mapped[str] = mapped_column(String(64).with_variant(String(64, collation="utf8mb4_0900_bin"), "mysql"), nullable=False)
    checkpoint_id: Mapped[str | None] = mapped_column(String(200).with_variant(String(200, collation="utf8mb4_0900_bin"), "mysql"))
    facts_version: Mapped[str | None] = mapped_column(String(200).with_variant(String(200, collation="utf8mb4_0900_bin"), "mysql"))
    response: Mapped[dict | None] = mapped_column(JSON)
    error_code: Mapped[str | None] = mapped_column(String(64).with_variant(String(64, collation="utf8mb4_0900_bin"), "mysql"))
    created_at: Mapped[str] = mapped_column(String(40).with_variant(String(40, collation="utf8mb4_0900_bin"), "mysql"), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(40).with_variant(String(40, collation="utf8mb4_0900_bin"), "mysql"), nullable=False)


class CaseCommitRecord(Base):
    """Published result pointer; graph checkpoints beyond it are drafts."""

    __tablename__ = "case_commits"

    case_id: Mapped[str] = mapped_column(String(200).with_variant(String(200, collation="utf8mb4_0900_bin"), "mysql"), primary_key=True)
    checkpoint_id: Mapped[str | None] = mapped_column(String(200).with_variant(String(200, collation="utf8mb4_0900_bin"), "mysql"))
    turn_id: Mapped[str | None] = mapped_column(String(200).with_variant(String(200, collation="utf8mb4_0900_bin"), "mysql"))
    facts_version: Mapped[str | None] = mapped_column(String(200).with_variant(String(200, collation="utf8mb4_0900_bin"), "mysql"))


class TurnEventRecord(Base):
    __tablename__ = "turn_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    turn_id: Mapped[str] = mapped_column(String(200).with_variant(String(200, collation="utf8mb4_0900_bin"), "mysql"), index=True, nullable=False)
    event: Mapped[str] = mapped_column(Text().with_variant(LONGTEXT(), "mysql"), nullable=False)
    data: Mapped[dict] = mapped_column(JSON, nullable=False)


@dataclass(frozen=True)
class CaseSummary:
    id: str
    title: str
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class CaseMessage:
    id: int
    role: Literal["user", "assistant"]
    content: str
    created_at: str
    result: dict | None = None


@dataclass(frozen=True)
class CaseDetail:
    summary: CaseSummary
    messages: list[CaseMessage]
    facts: dict[str, str]
    question: str
    result: dict | None
