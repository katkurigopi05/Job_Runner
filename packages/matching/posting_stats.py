"""Counts and shares of open postings, computed in code.

The assistant's model may repeat a number and derive none (CLAUDE.md §14,
§27), and a caller over MCP is a model too. So the questions a model is worst
at (how many, what share, broken down how) are answered here from the rows,
with the scope in words so the answer says what was counted.

What each filter reads:

- **Role** is the role table (`roles.canonical`). It knows nine engineering
  and data roles, which on the owner's corpus on 2026-11-05 labelled 1,473 of
  19,245 open postings, and since 2026-12-04 business / systems analyst and
  solutions / forward-deployed engineer. **Title** is a title's role words (`roles.normalize`)
  and reads every posting with a title: "Senior Product Manager, Payments"
  is a "product manager".
- **Place** is the location reader the feed uses (`locality`), office by
  office. A title places a job only when the location field names no place,
  as `names_bay_area_office` does. California is an office in California, so
  a remote job that names no state is not in it.
- **Remote** is `locality.reads_as_remote`. Titles and locations settle most
  postings; a description is read only for one they leave open, and only
  when the answer depends on it.

Postings, not jobs: a job listed on two boards is two postings, as in the
assistant's own counts.
"""

from __future__ import annotations

import asyncio
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from statistics import median
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.config import get_settings
from packages.core.models import Company, Posting
from packages.core.models_skill_links import PostingSkill, PostingSkillRead
from packages.matching.chunk_search import one_of
from packages.matching.filters import detect_seniority
from packages.matching.gaps import skill_label
from packages.matching.locality import (
    area_exclusion,
    names_bay_area_office,
    names_california_office,
    names_city_office,
    prose_can_keep,
    reads_as_remote,
    remote_by_metadata,
)
from packages.matching.location_fields import OfficeFacts, office_facts
from packages.matching.retrieve import _kind_of, _metadata_area_exclusion
from packages.matching.roles import ROLE_ALIASES, canonical, display_name, full_title, normalize
from packages.matching.stats_schema import (
    GroupBy,
    Level,
    Place,
    PostingStats,
    StatMetric,
    StatsGroup,
    StatsRequest,
    WorkMode,
)

#: Descriptions are read this many at a time, so a count over every posting
#: whose work mode only its body states never holds all their text at once.
DESCRIPTION_BATCH = 1_000
#: How many of the best paid jobs an answer names.
TOP_PAID = 5

_MODE_WORDS = {
    WorkMode.ANY: "",
    WorkMode.REMOTE: "remote",
    WorkMode.NOT_REMOTE: "on-site or hybrid",
}


@dataclass(frozen=True)
class _Row:
    id: uuid.UUID
    title: str | None
    location: str | None
    company: str | None
    country_code: str | None
    state_code: str | None
    is_remote: bool | None
    offices: OfficeFacts
    first_seen_at: datetime | None = None
    salary_min: float | None = None
    salary_max: float | None = None


@lru_cache(maxsize=50_000)
def _role_of(title: str) -> str | None:
    return canonical(title)


@lru_cache(maxsize=50_000)
def _words_of(title: str) -> str:
    return normalize(title)


@lru_cache(maxsize=50_000)
def _level_of(title: str) -> str | None:
    return detect_seniority(title)


def _kind_matches(
    roles: tuple[str, ...], title_words: str | None, level: Level | None, row: _Row
) -> bool:
    title = row.title or ""
    if roles and _role_of(title) not in roles:
        return False
    if level is not None and _level_of(title) != level:
        return False
    return not title_words or f" {title_words} " in f" {_words_of(title)} "


def _mode_matches(
    mode: WorkMode, row: _Row, description: str | None, *, final: bool
) -> bool | None:
    if mode is WorkMode.ANY:
        return True
    remote = row.is_remote
    if remote is None:
        remote = remote_by_metadata(title=row.title, location=row.location)
    if remote is None:
        if not final:
            return None
        remote = reads_as_remote(title=row.title, location=row.location, description=description)
    return remote if mode is WorkMode.REMOTE else not remote


def _both(left: bool | None, right: bool | None) -> bool | None:
    if left is False or right is False:
        return False
    return None if left is None or right is None else True


def _first_seen_since(window: str, now: datetime) -> datetime:
    if window in {"today", "this week"}:
        local = now.astimezone(ZoneInfo("America/Los_Angeles"))
        start = local.replace(hour=0, minute=0, second=0, microsecond=0)
        if window == "this week":
            start -= timedelta(days=start.weekday())
        return start.astimezone(UTC)
    return now - timedelta(days=int(window.split()[0]))


