"""Storage for coding attempts and system-design sessions."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from packages.core.models import Base, _pk


class InterviewCodingAttempt(Base):
    __tablename__ = "interview_coding_attempts"

    id: Mapped[UUID] = _pk()
    problem_id: Mapped[str | None] = mapped_column(Text)
    language: Mapped[str] = mapped_column(Text)
    code: Mapped[str] = mapped_column(Text)
    result_json: Mapped[str] = mapped_column(Text)
    runner: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class InterviewDesignSession(Base):
    __tablename__ = "interview_design_sessions"

    id: Mapped[UUID] = _pk()
    prompt: Mapped[str | None] = mapped_column(Text)
    scene_json: Mapped[str] = mapped_column(Text)
    notes: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
