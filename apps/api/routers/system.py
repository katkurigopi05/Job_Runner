"""Local telemetry: this Mac's load and memory, and the last LLM call timings.

Counts and durations only (§10). Under the app-wide localhost guard (§11).
"""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from time import monotonic

import structlog
from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict

from apps.api.errors import ApiError
from packages.core import system_metrics
from packages.core.enums import ErrorCode
from packages.llm import router as llm_router
from packages.llm import timing

log = structlog.get_logger(__name__)

router = APIRouter(tags=["telemetry"])

#: When this API process started, for its uptime.
API_STARTED = monotonic()
DEFAULT_TIMINGS = 20
MAX_TIMINGS = 200


class SystemMetrics(BaseModel):
    sampled_at: datetime
    load_1m: float | None
    load_5m: float | None
    load_15m: float | None
    cpu_count: int | None
    ram_used_mib: int | None
    ram_total_mib: int | None
    api_uptime_s: int
    api_peak_rss_mib: int | None


class TailoringRouteOut(BaseModel):
    """`router.TailoringRoute`: the provider the next tailoring call would use."""

    model_config = ConfigDict(from_attributes=True)

    provider: str
    model: str | None
    local: bool
    fallback: str | None


class TimingLine(BaseModel):
    """One call's counts and durations; nothing of the prompt, not even its digest."""

    at: str
    provider: str
    model: str | None
    prompt_tokens: int | None
    answer_tokens: int | None
    first_token_ms: float | None
    answer_tokens_per_second: float | None
    total_ms: float | None
    context_limit: int | None
    context_full: bool


@router.get("/system/metrics", response_model=SystemMetrics)
async def read_system_metrics() -> SystemMetrics:
    load = system_metrics.load_average()
    used, total = system_metrics.memory_mib()
    return SystemMetrics(
        sampled_at=datetime.now(UTC),
        load_1m=load[0] if load else None,
        load_5m=load[1] if load else None,
        load_15m=load[2] if load else None,
        cpu_count=os.cpu_count(),
        ram_used_mib=used,
        ram_total_mib=total,
        api_uptime_s=int(monotonic() - API_STARTED),
        api_peak_rss_mib=system_metrics.peak_rss_mib(),
    )


def _line(kept: timing.CallTiming) -> TimingLine:
    return TimingLine(
        at=kept.at,
        provider=kept.provider,
        model=kept.model,
        prompt_tokens=kept.prompt_tokens,
        answer_tokens=kept.answer_tokens,
        first_token_ms=kept.before_first_token_ms,
        answer_tokens_per_second=kept.answer_tokens_per_second,
        total_ms=kept.total_ms,
        context_limit=kept.context_limit,
        context_full=kept.context_full,
    )


@router.get("/llm/tailoring", response_model=TailoringRouteOut)
async def read_tailoring_route() -> llm_router.TailoringRoute:
    """Where a résumé line would be sent, so a caller can say so first. Sends nothing."""
    return llm_router.tailoring_route()


@router.get("/llm/timings", response_model=list[TimingLine])
async def read_llm_timings(
    limit: int = Query(default=DEFAULT_TIMINGS, ge=1, le=MAX_TIMINGS),
) -> list[TimingLine]:
    """The last `limit` calls' measurements, newest first."""
    try:
        # File I/O and a lock wait, off the event loop (§10).
        kept = await asyncio.to_thread(timing.read_timings, limit)
    except (OSError, TypeError, ValueError) as exc:
        # The type only: an OSError's message carries a path.
        log.error("llm_timings_read_failed", error=type(exc).__name__)
        raise ApiError(ErrorCode.INTERNAL_ERROR, "The LLM timing file could not be read.") from None
    return [_line(row) for row in reversed(kept)]
