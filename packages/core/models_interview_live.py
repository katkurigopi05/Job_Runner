"""Live mock interview sessions and their turns (docs/implementation/LIVE_INTERVIEW_CONTRACT.md).

No column holds audio or video. Raw audio lives only in the transcriber's
memory until an answer is finalized or discarded; what is kept here is text,
word timings, measured delivery metrics and the notes made from them.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy import text as sql_text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from packages.core.models import Base, _pk


class InterviewLiveSession(Base):
    __tablename__ = "interview_live_sessions"

    id: Mapped[uuid.UUID] = _pk()
    #: The `SessionCreate` the owner submitted, as JSON.
    config: Mapped[dict[str, Any]] = mapped_column(JSONB)
    interview_type: Mapped[str] = mapped_column(String(32), index=True)
    #: created, active, paused or completed (`contracts.SessionState`).
    state: Mapped[str] = mapped_column(String(16))
    current_difficulty: Mapped[str] = mapped_column(String(8))
    #: Active seconds banked by earlier pauses. The live figure adds now minus
    #: `active_since` while the session is active.
    elapsed_s: Mapped[float] = mapped_column(Float, server_default=sql_text("0"))
    active_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checkpoint: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=sql_text("'{}'::jsonb")
    )
    #: Asked question keys, topic coverage, the difficulty streak, a short summary.
    memory: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=sql_text("'{}'::jsonb"))
    report: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    application_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("applications.id", ondelete="SET NULL")
    )
    plan_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("interview_plans.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_interview_live_sessions_created_at", created_at.desc()),)


class InterviewLiveTurn(Base):
    __tablename__ = "interview_live_turns"

    id: Mapped[uuid.UUID] = _pk()
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("interview_live_sessions.id", ondelete="CASCADE")
    )
    seq: Mapped[int] = mapped_column(Integer)
    #: interviewer or candidate.
    role: Mapped[str] = mapped_column(String(16))
    #: question, followup or closing for the interviewer; answer for the candidate.
    kind: Mapped[str] = mapped_column(String(16))
    question_key: Mapped[str | None] = mapped_column(String(120))
    #: For an answer: the interviewer turn it answers.
    question_seq: Mapped[int | None] = mapped_column(Integer)
    answer_id: Mapped[uuid.UUID | None] = mapped_column()
    text: Mapped[str] = mapped_column(Text)
    corrected: Mapped[bool] = mapped_column(Boolean, server_default=sql_text("false"))
    words: Mapped[list[Any]] = mapped_column(JSONB, server_default=sql_text("'[]'::jsonb"))
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=sql_text("'{}'::jsonb"))
    notes: Mapped[list[Any]] = mapped_column(JSONB, server_default=sql_text("'[]'::jsonb"))
    topic: Mapped[str | None] = mapped_column(String(80))
    difficulty: Mapped[str | None] = mapped_column(String(8))
    source: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    #: The unique constraint on (session_id, seq) is also the (session_id, seq)
    #: index the contract asks for: Postgres backs it with exactly that index,
    #: so a second one would only double the writes.
    __table_args__ = (
        UniqueConstraint("session_id", "seq", name="uq_interview_live_turns_seq"),
        UniqueConstraint("session_id", "answer_id", name="uq_interview_live_turns_answer"),
    )
