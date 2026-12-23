"""Typed, content-free metrics returned by the Kaggle snapshot."""

from datetime import datetime
from functools import cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class QueueMetrics(BaseModel):
    model_config = ConfigDict(strict=True)

    active_requests: int = Field(ge=0, le=32)
    active_chat: int = Field(ge=0, le=32)
    active_resume: int = Field(ge=0, le=32)
    active_agent: int = Field(default=0, ge=0, le=32)
    queued_requests: int = Field(ge=0, le=32)
    oldest_queue_ms: int | None = Field(default=None, ge=0)
    reserved_context_tokens: int = Field(ge=0)


class GpuMetrics(BaseModel):
    model_config = ConfigDict(strict=True)

    index: int = Field(ge=0, le=31)
    utilization_pct: int | None = Field(default=None, ge=0, le=100)
    used_mib: int | None = Field(default=None, ge=0)
    total_mib: int | None = Field(default=None, gt=0)
    temperature_c: int | None = Field(default=None, ge=0, le=200)


class HostMetrics(BaseModel):
    """The Kaggle session's own machine, read from its /proc."""

    model_config = ConfigDict(strict=True)

    cpu_pct: int | None = Field(default=None, ge=0, le=100)
    ram_used_mib: int | None = Field(default=None, ge=0)
    ram_total_mib: int | None = Field(default=None, gt=0)
    uptime_s: int | None = Field(default=None, ge=0)


class KaggleMetrics(BaseModel):
    model: str
    shared_context: bool
    sampled_at: datetime
    queue: QueueMetrics | None = None
    gpus: list[GpuMetrics] = Field(default_factory=list, max_length=32)
    #: None from a notebook older than wave 6, or where /proc cannot be read.
    host: HostMetrics | None = None


@cache
def metrics_expression(helper: str) -> str:
    """Run the shipped sensor in a fresh namespace via Jupyter's silent channel."""
    source = Path(__file__).with_name("kaggle_metrics_kernel.py").read_text(encoding="utf-8")
    return (
        f"(lambda helper, scope: (exec({source!r}, scope), "
        "__import__('json').dumps(scope['snapshot'](helper)))[1])"
        f"(globals().get({helper!r}), {{}})"
    )
