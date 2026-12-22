"""Calendar routes (contract §D): upload, the vault-only address, refresh, links."""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.api.routers import calendar as calendar_router
from packages.career import calendar as cal
from packages.core.models import Application, Candidate, Company, Posting, Profile, User
from packages.core.vault import Vault, generate_key

NOW = datetime(2027, 3, 10, 18, tzinfo=UTC)
SECRET = "https://calendar.example/private-abc123def/basic.ics"


def ics(*events: str) -> bytes:
    body = "".join(f"BEGIN:VEVENT\r\n{e}\r\nEND:VEVENT\r\n" for e in events)
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n{body}END:VCALENDAR\r\n".encode()


INTERVIEW = ics(
    "UID:int-1\r\nSUMMARY:Interview with Acme Labs\r\nLOCATION:Zoom\r\n"
    "DESCRIPTION:dial 555-0100\r\nDTSTART;TZID=America/Los_Angeles:20270316T100000\r\n"
    "DTEND;TZID=America/Los_Angeles:20270316T110000",
    "UID:std\r\nSUMMARY:Standup\r\nDTSTART;TZID=America/Los_Angeles:20270311T100000\r\n"
    "RRULE:FREQ=WEEKLY;COUNT=2",
)


class FakeFetcher:
    def __init__(self, payload: bytes | Exception) -> None:
        self.payload = payload
        self.urls: list[str] = []

    async def fetch(self, url: str) -> bytes:
        self.urls.append(url)
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