class _Classifier:
    """Whether a posting is counted, and in the share, from what is read of it so far."""

    def __init__(self, request: StatsRequest, now: datetime) -> None:
        settings = get_settings()
        self.request = request
        self.since = _first_seen_since(request.first_seen, now) if request.first_seen else None
        self.us_only = settings.search_us_only
        self.remote_outside = settings.search_remote_outside_california
        self.allow_unstated = settings.search_unstated_location

    def verdict(
        self, row: _Row, description: str | None, *, final: bool
    ) -> tuple[bool, bool] | None:
        """(counted, in the share), or None when only the description can say."""
        request = self.request
        if self.since is not None and (row.first_seen_at is None or row.first_seen_at < self.since):
            return (False, False)
        if not _kind_matches(request.roles, request.title, request.level, row):
            return (False, False)
        within = _both(
            self._in_place(row, description, final=final),
            _mode_matches(request.work_mode, row, description, final=final),
        )
        if within is False:
            return (False, False)
        shared: bool | None = False
        if request.asks_share:
            shared = _kind_matches(
                request.share_roles, request.share_title, request.share_level, row
            ) and _mode_matches(request.share_work_mode, row, description, final=final)
        if within is None or shared is None:
            return None
        return (True, shared)

    def _in_place(self, row: _Row, description: str | None, *, final: bool) -> bool | None:
        place = self.request.place
        if place is Place.EVERYWHERE:
            return True
        if place is Place.CALIFORNIA:
            return names_california_office(row.location, title=row.title)
        if place is Place.BAY_AREA:
            if self.request.cities:
                return names_city_office(row.location, title=row.title, cities=self.request.cities)
            return names_bay_area_office(row.location, title=row.title)
        if not self.us_only:
            return True
        reason = _metadata_area_exclusion(
            row.title,
            row.location,
            self.remote_outside,
            self.allow_unstated,
            row.country_code,
            row.state_code,
            row.is_remote,
            row.offices,
        )
        if reason is None:
            return True
        if row.is_remote is False or not prose_can_keep(reason):
            return False
        if not final:
            return None
        if not reads_as_remote(title=None, location=None, description=description):
            return False
        return (
            area_exclusion(
                row.location,
                title=row.title,
                description=description,
                remote_outside_california=self.remote_outside,
                allow_unknown_location=self.allow_unstated,
                country_code=row.country_code,
                state_code=row.state_code,
                is_remote=row.is_remote,
                offices=row.offices,
            )
            is None
        )


async def posting_stats(session: AsyncSession, request: StatsRequest) -> PostingStats:
    return (await posting_stats_many(session, (request,)))[0]


async def posting_stats_many(
    session: AsyncSession, requests: Sequence[StatsRequest]
) -> tuple[PostingStats, ...]:
    """Share the open rows and description reads across the requests in one question."""
    now = datetime.now(UTC)
    classifiers = [_Classifier(request, now) for request in requests]
    windows = [classifier.since for classifier in classifiers if classifier.since is not None]
    rows = await _open_rows(
        session,
        first_seen=bool(windows),
        since=min(windows) if windows and len(windows) == len(requests) else None,
        salary=any(request.metric is StatMetric.SALARY for request in requests),
    )
    counted: list[list[tuple[_Row, bool]]] = [[] for _ in classifiers]
    pending = await asyncio.to_thread(_count_batch, classifiers, counted, rows)
    async for batch in _description_batches(session, pending):
        await asyncio.to_thread(_count_descriptions, classifiers, counted, batch)
    return tuple(
        [
            await _skill_summary(session, request, matches)
            if request.metric is StatMetric.SKILLS
            else _summary(request, matches)
            for request, matches in zip(requests, counted, strict=True)
        ]
    )


def _count_batch(
    classifiers: Sequence[_Classifier],
    counted: list[list[tuple[_Row, bool]]],
    rows: Sequence[_Row],
) -> dict[_Row, list[int]]:
    pending: dict[_Row, list[int]] = {}
    for index, classifier in enumerate(classifiers):
        for row in rows:
            verdict = classifier.verdict(row, None, final=False)
            if verdict is None:
                pending.setdefault(row, []).append(index)
            elif verdict[0]:
                counted[index].append((row, verdict[1]))
    return pending


