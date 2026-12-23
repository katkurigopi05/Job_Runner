"""The live panel reads queue and GPU state without submitting inference."""

from __future__ import annotations

import asyncio
import json
import subprocess
from concurrent.futures import Future
from unittest.mock import AsyncMock

import pytest

from packages.llm import kaggle, kaggle_choice
from packages.llm import kaggle_metrics_kernel as kernel
from packages.llm.kaggle_metrics import metrics_expression
from scripts import kaggle_qwen4_helper, kaggle_qwen38_helper
from tests.test_kaggle_setup_api import dashboard as dashboard  # noqa: F401


@pytest.mark.parametrize("shared", [True, False])
def test_running_queued_and_finished_are_counted_separately(shared):
    if shared:
        agents = kaggle_qwen4_helper.Agents(None)
        request_type = kaggle_qwen4_helper.Request
    else:
        agents = kaggle_qwen38_helper.Agents(None, None)
        request_type = kaggle_qwen38_helper.Request

    chat = request_type("assistant", [1, 2], 100, 0.0)
    finished = request_type("resume", [1], 100, 0.0)
    waiting = request_type("resume", [1], 100, 0.0)
    expired = request_type("resume", [1], 100, 0.0)
    chat.future = Future()
    finished.future = Future()
    finished.future.set_result({"text": "private answer"})
    expired.created -= 301
    agents.requests.update(chat=chat, finished=finished, waiting=waiting, expired=expired)
    if shared:
        agents.running = (chat, finished)
    else:
        agents.chat.request = chat
        slot = kaggle_qwen38_helper.Slot(None)
        slot.request = finished
        agents.rewrites.append(slot)
    helper = type("Helper", (), {"submit": agents.submit})

    snapshot = kernel.queue_snapshot(helper)

    assert snapshot is not None
    assert snapshot["active_requests"] == 1
    assert snapshot["active_chat"] == 1
    assert snapshot["active_resume"] == 0
    assert snapshot["queued_requests"] == 1
    assert snapshot["reserved_context_tokens"] == 102
    assert snapshot["oldest_queue_ms"] >= 0
    assert waiting.future is None and finished.response is None
    assert list(agents.requests) == ["chat", "finished", "waiting", "expired"]


def test_the_coding_agents_requests_are_counted_with_the_others():
    agents = kaggle_qwen4_helper.Agents(None)
    agent = kaggle_qwen4_helper.Request("agent", [1, 2], 100, 0.0, body=b"{}")
    agent.future = Future()
    agents.requests["agent"], agents.running = agent, (agent,)

    snapshot = kernel.queue_snapshot(type("Helper", (), {"submit": agents.submit}))

    assert snapshot is not None
    assert (snapshot["active_requests"], snapshot["active_agent"]) == (1, 1)
    assert snapshot["reserved_context_tokens"] == 102


def test_kernel_expression_reads_gpu_values_even_without_a_known_queue(monkeypatch):
    def nvidia_smi(args, *, capture_output, text, timeout, check):
        assert args[0] == "nvidia-smi" and timeout == 1 and check
        return subprocess.CompletedProcess(
            args, 0, stdout="0, 0, 1024, 15360, N/A\n1, 79, 9512, 15360, 48"
        )

    monkeypatch.setattr(subprocess, "run", nvidia_smi)
    notebook = {}
    snapshot = json.loads(eval(metrics_expression("configured_helper"), notebook))

    # /proc exists on Linux CI and not on a Mac; either way only these numbers.
    host = snapshot.pop("host")
    assert host is None or set(host) == {"cpu_pct", "ram_used_mib", "ram_total_mib", "uptime_s"}
    assert snapshot == {
        "queue": None,
        "gpus": [
            {
                "index": 0,
                "utilization_pct": 0,
                "used_mib": 1024,
                "total_mib": 15360,
                "temperature_c": None,
            },
            {
                "index": 1,
                "utilization_pct": 79,
                "used_mib": 9512,
                "total_mib": 15360,
                "temperature_c": 48,
            },
        ],
    }
    assert "snapshot" not in notebook


def test_failed_gpu_query_returns_no_devices(monkeypatch):
    def unavailable(*args, **kwargs):
        raise subprocess.TimeoutExpired("nvidia-smi", 1)

    monkeypatch.setattr(subprocess, "run", unavailable)
    assert kernel.gpu_snapshot() == []


async def test_metrics_endpoint_exposes_only_numeric_snapshot(dashboard, monkeypatch):
    client, _ = dashboard
    kaggle_choice.save_choice(kaggle.QWEN4_MODEL)
    sample = {
        "queue": {
            "active_requests": 1,
            "active_chat": 0,
            "active_resume": 1,
            "queued_requests": 2,
            "oldest_queue_ms": 276,
            "reserved_context_tokens": 2611,
            "prompt": "private prompt",
        },
        "gpus": [{"index": 0, "utilization_pct": 80, "used_mib": 9000, "total_mib": 15360}],
        "server_url": "synthetic-credential",
    }
    exchange = AsyncMock(return_value=sample)
    monkeypatch.setattr(kaggle.KaggleProvider, "_exchange", exchange)

    response = await client.get("/chat/kaggle/metrics")

    assert response.status_code == 200
    assert response.json()["queue"]["reserved_context_tokens"] == 2611
    assert response.json()["shared_context"] is True
    assert "private prompt" not in response.text and "synthetic-credential" not in response.text
    exchange.assert_awaited_once_with(
        metrics_expression(kaggle.HELPERS[kaggle.QWEN4_MODEL]), timeout=5
    )

    sample["gpus"][0]["utilization_pct"] = "untrusted text"
    assert (await client.get("/chat/kaggle/metrics")).json() is None


async def test_metrics_endpoint_pauses_during_model_setup(dashboard, monkeypatch):
    from apps.api.routers import kaggle as api

    client, _ = dashboard
    finish = asyncio.Event()
    setup = asyncio.create_task(finish.wait())
    monkeypatch.setattr(api, "_setup_task", setup)
    exchange = AsyncMock()
    monkeypatch.setattr(kaggle.KaggleProvider, "_exchange", exchange)
    try:
        assert (await client.get("/chat/kaggle/metrics")).json() is None
        exchange.assert_not_awaited()
    finally:
        finish.set()
        await setup
