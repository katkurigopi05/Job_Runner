"""Read-only calendar routes (contract §D), Pacific Time.

The private iCal address goes to the vault and nowhere else: every response
about it is `CalendarSourceOut`, and nothing here logs it. There is no route
that writes to a calendar, and the fetcher has no method that could.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, UploadFile
from sqlalchemy import delete, or_, select, text

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from apps.api.upload_limits import upload_route
from packages.career import calendar as cal
from packages.career.contracts import (
    MAX_ICS_BYTES,
    CalendarEventOut,
    CalendarSourceIn,
    CalendarSourceOut,
    ConfirmLinkIn,
)
from packages.core.enums import ApplicationStatus, ErrorCode, Outcome
from packages.core.models import Application, Company, Posting
from packages.core.models_career import CalendarEvent
from packages.core.vault import Vault, VaultError

router = APIRouter(prefix="/calendar", tags=["calendar"])

Source = Literal["upload", "ical_url"]
MAX_LISTED = 500
_CLOSED_OUTCOMES = (Outcome.REJECTED.value,)
_REFRESH_LOCK_KEY = 0x43414C52


async def _lock_source(session: SessionDep) -> None:
    """Serialize calendar source state transitions across workers in Postgres."""
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _REFRESH_LOCK_KEY})


def get_vault() -> Vault:
    """The vault, or a 409 that says why it cannot be used. Tests replace this."""
    try:
        return Vault()
    except VaultError as exc:
        raise ApiError(ErrorCode.INVALID_STATE, str(exc)) from exc


def get_fetcher() -> cal.IcalFetcher:
    return cal.IcalFetcher()


def _now() -> datetime:
    return datetime.now(UTC)


def _source_out(state: cal.SourceState) -> CalendarSourceOut:
    return CalendarSourceOut(
        configured=state.configured,
        last_refreshed_at=state.last_refreshed_at,
        last_error=state.last_error,
    )


def _event_out(row: CalendarEvent, suggested: UUID | None) -> CalendarEventOut:
    return CalendarEventOut(
        id=row.id,
        uid=row.uid,
        summary=row.summary,
        location=row.location,
        starts_at=row.starts_at,
        ends_at=row.ends_at,
        all_day=row.all_day,
        all_day_date=row.all_day_date,
        application_id=row.application_id,
        suggested_application_id=None if row.application_id else suggested,
    )


async def _open_companies(session: SessionDep) -> list[tuple[UUID, str]]:
    """Open applications with the company each one is for."""
    rows = await session.execute(
        select(Application.id, Company.name)
        .join(Posting, Posting.id == Application.posting_id)
        .join(Company, Company.id == Posting.company_id)
        .where(Application.status != ApplicationStatus.FAILED.value)
        .where(or_(Application.outcome.is_(None), Application.outcome.not_in(_CLOSED_OUTCOMES)))
    )
    return [(application_id, name) for application_id, name in rows.all()]


async def _replace(
    session: SessionDep,
    source: Source,
    events: list[cal.ParsedEvent],
    *,
    commit: bool = True,
) -> int:
    """Swap one source's events for these, keeping links the owner confirmed."""
    kept = await session.execute(
        select(CalendarEvent.uid, CalendarEvent.starts_at, CalendarEvent.application_id)
        .where(CalendarEvent.source == source)
        .where(CalendarEvent.application_id.is_not(None))
    )
    links = {(uid, starts.astimezone(UTC)): app_id for uid, starts, app_id in kept.all()}
    await session.execute(delete(CalendarEvent).where(CalendarEvent.source == source))
    # An occurrence already stored from the other source is not stored twice.
    other = await session.execute(
        select(CalendarEvent.uid, CalendarEvent.starts_at).where(CalendarEvent.source != source)
    )
    taken = {(uid, starts.astimezone(UTC)) for uid, starts in other.all()}
    fresh = [e for e in events if (e.uid, e.starts_at) not in taken]
    session.add_all(
        CalendarEvent(
            uid=e.uid,
            starts_at=e.starts_at,
            ends_at=e.ends_at,
            all_day=e.all_day,
            all_day_date=e.all_day_date,
            summary=e.summary,
            location=e.location,
            source=source,
            application_id=links.get((e.uid, e.starts_at)),
        )
        for e in fresh
    )
    if commit:
        await session.commit()
    else:
        await session.flush()
    return len(fresh)


