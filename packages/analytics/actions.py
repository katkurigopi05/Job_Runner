"""The week's to-do list: at most five things that need the owner, soonest first.

Counts what the other reports already know and says what to do about it. It
reads only: nothing here contacts an employer, moves an application or closes
a task, and every action is a link to the page where the owner decides.

No action states a rate. The one that rests on a share, a skill many matches
ask for, is left out until enough postings were read (`funnel.is_enough`).
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.analytics import cadence, funnel
from packages.career.contracts import CALENDAR_TZ
from packages.core.enums import Outcome
from packages.core.models import Application, Match, Posting
from packages.core.models_career import CalendarEvent
from packages.core.models_tracking import ApplicationTask
from packages.matching.gaps import target_gaps

ActionKind = Literal["interview", "approvals", "follow_ups", "saved_jobs", "skill_gap", "no_answer"]

MAX_ACTIONS = 5

#: How far ahead an interview or a dated follow-up is this week's business.
LOOKAHEAD_DAYS = 7

#: A saved job posted this long ago may close before the owner gets to it.
OLD_POSTING_DAYS = 14

#: "Many" matches: at least this share of those read, and never fewer than
#: `funnel.MEANINGFUL_SAMPLE` of them.
MIN_GAP_SHARE = 0.2

#: How soon each kind matters, in days. An interview has its own date. Equal
#: days are broken by this table's order, so the list never reshuffles.
MATTERS_IN_DAYS: dict[ActionKind, int] = {
    "interview": 0,
    "approvals": 1,
    "follow_ups": 3,
    "saved_jobs": 7,
    "skill_gap": 30,
    "no_answer": 30,
}

_PT = ZoneInfo(CALENDAR_TZ)


@dataclass(frozen=True)
class Action:
    kind: ActionKind
    #: One plain sentence, with the count in it.
    sentence: str
    count: int
    why: str
    href: str
    link_label: str
    matters_in_days: int


def ordered(actions: Sequence[Action]) -> list[Action]:
    """The soonest five, in an order that depends only on what they are."""
    rank = {kind: position for position, kind in enumerate(MATTERS_IN_DAYS)}
    return sorted(actions, key=lambda a: (a.matters_in_days, rank[a.kind]))[:MAX_ACTIONS]


async def follow_ups_due(
    session: AsyncSession,
    silence: cadence.CadenceReport,
    *,
    now: datetime,
    profile_id: str | None = None,
) -> frozenset[str]:
    """Applications owed a follow-up this week.

    The silent ones, and any the owner dated a follow-up task for. A silent one
    whose task is dated later is left out: the owner already chose the day.
    """
    query = select(ApplicationTask.application_id, func.min(ApplicationTask.due_at)).where(
        ApplicationTask.kind == "follow_up",
        ApplicationTask.completed_at.is_(None),
        ApplicationTask.due_at.is_not(None),
    )
    if profile_id is not None:
        query = query.join(Application, Application.id == ApplicationTask.application_id).where(
            Application.profile_id == profile_id
        )
    rows = (await session.execute(query.group_by(ApplicationTask.application_id))).tuples()
    limit = now + timedelta(days=LOOKAHEAD_DAYS)
    dated = {str(key): due is not None and due <= limit for key, due in rows}
    silent = {item.application_id for item in silence.due if dated.get(item.application_id, True)}
    return frozenset(silent | {key for key, is_due in dated.items() if is_due})


async def build(
    session: AsyncSession,
    *,
    now: datetime,
    awaiting_review: int,
    follow_ups: frozenset[str],
    silence: cadence.CadenceReport,
    profile_id: str | None = None,
) -> list[Action]:
    """This week's actions. Empty when nothing needs the owner."""
    found = [
        await _interviews(session, now, profile_id),
        _approvals(awaiting_review),
        _follow_ups(len(follow_ups)),
        await _saved_jobs(session, now, profile_id),
        await _skill_gap(session, profile_id),
        _no_answer([item for item in silence.stale if item.application_id not in follow_ups]),
    ]
    return ordered([action for action in found if action is not None])


