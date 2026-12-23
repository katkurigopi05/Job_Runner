"""The Kaggle session reports its machine, read from /proc (wave 6 contract A)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from packages.llm import kaggle_metrics_kernel as kernel
from packages.llm.kaggle_metrics import KaggleMetrics

STAT_BEFORE = """cpu  100 0 100 800 0 0 0 0 0 0
cpu0 50 0 50 400 0 0 0 0 0 0
intr 12345
"""
# 200 more jiffies, 50 of them idle: 75% busy.
STAT_AFTER = """cpu  200 0 150 850 0 0 0 0 0 0
cpu0 100 0 75 425 0 0 0 0 0 0
intr 12399
"""
MEMINFO = """MemTotal:       32876544 kB
MemFree:         1000000 kB
MemAvailable:   16438272 kB
Buffers:          100000 kB
"""
UPTIME = "4521.37 18000.12\n"


def test_cpu_busy_share_is_read_between_two_samples() -> None:
    assert kernel.cpu_pct(STAT_BEFORE, STAT_AFTER) == 75


def test_cpu_share_counts_iowait_as_idle() -> None:
    before = "cpu  0 0 0 0 0 0 0 0 0 0\n"
    after = "cpu  10 0 0 30 60 0 0 0 0 0\n"
    assert kernel.cpu_pct(before, after) == 10


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (STAT_BEFORE, STAT_BEFORE),  # no time passed
        ("", STAT_AFTER),
        ("cpu  a b c d\n", STAT_AFTER),
        ("cpu0 1 2 3 4\n", STAT_AFTER),  # no aggregate line
    ],
)
def test_unusable_cpu_samples_are_unknown(before: str, after: str) -> None:
    assert kernel.cpu_pct(before, after) is None


def test_memory_used_is_total_less_available_in_mib() -> None:
    assert kernel.memory_mib(MEMINFO) == (16053, 32106)


@pytest.mark.parametrize(
    "text",
    ["", "MemTotal: 100 kB\n", "MemTotal: x kB\nMemAvailable: 1 kB\n", "MemTotal: 0 kB\n"],
)
def test_unusable_meminfo_is_unknown(text: str) -> None:
    assert kernel.memory_mib(text) == (None, None)


def test_uptime_is_whole_seconds() -> None:
    assert kernel.uptime_seconds(UPTIME) == 4521


@pytest.mark.parametrize("text", ["", "soon\n", "-3 1\n"])
def test_unusable_uptime_is_unknown(text: str) -> None:
    assert kernel.uptime_seconds(text) is None


def test_host_snapshot_reads_proc(tmp_path: Path) -> None:
    (tmp_path / "meminfo").write_text(MEMINFO)
    (tmp_path / "uptime").write_text(UPTIME)
    stat = tmp_path / "stat"
    stat.write_text(STAT_BEFORE)

    def sleep(_seconds: float) -> None:
        stat.write_text(STAT_AFTER)

    assert kernel.host_snapshot(proc=str(tmp_path), sleep=sleep) == {
        "cpu_pct": 75,
        "ram_used_mib": 16053,
        "ram_total_mib": 32106,
        "uptime_s": 4521,
    }


def test_host_snapshot_without_proc_is_none(tmp_path: Path) -> None:
    assert kernel.host_snapshot(proc=str(tmp_path / "missing"), sleep=lambda _s: None) is None


def _metrics(**extra: object) -> KaggleMetrics:
    return KaggleMetrics.model_validate(
        {"model": "m", "shared_context": False, "sampled_at": datetime.now(UTC), **extra}
    )


def test_an_older_notebook_without_host_still_parses() -> None:
    assert _metrics().host is None


def test_host_values_are_typed_and_bounded() -> None:
    host = {"cpu_pct": 75, "ram_used_mib": 16053, "ram_total_mib": 32106, "uptime_s": 4521}
    assert _metrics(host=host).host is not None
    with pytest.raises(ValidationError):
        _metrics(host={**host, "cpu_pct": 140})
    with pytest.raises(ValidationError):
        _metrics(host={**host, "uptime_s": "a while"})


@pytest.mark.parametrize("text", ["inf 1.0", "nan 1.0", "-inf 2"])
def test_non_finite_uptime_is_unknown(text: str) -> None:
    assert kernel.uptime_seconds(text) is None


def test_oversized_counters_are_unknown_not_an_error() -> None:
    huge = "9" * 5000
    assert kernel.cpu_pct(f"cpu {huge} 1 1 1 1 1 1 1\n", "cpu 2 2 2 2 2 2 2 2\n") is None
    assert kernel.memory_mib(f"MemTotal: {huge} kB\nMemAvailable: 1 kB\n") == (None, None)


def test_a_total_under_one_mib_is_unknown() -> None:
    assert kernel.memory_mib("MemTotal: 512 kB\nMemAvailable: 100 kB\n") == (None, None)
