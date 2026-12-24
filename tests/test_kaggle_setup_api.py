"""The dashboard starts setup once, polls progress, and never exposes credentials."""

from __future__ import annotations

import asyncio
import threading
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from apps.api.errors import register_error_handlers
from apps.api.middleware import LocalhostOnlyMiddleware
from apps.api.routers import kaggle as api
from packages.llm import admission
from packages.llm.kaggle import DEFAULT_MODEL, Connection, ConnectionFailure, KaggleStatus
from packages.llm.kaggle_connection import save_connection
from tests.test_model_admission import report_for

SERVER = "https://kkb-production.jupyter-proxy.kaggle.net/k/123/synthetic-credential/proxy"
KERNEL = UUID("00000000-0000-4000-8000-000000000001")


@pytest.fixture
async def dashboard(tmp_path, monkeypatch):
    path = tmp_path / "connection.json"
    save_connection(Connection(server_url=SecretStr(SERVER), kernel_id=KERNEL), path)
    monkeypatch.setattr(api, "connection_path", lambda: path)
    monkeypatch.setattr(admission, "report_directory", lambda: tmp_path / "admission")
    monkeypatch.setattr(api, "run_entry_test", AsyncMock(return_value=report_for()))
    monkeypatch.setattr(api, "_setup_task", None)
    monkeypatch.setattr(api, "_setup_status", api.SetupStatus())
    monkeypatch.setattr(api.kaggle_setup, "Session", lambda url: url)
    monkeypatch.setattr(
        api.KaggleProvider,
        "health",
        AsyncMock(return_value=KaggleStatus(state="ready", detail="Ready")),
    )
    app = FastAPI()
    app.add_middleware(LocalhostOnlyMiddleware)
    register_error_handlers(app)
    app.include_router(api.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
        yield client, path
    if api._setup_task is not None:
        await asyncio.wait_for(api._setup_task, timeout=5)


async def test_button_starts_setup_once_and_reports_progress(dashboard, monkeypatch, caplog):
    client, path = dashboard
    release = threading.Event()
    started = threading.Event()
    calls = []

    async def setup(session, saved, destination, *, say, model):
        calls.append((session, saved, destination))
        say("Installing the helper...")
        say("  Installed synthetic-credential")  # raw kernel output is withheld
        started.set()
        assert release.wait(timeout=5)
        return "ready"

    monkeypatch.setattr(api.kaggle_setup, "setup", setup)
    initial = await client.post("/chat/kaggle/setup")
    assert initial.status_code == 202 and initial.json()["running"]
    try:
        assert await asyncio.to_thread(started.wait, 2)
        progress = await client.get("/chat/kaggle/setup")
        assert progress.json()["running"]
        assert progress.json()["detail"] == "Installing the helper..."
        duplicate = await client.post("/chat/kaggle/setup")
        assert duplicate.status_code == 202
        reconnect = await client.post("/chat/kaggle/connect", json={"server_url": SERVER})
        assert reconnect.status_code == 409
        assert len(calls) == 1
    finally:
        release.set()
        await asyncio.wait_for(api._setup_task, timeout=5)
    complete = await client.get("/chat/kaggle/setup")
    assert not complete.json()["running"]
    assert complete.json()["connection"]["state"] == "ready"
    assert calls[0][2] == path
    assert calls[0][1].kernel_id == KERNEL
    assert "synthetic-credential" not in initial.text + progress.text + complete.text + caplog.text


@pytest.mark.parametrize("failure", [RuntimeError(SERVER), ConnectionFailure("expired")])
async def test_failed_setup_is_private_and_can_be_retried(dashboard, monkeypatch, failure):
    client, path = dashboard
    before = path.read_bytes()
    setup = AsyncMock(side_effect=failure)
    monkeypatch.setattr(api.kaggle_setup, "setup", setup)
    await client.post("/chat/kaggle/setup")
    await asyncio.wait_for(api._setup_task, timeout=5)
    result = await client.get("/chat/kaggle/setup")
    assert not result.json()["running"]
    assert result.json()["error"]
    assert "synthetic-credential" not in result.text
    assert path.read_bytes() == before
    setup.side_effect = None
    setup.return_value = "ready"
    assert (await client.post("/chat/kaggle/setup")).status_code == 202
    await asyncio.wait_for(api._setup_task, timeout=5)
    assert (await client.get("/chat/kaggle/setup")).json()["connection"]["state"] == "ready"


async def test_setup_without_saved_connection_does_not_run(dashboard, monkeypatch):
    client, path = dashboard
    path.unlink()
    setup = AsyncMock()
    monkeypatch.setattr(api.kaggle_setup, "setup", setup)
    result = await client.post("/chat/kaggle/setup")
    assert result.status_code == 400
    setup.assert_not_called()


async def test_foreign_origin_cannot_start_setup(dashboard, monkeypatch):
    client, _ = dashboard
    setup = AsyncMock()
    monkeypatch.setattr(api.kaggle_setup, "setup", setup)
    result = await client.post("/chat/kaggle/setup", headers={"Origin": "https://example.test"})
    assert result.status_code == 401
    setup.assert_not_called()


async def test_missing_dataset_reports_configuration_without_leaking_exception(
    dashboard, monkeypatch
):
    from packages.llm.kaggle_qwen27 import DATASET_REQUIRED, DatasetNotConfigured

    client, path = dashboard
    before = path.read_bytes()
    monkeypatch.setattr(
        api.kaggle_setup, "setup", AsyncMock(side_effect=DatasetNotConfigured(SERVER))
    )
    assert (await client.post("/chat/kaggle/setup")).status_code == 202
    await asyncio.wait_for(api._setup_task, timeout=5)
    result = (await client.get("/chat/kaggle/setup")).json()
    assert not result["running"]
    assert result["error"] == DATASET_REQUIRED
    assert "synthetic-credential" not in str(result)
    assert path.read_bytes() == before


async def test_ready_model_is_tested_once_and_verdicts_are_shown(dashboard, monkeypatch):
    client, _ = dashboard
    monkeypatch.setattr(api.kaggle_setup, "setup", AsyncMock())
    started = asyncio.Event()
    release = asyncio.Event()

    async def run(provider):
        started.set()
        await release.wait()
        return report_for()

    entry = AsyncMock(side_effect=run)
    monkeypatch.setattr(api, "run_entry_test", entry)
    await client.post("/chat/kaggle/setup")
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        progress = (await client.get("/chat/kaggle/setup")).json()
        assert progress["running"] and progress["detail"] == "Testing the model…"
        models = (await client.get("/chat/kaggle/models")).json()["models"]
        assert set(models[0]["verdicts"].values()) == {"untested"}
        assert api._setup_task is not None and not api._setup_task.cancelled()
    finally:
        release.set()
        await asyncio.wait_for(api._setup_task, timeout=5)

    models = (await client.get("/chat/kaggle/models")).json()["models"]
    assert models[0]["verdicts"] == {"writing": "failed", "answers": "passed", "typed": "passed"}
    assert set(models[1]["verdicts"].values()) == {"untested"}

    await client.post("/chat/kaggle/setup")
    await asyncio.wait_for(api._setup_task, timeout=5)
    entry.assert_awaited_once()


@pytest.mark.parametrize(
    "failure", [TimeoutError(), ConnectionFailure("expired"), report_for(errors=1)]
)
async def test_entry_test_errors_keep_the_model_ready_without_a_report(
    dashboard, monkeypatch, failure
):
    client, _ = dashboard
    monkeypatch.setattr(api.kaggle_setup, "setup", AsyncMock())
    entry = (
        AsyncMock(side_effect=failure)
        if isinstance(failure, Exception)
        else AsyncMock(return_value=failure)
    )
    monkeypatch.setattr(api, "run_entry_test", entry)
    for _ in range(2):
        await client.post("/chat/kaggle/setup")
        await asyncio.wait_for(api._setup_task, timeout=5)
        result = (await client.get("/chat/kaggle/setup")).json()
        assert result["connection"]["state"] == "ready"
        assert not result["running"] and result["error"] is None
        assert admission.verdict(DEFAULT_MODEL, "writing") == "untested"
    assert entry.await_count == 2


async def test_a_model_that_is_not_ready_is_not_tested(dashboard, monkeypatch):
    client, _ = dashboard
    monkeypatch.setattr(api.kaggle_setup, "setup", AsyncMock())
    monkeypatch.setattr(
        api.KaggleProvider,
        "health",
        AsyncMock(return_value=KaggleStatus(state="model_not_ready", detail="Loading")),
    )
    await client.post("/chat/kaggle/setup")
    await asyncio.wait_for(api._setup_task, timeout=5)
    api.run_entry_test.assert_not_awaited()


@pytest.mark.parametrize("state", ["expired", "unreachable", "kernel_missing", "helper_missing"])
async def test_bridge_lost_during_entry_test_reports_connection_error(
    dashboard, monkeypatch, state
):
    client, _ = dashboard
    monkeypatch.setattr(api.kaggle_setup, "setup", AsyncMock())
    health = AsyncMock(return_value=KaggleStatus(state="ready", detail="Ready"))
    monkeypatch.setattr(api.KaggleProvider, "health", health)

    async def run(provider):
        health.return_value = KaggleStatus(state=state, detail=api.DETAILS[state])
        return report_for()

    entry = AsyncMock(side_effect=run)
    monkeypatch.setattr(api, "run_entry_test", entry)
    await client.post("/chat/kaggle/setup")
    await asyncio.wait_for(api._setup_task, timeout=5)

    result = (await client.get("/chat/kaggle/setup")).json()
    entry.assert_awaited_once()
    assert not result["running"]
    assert result["error"] == api.DETAILS[state]
    assert result["connection"] is None
    assert set(admission.verdicts(DEFAULT_MODEL).values()) == {"untested"}
