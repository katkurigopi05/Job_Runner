"""Calendar parsing in Pacific Time (contract §D): no DB, no network."""

import asyncio
import logging
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
import structlog

from packages.career import calendar as cal
from packages.career.contracts import CALENDAR_MIN_REFRESH_S, MAX_ICS_BYTES
from packages.core.vault import Vault, generate_key

PT = ZoneInfo("America/Los_Angeles")


def ics(*events: str) -> bytes:
    body = "".join(f"BEGIN:VEVENT\r\n{e.strip()}\r\nEND:VEVENT\r\n" for e in events)
    return (
        f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//t//EN\r\n{body}END:VCALENDAR\r\n".encode()
    )


def ev(*lines: str) -> str:
    return "\r\n".join(lines)


def local(event: cal.ParsedEvent) -> datetime:
    return event.starts_at.astimezone(PT)


@pytest.mark.parametrize(
    ("now", "first", "change_day"),
    [
        (datetime(2027, 3, 1, 12, tzinfo=UTC), "20270301T100000", date(2027, 3, 14)),
        (datetime(2027, 10, 25, 12, tzinfo=UTC), "20271025T100000", date(2027, 11, 7)),
    ],
)
def test_weekly_ten_am_stays_ten_am_across_dst_change(
    now: datetime, first: str, change_day: date
) -> None:
    # Arrange: a weekly 10:00 PT meeting on the day of the change (both are Sundays).
    data = ics(
        ev(
            "UID:weekly",
            "SUMMARY:Standup",
            f"DTSTART;TZID=America/Los_Angeles:{first}",
            "DTEND;TZID=America/Los_Angeles:" + first[:9] + "103000",
            "RRULE:FREQ=DAILY",
        )
    )

    # Act
    events = cal.parse_ics(data, now)

    # Assert: every occurrence is 10:00-10:30 PT, the offset flips on the change day.
    assert all((local(e).hour, local(e).minute) == (10, 0) for e in events)
    assert all(
        e.ends_at is not None and e.ends_at - e.starts_at == timedelta(minutes=30) for e in events
    )
    on_day = next(e for e in events if local(e).date() == change_day)
    before = next(e for e in events if local(e).date() == change_day - timedelta(days=1))
    assert on_day.starts_at.utcoffset() == timedelta(0)  # stored as UTC
    assert local(on_day).utcoffset() != local(before).utcoffset()
    assert {local(on_day).tzname(), local(before).tzname()} == {"PST", "PDT"}


def test_floating_time_is_read_as_pacific() -> None:
    data = ics(ev("UID:f", "SUMMARY:Lunch", "DTSTART:20270320T120000"))
    [event] = cal.parse_ics(data, datetime(2027, 3, 10, tzinfo=UTC))
    assert event.starts_at == datetime(2027, 3, 20, 19, tzinfo=UTC)  # 12:00 PDT
    assert event.ends_at is None


def test_zoned_time_is_that_instant() -> None:
    data = ics(ev("UID:z", "SUMMARY:Call", "DTSTART:20270320T170000Z"))
    [event] = cal.parse_ics(data, datetime(2027, 3, 10, tzinfo=UTC))
    assert local(event).hour == 10


def test_all_day_event_stays_its_pacific_date() -> None:
    # 2027-03-20 00:00 PT is 07:00 UTC; a naive UTC reading would show the 19th.
    data = ics(
        ev("UID:a", "SUMMARY:Offsite", "DTSTART;VALUE=DATE:20270320", "DTEND;VALUE=DATE:20270322")
    )
    [event] = cal.parse_ics(data, datetime(2027, 3, 10, tzinfo=UTC))
    assert event.all_day and event.all_day_date == date(2027, 3, 20)
    assert local(event) == datetime(2027, 3, 20, tzinfo=PT)
    assert event.ends_at is not None and event.ends_at.astimezone(PT).date() == date(2027, 3, 22)


