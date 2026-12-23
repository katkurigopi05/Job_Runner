"""This Mac's CPU, RAM and the API's uptime, and the last LLM call timings (wave 6, A)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from time import monotonic
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from apps.api.main import app
from apps.api.routers import system
from packages.core import system_metrics
from packages.llm import audit, timing

VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               10000.
Pages active:                            300000.
Pages inactive:                           20000.
Pages speculative:                         2000.
Pages throttled:                              0.
Pages wired down:                        100000.
"""


def test_vm_stat_available_is_free_inactive_and_speculative() -> None:
    assert system_metrics.vm_stat_available_bytes(VM_STAT) == 32000 * 16384


@pytest.mark.parametrize(
    "text",
    ["", "Pages free: 10.\n", VM_STAT.replace("16384", "many"), VM_STAT.replace("10000.", "x.")],
)
def test_unusable_vm_stat_is_unknown(text: str) -> None:
    assert system_metrics.vm_stat_available_bytes(text) is None


def test_mac_memory_comes_from_vm_stat(monkeypatch: pytest.MonkeyPatch) -> None:
    total = 512 * 1024 * 1024 * 16  # 8 GiB
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(system_metrics, "_physical_bytes", lambda: total)

    def vm_stat(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert args == ["/usr/bin/vm_stat"] and kwargs["timeout"] == 1
        return subprocess.CompletedProcess(args, 0, stdout=VM_STAT)

    monkeypatch.setattr(subprocess, "run", vm_stat)

    assert system_metrics.memory_mib() == ((total - 32000 * 16384) // 2**20, 8192)


def test_a_failed_vm_stat_leaves_used_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(system_metrics, "_physical_bytes", lambda: 2**30)

    def missing(*_args: Any, **_kwargs: Any) -> None:
        raise FileNotFoundError("/usr/bin/vm_stat")

    monkeypatch.setattr(subprocess, "run", missing)

    assert system_metrics.memory_mib() == (None, 1024)


def test_linux_memory_comes_from_proc_meminfo(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(
        system_metrics,
        "_read_meminfo",
        lambda: "MemTotal: 2097152 kB\nMemAvailable: 1048576 kB\n",
    )
    assert system_metrics.memory_mib() == (1024, 2048)


@pytest.fixture
async def local() -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app, client=("127.0.0.1", 12345))
    async with AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield client


async def test_system_metrics_reports_load_ram_and_uptime(
    local: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "getloadavg", lambda: (1.5, 1.25, 1.0))
    monkeypatch.setattr(system_metrics, "memory_mib", lambda: (6000, 16384))
    monkeypatch.setattr(system, "API_STARTED", monotonic() - 90)

    response = await local.get("/system/metrics")

    assert response.status_code == 200
    body = response.json()
    assert body["load_1m"] == 1.5 and body["load_5m"] == 1.25 and body["load_15m"] == 1.0
    assert body["ram_used_mib"] == 6000 and body["ram_total_mib"] == 16384
    assert 90 <= body["api_uptime_s"] < 120
    assert body["cpu_count"] is None or body["cpu_count"] > 0
    assert body["api_peak_rss_mib"] is None or body["api_peak_rss_mib"] > 0


async def test_system_metrics_survives_unknown_readings(
    local: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_load() -> tuple[float, float, float]:
        raise OSError("load average unobtainable")

    monkeypatch.setattr(os, "getloadavg", no_load)
    monkeypatch.setattr(system_metrics, "memory_mib", lambda: (None, None))

    body = (await local.get("/system/metrics")).json()

    assert body["load_1m"] is None and body["ram_used_mib"] is None


@pytest.mark.parametrize("path", ["/system/metrics", "/llm/timings"])
async def test_telemetry_is_local_only(path: str) -> None:
    remote = ASGITransport(app=app, client=("10.0.0.5", 12345))
    async with AsyncClient(transport=remote, base_url="http://localhost") as client:
        assert (await client.get(path)).status_code == 401


def _kept(n: int, provider: str = "ollama") -> timing.CallTiming:
    return timing.CallTiming(
        at=f"2026-12-21T00:00:{n:02d}+00:00",
        provider=provider,
        model="m",
        user_sha256=audit.digest_of(f"private prompt {n}"),
        prompt_tokens=100 + n,
        answer_tokens=50,
        load_ms=None,
        prompt_ms=200.0,
        answer_ms=1000.0,
        total_ms=1300.0,
        context_limit=4096,
        trace_id="private-trace",
    )


async def test_llm_timings_are_the_last_calls_newest_first(local: AsyncClient) -> None:
    for n in range(25):
        timing._append(_kept(n))

    response = await local.get("/llm/timings")

    assert response.status_code == 200
    rows = response.json()
    assert len(rows) == 20
    assert [row["prompt_tokens"] for row in rows[:2]] == [124, 123]
    assert rows[0] == {
        "at": "2026-12-21T00:00:24+00:00",
        "provider": "ollama",
        "model": "m",
        "prompt_tokens": 124,
        "answer_tokens": 50,
        "first_token_ms": 200.0,
        "answer_tokens_per_second": 50.0,
        "total_ms": 1300.0,
        "context_limit": 4096,
        "context_full": False,
    }
    assert "private" not in response.text
    assert audit.digest_of("private prompt 24") not in response.text


async def test_llm_timings_limit_is_bounded(local: AsyncClient) -> None:
    for n in range(3):
        timing._append(_kept(n, provider="kaggle"))

    assert len((await local.get("/llm/timings?limit=2")).json()) == 2
    assert (await local.get("/llm/timings?limit=0")).status_code == 400
    assert (await local.get("/llm/timings?limit=201")).status_code == 400


async def test_llm_timings_empty_before_any_call(local: AsyncClient) -> None:
    response = await local.get("/llm/timings")
    assert response.status_code == 200 and response.json() == []


async def test_an_unreadable_timing_file_is_an_error_not_a_crash(local: AsyncClient) -> None:
    path = timing.timings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"unexpected": 1}) + "\n", encoding="utf-8")

    response = await local.get("/llm/timings")

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"


def test_read_last_payloads_reads_only_the_tail(tmp_path) -> None:
    from packages.llm import journal

    path = tmp_path / "timings.jsonl"
    lines = [json.dumps({"n": i, "pad": "x" * 200}) for i in range(5000)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert [p["n"] for p in journal.read_last_payloads_unlocked(path, 1)] == [4999]
    assert [p["n"] for p in journal.read_last_payloads_unlocked(path, 3)] == [4997, 4998, 4999]
    assert len(journal.read_last_payloads_unlocked(path, 10_000)) == 5000
    assert journal.read_last_payloads_unlocked(tmp_path / "absent.jsonl", 5) == []