def _count_descriptions(
    classifiers: Sequence[_Classifier],
    counted: list[list[tuple[_Row, bool]]],
    batch: Sequence[tuple[_Row, str | None, list[int]]],
) -> None:
    for row, body, indexes in batch:
        for index in indexes:
            verdict = classifiers[index].verdict(row, body, final=True)
            if verdict is None:
                raise RuntimeError("a posting stayed undecided after its description was read")
            if verdict[0]:
                counted[index].append((row, verdict[1]))


async def _open_rows(
    session: AsyncSession, *, first_seen: bool, since: datetime | None, salary: bool
) -> list[_Row]:
    statement = (
        select(
            Posting.id,
            Posting.title,
            Posting.location,
            Company.name,
            Posting.country_code,
            Posting.state_code,
            Posting.is_remote,
            Posting.locations_json,
        )
        .outerjoin(Company, Company.id == Posting.company_id)
        .where(Posting.closed_at.is_(None))
    )
    if first_seen:
        statement = statement.add_columns(Posting.first_seen_at)
    if since is not None:
        statement = statement.where(Posting.first_seen_at >= since)
    if salary:
        annual_usd = and_(Posting.salary_currency == "USD", Posting.salary_period == "year")
        statement = statement.add_columns(
            case((annual_usd, Posting.salary_min)), case((annual_usd, Posting.salary_max))
        )
    rows = await session.execute(statement)
    if not first_seen and not salary:
        return [
            _Row(ident, title, location, company, country, state, remote, office_facts(offices))
            for ident, title, location, company, country, state, remote, offices in rows.all()
        ]
    return [
        _Row(
            ident,
            title,
            location,
            company,
            country,
            state,
            remote,
            office_facts(offices),
            values[0] if first_seen else None,
            values[-2] if salary else None,
            values[-1] if salary else None,
        )
        for ident, title, location, company, country, state, remote, offices, *values in rows.all()
    ]


async def _description_batches(
    session: AsyncSession, pending: dict[_Row, list[int]]
) -> AsyncIterator[list[tuple[_Row, str | None, list[int]]]]:
    rows = list(pending)
    for start in range(0, len(rows), DESCRIPTION_BATCH):
        batch = rows[start : start + DESCRIPTION_BATCH]
        result = await session.execute(
            select(Posting.id, Posting.description_raw).where(
                one_of(Posting.id, [row.id for row in batch])
            )
        )
        found: dict[uuid.UUID, str | None] = {
            ident: description for ident, description in result.all()
        }
        yield [(row, found.get(row.id), pending[row]) for row in batch]


def _percent(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 2) if whole else None


def _summary(request: StatsRequest, counted: list[tuple[_Row, bool]]) -> PostingStats:
    total = len(counted)
    matching = sum(1 for _, shared in counted if shared) if request.asks_share else None
    groups, other, unclassified = _groups(request, [row for row, _ in counted], total)
    kinds: Counter[str] = Counter()
    if request.title_kind is not None:
        for row, shared in counted:
            if (not request.asks_share or shared) and (kind := _kind_of(row.title or "")):
                kinds[full_title(kind)] += 1
    exact = kinds.pop(full_title(request.title_kind), 0) if request.title_kind else None
    related = min(kinds, key=lambda kind: (-kinds[kind], kind), default=None)
    lows: list[float] = []
    highs: list[float] = []
    salary_count = 0
    paid: dict[str, float] = {}
    if request.metric is StatMetric.SALARY:
        for row, _ in counted:
            if row.salary_min is not None:
                lows.append(row.salary_min)
            if row.salary_max is not None:
                highs.append(row.salary_max)
                job = f"{row.title or 'Untitled'} at {row.company or 'an unnamed company'}"
                paid[job] = max(paid.get(job, 0.0), row.salary_max)
            if row.salary_min is not None or row.salary_max is not None:
                salary_count += 1
    return PostingStats(
        scope=_scope(request),
        total=total,
        share_of=_share_words(request) if request.asks_share else None,
        matching=matching,
        percentage=_percent(matching, total) if matching is not None else None,
        group_by=request.group_by,
        groups=groups,
        other=other,
        unclassified=unclassified,
        notes=_notes(request),
        title_kind_count=exact,
        related_title=related,
        salary_count=salary_count,
        median_low=median(lows) if salary_count >= 5 and lows else None,
        median_high=median(highs) if salary_count >= 5 and highs else None,
        top_paid=tuple(sorted(paid.items(), key=lambda item: (-item[1], item[0]))[:TOP_PAID]),
    )


