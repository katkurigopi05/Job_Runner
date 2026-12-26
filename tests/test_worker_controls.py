"""Tests for crawler pause/resume/stop and worker task-kind / concurrency controls."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from apps.api.deps import db_session
from apps.api.main import app
from packages.core import worker_controls
from packages.core.careers import VERIFY_CAREERS_CORRECTION_TASK_KIND
from packages.core.worker_controls import (
    ALL_WORKER_KINDS,
    load_worker_controls,
    save_worker_controls,
)


@pytest.mark.parametrize("use_override", [False, True])
def test_controls_reject_default_path_before_test_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use_override: bool
) -> None:
    # Reproduce the import/session/server window with a fake default file.
    default = tmp_path / "storage" / "worker-controls.json"
    default.parent.mkdir(exist_ok=True)
    original = '{"crawler_paused": false, "max_workers": 1}'
    default.write_text(original, encoding="utf-8")
    monkeypatch.setattr(worker_controls, "DEFAULT_CONTROLS_PATH", default)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("JOBRUNNER_WORKER_CONTROLS_TEST_DIR", str(tmp_path / "isolated"))
    if use_override:
        monkeypatch.setenv("JOBRUNNER_WORKER_CONTROLS_FILE", str(default))
    else:
        monkeypatch.delenv("JOBRUNNER_WORKER_CONTROLS_FILE", raising=False)

    with pytest.raises(RuntimeError, match="test worker controls"):
        save_worker_controls(crawler_paused=True)
    assert default.read_text(encoding="utf-8") == original


def test_worker_controls_persist_and_filter_active_kinds(tmp_path: Path, monkeypatch) -> None:
    controls_file = tmp_path / "worker-controls.json"
    monkeypatch.setenv("JOBRUNNER_WORKER_CONTROLS_FILE", str(controls_file))

    available = (*ALL_WORKER_KINDS, VERIFY_CAREERS_CORRECTION_TASK_KIND)
    initial = load_worker_controls()
    assert initial.crawler_paused is False
    assert initial.max_workers == 1
    assert initial.enabled_kinds == list(ALL_WORKER_KINDS)
    assert VERIFY_CAREERS_CORRECTION_TASK_KIND in initial.active_kinds(available)

    paused = save_worker_controls(crawler_paused=True, max_workers=4)
    assert paused.crawler_paused is True
    assert paused.max_workers == 4
    active = paused.active_kinds(available)
    assert "rescore" in active
    assert "apply" in active
    assert "inbox" in active
    assert "crawl" not in active
    assert "crawl_company" not in active
    assert "discover_company" not in active
    assert VERIFY_CAREERS_CORRECTION_TASK_KIND not in active

    subset = save_worker_controls(
        crawler_paused=False,
        enabled_kinds=["rescore", "invalid_kind"],
        max_workers=99,
    )
    assert subset.crawler_paused is False
    assert subset.enabled_kinds == ["rescore"]
    assert subset.max_workers == 8
    assert subset.active_kinds(available) == ["rescore"]


def test_controls_without_enabled_kinds_pause_sending(tmp_path: Path) -> None:
    (tmp_path / "worker-controls.json").write_text("{}", encoding="utf-8")

    controls = load_worker_controls()

    assert controls.sending_paused is True
    assert controls.settings_unreadable is True


async def test_worker_run_once_respects_enabled_kinds_and_pause(
    tmp_path: Path, monkeypatch
) -> None:
    from apps.worker import run as worker_run

    controls_file = tmp_path / "worker-controls.json"
    monkeypatch.setenv("JOBRUNNER_WORKER_CONTROLS_FILE", str(controls_file))

    save_worker_controls(enabled_kinds=[])
    assert await worker_run.run_once(worker_id="w1") is False

    save_worker_controls(
        crawler_paused=True,
        enabled_kinds=["crawl", "crawl_company", "rescore"],
    )
    captured_kinds: list[str] = []

    async def fake_claim(session, *, kinds, **_):
        captured_kinds.extend(kinds)
        return None

    fake_session = AsyncMock()
    fake_cm = AsyncMock()
    fake_cm.__aenter__.return_value = fake_session
    fake_cm.__aexit__.return_value = None
    monkeypatch.setattr(worker_run.core_db, "get_sessionmaker", lambda: lambda: fake_cm)
    monkeypatch.setattr(worker_run, "claim_task", fake_claim)

    assert await worker_run.run_once(worker_id="w1") is False
    assert captured_kinds == ["rescore"]


async def test_crawl_pause_resume_stop_and_controls_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.api.routers import crawl as crawl_router
    from packages.core import heartbeat

    controls_file = tmp_path / "worker-controls.json"
    monkeypatch.delenv("PYTEST_CURRENT_TEST")

    fake_session = AsyncMock()

    async def override_db() -> AsyncIterator[AsyncMock]:
        yield fake_session

    monkeypatch.setattr(heartbeat, "workers", AsyncMock(return_value=[]))
    monkeypatch.setattr(
        crawl_router,
        "request_crawl",
        AsyncMock(return_value=type("R", (), {"queued": object(), "waiting": 0})()),
    )
    monkeypatch.setattr(crawl_router, "cancel_pending", AsyncMock(return_value=[1, 2]))

    app.dependency_overrides[db_session] = override_db
    try:
        transport = ASGITransport(app=app, client=("127.0.0.1", 12345))
        async with AsyncClient(transport=transport, base_url="http://localhost") as client:
            pause_res = await client.post("/crawl/pause")
            assert pause_res.status_code == 200
            assert pause_res.json()["paused"] is True
            persisted = json.loads(controls_file.read_text(encoding="utf-8"))
            assert persisted["crawler_paused"] is True
            assert persisted["max_workers"] == 1

            get_res = await client.get("/crawl/controls")
            assert get_res.status_code == 200
            assert get_res.json()["crawler_paused"] is True

            put_res = await client.put(
                "/crawl/controls",
                json={"max_workers": 4, "enabled_kinds": ["crawl", "rescore"]},
            )
            assert put_res.status_code == 200
            assert put_res.json()["max_workers"] == 4
            assert put_res.json()["enabled_kinds"] == ["crawl", "rescore"]

            # A page that loaded before the owner paused sending can still change another kind.
            save_worker_controls(sending_paused=False)
            stale_controls = (await client.get("/crawl/controls")).json()
            assert "apply" in stale_controls["enabled_kinds"]
            await client.put("/crawl/controls", json={"sending_paused": True})
            toggled = await client.put(
                "/crawl/controls", json={"kind_updates": {"crawl": False, "inbox": True}}
            )
            assert toggled.status_code == 200
            assert toggled.json()["sending_paused"] is True
            assert toggled.json()["enabled_kinds"] == ["rescore", "inbox"]

            stop_res = await client.post("/crawl/stop")
            assert stop_res.status_code == 200
            assert stop_res.json()["paused"] is True
            assert stop_res.json()["cancelled"] == 4

            resume_res = await client.post("/crawl/resume")
            assert resume_res.status_code == 200
            assert resume_res.json()["queued"] is True
    finally:
        app.dependency_overrides.pop(db_session, None)
