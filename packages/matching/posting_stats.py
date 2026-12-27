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
import calendar
import re
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from statistics import median
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, and_, case, func, null, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.config import get_settings
from packages.core.models import Company, Posting
from packages.core.models_skill_links import PostingSkill, PostingSkillRead
from packages.matching.chunk_search import one_of
from packages.matching.filters import detect_seniority
from packages.matching.gaps import skill_label
from packages.matching.locality import (
    STATE_BY_CODE,
    area_exclusion,
    names_bay_area_office,
    names_california_office,
    names_city_office,
    prose_can_keep,
    reads_as_remote,
    remote_by_metadata,
)
from packages.matching.location_fields import OfficeFacts, office_facts
from packages.matching.question_vocab import RANKS
from packages.matching.question_words import spellings
from packages.matching.retrieve import _metadata_area_exclusion, resolve_company_name
from packages.matching.roles import ROLE_ALIASES, canonical, display_name, normalize
from packages.matching.stats_schema import (
    GroupBy,
    Level,
    ListingState,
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
    company_id: uuid.UUID | None = None
    published_at: datetime | None = None
    closed: bool = False
    described: bool = True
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
    return not title_words or says_title(title_words, title)


def says_title(words: str, title: str) -> bool:
    """Whether a title's role words include these, in either spelling of ML."""
    padded = f" {_words_of(title)} "
    return any(f" {spelling} " in padded for spelling in spellings(words))


def _one_line(text: str | None) -> str:
    return " ".join((text or "").split()).casefold()


def _is_exactly(asked: str, title: str | None) -> bool:
    """The same words. Punctuation counts only when the owner typed some."""
    asked, title = _one_line(asked), _one_line(title)
    if re.fullmatch(r"[\w ]+", asked):
        title = _one_line(re.sub(r"[^\w+#.]+", " ", title))
    return asked == title


@lru_cache(maxsize=256)
def _place_pattern(name: str) -> re.Pattern[str]:
    codes = [code for code, state in STATE_BY_CODE.items() if state == name.casefold()]
    written = [re.escape(name), *(rf"(?<=, ){code}" for code in codes)]
    return re.compile(rf"(?<!\w)(?:{'|'.join(written)})(?!\w)", re.IGNORECASE)


def _located_in(name: str, row: _Row) -> bool:
    """Whether the posting's own location field names the place, by name or state code."""
    if row.state_code and STATE_BY_CODE.get(row.state_code.upper()) == name.casefold():
        return True
    return bool(_place_pattern(name).search(row.location or ""))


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


def window_bounds(window: str, now: datetime) -> tuple[datetime, datetime]:
    """[from, to) in the owner's time zone; a week starts on Monday."""
    if window.split()[0].isdigit():
        return now - timedelta(days=int(window.split()[0])), now + timedelta(seconds=1)
    local = now.astimezone(ZoneInfo("America/Los_Angeles"))
    today = local.replace(hour=0, minute=0, second=0, microsecond=0)
    week = today - timedelta(days=today.weekday())
    month = today.replace(day=1)
    if window.startswith("in "):
        number = [name.casefold() for name in calendar.month_name].index(window[3:])
        year = today.year - (1 if number > today.month else 0)
        first = month.replace(year=year, month=number)
        return first.astimezone(UTC), (first + timedelta(days=32)).replace(day=1).astimezone(UTC)
    if window.startswith("since "):
        since = {"yesterday": today - timedelta(days=1), "last week": week - timedelta(days=7)}
        names = [name.casefold() for name in calendar.day_name]
        day = window.removeprefix("since ")
        first = since.get(day) or today - timedelta(days=(today.weekday() - names.index(day)) % 7)
        return first.astimezone(UTC), (today + timedelta(days=1)).astimezone(UTC)
    start, end = {
        "today": (today, today + timedelta(days=1)),
        "yesterday": (today - timedelta(days=1), today),
        "this week": (week, week + timedelta(days=7)),
        "last week": (week - timedelta(days=7), week),
        "this month": (month, (month + timedelta(days=32)).replace(day=1)),
        "last month": ((month - timedelta(days=1)).replace(day=1), month),
    }[window]
    return start.astimezone(UTC), end.astimezone(UTC)


def _inside(when: datetime | None, bounds: tuple[datetime, datetime] | None) -> bool:
    return bounds is None or (when is not None and bounds[0] <= when < bounds[1])


@dataclass(frozen=True)
class _Known:
    """What the filters look up by posting id, read once for all the requests."""

    employers: Mapping[str, frozenset[uuid.UUID]] = field(default_factory=dict)
    skills: Mapping[str, frozenset[uuid.UUID]] = field(default_factory=dict)
    mentions: Mapping[str, frozenset[uuid.UUID]] = field(default_factory=dict)


@lru_cache(maxsize=16)
def _rank_pattern(ranks: tuple[str, ...]) -> re.Pattern[str]:
    words = "|".join(RANKS[rank] for rank in ranks)
    return re.compile(rf"(?<![a-z0-9])(?:{words})(?![a-z0-9])", re.IGNORECASE)


class _Classifier:
    """Whether a posting is counted, and in the share, from what is read of it so far."""

    def __init__(self, request: StatsRequest, now: datetime, known: _Known) -> None:
        settings = get_settings()
        self.request = request
        self.company_ids = known.employers.get(request.company or "", frozenset())
        self.not_company = known.employers.get(request.without_company or "", frozenset())
        self.held = [known.skills[skill] for skill in request.skills]
        if request.mentions:
            self.held.append(known.mentions[request.mentions])
        self.seen = window_bounds(request.first_seen, now) if request.first_seen else None
        self.published = window_bounds(request.published, now) if request.published else None
        self.us_only = settings.search_us_only
        self.remote_outside = settings.search_remote_outside_california
        self.allow_unstated = settings.search_unstated_location

    def verdict(
        self, row: _Row, description: str | None, *, final: bool
    ) -> tuple[bool, bool] | None:
        """(counted, in the share), or None when only the description can say."""
        request = self.request
        if request.state is not ListingState.ANY and row.closed != (
            request.state is ListingState.CLOSED
        ):
            return (False, False)
        if not _inside(row.first_seen_at, self.seen):
            return (False, False)
        if not _inside(row.published_at, self.published):
            return (False, False)
        if request.company and row.company_id not in self.company_ids:
            return (False, False)
        if request.exact_title and not _is_exactly(request.exact_title, row.title):
            return (False, False)
        if row.company_id in self.not_company:
            return (False, False)
        if request.without_place and self._in_named_place(request.without_place, row):
            return (False, False)
        title = row.title or ""
        if request.any_titles and not any(says_title(words, title) for words in request.any_titles):
            return (False, False)
        if request.ranks and not _rank_pattern(request.ranks).search(title):
            return (False, False)
        if request.without_ranks and _rank_pattern(request.without_ranks).search(title):
            return (False, False)
        if any(row.id not in ids for ids in self.held):
            return (False, False)
        if any(says_title(words, title) for words in request.without_titles):
            return (False, False)
        if request.located and not _located_in(request.located, row):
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
        if place is Place.UNSTATED:
            return not (row.location or "").strip() and not row.offices
        if place is Place.OUTSIDE:
            inside = self._in_area(row, description, final=final)
            return None if inside is None else not inside
        if place is Place.CALIFORNIA:
            return names_california_office(row.location, title=row.title)
        if place is Place.BAY_AREA:
            if self.request.cities:
                return names_city_office(row.location, title=row.title, cities=self.request.cities)
            return names_bay_area_office(row.location, title=row.title)
        return self._in_area(row, description, final=final)

    @staticmethod
    def _in_named_place(name: str, row: _Row) -> bool:
        if name in {"california", "ca"}:
            return bool(names_california_office(row.location, title=row.title))
        return _located_in(name, row)

    def _in_area(self, row: _Row, description: str | None, *, final: bool) -> bool | None:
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
    return tuple(counted.stats for counted in await counted_postings(session, requests))


@dataclass(frozen=True)
class Counted:
    """A count and the rows behind it, newest first, so a list can never differ from it."""

    stats: PostingStats
    posting_ids: tuple[uuid.UUID, ...]


async def counted_postings(
    session: AsyncSession, requests: Sequence[StatsRequest]
) -> tuple[Counted, ...]:
    """Share the rows and description reads across the requests in one question."""
    now = datetime.now(UTC)
    known = await _look_up(session, requests)
    classifiers = [_Classifier(request, now, known) for request in requests]
    rows = await _rows(session, requests, classifiers)
    counted: list[list[tuple[_Row, bool]]] = [[] for _ in classifiers]
    pending = await asyncio.to_thread(_count_batch, classifiers, counted, rows)
    async for batch in _description_batches(session, pending):
        await asyncio.to_thread(_count_descriptions, classifiers, counted, batch)
    results: list[Counted] = []
    for request, matches in zip(requests, counted, strict=True):
        stats = (
            await _skill_summary(session, request, matches)
            if request.metric is StatMetric.SKILLS
            else _summary(request, matches)
        )
        if request.published:
            undated = [row for row in rows if row.published_at is None]
            stats = stats.model_copy(
                update={"undated": _fitting(request, {"published": None}, undated, now, known)}
            )
        if request.skills or request.mentions:
            bare = [row for row in rows if not row.described]
            without = {"skills": (), "mentions": None}
            stats = stats.model_copy(
                update={"undescribed": _fitting(request, without, bare, now, known)}
            )
        if request.skills:
            stats = stats.model_copy(
                update={"required": await _requiring(session, request, [row for row, _ in matches])}
            )
        named = [name for name in (request.company, request.without_company) if name]
        if not all(known.employers[name] for name in named):
            stats = stats.model_copy(update={"company_known": False})
        newest = sorted(
            (row for row, _ in matches),
            key=lambda row: (row.first_seen_at or datetime.min.replace(tzinfo=UTC), str(row.id)),
            reverse=True,
        )
        results.append(Counted(stats, tuple(row.id for row in newest)))
    return tuple(results)


def _fitting(
    request: StatsRequest,
    dropped: Mapping[str, object],
    rows: Sequence[_Row],
    now: datetime,
    known: _Known,
) -> int:
    """How many rows would be counted but for a filter nothing on them can answer."""
    classifier = _Classifier(request.model_copy(update=dict(dropped)), now, known)
    verdicts = (classifier.verdict(row, None, final=True) for row in rows)
    return sum(1 for verdict in verdicts if verdict is not None and verdict[0])


def _says_in_text(phrase: str) -> ColumnElement[bool]:
    spelled = "|".join(re.escape(part) for part in spellings(phrase)).replace(r"\ ", "[ -]+")
    whole = rf"(^|[^[:alnum:]])({spelled})s?([^[:alnum:]]|$)"
    return Posting.description_raw.op("~*")(whole)


async def _look_up(session: AsyncSession, requests: Sequence[StatsRequest]) -> _Known:
    skills: dict[str, frozenset[uuid.UUID]] = {}
    for skill in {skill for request in requests for skill in request.skills}:
        rows = await session.scalars(
            select(PostingSkill.posting_id).where(PostingSkill.skill == skill)
        )
        # Skills are read after a posting is stored. Until then its text answers.
        unread = await session.scalars(
            select(Posting.id)
            .outerjoin(PostingSkillRead, PostingSkillRead.posting_id == Posting.id)
            .where(PostingSkillRead.posting_id.is_(None), _says_in_text(skill_label(skill)))
        )
        skills[skill] = frozenset(rows) | frozenset(unread)
    mentions: dict[str, frozenset[uuid.UUID]] = {}
    for phrase in {request.mentions for request in requests if request.mentions}:
        found = await session.scalars(select(Posting.id).where(_says_in_text(phrase)))
        mentions[phrase] = frozenset(found)
    return _Known(
        employers={
            name: await _company_ids(session, name)
            for request in requests
            for name in (request.company, request.without_company)
            if name
        },
        skills=skills,
        mentions=mentions,
    )


async def _requiring(session: AsyncSession, request: StatsRequest, rows: Sequence[_Row]) -> int:
    """How many of the counted postings require every skill, rather than naming it."""
    if not rows:
        return 0
    held = await session.execute(
        select(PostingSkill.posting_id)
        .where(
            PostingSkill.skill.in_(request.skills),
            PostingSkill.strength == "required",
            one_of(PostingSkill.posting_id, [row.id for row in rows]),
        )
        .group_by(PostingSkill.posting_id)
        .having(func.count() == len(request.skills))
    )
    return len(held.all())


async def _company_ids(session: AsyncSession, name: str) -> frozenset[uuid.UUID]:
    """Every employer row with this whole name, else the one it is known by, or both of two."""
    if ids := await _one_company(session, name):
        return ids
    parts = re.split(r" (?:and|or) ", name)
    found = [await _one_company(session, part) for part in parts] if len(parts) > 1 else []
    return frozenset().union(*found) if found and all(found) else frozenset()


async def _one_company(session: AsyncSession, name: str) -> frozenset[uuid.UUID]:
    surface = " ".join(re.findall(r"\w+", name.casefold()))
    rows = await session.execute(select(Company.id, Company.name).where(Company.name.is_not(None)))
    exact = frozenset(
        ident
        for ident, known in rows.all()
        if " ".join(re.findall(r"\w+", (known or "").casefold())) == surface
    )
    if exact:
        return exact
    resolved = await resolve_company_name(session, name)
    return frozenset(resolved[0]) if resolved is not None else frozenset()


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


async def _rows(
    session: AsyncSession, requests: Sequence[StatsRequest], classifiers: Sequence[_Classifier]
) -> list[_Row]:
    """The rows any request could count, with only the columns one of them reads."""
    annual_usd = and_(Posting.salary_currency == "USD", Posting.salary_period == "year")
    salary = any(request.metric is StatMetric.SALARY for request in requests)
    statement = select(
        Posting.id,
        Posting.title,
        Posting.location,
        Company.name,
        Posting.country_code,
        Posting.state_code,
        Posting.is_remote,
        Posting.locations_json,
        Posting.company_id,
        Posting.published_at,
        Posting.closed_at.is_not(None),
        Posting.first_seen_at,
        Posting.description_raw.is_not(None),
        case((annual_usd, Posting.salary_min)) if salary else null(),
        case((annual_usd, Posting.salary_max)) if salary else null(),
    ).outerjoin(Company, Company.id == Posting.company_id)
    if all(request.state is ListingState.OPEN for request in requests):
        statement = statement.where(Posting.closed_at.is_(None))
    seen = [classifier.seen for classifier in classifiers]
    if all(seen):
        statement = statement.where(
            Posting.first_seen_at >= min(bounds[0] for bounds in seen if bounds)
        )
    found = (await session.execute(statement)).all()
    return [
        _Row(
            id=ident,
            title=title,
            location=location,
            company=company,
            country_code=country,
            state_code=state,
            is_remote=remote,
            offices=office_facts(offices),
            company_id=company_id,
            published_at=published,
            closed=closed,
            first_seen_at=first_seen,
            described=described,
            salary_min=low,
            salary_max=high,
        )
        for (
            ident,
            title,
            location,
            company,
            country,
            state,
            remote,
            offices,
            company_id,
            published,
            closed,
            first_seen,
            described,
            low,
            high,
        ) in found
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
        companies=len({row.company_id for row, _ in counted if row.company_id is not None}),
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
    if request.place is Place.OUTSIDE:
        return "outside your search area"
    if request.place is Place.UNSTATED:
        return "that state no location"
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
