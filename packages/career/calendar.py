"""Read-only calendar (contract §D), in Pacific Time.

Parses an `.ics` export with `icalendar`, expands recurrence over the next
`CALENDAR_WINDOW_DAYS` measured in `CALENDAR_TZ`, and keeps only title, time,
place and UID: descriptions and attendees are never read into an event.

Time rules (owner, 2026-12-21):
- a time with a zone is that instant; a floating time is read as PT;
- an all-day event stays a PT date and is stored at PT midnight;
- recurrence is expanded on the event's wall clock, so a weekly 10:00 PT
  meeting stays at 10:00 across the March and November changes.

The private iCal address is a credential. It lives only in the vault, under
`SOURCE_REF`, together with the refresh bookkeeping; nothing here logs it or
puts it in an error message. `IcalFetcher` is the only network client and it
can only read.
"""

from __future__ import annotations

import logging
import math
import re
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx
from dateutil.rrule import rrule, rrulestr  # type: ignore[import-untyped]  # no stubs installed
from icalendar import Calendar

from packages.career.contracts import (
    CALENDAR_MIN_REFRESH_S,
    CALENDAR_TZ,
    CALENDAR_WINDOW_DAYS,
    MAX_ICS_BYTES,
)
from packages.core.vault import Vault

PT = ZoneInfo(CALENDAR_TZ)
SOURCE_REF = "calendar_ical_source"
MAX_EVENTS = 2_000
MAX_OCCURRENCES_PER_EVENT = 400
MAX_TEXT_CHARS = 500
FETCH_TIMEOUT_S = 20.0


class CalendarParseError(ValueError):
    """The upload is not a calendar we can read."""


class CalendarFetchError(Exception):
    """The address could not be read. The message never contains the address."""


@dataclass(frozen=True)
class ParsedEvent:
    uid: str
    summary: str
    location: str | None
    starts_at: datetime  # aware, UTC
    ends_at: datetime | None
    all_day: bool
    all_day_date: date | None


# ---- time ----------------------------------------------------------------


def to_pt(value: datetime) -> datetime:
    """An aware datetime in PT. A floating (naive) time is read as PT."""
    if value.tzinfo is None:
        return value.replace(tzinfo=PT)
    return value.astimezone(PT)


def pt_midnight(day: date) -> datetime:
    return datetime.combine(day, time(0), tzinfo=PT)


def window(now: datetime) -> tuple[datetime, datetime]:
    """Start of today in PT, and the same PT wall clock CALENDAR_WINDOW_DAYS later."""
    today = to_pt(now).date()
    return pt_midnight(today), pt_midnight(today + timedelta(days=CALENDAR_WINDOW_DAYS))


def _anchor(value: date | datetime) -> tuple[datetime, bool]:
    """The aware start to expand from, and whether the event is all-day."""
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=PT)), False
    return pt_midnight(value), True


