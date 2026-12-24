"""Read-only snapshot executed inside the connected Kaggle kernel.

This source is sent on demand, so an already installed helper can be
observed without replacing it or touching its inference queue.
"""

from __future__ import annotations

import math
import subprocess
from collections.abc import Callable
from time import monotonic
from time import sleep as wait
from typing import Any

# Both schedulers discard requests waiting five minutes on the next reap.
REQUEST_TTL_S = 300
# CPU busy share is read between two /proc/stat samples this far apart.
CPU_SAMPLE_S = 0.2
KIB_PER_MIB = 1024
# /proc/stat's aggregate line: user nice system idle iowait irq softirq steal.
# guest and guest_nice are already inside user and nice, so they are left out.
_CPU_FIELDS = 8
_IDLE_FIELDS = (3, 4)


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
            "active_agent": sum(r.role == "agent" for r in active),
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


_MAX_COUNT_DIGITS = 20  # a 64-bit counter; longer is malformed, and int() caps digits


def _is_count(text: str) -> bool:
    return text.isascii() and text.isdecimal() and len(text) <= _MAX_COUNT_DIGITS


def _cpu_jiffies(stat: str) -> tuple[int, int] | None:
    """(total, idle) from the aggregate `cpu` line, or None."""
    for line in stat.splitlines():
        cells = line.split()
        if not cells or cells[0] != "cpu":
            continue
        values = cells[1 : 1 + _CPU_FIELDS]
        if len(values) < len(_IDLE_FIELDS) + 2 or not all(_is_count(v) for v in values):
            return None
        numbers = [int(v) for v in values]
        return sum(numbers), sum(numbers[i] for i in _IDLE_FIELDS if i < len(numbers))
    return None


def cpu_pct(before: str, after: str) -> int | None:
    """Share of CPU time spent busy between two /proc/stat samples."""
    first, second = _cpu_jiffies(before), _cpu_jiffies(after)
    if first is None or second is None:
        return None
    total, idle = second[0] - first[0], second[1] - first[1]
    if total <= 0 or not 0 <= idle <= total:
        return None
    return round(100 * (total - idle) / total)


def memory_mib(meminfo: str) -> tuple[int | None, int | None]:
    """(used, total) in MiB from /proc/meminfo; used is total less available."""
    kib: dict[str, int] = {}
    for line in meminfo.splitlines():
        name, _, rest = line.partition(":")
        cells = rest.split()
        if name in {"MemTotal", "MemAvailable"} and cells and _is_count(cells[0]):
            kib[name] = int(cells[0])
    total, available = kib.get("MemTotal"), kib.get("MemAvailable")
    if not total or available is None or available > total or total < KIB_PER_MIB:
        # Under 1 MiB rounds to a 0 MiB total, which the metrics model rejects.
        return None, None
    return (total - available) // KIB_PER_MIB, total // KIB_PER_MIB


def uptime_seconds(uptime: str) -> int | None:
    """Whole seconds since the session's machine started, from /proc/uptime."""
    cells = uptime.split()
    try:
        value = float(cells[0]) if cells else -1.0
    except ValueError:
        return None
    # "inf" and "nan" parse as floats; int(inf) raises (review 191).
    return int(value) if math.isfinite(value) and value >= 0 else None


def _read(path: str) -> str:
    with open(path, encoding="ascii") as stream:
        return stream.read(65536)


def host_snapshot(
    proc: str = "/proc", sleep: Callable[[float], None] = wait
) -> dict[str, int | None] | None:
    """The session machine's CPU, RAM and uptime; None where /proc cannot be read."""
    try:
        before = _read(f"{proc}/stat")
        sleep(CPU_SAMPLE_S)
        after = _read(f"{proc}/stat")
        used, total = memory_mib(_read(f"{proc}/meminfo"))
        uptime = uptime_seconds(_read(f"{proc}/uptime"))
    except (OSError, UnicodeDecodeError):
        return None
    return {
        "cpu_pct": cpu_pct(before, after),
        "ram_used_mib": used,
        "ram_total_mib": total,
        "uptime_s": uptime,
    }


def snapshot(helper: Any) -> dict[str, Any]:
    return {"queue": queue_snapshot(helper), "gpus": gpu_snapshot(), "host": host_snapshot()}
