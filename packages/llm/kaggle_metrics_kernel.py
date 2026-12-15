"""Read-only snapshot executed inside the connected Kaggle kernel.

This source is sent on demand, so an already installed helper can be
observed without replacing it or touching its inference queue.
"""

from __future__ import annotations

import subprocess
from time import monotonic
from typing import Any

# Both schedulers discard requests older than five minutes on the next reap.
REQUEST_TTL_S = 300


def queue_snapshot(helper: Any) -> dict[str, int | None] | None:
    # Both loadable helpers already expose the scheduler through their bound
    # submit method. Qwen4 shares a cache and 27B tracks separate contexts.
    agents = getattr(getattr(helper, "submit", None), "__self__", None)
    if agents is None:
        return None
    requests = getattr(agents, "requests", None)
    if not isinstance(requests, dict):
        return None
    try:
        if hasattr(agents, "running"):
            running = agents.running
        else:
            running = [
                slot.request for slot in (agents.chat, *agents.rewrites) if slot.request is not None
            ]
        # Completed results may still be in the helper's maps until collected.
        # Read futures without reaping or starting anything.
        active = [r for r in running if r.future is not None and not r.future.done()]
        now = monotonic()
        waiting = [
            r
            for r in requests.values()
            if r.future is None and r.response is None and now - r.created < REQUEST_TTL_S
        ]
        age = max((now - r.created for r in waiting), default=None)
        return {
            "active_requests": len(active),
            "active_chat": sum(r.role == "assistant" for r in active),
            "active_resume": sum(r.role == "resume" for r in active),
            "queued_requests": len(waiting),
            "oldest_queue_ms": round(age * 1000) if age is not None else None,
            "reserved_context_tokens": sum(len(r.tokens) + r.budget for r in active),
        }
    except (AttributeError, TypeError):
        # An older or unsupported scheduler can still report device readings.
        return None


def gpu_snapshot() -> list[dict[str, int | None]]:
    try:
        result = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=index,utilization.gpu,memory.used,memory.total,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=1,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return []

    readings = []
    for line in result.stdout.splitlines():
        cells = [cell.strip() for cell in line.split(",")]
        if len(cells) != 5 or not cells[0].isascii() or not cells[0].isdecimal():
            continue
        values = [int(cell) if cell.isascii() and cell.isdecimal() else None for cell in cells]
        readings.append(
            dict(
                zip(
                    ("index", "utilization_pct", "used_mib", "total_mib", "temperature_c"),
                    values,
                    strict=True,
                )
            )
        )
    return readings


def snapshot(helper: Any) -> dict[str, Any]:
    return {"queue": queue_snapshot(helper), "gpus": gpu_snapshot()}