def _instant(value: date | datetime, zone: tzinfo) -> datetime:
    """An EXDATE/RDATE/RECURRENCE-ID value as an aware instant."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=zone)
    return datetime.combine(value, time(0), tzinfo=zone)


# ---- parsing -------------------------------------------------------------


def _text(component: Any, name: str) -> str | None:
    raw = component.get(name)
    if raw is None:
        return None
    cleaned = " ".join(str(raw).split())[:MAX_TEXT_CHARS]
    return cleaned or None


def _values(component: Any, name: str) -> list[date | datetime]:
    raw = component.get(name)
    if raw is None:
        return []
    lists = raw if isinstance(raw, list) else [raw]
    return [item.dt for group in lists for item in group.dts]


def _rule(component: Any, start: datetime) -> rrule | None:
    recur = component.get("RRULE")
    if recur is None:
        return None
    parts = dict(recur)
    until = parts.pop("UNTIL", None)
    body = recur.__class__(parts).to_ical().decode()
    rule = rrulestr(body, dtstart=start)
    if not isinstance(rule, rrule):  # pragma: no cover - rrulestr without forceset
        return None
    if until:
        # dateutil wants UNTIL aware exactly when DTSTART is; .ics files mix them.
        limit = until[0]
        rule = rule.replace(until=_instant(limit, start.tzinfo or PT) + _whole_day(limit))
    return rule


def _whole_day(value: date | datetime) -> timedelta:
    # An all-day UNTIL date includes that whole day.
    return timedelta(0) if isinstance(value, datetime) else timedelta(days=1, microseconds=-1)


def _duration(component: Any, start: date | datetime) -> timedelta | None:
    if component.get("DTEND") is not None:
        end: object = component.decoded("DTEND")
        if isinstance(start, datetime) and isinstance(end, datetime):
            return to_pt(end) - to_pt(start)
        if not isinstance(start, datetime) and isinstance(end, date):
            return None if isinstance(end, datetime) else end - start
        return None
    if component.get("DURATION") is not None:
        duration: object = component.decoded("DURATION")
        return duration if isinstance(duration, timedelta) else None
    return None


def _starts(component: Any, start: datetime, lo: datetime, hi: datetime) -> Iterator[datetime]:
    """Occurrence starts in [lo, hi), on the event's own wall clock."""
    rule = _rule(component, start)
    zone = start.tzinfo or PT
    excluded = {_instant(v, zone) for v in _values(component, "EXDATE")}
    extra = [_instant(v, zone) for v in _values(component, "RDATE")]
    found = list(rule.between(lo, hi, inc=True)) if rule else [start]
    seen: set[datetime] = set()
    for moment in sorted([*found, *extra]):
        if moment in excluded or moment in seen or not lo <= moment < hi:
            continue
        seen.add(moment)
        yield moment
        if len(seen) >= MAX_OCCURRENCES_PER_EVENT:
            return


def _occurrence(
    uid: str,
    summary: str,
    location: str | None,
    start: datetime,
    length: timedelta | None,
    all_day: bool,
) -> ParsedEvent:
    if all_day:
        day = start.astimezone(PT).date()
        days = max(1, length.days) if length else 1
        return ParsedEvent(
            uid=uid,
            summary=summary,
            location=location,
            starts_at=pt_midnight(day).astimezone(UTC),
            ends_at=pt_midnight(day + timedelta(days=days)).astimezone(UTC),
            all_day=True,
            all_day_date=day,
        )
    end = (start + length).astimezone(UTC) if length is not None else None
    return ParsedEvent(
        uid=uid,
        summary=summary,
        location=location,
        starts_at=start.astimezone(UTC),
        ends_at=end,
        all_day=False,
        all_day_date=None,
    )


def _expand(component: Any, lo: datetime, hi: datetime) -> Iterator[tuple[datetime, ParsedEvent]]:
    uid = _text(component, "UID")
    if uid is None or component.get("DTSTART") is None:
        return
    raw_start = component.decoded("DTSTART")
    start, all_day = _anchor(raw_start)
    summary = _text(component, "SUMMARY") or "(no title)"
    location = _text(component, "LOCATION")
    length = _duration(component, raw_start)
    for moment in _starts(component, start, lo, hi):
        yield moment, _occurrence(uid, summary, location, moment, length, all_day)


def parse_ics(data: bytes, now: datetime) -> list[ParsedEvent]:
    """Events from an `.ics` payload whose occurrences start inside the PT window."""
    if len(data) > MAX_ICS_BYTES:
        raise CalendarParseError("The calendar file is larger than 2 MB.")
    if not data or not data.strip():
        raise CalendarParseError("That file is not a readable .ics calendar.")
    try:
        calendar = Calendar.from_ical(data)
    except (ValueError, IndexError, KeyError) as exc:
        raise CalendarParseError("That file is not a readable .ics calendar.") from exc
    if getattr(calendar, "name", None) != "VCALENDAR":
        raise CalendarParseError("That file is not a readable .ics calendar.")
    lo, hi = window(now)
    components = calendar.walk("VEVENT")
    overrides = [c for c in components if c.get("RECURRENCE-ID") is not None]
    replaced = {
        (str(c.get("UID")), _instant(c.decoded("RECURRENCE-ID"), PT).astimezone(UTC))
        for c in overrides
    }
    events: dict[tuple[str, datetime], ParsedEvent] = {}
    for component in components:
        is_override = component.get("RECURRENCE-ID") is not None
        for moment, event in _expand(component, lo, hi):
            key = (event.uid, moment.astimezone(UTC))
            if not is_override and key in replaced:
                continue
            events[(event.uid, event.starts_at)] = event
            if len(events) >= MAX_EVENTS:
                break
    return sorted(events.values(), key=lambda e: (e.starts_at, e.uid))


