"""Saved Interview Companion sessions (`docs/implementation/COMPANION_CONTRACT.md`).

A row exists only because the owner pressed Save. No column holds audio,
video or a rating of the owner.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from packages.core.models import Base, _pk


class InterviewCompanionSession(Base):
    __tablename__ = "interview_companion_sessions"

    id: Mapped[uuid.UUID] = _pk()
    application_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("applications.id", ondelete="SET NULL")
    )
    #: The `CompanionContext`: company, role, résumé, and what was missing.
    context: Mapped[dict[str, Any]] = mapped_column(JSONB)
    notes: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    stopped_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (Index("ix_interview_companion_sessions_created_at", created_at.desc()),)


class InterviewCompanionQuestion(Base):
    __tablename__ = "interview_companion_questions"

    id: Mapped[uuid.UUID] = _pk()
    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("interview_companion_sessions.id", ondelete="CASCADE")
    )
    seq: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    #: typed or audio.
    origin: Mapped[str] = mapped_column(String(16))
    suggestion: Mapped[dict[str, Any]] = mapped_column(JSONB)

    __table_args__ = (
        UniqueConstraint("session_id", "seq", name="uq_interview_companion_questions_seq"),
    )
