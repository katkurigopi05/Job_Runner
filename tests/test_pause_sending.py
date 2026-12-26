"""Pause sending: nothing is sent while it is on, and each waiting job goes once after."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest
from httpx import AsyncClient

from apps.api.routers import crawl
from apps.worker import apply_job
from apps.worker import run as worker_run
from packages.ats.base import FillReport, Receipt
from packages.core.worker_controls import (
    ALL_WORKER_KINDS,
    load_worker_controls,
    save_worker_controls,
)
from tests.approving import approve

URL = "https://boards.greenhouse.io/contoso/jobs/{}"


class _Site:
    """A stand-in site: counts what is sent, and acts while a form is being filled."""

    name = "greenhouse"

    def __init__(self) -> None:
        self.filled: list[str] = []
        self.sent: list[str] = []
        self.while_filling: Callable[[], object] = lambda: None

    async def submit(self, page: object) -> Receipt:
        self.sent.append(str(page))
        return Receipt(submitted=True, ats=self.name, url=str(page), confirmation_text="Received")


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> _Site:
    fake = _Site()

    async def pipeline(session, application, candidate, profile):
        fake.filled.append(application.url)
        fake.while_filling()
        await apply_job._decide(session, application, profile, FillReport(), fake, application.url)

    async def no_screenshot(*_: object) -> None:
        return None

    monkeypatch.setattr(apply_job, "_run_pipeline", pipeline)
    monkeypatch.setattr(apply_job, "_capture", no_screenshot)
    return fake


async def _drain(limit: int = 10) -> int:
    for done in range(limit):
        if not await worker_run.run_once(worker_id="pause-worker"):
            return done
    return limit


async def _pause(client: AsyncClient, paused: bool) -> None:
    response = await client.put("/crawl/controls", json={"sending_paused": paused})
    assert response.status_code == 200
    assert response.json()["sending_paused"] is paused


async def _parked(client: AsyncClient, candidate: dict[str, str], number: int) -> str:
    """An application filled once and waiting for the owner."""
    created = await client.post("/applications", json={**candidate, "url": URL.format(number)})
    application_id = created.json()["id"]
    assert await _drain() == 1
    assert await _status(client, application_id) == "needs_review"
    return application_id


async def _status(client: AsyncClient, application_id: str) -> str:
    return (await client.get(f"/applications/{application_id}")).json()["status"]


def test_the_switch_is_the_apply_kind_and_leaves_the_other_controls() -> None:
    save_worker_controls(crawler_paused=True, enabled_kinds=["apply", "rescore"], max_workers=3)

    paused = save_worker_controls(sending_paused=True)
    assert (paused.sending_paused, paused.enabled_kinds) == (True, ["rescore"])
    assert (paused.crawler_paused, paused.max_workers) == (True, 3)
    assert load_worker_controls().sending_paused is True

    resumed = save_worker_controls(sending_paused=False)
    assert sorted(resumed.enabled_kinds) == ["apply", "rescore"]
    assert save_worker_controls(enabled_kinds=list(ALL_WORKER_KINDS)).sending_paused is False


async def test_a_pause_that_was_not_stored_is_an_error(
    client: AsyncClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unwritten = save_worker_controls(sending_paused=False)
    monkeypatch.setattr(crawl, "save_worker_controls", lambda **_: unwritten)

    response = await client.put("/crawl/controls", json={"sending_paused": True})

    assert response.status_code == 500
    assert "not saved" in response.json()["error"]["message"]


@pytest.mark.parametrize(
    "content", [b"{half a fi", b"\xff\xfe", b"[]", b'{"enabled_kinds": "apply"}']
)
async def test_an_unreadable_controls_file_pauses_sending_until_the_switch_is_turned(
    client: AsyncClient, complete_candidate: dict[str, str], site: _Site, content: bytes
) -> None:
    controls_file = Path(os.environ["JOBRUNNER_WORKER_CONTROLS_FILE"])
    controls_file.unlink(missing_ok=True)
    never_set = (await client.get("/crawl/controls")).json()
    assert (never_set["sending_paused"], never_set["settings_unreadable"]) == (False, False)

    controls_file.write_bytes(content)
    await client.post("/applications", json={**complete_candidate, "url": URL.format(5)})

    unread = (await client.get("/crawl/controls")).json()
    assert (unread["sending_paused"], unread["settings_unreadable"]) == (True, True)
    assert unread["enabled_kinds"] == [kind for kind in ALL_WORKER_KINDS if kind != "apply"]
    assert unread["crawler_paused"] is False
    assert await _drain() == 0
    assert site.filled == []

    await _pause(client, False)
    stored = load_worker_controls()
    assert (stored.sending_paused, stored.settings_unreadable) == (False, False)
    assert sorted(stored.enabled_kinds) == sorted(ALL_WORKER_KINDS)
    assert await _drain() == 1


async def test_nothing_new_starts_while_paused(
    client: AsyncClient, complete_candidate: dict[str, str], site: _Site
) -> None:
    await _pause(client, True)
    created = await client.post("/applications", json={**complete_candidate, "url": URL.format(1)})
    assert await _drain() == 0
    assert site.filled == []
    assert await _status(client, created.json()["id"]) == "queued"


async def test_approved_while_paused_waits_and_goes_once(
    client: AsyncClient, complete_candidate: dict[str, str], site: _Site
) -> None:
    application_id = await _parked(client, complete_candidate, 2)
    await _pause(client, True)

    assert (await approve(client, f"/applications/{application_id}")).status_code == 200
    assert await _drain() == 0
    assert site.sent == []

    await _pause(client, False)
    assert await _drain() == 1
    assert await _drain() == 0
    assert site.sent == [URL.format(2)]
    assert await _status(client, application_id) == "submitted"


async def test_paused_while_a_form_is_filled_stops_before_the_click_and_goes_once(
    client: AsyncClient, complete_candidate: dict[str, str], site: _Site
) -> None:
    ids = [await _parked(client, complete_candidate, number) for number in (3, 4)]
    for application_id in ids:
        assert (await approve(client, f"/applications/{application_id}")).status_code == 200
    site.filled.clear()
    site.while_filling = lambda: save_worker_controls(sending_paused=True)

    # The first is being filled when the pause is pressed; the second never starts.
    assert await _drain() == 1
    assert site.filled == [URL.format(3)]
    assert site.sent == []
    assert [await _status(client, application_id) for application_id in ids] == ["running"] * 2
    first = (await client.get(f"/applications/{ids[0]}")).json()
    assert first["review"]["owner_approved"] is True

    site.while_filling = lambda: None
    await _pause(client, False)
    assert await _drain() == 2
    assert await _drain() == 0
    assert sorted(site.sent) == [URL.format(3), URL.format(4)]
    assert [await _status(client, application_id) for application_id in ids] == ["submitted"] * 2