# ---- matching ------------------------------------------------------------


def suggest_application(summary: str, companies: Iterable[tuple[UUID, str]]) -> UUID | None:
    """An open application whose company the title names, longest name first.

    Only a suggestion: nothing links until the owner confirms it.
    """
    title = summary.casefold()
    best: tuple[int, UUID] | None = None
    for application_id, name in companies:
        needle = name.strip().casefold()
        if len(needle) < 2:
            continue
        if re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", title) is None:
            continue
        if best is None or len(needle) > best[0]:
            best = (len(needle), application_id)
    return best[1] if best else None


# ---- the private address (vault only) -------------------------------------


@dataclass(frozen=True)
class SourceState:
    configured: bool
    last_refreshed_at: datetime | None
    last_attempt_at: datetime | None
    last_error: str | None


def _when(raw: str | None) -> datetime | None:
    return datetime.fromisoformat(raw) if raw else None


_SOURCE_LOCK = threading.Lock()


@dataclass(frozen=True)
class RefreshSlot:
    configured: bool
    url: str | None
    wait_seconds: int
    generation: int = 0


def _generation(stored: dict[str, str]) -> int:
    """Bumped on every save and delete, so a fetch can tell its source still stands."""
    return int(stored.get("generation") or 0)


def read_state(vault: Vault) -> SourceState:
    with _SOURCE_LOCK:
        if not vault.exists(SOURCE_REF):
            return SourceState(False, None, None, None)
        stored = vault.get(SOURCE_REF)
    return SourceState(
        configured=bool(stored.get("url")),
        last_refreshed_at=_when(stored.get("last_refreshed_at")),
        last_attempt_at=_when(stored.get("last_attempt_at")),
        last_error=stored.get("last_error") or None,
    )


def save_url(vault: Vault, url: str) -> None:
    """Store an address, keeping the refresh cooldown across edits."""
    with _SOURCE_LOCK:
        existing = vault.get(SOURCE_REF) if vault.exists(SOURCE_REF) else {}
        updated: dict[str, str] = {"url": url, "generation": str(_generation(existing) + 1)}
        if existing.get("last_attempt_at"):
            updated["last_attempt_at"] = existing["last_attempt_at"]
        if existing.get("url") == url:
            if existing.get("last_refreshed_at"):
                updated["last_refreshed_at"] = existing["last_refreshed_at"]
            if existing.get("last_error"):
                updated["last_error"] = existing["last_error"]
        vault.put(SOURCE_REF, updated)


def clear_url(vault: Vault) -> None:
    """Forget the address but keep the cooldown, so delete and re-add cannot skip it."""
    with _SOURCE_LOCK:
        if not vault.exists(SOURCE_REF):
            return
        existing = vault.get(SOURCE_REF)
        kept: dict[str, str] = {"generation": str(_generation(existing) + 1)}
        if existing.get("last_attempt_at"):
            kept["last_attempt_at"] = existing["last_attempt_at"]
        vault.put(SOURCE_REF, kept)


def seconds_until_refresh(state: SourceState, now: datetime) -> int:
    if state.last_attempt_at is None:
        return 0
    remaining = (
        state.last_attempt_at + timedelta(seconds=CALENDAR_MIN_REFRESH_S) - now
    ).total_seconds()
    return math.ceil(remaining) if remaining > 0 else 0


def reserve_refresh(vault: Vault, now: datetime) -> RefreshSlot:
    """Atomically reserve the refresh slot before fetching."""
    with _SOURCE_LOCK:
        if not vault.exists(SOURCE_REF):
            return RefreshSlot(configured=False, url=None, wait_seconds=0)
        stored = vault.get(SOURCE_REF)
        url = stored.get("url")
        if not url:
            return RefreshSlot(configured=False, url=None, wait_seconds=0)
        state = SourceState(
            configured=True,
            last_refreshed_at=_when(stored.get("last_refreshed_at")),
            last_attempt_at=_when(stored.get("last_attempt_at")),
            last_error=stored.get("last_error") or None,
        )
        wait = seconds_until_refresh(state, now)
        if wait > 0:
            return RefreshSlot(configured=True, url=None, wait_seconds=wait)
        vault.put(SOURCE_REF, {**stored, "last_attempt_at": now.isoformat()})
        return RefreshSlot(configured=True, url=url, wait_seconds=0, generation=_generation(stored))