def test_all_day_on_dst_change_day_is_not_shifted() -> None:
    data = ics(ev("UID:d", "SUMMARY:Holiday", "DTSTART;VALUE=DATE:20271107"))
    [event] = cal.parse_ics(data, datetime(2027, 11, 1, tzinfo=UTC))
    assert event.all_day_date == date(2027, 11, 7)
    assert local(event).date() == date(2027, 11, 7)


def test_window_is_sixty_days_from_today_in_pacific() -> None:
    data = ics(
        ev(
            "UID:w",
            "SUMMARY:Gym",
            "DTSTART;TZID=America/Los_Angeles:20270101T070000",
            "RRULE:FREQ=DAILY",
        )
    )
    # 2027-01-10 03:00 UTC is still 2027-01-09 in PT.
    events = cal.parse_ics(data, datetime(2027, 1, 10, 3, tzinfo=UTC))
    days = [local(e).date() for e in events]
    assert days[0] == date(2027, 1, 9)
    assert days[-1] == date(2027, 3, 9)
    assert len(days) == 60


def test_exdate_until_and_override_are_honoured() -> None:
    data = ics(
        ev(
            "UID:r",
            "SUMMARY:Sync",
            "DTSTART;TZID=America/Los_Angeles:20270301T090000",
            "RRULE:FREQ=WEEKLY;UNTIL=20270330T000000Z",
            "EXDATE;TZID=America/Los_Angeles:20270308T090000",
        ),
        ev(
            "UID:r",
            "SUMMARY:Sync (moved)",
            "RECURRENCE-ID;TZID=America/Los_Angeles:20270315T090000",
            "DTSTART;TZID=America/Los_Angeles:20270315T140000",
        ),
    )
    events = cal.parse_ics(data, datetime(2027, 2, 28, tzinfo=UTC))
    assert [(local(e).day, local(e).hour, e.summary) for e in events] == [
        (1, 9, "Sync"),
        (15, 14, "Sync (moved)"),
        (22, 9, "Sync"),
        (29, 9, "Sync"),
    ]


def test_descriptions_and_attendees_are_not_kept() -> None:
    data = ics(
        ev(
            "UID:p",
            "SUMMARY:Interview with Acme",
            "LOCATION:Zoom",
            "DESCRIPTION:secret dial-in 12345",
            "ATTENDEE:mailto:recruiter@acme.test",
            "DTSTART:20270320T170000Z",
        )
    )
    [event] = cal.parse_ics(data, datetime(2027, 3, 10, tzinfo=UTC))
    assert set(vars(event)) == {
        "uid",
        "summary",
        "location",
        "starts_at",
        "ends_at",
        "all_day",
        "all_day_date",
    }
    assert "secret" not in repr(event) and "recruiter" not in repr(event)
    assert event.location == "Zoom"


def test_bad_and_oversized_files_are_refused() -> None:
    with pytest.raises(cal.CalendarParseError):
        cal.parse_ics(b"not a calendar", datetime(2027, 1, 1, tzinfo=UTC))
    with pytest.raises(cal.CalendarParseError):
        cal.parse_ics(b"x" * (MAX_ICS_BYTES + 1), datetime(2027, 1, 1, tzinfo=UTC))


@pytest.mark.parametrize(
    "payload",
    [
        b"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Alice\r\nEND:VCARD\r\n",
        b"",
        b"   \r\n",
    ],
)
def test_non_vcalendar_payloads_are_refused(payload: bytes) -> None:
    with pytest.raises(cal.CalendarParseError):
        cal.parse_ics(payload, datetime(2027, 1, 1, tzinfo=UTC))


def test_suggestion_prefers_the_longest_whole_word_company() -> None:
    acme, acme_labs, ai = uuid4(), uuid4(), uuid4()
    companies = [(acme, "Acme"), (acme_labs, "Acme Labs"), (ai, "AI")]
    assert cal.suggest_application("Interview with Acme Labs", companies) == acme_labs
    assert cal.suggest_application("acme onsite", companies) == acme
    assert cal.suggest_application("Acmeville picnic", companies) is None
    assert cal.suggest_application("Dentist", companies) is None