def _counted(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _day(when: date, today: date) -> str:
    if when == today:
        return "today"
    if when == today + timedelta(days=1):
        return "tomorrow"
    return f"on {when:%A} {when.day} {when:%B}"


async def _interviews(
    session: AsyncSession, now: datetime, profile_id: str | None
) -> Action | None:
    """Dated interview tasks, and calendar events the owner linked to an application."""
    until = now + timedelta(days=LOOKAHEAD_DAYS)
    today = now.astimezone(_PT).date()
    midnight = datetime.combine(today, datetime.min.time(), tzinfo=_PT)
    still_on = or_(Application.outcome.is_(None), Application.outcome != Outcome.REJECTED.value)
    tasks = (
        select(ApplicationTask.application_id, ApplicationTask.due_at)
        .join(Application, Application.id == ApplicationTask.application_id)
        .where(
            still_on,
            ApplicationTask.kind == "interview",
            ApplicationTask.completed_at.is_(None),
            ApplicationTask.due_at >= now,
            ApplicationTask.due_at <= until,
        )
    )
    events = (
        select(CalendarEvent.application_id, CalendarEvent.starts_at)
        .join(Application, Application.id == CalendarEvent.application_id)
        .where(
            still_on,
            # An all-day event starts at midnight, so today's has "started".
            or_(
                CalendarEvent.starts_at >= now,
                and_(CalendarEvent.all_day, CalendarEvent.starts_at >= midnight),
            ),
            CalendarEvent.starts_at <= until,
        )
    )
    if profile_id is not None:
        tasks = tasks.where(Application.profile_id == profile_id)
        events = events.where(Application.profile_id == profile_id)
    # One meeting is often both a task and an event: one a day per application.
    meetings = {
        (application_id, starts.astimezone(_PT).date())
        for query in (tasks, events)
        for application_id, starts in (await session.execute(query)).tuples()
    }
    if not meetings:
        return None
    first = min(day for _, day in meetings)
    when = _day(first, today)
    count = len(meetings)
    return Action(
        kind="interview",
        sentence=(
            f"You have an interview {when}."
            if count == 1
            else f"You have {count} interviews in the next {LOOKAHEAD_DAYS} days, the first {when}."
        ),
        count=count,
        why="The date is fixed, so any preparation has to happen before it.",
        href="/tracker",
        link_label="Open the tracker",
        matters_in_days=(first - today).days,
    )


def _approvals(count: int) -> Action | None:
    if not count:
        return None
    return Action(
        kind="approvals",
        sentence=f"{_counted(count, 'application is', 'applications are')} "
        "waiting for your approval.",
        count=count,
        why="Nothing is sent until you approve it, and a posting can close while it waits.",
        href="/review",
        link_label="Review them",
        matters_in_days=MATTERS_IN_DAYS["approvals"],
    )


def _follow_ups(count: int) -> Action | None:
    if not count:
        return None
    return Action(
        kind="follow_ups",
        sentence=f"{_counted(count, 'application is', 'applications are')} due a follow-up.",
        count=count,
        why=f"After {cadence.DEFAULT_STALE_AFTER_DAYS} days one is unlikely to help. "
        "You write it and send it yourself.",
        href="/tracker",
        link_label="Open the tracker",
        matters_in_days=MATTERS_IN_DAYS["follow_ups"],
    )


async def _saved_jobs(
    session: AsyncSession, now: datetime, profile_id: str | None
) -> Action | None:
    """Jobs kept in the swipe feed, still open, not applied to, and posted a while ago.

    No posting stores a closing date, so none is predicted. The saved jobs that
    did close this week are counted instead, as the reason not to wait.
    """
    applied = (
        select(Application.id)
        .where(or_(Application.posting_id == Posting.id, Application.url == Posting.url))
        .exists()
    )
    posted = func.coalesce(Posting.published_at, Posting.first_seen_at)
    saved = (
        select(Posting.id, Posting.title)
        .join(Match, Match.posting_id == Posting.id)
        .where(Match.decision == "interested", ~applied)
        .group_by(Posting.id)
        .order_by(posted, Posting.id)
    )
    if profile_id is not None:
        saved = saved.where(Match.profile_id == profile_id)
    old: list[tuple[uuid.UUID, str | None]] = list(
        (
            await session.execute(
                saved.where(
                    Posting.closed_at.is_(None), posted <= now - timedelta(days=OLD_POSTING_DAYS)
                )
            )
        ).tuples()
    )
    if not old:
        return None
    week_ago = now - timedelta(days=LOOKAHEAD_DAYS)
    closed = len((await session.execute(saved.where(Posting.closed_at >= week_ago))).all())
    posting_id, title = old[0]
    count = len(old)
    oldest = f" The oldest is “{title}”." if title and count > 1 else ""
    return Action(
        kind="saved_jobs",
        sentence=f"{_counted(count, 'job you saved was', 'jobs you saved were')} posted "
        f"{OLD_POSTING_DAYS} or more days ago, and you have not applied.{oldest}",
        count=count,
        why=(
            f"{_counted(closed, 'job you saved', 'jobs you saved')} closed in the last "
            f"{LOOKAHEAD_DAYS} days before you applied."
            if closed
            else "An older posting can close without notice."
        ),
        href=f"/postings/{posting_id}",
        link_label="Open the job" if count == 1 else "Open the oldest",
        matters_in_days=MATTERS_IN_DAYS["saved_jobs"],
    )


async def _skill_gap(session: AsyncSession, profile_id: str | None) -> Action | None:
    """The skill most of the owner's best matches require and no résumé lists."""
    report = await target_gaps(
        session, profile_id=uuid.UUID(profile_id) if profile_id is not None else None
    )
    # Without a résumé every skill is missing, which says nothing about a skill.
    if not report.resumes or not report.missing or not funnel.is_enough(report.read):
        return None
    top = report.missing[0]
    if not funnel.is_enough(top.required) or top.required < MIN_GAP_SHARE * report.read:
        return None
    return Action(
        kind="skill_gap",
        sentence=f"{top.required} of your best {report.read} matches require {top.label}, "
        "and no résumé of yours lists it.",
        count=top.required,
        why="If you have used it, your résumé should say so. If you have not, it is one to "
        "learn, not to add.",
        href="/insights",
        link_label="See skill demand",
        matters_in_days=MATTERS_IN_DAYS["skill_gap"],
    )


def _no_answer(stale: Sequence[cadence.SilentApplication]) -> Action | None:
    count = len(stale)
    if not count:
        return None
    return Action(
        kind="no_answer",
        sentence=f"{_counted(count, 'application has', 'applications have')} had no answer for "
        f"{cadence.DEFAULT_STALE_AFTER_DAYS} days or more.",
        count=count,
        why="A follow-up is unlikely to help now, so your time is better spent on newer jobs.",
        href="/tracker",
        link_label="Open the tracker",
        matters_in_days=MATTERS_IN_DAYS["no_answer"],
    )


__all__ = [
    "LOOKAHEAD_DAYS",
    "MATTERS_IN_DAYS",
    "MAX_ACTIONS",
    "OLD_POSTING_DAYS",
    "Action",
    "ActionKind",
    "build",
    "follow_ups_due",
    "ordered",
]