async def upload_ics(file: UploadFile, session: SessionDep) -> dict[str, int]:
    data = await file.read(MAX_ICS_BYTES + 1)
    try:
        events = cal.parse_ics(data, _now())
    except cal.CalendarParseError as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, str(exc)) from exc
    return {"stored": await _replace(session, "upload", events)}


router.add_api_route(
    "/upload",
    upload_ics,
    methods=["POST"],
    route_class_override=upload_route(MAX_ICS_BYTES, "Calendar upload exceeds the 2 MB limit."),
)


@router.get("/source")
def get_source() -> CalendarSourceOut:
    return _source_out(cal.read_state(get_vault()))


@router.put("/source")
async def put_source(payload: CalendarSourceIn, session: SessionDep) -> CalendarSourceOut:
    if payload.url.scheme != "https":
        raise ApiError(ErrorCode.INVALID_REQUEST, "The calendar address must start with https://.")
    vault = get_vault()
    await _lock_source(session)
    cal.save_url(vault, str(payload.url))
    await session.commit()
    return _source_out(cal.read_state(vault))


@router.delete("/source")
async def delete_source(session: SessionDep) -> CalendarSourceOut:
    await _lock_source(session)
    cal.clear_url(get_vault())
    await session.execute(delete(CalendarEvent).where(CalendarEvent.source == "ical_url"))
    await session.commit()
    return CalendarSourceOut(configured=False, last_refreshed_at=None, last_error=None)


@router.post("/refresh")
async def refresh(session: SessionDep) -> CalendarSourceOut:
    vault = get_vault()
    now = _now()
    await _lock_source(session)
    slot = cal.reserve_refresh(vault, now)
    await session.commit()
    if not slot.configured:
        raise ApiError(ErrorCode.INVALID_STATE, "No calendar address is set.")
    if slot.wait_seconds > 0 or slot.url is None:
        raise ApiError(
            ErrorCode.RATE_LIMITED,
            f"The calendar was read recently. Try again in {slot.wait_seconds // 60 + 1} min.",
        )
    try:
        data = await get_fetcher().fetch(slot.url)
        events = cal.parse_ics(data, now)
    except (cal.CalendarFetchError, cal.CalendarParseError) as exc:
        await _lock_source(session)
        cal.record_attempt(
            vault,
            now,
            ok=False,
            error=str(exc),
            generation=slot.generation,
            reservation=slot.reservation,
        )
        await session.commit()
        return _source_out(cal.read_state(vault))
    await _lock_source(session)
    if cal.slot_is_current(vault, slot):
        await _replace(session, "ical_url", events, commit=False)
        before = cal.snapshot_source(vault)
        cal.record_attempt(
            vault,
            now,
            ok=True,
            generation=slot.generation,
            reservation=slot.reservation,
        )
        written = cal.snapshot_source(vault)
        try:
            await session.commit()
        except BaseException:
            # Cancellation too: the events rolled back, so the success goes.
            cal.restore_source_if_unchanged(vault, before, written)
            raise
    else:
        await session.commit()
    return _source_out(cal.read_state(vault))


@router.get("/events")
async def list_events(session: SessionDep) -> list[CalendarEventOut]:
    lo, hi = cal.window(_now())
    rows = await session.scalars(
        select(CalendarEvent)
        .where(CalendarEvent.starts_at >= lo, CalendarEvent.starts_at < hi)
        .order_by(CalendarEvent.starts_at, CalendarEvent.uid)
        .limit(MAX_LISTED)
    )
    companies = await _open_companies(session)
    return [_event_out(row, cal.suggest_application(row.summary, companies)) for row in rows]


@router.put("/events/{event_id}/link")
async def confirm_link(
    event_id: UUID, payload: ConfirmLinkIn, session: SessionDep
) -> CalendarEventOut:
    row = await session.get(CalendarEvent, event_id)
    if row is None:
        raise ApiError(ErrorCode.NOT_FOUND, "Calendar event not found.")
    application_id = payload.application_id
    if application_id is not None and await session.get(Application, application_id) is None:
        raise ApiError(ErrorCode.INVALID_REQUEST, "That application does not exist.")
    row.application_id = payload.application_id
    await session.commit()
    await session.refresh(row)
    return _event_out(row, None)