def test_fetcher_has_no_write_method() -> None:
    public = {name for name in dir(cal.IcalFetcher) if not name.startswith("_")}
    assert public == {"fetch"}
    source = Path(cal.__file__).read_text(encoding="utf-8")
    assert set(re.findall(r"client\.(\w+)\(", source)) == {"stream"}
    assert re.findall(r'client\.stream\("(\w+)"', source) == ["GET"]
    for verb in ('"POST"', '"PUT"', '"PATCH"', '"DELETE"'):
        assert verb not in source


async def test_fetch_errors_never_name_the_address() -> None:
    secret = "https://calendar.example/private-abc123/basic.ics"

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot connect to {request.url}")

    with pytest.raises(cal.CalendarFetchError) as caught:
        await cal.IcalFetcher(httpx.MockTransport(refuse)).fetch(secret)
    assert "abc123" not in str(caught.value) and caught.value.__cause__ is None

    fetcher = cal.IcalFetcher(httpx.MockTransport(lambda r: httpx.Response(404)))
    with pytest.raises(cal.CalendarFetchError, match="HTTP 404"):
        await fetcher.fetch(secret)

    big = cal.IcalFetcher(
        httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * (MAX_ICS_BYTES + 1)))
    )
    with pytest.raises(cal.CalendarFetchError, match="2 MB"):
        await big.fetch(secret)


async def test_fetch_never_logs_the_address(caplog: pytest.LogCaptureFixture) -> None:
    secret = "https://calendar.example/private-secret-token/basic.ics"
    host_path = "calendar.example/private-secret-token/basic.ics"
    ok_body = ics(ev("UID:ok", "SUMMARY:Call", "DTSTART:20270320T170000Z"))

    def emit_httpcore_debug(request: httpx.Request) -> None:
        logging.getLogger("httpcore.http11").debug(
            "send_request_headers.started request=%r", request.url
        )

    def handle_ok(request: httpx.Request) -> httpx.Response:
        emit_httpcore_debug(request)
        return httpx.Response(200, content=ok_body)

    def handle_404(request: httpx.Request) -> httpx.Response:
        emit_httpcore_debug(request)
        return httpx.Response(404)

    def handle_timeout(request: httpx.Request) -> httpx.Response:
        emit_httpcore_debug(request)
        raise httpx.ReadTimeout(f"timed out reading {request.url}")

    def handle_oversized(request: httpx.Request) -> httpx.Response:
        emit_httpcore_debug(request)
        return httpx.Response(200, content=b"x" * (MAX_ICS_BYTES + 1))

    with caplog.at_level(logging.DEBUG):
        assert await cal.IcalFetcher(httpx.MockTransport(handle_ok)).fetch(secret) == ok_body
        with pytest.raises(cal.CalendarFetchError, match="HTTP 404"):
            await cal.IcalFetcher(httpx.MockTransport(handle_404)).fetch(secret)
        with pytest.raises(cal.CalendarFetchError):
            await cal.IcalFetcher(httpx.MockTransport(handle_timeout)).fetch(secret)
        with pytest.raises(cal.CalendarFetchError, match="2 MB"):
            await cal.IcalFetcher(httpx.MockTransport(handle_oversized)).fetch(secret)

    logged = "\n".join([caplog.text, *(r.getMessage() for r in caplog.records)])
    assert secret not in logged
    assert host_path not in logged
    assert "private-secret-token" not in logged


