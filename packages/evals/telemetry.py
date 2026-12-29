"""Persist only digests for stage inputs. The caller owns the transaction."""

from __future__ import annotations

import hashlib
import json
import uuid
from time import perf_counter

from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models_evals import LLMTrace
from packages.llm.timing import StageUsage


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def observe(
    session: AsyncSession,
    stage: str,
    *,
    model: str,
    prompt: str,
    inputs: object,
    start: float,
    status: str,
    job_id: uuid.UUID | None = None,
    profile_id: uuid.UUID | None = None,
    score: float | None = None,
    usage: StageUsage | None = None,
) -> None:
    session.add(
        LLMTrace(
            stage=stage,
            model_id=model,
            prompt_hash=digest(prompt),
            input_hash=digest(json.dumps(inputs, sort_keys=True, default=str)),
            job_id=job_id,
            profile_id=profile_id,
            score=score,
            latency_ms=(perf_counter() - (usage.started if usage else start)) * 1000,
            tokens_in=usage.tokens_in if usage else None,
            tokens_out=usage.tokens_out if usage else None,
            verifier_status=status,
        )
    )