async def _skill_summary(
    session: AsyncSession, request: StatsRequest, counted: list[tuple[_Row, bool]]
) -> PostingStats:
    summary = _summary(request, counted)
    if not counted:
        return summary
    rows = await session.execute(
        select(PostingSkillRead.posting_id, PostingSkill.skill)
        .outerjoin(
            PostingSkill,
            and_(
                PostingSkill.posting_id == PostingSkillRead.posting_id,
                PostingSkill.strength == "required",
                PostingSkill.is_option.is_(False),
            ),
        )
        .where(one_of(PostingSkillRead.posting_id, [row.id for row, _ in counted]))
    )
    read = set()
    skills: Counter[str] = Counter()
    for posting_id, skill in rows:
        read.add(posting_id)
        if skill is not None:
            skills[skill] += 1
    groups = tuple(
        StatsGroup(label=skill_label(skill), count=count, percentage=None)
        for skill, count in sorted(skills.items(), key=lambda item: (-item[1], item[0]))[:10]
    )
    return summary.model_copy(update={"groups": groups, "skills_read": len(read)})


def _label(group_by: GroupBy, row: _Row) -> str | None:
    if group_by is GroupBy.ROLE:
        role = _role_of(row.title or "")
        return display_name(role) if role else None
    if group_by is GroupBy.TITLE:
        return _words_of(row.title or "") or None
    return row.company or None


def _groups(
    request: StatsRequest, rows: list[_Row], total: int
) -> tuple[tuple[StatsGroup, ...], int, int]:
    """The `top` groups, the postings in the groups after them, and the unlabelled."""
    if request.group_by is None:
        return (), 0, 0
    group_by = request.group_by
    labels: Counter[str | None] = Counter(_label(group_by, row) for row in rows)
    unclassified = labels.pop(None, 0)
    ranked = sorted(
        ((label, count) for label, count in labels.items() if label is not None),
        key=lambda item: (-item[1], item[0]),
    )
    shown = tuple(
        StatsGroup(label=label, count=count, percentage=_percent(count, total))
        for label, count in ranked[: request.top]
    )
    return shown, sum(count for _, count in ranked[request.top :]), unclassified


def _kind_words(roles: tuple[str, ...], title: str | None) -> str:
    words = " or ".join(display_name(role) for role in roles)
    if title:
        words = f'{words} "{title}"'.strip()
    return words


def _subject(mode: WorkMode, roles: tuple[str, ...], title: str | None, level: Level | None) -> str:
    return " ".join(part for part in (_MODE_WORDS[mode], level, _kind_words(roles, title)) if part)


def place_words(request: StatsRequest) -> str:
    if request.place is Place.EVERYWHERE:
        return "everywhere"
    if request.place is Place.CALIFORNIA:
        return "with an office in California"
    if request.place is Place.BAY_AREA:
        if request.cities:
            return "with an office in " + " or ".join(city.title() for city in request.cities)
        return "with an office in the Bay Area"
    settings = get_settings()
    if not settings.search_us_only:
        area = "no location limit"
    elif settings.search_remote_outside_california:
        area = "California in any working mode, and the rest of the United States remote only"
    else:
        area = "the United States"
    return f"in your search area ({area})"


def _scope(request: StatsRequest) -> str:
    subject = _subject(request.work_mode, request.roles, request.title, request.level) or "open"
    return f"{subject} postings {place_words(request)}"


def _share_words(request: StatsRequest) -> str:
    return _subject(
        request.share_work_mode, request.share_roles, request.share_title, request.share_level
    )


def _notes(request: StatsRequest) -> tuple[str, ...]:
    notes = ["Counts are open postings: a job listed on two boards counts twice."]
    if request.group_by is GroupBy.ROLE:
        known = ", ".join(display_name(role) for role in sorted(ROLE_ALIASES))
        notes.append(
            f"Roles are the role table's {len(ROLE_ALIASES)} ({known}). "
            "A title it does not know is counted as unclassified, not guessed."
        )
    if request.place in (Place.CALIFORNIA, Place.BAY_AREA):
        notes.append("A remote posting that names no office there is not counted as there.")
    if request.work_mode is not WorkMode.ANY or request.share_work_mode is not WorkMode.ANY:
        notes.append(
            "Remote follows the job board, then the title or location, then a description "
            "that says this role is remote."
        )
    return tuple(notes)