def test_source_state_lives_in_the_vault(tmp_path) -> None:
    vault = Vault(key=generate_key(), root=tmp_path / "vault")
    assert cal.read_state(vault).configured is False

    cal.save_url(vault, "https://calendar.example/private-abc123/basic.ics")
    now = datetime(2027, 1, 1, tzinfo=UTC)
    assert cal.seconds_until_refresh(cal.read_state(vault), now) == 0
    cal.record_attempt(vault, now, ok=True)

    state = cal.read_state(vault)
    assert state.configured and state.last_refreshed_at == now and state.last_error is None
    assert (
        cal.seconds_until_refresh(state, now + timedelta(seconds=60)) == CALENDAR_MIN_REFRESH_S - 60
    )
    assert b"abc123" not in next((tmp_path / "vault").iterdir()).read_bytes()

    cal.record_attempt(vault, now + timedelta(hours=1), ok=False, error="HTTP 500")
    state = cal.read_state(vault)
    assert state.last_refreshed_at == now and state.last_error == "HTTP 500"

    cal.clear_url(vault)
    assert cal.read_state(vault).configured is False


def test_seconds_until_refresh_does_not_truncate() -> None:
    now = datetime(2027, 1, 1, tzinfo=UTC)
    state = cal.SourceState(
        configured=True, last_refreshed_at=now, last_attempt_at=now, last_error=None
    )
    half_sec_early = now + timedelta(seconds=CALENDAR_MIN_REFRESH_S - 0.5)
    assert cal.seconds_until_refresh(state, half_sec_early) == 1
    assert cal.seconds_until_refresh(state, now + timedelta(seconds=CALENDAR_MIN_REFRESH_S)) == 0


def test_save_url_preserves_refresh_cooldown(tmp_path) -> None:
    vault = Vault(key=generate_key(), root=tmp_path / "vault")
    now = datetime(2027, 1, 1, tzinfo=UTC)
    cal.save_url(vault, "https://calendar.example/first/basic.ics")
    cal.record_attempt(vault, now, ok=True)

    cal.save_url(vault, "https://calendar.example/first/basic.ics")
    same_state = cal.read_state(vault)
    assert same_state.last_attempt_at == now
    assert cal.seconds_until_refresh(same_state, now + timedelta(seconds=60)) > 0

    cal.save_url(vault, "https://calendar.example/second/basic.ics")
    new_state = cal.read_state(vault)
    assert new_state.last_attempt_at == now
    assert cal.seconds_until_refresh(new_state, now + timedelta(seconds=60)) > 0


async def test_fetch_silences_only_its_own_http_logs(caplog: pytest.LogCaptureFixture) -> None:
    secret = "https://calendar.example/private-overlap-token/basic.ics"
    entered = asyncio.Event()
    release = asyncio.Event()
    levels_before = {n: logging.getLogger(n).level for n in ("httpx", "httpcore")}
    levels_during: dict[str, int] = {}

    async def slow(request: httpx.Request) -> httpx.Response:
        logging.getLogger("httpcore.http11").debug("request=%r", request.url)
        entered.set()
        await release.wait()
        logging.getLogger("httpx").info("HTTP Request: GET %s", request.url)
        return httpx.Response(200, content=ics(ev("UID:o", "DTSTART:20270320T170000Z")))

    async def unrelated() -> None:
        await entered.wait()
        levels_during.update({n: logging.getLogger(n).level for n in levels_before})
        logging.getLogger("httpx").info("HTTP Request: GET https://other.example/during")
        logging.getLogger("httpcore.http11").debug("other.example/during-debug")
        release.set()

    with caplog.at_level(logging.DEBUG):
        logging.getLogger("httpx").info("HTTP Request: GET https://other.example/before")
        fetch = asyncio.create_task(cal.IcalFetcher(httpx.MockTransport(slow)).fetch(secret))
        await asyncio.wait_for(asyncio.gather(fetch, asyncio.create_task(unrelated())), 2.0)
        logging.getLogger("httpx").info("HTTP Request: GET https://other.example/after")

    logged = caplog.text
    for marker in ("other.example/before", "other.example/during", "other.example/after"):
        assert marker in logged
    assert "other.example/during-debug" in logged
    assert "private-overlap-token" not in logged
    assert levels_during == levels_before


