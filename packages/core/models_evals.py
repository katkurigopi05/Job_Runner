"""Stage observations contain identifiers and digests only, never the input text."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from packages.core.models import Base


class EvalRun(Base):
    __tablename__ = "eval_runs"
    run_id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    git_sha: Mapped[str] = mapped_column(String(64))
    stage: Mapped[str] = mapped_column(String(16))
    dataset_version: Mapped[str] = mapped_column(String(64))
    model_id: Mapped[str] = mapped_column(String(256))
    metrics_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    passed_gates: Mapped[bool]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LLMTrace(Base):
    __tablename__ = "llm_traces"
    __table_args__ = (
        CheckConstraint("verifier_status IN ('PASS','WARN','BLOCK')", name="ck_trace_status"),
        CheckConstraint("stage IN ('match','tailor','inbox')", name="ck_trace_stage"),
        Index("ix_trace_lookup", "profile_id", "job_id", "stage", "created_at"),
    )
    trace_id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("eval_runs.run_id", ondelete="CASCADE")
    )
    job_id: Mapped[uuid.UUID | None]
    profile_id: Mapped[uuid.UUID | None]
    stage: Mapped[str] = mapped_column(String(16))
    prompt_hash: Mapped[str] = mapped_column(String(64))
    model_id: Mapped[str] = mapped_column(String(256))
    input_hash: Mapped[str] = mapped_column(String(64))
    latency_ms: Mapped[float]
    tokens_in: Mapped[int | None]
    tokens_out: Mapped[int | None]
    score: Mapped[float | None]
    verifier_status: Mapped[str] = mapped_column(String(8))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