@pytest.fixture
def vault(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Vault:
    store = Vault(key=generate_key(), root=tmp_path / "vault")
    monkeypatch.setattr(calendar_router, "get_vault", lambda: store)
    monkeypatch.setattr(calendar_router, "_now", lambda: NOW)
    return store


@pytest.fixture
def fetcher(monkeypatch: pytest.MonkeyPatch) -> FakeFetcher:
    fake = FakeFetcher(INTERVIEW)
    monkeypatch.setattr(calendar_router, "get_fetcher", lambda: fake)
    return fake


async def _open_application(maker: async_sessionmaker[AsyncSession], company: str) -> uuid.UUID:
    suffix = uuid.uuid4().hex[:8]
    async with maker() as session:
        user = User(email=f"o-{suffix}@example.com")
        session.add(user)
        await session.flush()
        candidate = Candidate(user_id=user.id, name="Owner", email=f"o-{suffix}@example.com")
        firm = Company(name=company)
        session.add_all([candidate, firm])
        await session.flush()
        profile = Profile(candidate_id=candidate.id, label="default")
        posting = Posting(
            company_id=firm.id,
            url=f"https://x.test/{suffix}",
            title="Engineer",
            content_hash=suffix,
        )
        session.add_all([profile, posting])
        await session.flush()
        app = Application(
            candidate_id=candidate.id,
            profile_id=profile.id,
            posting_id=posting.id,
            url=posting.url,
            status="submitted",
            outcome="interview",
        )
        session.add(app)
        await session.commit()
        return app.id


async def upload(client: AsyncClient, data: bytes) -> httpx.Response:
    return await client.post("/calendar/upload", files={"file": ("cal.ics", data, "text/calendar")})


async def test_upload_stores_pt_events_without_descriptions(client: AsyncClient, vault) -> None:
    stored = await upload(client, INTERVIEW)
    assert stored.status_code == 200 and stored.json() == {"stored": 3}

    events = (await client.get("/calendar/events")).json()
    assert [e["summary"] for e in events] == ["Standup", "Interview with Acme Labs", "Standup"]
    # Weekly 10:00 PT across 2027-03-14: 18:00 UTC (PST) then 17:00 UTC (PDT).
    assert [e["starts_at"][11:16] for e in events if e["uid"] == "std"] == ["18:00", "17:00"]
    assert "555-0100" not in str(events) and all("description" not in e for e in events)

    again = await upload(client, INTERVIEW)  # re-upload replaces, never duplicates
    assert again.json() == {"stored": 3}
    assert len((await client.get("/calendar/events")).json()) == 3


async def test_bad_or_oversized_upload_is_refused(client: AsyncClient, vault) -> None:
    assert (await upload(client, b"hello")).status_code == 400
    too_big = await upload(client, b"x" * (cal.MAX_ICS_BYTES + 10))
    assert too_big.status_code == 400 and "2 MB" in too_big.json()["error"]["message"]


@pytest.mark.parametrize(
    "bad_payload",
    [
        b"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Alice\r\nEND:VCARD\r\n",
        b"",
    ],
)
async def test_non_vcalendar_preserves_existing_events_and_last_success(
    client: AsyncClient, vault: Vault, fetcher: FakeFetcher, monkeypatch, bad_payload: bytes
) -> None:
    # Seed uploaded events and confirm a bad upload preserves them.
    assert (await upload(client, INTERVIEW)).status_code == 200
    assert (await upload(client, bad_payload)).status_code == 400
    assert len((await client.get("/calendar/events")).json()) == 3

    # Clear upload events by uploading an empty valid VCALENDAR, then test URL refresh.
    await upload(client, b"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nEND:VCALENDAR\r\n")
    await client.put("/calendar/source", json={"url": SECRET})
    fetcher.payload = INTERVIEW
    first = await client.post("/calendar/refresh")
    assert first.status_code == 200 and first.json()["last_error"] is None
    first_success = first.json()["last_refreshed_at"]
    assert first_success is not None
    assert len((await client.get("/calendar/events")).json()) == 3

    later = NOW + timedelta(seconds=cal.CALENDAR_MIN_REFRESH_S)
    monkeypatch.setattr(calendar_router, "_now", lambda: later)
    fetcher.payload = bad_payload
    second = await client.post("/calendar/refresh")
    assert second.status_code == 200
    assert second.json()["last_error"] is not None
    assert second.json()["last_refreshed_at"] == first_success
    assert len((await client.get("/calendar/events")).json()) == 3


async def test_suggestion_then_confirmed_link(
    client: AsyncClient, vault, committing_sessionmaker
) -> None:
    acme = await _open_application(committing_sessionmaker, "Acme Labs")
    await upload(client, INTERVIEW)

    events = (await client.get("/calendar/events")).json()
    interview = next(e for e in events if e["uid"] == "int-1")
    assert interview["suggested_application_id"] == str(acme)
    assert interview["application_id"] is None  # nothing links without the owner
    assert all(e["suggested_application_id"] is None for e in events if e["uid"] == "std")

    linked = await client.put(
        f"/calendar/events/{interview['id']}/link", json={"application_id": str(acme)}
    )
    assert linked.status_code == 200
    assert linked.json()["application_id"] == str(acme)
    assert linked.json()["suggested_application_id"] is None

    await upload(client, INTERVIEW)  # a re-upload keeps the confirmed link
    kept = next(e for e in (await client.get("/calendar/events")).json() if e["uid"] == "int-1")
    assert kept["application_id"] == str(acme)

    unlinked = await client.put(
        f"/calendar/events/{kept['id']}/link", json={"application_id": None}
    )
    assert unlinked.json()["application_id"] is None
    missing = await client.put(
        f"/calendar/events/{uuid.uuid4()}/link", json={"application_id": None}
    )
    assert missing.status_code == 404
    bad_app = await client.put(
        f"/calendar/events/{kept['id']}/link", json={"application_id": str(uuid.uuid4())}
    )
    assert bad_app.status_code == 400


async def test_address_is_kept_only_in_the_vault(
    client: AsyncClient, vault: Vault, fetcher: FakeFetcher, caplog, tmp_path
) -> None:
    caplog.set_level(logging.DEBUG)
    assert (await client.get("/calendar/source")).json() == {
        "configured": False,
        "last_refreshed_at": None,
        "last_error": None,
    }

    saved = await client.put("/calendar/source", json={"url": SECRET})
    assert saved.status_code == 200
    assert saved.json() == {"configured": True, "last_refreshed_at": None, "last_error": None}

    refreshed = await client.post("/calendar/refresh")
    assert refreshed.status_code == 200 and refreshed.json()["last_error"] is None
    assert fetcher.urls == [SECRET]
    assert len((await client.get("/calendar/events")).json()) == 3

    for response in (saved, refreshed, await client.get("/calendar/source")):
        assert "abc123def" not in response.text
    assert "abc123def" not in caplog.text
    for path in (tmp_path / "vault").iterdir():
        assert b"abc123def" not in path.read_bytes()  # encrypted at rest

    cleared = await client.delete("/calendar/source")
    assert cleared.json()["configured"] is False
    assert cal.read_state(vault).configured is False
    for path in (tmp_path / "vault").iterdir():
        assert b"abc123def" not in path.read_bytes()  # only the cooldown is kept
    assert (await client.get("/calendar/events")).json() == []


async def test_refresh_is_throttled_and_errors_are_recorded(
    client: AsyncClient, vault: Vault, fetcher: FakeFetcher, monkeypatch
) -> None:
    assert (await client.post("/calendar/refresh")).status_code == 409  # nothing set
    await client.put("/calendar/source", json={"url": SECRET})

    fetcher.payload = cal.CalendarFetchError("The calendar address answered HTTP 500.")
    failed = await client.post("/calendar/refresh")
    assert failed.status_code == 200
    assert failed.json()["last_error"] == "The calendar address answered HTTP 500."
    assert failed.json()["last_refreshed_at"] is None

    soon = await client.post("/calendar/refresh")  # a failed attempt counts too
    assert soon.status_code == 429 and len(fetcher.urls) == 1

    later = NOW + timedelta(seconds=cal.CALENDAR_MIN_REFRESH_S)
    monkeypatch.setattr(calendar_router, "_now", lambda: later)
    fetcher.payload = INTERVIEW
    ok = await client.post("/calendar/refresh")
    assert ok.json()["last_error"] is None
    assert ok.json()["last_refreshed_at"].startswith("2027-03-10T18:30")


async def test_concurrent_refresh_only_fetches_once(
    client: AsyncClient, vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    await client.put("/calendar/source", json={"url": SECRET})
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[str] = []

    class SlowFetcher:
        async def fetch(self, url: str) -> bytes:
            calls.append(url)
            started.set()
            await release.wait()
            return INTERVIEW

    monkeypatch.setattr(calendar_router, "get_fetcher", lambda: SlowFetcher())

    first = asyncio.create_task(client.post("/calendar/refresh"))
    await asyncio.wait_for(started.wait(), timeout=2.0)
    second = await client.post("/calendar/refresh")
    release.set()
    first_resp = await first

    assert {first_resp.status_code, second.status_code} == {200, 429}
    assert len(calls) == 1


class GatedFetcher:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.urls: list[str] = []

    async def fetch(self, url: str) -> bytes:
        self.urls.append(url)
        self.started.set()
        await self.release.wait()
        return INTERVIEW


async def _refresh_while(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    *changes: Callable[[], Awaitable[None]],
) -> int:
    """Start a refresh, apply source changes mid-fetch, then let it finish."""
    gated = GatedFetcher()
    monkeypatch.setattr(calendar_router, "get_fetcher", lambda: gated)
    pending = asyncio.create_task(client.post("/calendar/refresh"))
    await asyncio.wait_for(gated.started.wait(), timeout=2.0)
    for change in changes:
        await change()
    gated.release.set()
    return (await pending).status_code


@pytest.mark.parametrize("mid_fetch", ["new_url", "delete_readd"])
async def test_refresh_discards_result_when_source_changed_mid_fetch(
    client: AsyncClient, vault: Vault, monkeypatch: pytest.MonkeyPatch, mid_fetch: str
) -> None:
    other = "https://calendar.example/private-other999/basic.ics"
    await client.put("/calendar/source", json={"url": SECRET})

    async def put_other() -> None:
        await client.put("/calendar/source", json={"url": other})

    async def delete() -> None:
        await client.delete("/calendar/source")

    async def readd() -> None:
        await client.put("/calendar/source", json={"url": SECRET})

    changes = (put_other,) if mid_fetch == "new_url" else (delete, readd)
    assert await _refresh_while(client, monkeypatch, *changes) == 200

    assert (await client.get("/calendar/events")).json() == []
    state = (await client.get("/calendar/source")).json()
    assert state["configured"] is True and state["last_refreshed_at"] is None


async def test_delete_and_readd_keeps_refresh_cooldown(
    client: AsyncClient, vault: Vault, fetcher: FakeFetcher
) -> None:
    await client.put("/calendar/source", json={"url": SECRET})
    assert (await client.post("/calendar/refresh")).status_code == 200
    await client.delete("/calendar/source")
    await client.put("/calendar/source", json={"url": SECRET})
    assert (await client.post("/calendar/refresh")).status_code == 429
    assert fetcher.urls == [SECRET]


async def test_refresh_half_second_early_and_save_keep_cooldown(
    client: AsyncClient, vault: Vault, fetcher: FakeFetcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    await client.put("/calendar/source", json={"url": SECRET})
    first = await client.post("/calendar/refresh")
    assert first.status_code == 200
    assert len(fetcher.urls) == 1

    # Saving the same or a new URL must not clear the cooldown.
    await client.put("/calendar/source", json={"url": SECRET})
    assert (await client.post("/calendar/refresh")).status_code == 429
    assert len(fetcher.urls) == 1

    other = "https://calendar.example/private-other999/basic.ics"
    await client.put("/calendar/source", json={"url": other})
    assert (await client.post("/calendar/refresh")).status_code == 429
    assert len(fetcher.urls) == 1

    # 0.5 s before the interval expires must still be refused.
    half_sec_early = NOW + timedelta(seconds=cal.CALENDAR_MIN_REFRESH_S - 0.5)
    monkeypatch.setattr(calendar_router, "_now", lambda: half_sec_early)
    assert (await client.post("/calendar/refresh")).status_code == 429
    assert len(fetcher.urls) == 1

    # Exactly at the interval boundary it is allowed again.
    on_time = NOW + timedelta(seconds=cal.CALENDAR_MIN_REFRESH_S)
    monkeypatch.setattr(calendar_router, "_now", lambda: on_time)
    ok = await client.post("/calendar/refresh")
    assert ok.status_code == 200
    assert fetcher.urls == [SECRET, other]


@pytest.mark.parametrize("stale_outcome", ["success", "failure"])
async def test_stale_reservation_finishing_after_newer_refresh_changes_nothing(
    client: AsyncClient,
    vault: Vault,
    monkeypatch: pytest.MonkeyPatch,
    stale_outcome: str,
) -> None:
    await client.put("/calendar/source", json={"url": SECRET})
    stale_ics = ics(
        "UID:stale-a\r\nSUMMARY:Stale Event A\r\nDTSTART;TZID=America/Los_Angeles:20270316T100000"
    )
    fresh_ics = ics(
        "UID:fresh-b\r\nSUMMARY:Fresh Event B\r\nDTSTART;TZID=America/Los_Angeles:20270317T100000"
    )

    a_started = asyncio.Event()
    a_release = asyncio.Event()
    call_num = 0

    class SequencedFetcher:
        async def fetch(self, url: str) -> bytes:
            nonlocal call_num
            call_num += 1
            if call_num == 1:
                a_started.set()
                await a_release.wait()
                if stale_outcome == "failure":
                    raise cal.CalendarFetchError("Stale fetch failed.")
                return stale_ics
            return fresh_ics

    monkeypatch.setattr(calendar_router, "get_fetcher", lambda: SequencedFetcher())

    # Refresh A reserves at NOW and blocks mid-fetch.
    refresh_a = asyncio.create_task(client.post("/calendar/refresh"))
    await asyncio.wait_for(a_started.wait(), timeout=2.0)

    # Cooldown elapses; Refresh B reserves and completes first.
    later = NOW + timedelta(seconds=cal.CALENDAR_MIN_REFRESH_S)
    monkeypatch.setattr(calendar_router, "_now", lambda: later)
    resp_b = await client.post("/calendar/refresh")
    assert resp_b.status_code == 200
    assert resp_b.json()["last_error"] is None
    b_refreshed_at = resp_b.json()["last_refreshed_at"]
    assert b_refreshed_at is not None

    # Refresh A finishes afterwards and must discard everything.
    a_release.set()
    resp_a = await refresh_a
    assert resp_a.status_code == 200

    events = (await client.get("/calendar/events")).json()
    assert [e["summary"] for e in events] == ["Fresh Event B"]
    state = (await client.get("/calendar/source")).json()
    assert state["last_refreshed_at"] == b_refreshed_at
    assert state["last_error"] is None

    # Cooldown from B still stands immediately after A finishes.
    too_soon = await client.post("/calendar/refresh")
    assert too_soon.status_code == 429


async def test_same_url_save_before_commit_discards_refresh_result(
    client: AsyncClient, vault: Vault, monkeypatch: pytest.MonkeyPatch
) -> None:
    await client.put("/calendar/source", json={"url": SECRET})

    async def save_same() -> None:
        resp = await client.put("/calendar/source", json={"url": SECRET})
        assert resp.status_code == 200

    assert await _refresh_while(client, monkeypatch, save_same) == 200
    assert (await client.get("/calendar/events")).json() == []
    state = (await client.get("/calendar/source")).json()
    assert state["configured"] is True and state["last_refreshed_at"] is None


async def test_same_url_save_during_commit_is_serialized_and_preserves_success(
    client: AsyncClient, vault: Vault, fetcher: FakeFetcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    await client.put("/calendar/source", json={"url": SECRET})
    original_replace = calendar_router._replace
    put_task: asyncio.Task[httpx.Response] | None = None
    put_done_before_commit: bool | None = None

    async def racing_replace(*args, **kwargs):
        nonlocal put_task, put_done_before_commit
        stored = await original_replace(*args, **kwargs)
        put_task = asyncio.create_task(client.put("/calendar/source", json={"url": SECRET}))
        await asyncio.sleep(0.05)
        put_done_before_commit = put_task.done()
        return stored

    monkeypatch.setattr(calendar_router, "_replace", racing_replace)
    refreshed = await client.post("/calendar/refresh")
    assert refreshed.status_code == 200
    assert put_task is not None
    saved = await asyncio.wait_for(put_task, timeout=2.0)
    assert saved.status_code == 200

    assert put_done_before_commit is False
    assert len((await client.get("/calendar/events")).json()) == 3
    state = (await client.get("/calendar/source")).json()
    assert state["last_refreshed_at"] is not None
    assert saved.json()["last_refreshed_at"] == state["last_refreshed_at"]


async def test_save_after_commit_preserves_same_url_and_resets_different_url(
    client: AsyncClient, vault: Vault, fetcher: FakeFetcher
) -> None:
    await client.put("/calendar/source", json={"url": SECRET})
    refreshed = await client.post("/calendar/refresh")
    assert refreshed.status_code == 200
    refreshed_at = refreshed.json()["last_refreshed_at"]
    assert refreshed_at is not None

    same = await client.put("/calendar/source", json={"url": SECRET})
    assert same.status_code == 200
    assert same.json()["last_refreshed_at"] == refreshed_at
    assert len((await client.get("/calendar/events")).json()) == 3

    other = "https://calendar.example/private-other999/basic.ics"
    different = await client.put("/calendar/source", json={"url": other})
    assert different.status_code == 200
    assert different.json()["last_refreshed_at"] is None
    assert len((await client.get("/calendar/events")).json()) == 3


async def test_address_must_be_https_and_is_not_echoed(client: AsyncClient, vault) -> None:
    plain = await client.put("/calendar/source", json={"url": "http://calendar.example/abc123def"})
    assert plain.status_code == 400 and "abc123def" not in plain.text
    junk = await client.put("/calendar/source", json={"url": "not a url abc123def"})
    assert junk.status_code == 400 and "abc123def" not in junk.text


def test_router_has_no_calendar_write_route() -> None:
    writes = {
        (method, route.path)
        for route in calendar_router.router.routes
        for method in getattr(route, "methods", set())
        if method in {"POST", "PUT", "DELETE", "PATCH"}
    }
    # Each one changes local state only: the upload, the vault entry, a link.
    assert writes == {
        ("POST", "/calendar/upload"),
        ("PUT", "/calendar/source"),
        ("DELETE", "/calendar/source"),
        ("POST", "/calendar/refresh"),
        ("PUT", "/calendar/events/{event_id}/link"),
    }


async def _refresh_with_failing_commit(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
    before_fail: Callable[[], None] | None = None,
) -> None:
    """Refresh while the commit that stores the events fails once (review 178)."""
    original_replace = calendar_router._replace

    async def replace_then_break_commit(session, *args, **kwargs):
        stored = await original_replace(session, *args, **kwargs)
        real_commit = session.commit

        async def failing_commit() -> None:
            session.commit = real_commit
            await session.rollback()
            if before_fail is not None:
                before_fail()
            raise error

        session.commit = failing_commit
        return stored

    monkeypatch.setattr(calendar_router, "_replace", replace_then_break_commit)
    # Starlette's middleware turns a cancelled handler into "No response returned."
    with pytest.raises((type(error), RuntimeError)):
        await client.post("/calendar/refresh")
    monkeypatch.setattr(calendar_router, "_replace", original_replace)


@pytest.mark.parametrize("error", [RuntimeError("commit failed"), asyncio.CancelledError()])
async def test_failed_or_cancelled_commit_records_no_success(
    client: AsyncClient,
    vault: Vault,
    fetcher: FakeFetcher,
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
) -> None:
    await client.put("/calendar/source", json={"url": SECRET})
    await _refresh_with_failing_commit(client, monkeypatch, error)
    assert (await client.get("/calendar/events")).json() == []
    assert (await client.get("/calendar/source")).json()["last_refreshed_at"] is None


async def test_failed_commit_does_not_undo_a_newer_save(
    client: AsyncClient, vault: Vault, fetcher: FakeFetcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    await client.put("/calendar/source", json={"url": SECRET})
    other = "https://calendar.example/private-newer555/basic.ics"
    await _refresh_with_failing_commit(
        client, monkeypatch, RuntimeError("commit failed"), lambda: cal.save_url(vault, other)
    )
    state = (await client.get("/calendar/source")).json()
    assert state["configured"] is True and state["last_refreshed_at"] is None
    assert cal.stored_url(vault) == other