def test_stale_generation_cannot_write_and_delete_keeps_cooldown(tmp_path: Path) -> None:
    vault = Vault(key=generate_key(), root=tmp_path / "vault")
    now = datetime(2027, 1, 1, tzinfo=UTC)
    url = "https://calendar.example/private-gen/basic.ics"
    cal.save_url(vault, url)
    slot = cal.reserve_refresh(vault, now)
    assert slot.url == url and cal.slot_is_current(vault, slot)

    cal.save_url(vault, url)  # any save bumps the generation
    assert not cal.slot_is_current(vault, slot)
    assert cal.record_attempt(vault, now, ok=True, generation=slot.generation) is False
    assert cal.read_state(vault).last_refreshed_at is None

    cal.clear_url(vault)
    assert cal.read_state(vault).configured is False
    assert b"private-gen" not in next((tmp_path / "vault").iterdir()).read_bytes()
    cal.save_url(vault, url)
    later = now + timedelta(seconds=60)
    assert cal.reserve_refresh(vault, later).wait_seconds == CALENDAR_MIN_REFRESH_S - 60


async def test_redaction_covers_child_loggers_spawned_tasks_and_structlog(
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    secret = "https://calendar.example/private-redact-777/basic.ics"
    host_path = "calendar.example/private-redact-777/basic.ics"
    vault = Vault(key=generate_key(), root=tmp_path / "vault")

    spawned_ran_during = asyncio.Event()
    fetch_finished = asyncio.Event()
    spawned_task: asyncio.Task[None] | None = None
    child_logger_name = f"httpcore.xyz_{uuid4().hex[:6]}"

    async def spawned() -> None:
        logging.getLogger("httpx").info("HTTP Request: GET https://other.example/spawned-during")
        logging.getLogger(child_logger_name).debug("spawned leak %s %s", secret, host_path)
        spawned_ran_during.set()
        await fetch_finished.wait()
        logging.getLogger("httpcore.http11").debug("https://other.example/spawned-after")

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal spawned_task
        spawned_task = asyncio.create_task(spawned())
        await spawned_ran_during.wait()
        logging.getLogger(child_logger_name).debug(
            "send_request_headers.started request=%r host=%s", request.url, host_path
        )
        return httpx.Response(200, content=ics(ev("UID:r", "DTSTART:20270320T170000Z")))

    with caplog.at_level(logging.DEBUG):
        cal.save_url(vault, secret)
        await cal.IcalFetcher(httpx.MockTransport(handle)).fetch(secret)
        fetch_finished.set()
        assert spawned_task is not None
        await asyncio.wait_for(spawned_task, timeout=2.0)

        # Newly created httpcore child logger outside fetch must also be redacted.
        late_child = logging.getLogger(f"httpcore.xyz_late_{uuid4().hex[:6]}")
        late_child.debug("late %s and %s", httpx.URL(secret), host_path)

        # Unrelated request logs remain completely unchanged.
        unrelated_url = "https://other.example/unrelated-keep"
        logging.getLogger("httpx").info("HTTP Request: GET %s", unrelated_url)
        logging.getLogger(child_logger_name).debug("unrelated child %s", unrelated_url)

        # Structlog output must redact the configured URL and host+path, leaving others intact.
        slog = structlog.get_logger("test.calendar.redaction")
        slog.info("reading calendar", url=secret, host_path=host_path, note=f"url={secret}")
        slog.info("unrelated structlog", url=unrelated_url)

    out = capsys.readouterr().out
    logged = "\n".join(
        [
            caplog.text,
            *(r.getMessage() for r in caplog.records),
            *(repr(r.args) for r in caplog.records),
            out,
        ]
    )
    assert secret not in logged
    assert host_path not in logged
    assert "private-redact-777" not in logged
    assert "[calendar-url]" in caplog.text
    assert "[calendar-url]" in out

    # Unrelated logs (including from a task spawned during fetch) are untouched.
    assert "https://other.example/spawned-during" in caplog.text
    assert "https://other.example/spawned-after" in caplog.text
    assert "https://other.example/unrelated-keep" in caplog.text
    assert "https://other.example/unrelated-keep" in out
    unrelated_records = [r for r in caplog.records if "unrelated child" in r.getMessage()]
    assert len(unrelated_records) == 1
    assert unrelated_records[0].args == (unrelated_url,)


def test_stale_reservation_cannot_write_success_or_failure(tmp_path: Path) -> None:
    vault = Vault(key=generate_key(), root=tmp_path / "vault")
    t0 = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
    t1 = t0 + timedelta(seconds=CALENDAR_MIN_REFRESH_S)
    url = "https://calendar.example/private-res/basic.ics"
    cal.save_url(vault, url)

    slot_a = cal.reserve_refresh(vault, t0)
    assert slot_a.url == url and cal.slot_is_current(vault, slot_a)

    slot_b = cal.reserve_refresh(vault, t1)
    assert slot_b.url == url and slot_b.reservation != slot_a.reservation
    assert cal.slot_is_current(vault, slot_b)
    assert not cal.slot_is_current(vault, slot_a)

    # B finishes first.
    assert cal.record_attempt(
        vault, t1, ok=True, generation=slot_b.generation, reservation=slot_b.reservation
    )
    # A finishes later (success or failure) and must change nothing.
    assert (
        cal.record_attempt(
            vault, t0, ok=True, generation=slot_a.generation, reservation=slot_a.reservation
        )
        is False
    )
    assert (
        cal.record_attempt(
            vault,
            t0,
            ok=False,
            error="stale timeout",
            generation=slot_a.generation,
            reservation=slot_a.reservation,
        )
        is False
    )
    state = cal.read_state(vault)
    assert state.last_refreshed_at == t1
    assert state.last_attempt_at == t1
    assert state.last_error is None
    assert cal.seconds_until_refresh(state, t1 + timedelta(seconds=60)) > 0


async def test_redaction_reaches_handlers_attached_during_the_fetch(tmp_path: Path) -> None:
    secret = "https://calendar.example/private-late-handler-42/basic.ics?token=s3cr3t"
    seen: list[str] = []

    class Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(self.format(record))

    child = logging.getLogger(f"httpcore.late_{uuid4().hex[:6]}")
    child.setLevel(logging.DEBUG)

    async def handle(request: httpx.Request) -> httpx.Response:
        child.addHandler(Collect())
        child.debug("request %s", request.url)
        child.debug(
            "unrelated %s", "https://calendar.example/private-late-handler-42/basic.ics?x=1"
        )
        return httpx.Response(200, content=ics(ev("UID:h", "DTSTART:20270320T170000Z")))

    vault = Vault(key=generate_key(), root=tmp_path / "vault")
    cal.save_url(vault, secret)
    await cal.IcalFetcher(httpx.MockTransport(handle)).fetch(secret)
    joined = "\n".join(seen)
    assert "s3cr3t" not in joined and secret not in joined
    # Another query on the same path is not the configured address and stays readable.
    assert "basic.ics?x=1" in joined


def test_redaction_survives_chained_factories_extra_fields_and_make_log_record(
    tmp_path: Path,
) -> None:
    secret = "https://calendar.example/private-chain-77/basic.ics"
    vault = Vault(key=generate_key(), root=tmp_path / "vault")
    cal.save_url(vault, secret)
    cal.stored_url(vault)  # registers the address and installs the factory
    seen: list[str] = []

    class Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(f"{record.getMessage()} {getattr(record, 'target', '')}")

    previous = logging.getLogRecordFactory()

    def chained(*args, **kwargs):  # another library wrapping the current factory
        return previous(*args, **kwargs)

    logging.setLogRecordFactory(chained)
    handler = Collect()
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        cal.stored_url(vault)  # registering again must not loop
        logging.getLogger("x.chain").warning("url %s", secret, extra={"target": secret})
        handler.handle(logging.makeLogRecord({"msg": f"made {secret}"}))
    finally:
        root.removeHandler(handler)
        logging.setLogRecordFactory(previous)
    assert len(seen) == 2
    assert all(secret not in line for line in seen)