def _is_current(stored: dict[str, str], generation: int | None) -> bool:
    return bool(stored.get("url")) and (generation is None or _generation(stored) == generation)


def slot_is_current(vault: Vault, slot: RefreshSlot) -> bool:
    """True while the reserved source has not been saved over or deleted since."""
    with _SOURCE_LOCK:
        if slot.url is None or not vault.exists(SOURCE_REF):
            return False
        stored = vault.get(SOURCE_REF)
        return stored.get("url") == slot.url and _is_current(stored, slot.generation)


def record_attempt(
    vault: Vault,
    now: datetime,
    *,
    ok: bool,
    error: str | None = None,
    generation: int | None = None,
) -> bool:
    """Record a fetch outcome; with `generation`, only on the source that was reserved."""
    with _SOURCE_LOCK:
        if not vault.exists(SOURCE_REF):
            return False
        stored = vault.get(SOURCE_REF)
        if not _is_current(stored, generation):
            return False
        updated = {**stored, "last_attempt_at": now.isoformat(), "last_error": error or ""}
        if ok:
            updated["last_refreshed_at"] = now.isoformat()
        vault.put(SOURCE_REF, updated)
        return True


def stored_url(vault: Vault) -> str:
    """The address, for the fetcher only. Never log or return it."""
    return vault.get(SOURCE_REF)["url"]


_IN_CALENDAR_FETCH: ContextVar[bool] = ContextVar("_in_calendar_fetch", default=False)
_HTTP_LOG_LOCK = threading.Lock()
_HTTP_LOGGERS = (
    "httpx",
    "httpcore",
    "httpcore.connection",
    "httpcore.http11",
    "httpcore.http2",
    "httpcore.proxy",
    "httpcore.socks",
)


class _SilenceCalendarHttpFilter(logging.Filter):
    """Drops httpx/httpcore records only in the context of a calendar fetch."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not _IN_CALENDAR_FETCH.get()


_CALENDAR_HTTP_FILTER = _SilenceCalendarHttpFilter()


def _install_http_filter() -> None:
    """Attach the filter to every httpx/httpcore logger; levels are never touched."""
    with _HTTP_LOG_LOCK:
        names = set(_HTTP_LOGGERS) | {
            name
            for name, candidate in list(logging.root.manager.loggerDict.items())
            if isinstance(candidate, logging.Logger) and name.startswith(("httpx.", "httpcore."))
        }
        for name in names:
            logger = logging.getLogger(name)
            if _CALENDAR_HTTP_FILTER not in logger.filters:
                logger.addFilter(_CALENDAR_HTTP_FILTER)


@contextmanager
def _silence_http_logging() -> Iterator[None]:
    """Suppress this task's httpx/httpcore logs so the private URL never logs.

    The flag is a ContextVar, so requests running alongside keep their logs.
    """
    _install_http_filter()
    token = _IN_CALENDAR_FETCH.set(True)
    try:
        yield
    finally:
        _IN_CALENDAR_FETCH.reset(token)


class IcalFetcher:
    """Reads the private address. Read-only by construction: it has `fetch` only."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    async def fetch(self, url: str) -> bytes:
        transport = self._transport or httpx.AsyncHTTPTransport()
        with _silence_http_logging():
            try:
                async with (
                    httpx.AsyncClient(
                        transport=transport, timeout=FETCH_TIMEOUT_S, follow_redirects=False
                    ) as client,
                    client.stream("GET", url) as response,
                ):
                    if response.status_code != httpx.codes.OK:
                        raise CalendarFetchError(
                            f"The calendar address answered HTTP {response.status_code}."
                        )
                    return await _capped(response)
            except httpx.HTTPError:
                # httpx messages carry the URL; this one must not.
                raise CalendarFetchError("Could not reach the calendar address.") from None


async def _capped(response: httpx.Response) -> bytes:
    chunks: list[bytes] = []
    size = 0
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > MAX_ICS_BYTES:
            raise CalendarFetchError("The calendar is larger than 2 MB.")
        chunks.append(chunk)
    return b"".join(chunks)
