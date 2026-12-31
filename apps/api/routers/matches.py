"""Match feed and an explicit queue trigger for rescoring.

`packages/matching/` scores postings and writes Match rows during a crawl, and
nothing could read them back, so §9 Phase 5's "match feed in the dashboard" had
a working scorer and no feed.

Every match carries the breakdown that produced its score. A feed that shows a
number and not the reasoning is a ranking the owner has to take on trust, and
the score decides what gets applied to.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import UTC, datetime
from functools import partial
from heapq import nlargest
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import defer
from starlette.concurrency import run_in_threadpool

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from apps.api.routers.ranking import preferences_for
from apps.worker.rescore_job import RESCORE_TASK_KIND, request_rescore
from packages.core import heartbeat
from packages.core.config import get_settings
from packages.core.enums import ErrorCode, QueueTaskStatus
from packages.core.heartbeat import WorkerState
from packages.core.models import Application, CompanyCrawlState, Match, Posting, Profile, QueueTask
from packages.core.models_jobs import PostingCopy
from packages.core.schemas import (
    CalibrationOut,
    CrawlStartOut,
    FoundJobOut,
    KeywordHitOut,
    MatchDecision,
    MatchDecisionOut,
    MatchOut,
    MatchSummaryOut,
    ProjectCoverageOut,
)
from packages.core.schemas_search import MatchFeedFilterQuery
from packages.crawler.leads import is_lead, is_unread
from packages.evals.feedback import update_candidates
from packages.matching import project_coverage
from packages.matching.closing import closing_date
from packages.matching.employers import employers
from packages.matching.feed_order import NEAREST, Ranked, in_feed_order
from packages.matching.filters import eligibility_of, experience_of
from packages.matching.job_lookup import find_jobs
from packages.matching.keywords import find as find_keyword
from packages.matching.keywords import parse as parse_keyword
from packages.matching.locality import locality_of
from packages.matching.locality import rank as locality_rank
from packages.matching.manual_import import typed_companies
from packages.matching.personalize import SKIP_REASONS, Applied, adjust, headroom
from packages.matching.requirements import EDUCATION_LEVELS, PERIODS
from packages.matching.search import (
    ROLE_FILTERS,
    SENIORITY_ORDER,
    SPONSORSHIP_FILTERS,
    SearchFilters,
    title_names_role,
)
from packages.matching.search import matches as filter_matches
from packages.matching.skill_vocab import normalize_skill

router = APIRouter(prefix="/matches", tags=["matches"])

#: Whether the cards kept so far already hold the page, given the last match read.
PageCheck = Callable[[list[tuple[Match, Posting]], Ranked], Awaitable[bool]]
#: Every listing of a job, by the profile whose card shows it and the job's group.
GroupSources = dict[tuple[uuid.UUID, uuid.UUID | None], list[dict[str, object]]]


class RescoreStatusOut(BaseModel):
    pending: int
    running: bool
    worker_alive: bool
    last_status: str | None
    last_finished_at: datetime | None


@router.post("/rescore", response_model=CrawlStartOut, status_code=202)
async def start_rescore(session: SessionDep) -> CrawlStartOut:
    """Deliberately queue all-profile scoring; the loopback middleware applies."""
    queued = await request_rescore(session)
    await session.commit()
    return CrawlStartOut(
        queued=queued,
        already_waiting=0 if queued else 1,
        worker_alive=any(
            worker.state is WorkerState.ALIVE for worker in await heartbeat.workers(session)
        ),
    )


@router.get("/rescore", response_model=RescoreStatusOut)
async def rescore_status(session: SessionDep) -> RescoreStatusOut:
    tasks = list(
        (
            await session.scalars(
                select(QueueTask).where(
                    QueueTask.kind == RESCORE_TASK_KIND,
                    QueueTask.status.in_(
                        (QueueTaskStatus.PENDING.value, QueueTaskStatus.RUNNING.value)
                    ),
                )
            )
        ).all()
    )
    last = await session.scalar(
        select(QueueTask)
        .where(
            QueueTask.kind == RESCORE_TASK_KIND,
            QueueTask.status.in_(
                (
                    QueueTaskStatus.DONE.value,
                    QueueTaskStatus.FAILED.value,
                    QueueTaskStatus.CANCELLED.value,
                )
            ),
        )
        .order_by(QueueTask.finished_at.desc().nulls_last())
        .limit(1)
    )
    now = datetime.now(UTC)
    running = any(
        task.status == QueueTaskStatus.RUNNING.value
        and task.lease_expires_at is not None
        and task.lease_expires_at > now
        for task in tasks
    )
    return RescoreStatusOut(
        pending=len(tasks),
        running=running,
        worker_alive=any(
            worker.state is WorkerState.ALIVE for worker in await heartbeat.workers(session)
        ),
        last_status=last.status if last else None,
        last_finished_at=last.finished_at if last else None,
    )


def _lag_hours(posting: Posting) -> float | None:
    """How long the crawler took to notice, in hours.

    None when the board reports no publication date. That is an unmeasurable
    lag, not a lag of zero, and reporting it as zero would flatter the number
    the measurement exists to question.
    """
    if posting.published_at is None:
        return None
    published = posting.published_at
    if published.tzinfo is None:
        published = published.replace(tzinfo=UTC)
    seen = posting.first_seen_at
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=UTC)
    return round(max((seen - published).total_seconds(), 0.0) / 3600, 2)


DEFAULT_LIMIT = 50
MAX_LIMIT = 200

#: Below this many kept postings, a suggested threshold would be noise
#: dressed as a measurement.
MIN_DECISIONS_TO_SUGGEST = 10


@router.get("", response_model=list[MatchOut])
async def list_matches(
    session: SessionDep,
    feed_filters: Annotated[MatchFeedFilterQuery, Depends()],
    profile_id: uuid.UUID | None = None,
    #: One posting's score. The other filters still apply to it.
    posting_id: uuid.UUID | None = None,
    min_score: float = Query(default=0.0, ge=0.0, le=1.0),
    include_applied: bool = True,
    #: Only the career-ops Map's unchecked leads, which are otherwise left out.
    leads: bool = False,
    #: The swipe feed's filter: only what the owner has not ruled on yet.
    undecided_only: bool = False,
    limit: int = Query(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
    # Search filters — what the owner asked to see. Deliberately not read from
    # the profile: narrowing a search must not change what goes on a form.
    keywords: str = "",
    #: One role from `ROLE_FILTERS`, read from the title alone. A vocabulary
    #: rather than free text, so a typo is a 400 and not "no preference".
    role: str | None = None,
    locations: str = "",
    remote: bool | None = None,
    min_seniority: str | None = None,
    max_seniority: str | None = None,
    posted_within_days: int | None = Query(default=None, ge=1, le=3650),
    include_closed: bool = False,
    #: None means "use the standing preference" (Settings.search_us_only).
    #: Pass false to look outside the US for one call.
    us_only: bool | None = None,
    #: None means "use the standing preference"
    #: (Settings.search_remote_outside_california). Pass false to see on-site
    #: roles nationwide, which is what relocating would want.
    remote_outside_california: bool | None = None,
    #: None means "use the standing preference" (Settings.search_unstated_location).
    #: Pass true to also see jobs that say neither California nor remote.
    allow_unknown_location: bool | None = None,
    allow_unknown_seniority: bool = False,
    # Structured requirements. Each refuses to treat an unknown as satisfied
    # unless its include_unknown_* switch says otherwise.
    min_salary: float | None = Query(default=None, ge=0),
    salary_currency: str = Query(default="USD", min_length=3, max_length=3),
    salary_period: str = "year",
    include_unknown_salary: bool = False,
    salary_unstated_period_as_year: bool = False,
    wanted_skills: str = "",
    lacking_skills: str = "",
    include_unknown_skills: bool = False,
    max_education: str | None = None,
    include_unknown_education: bool = False,
    # Work authorization. A feed filter, never a profile answer (§1): it
    # narrows what the owner sees and is never typed onto an application.
    #: `available` keeps only postings stating sponsorship is available. Pair
    #: with `include_unknown_sponsorship` to drop only explicit refusals.
    sponsorship: str | None = None,
    include_unknown_sponsorship: bool = False,
    exclude_citizenship_restricted: bool = False,
    #: `base` orders by the similarity score; `personalized` by the base score
    #: adjusted with the owner's explicit ranking preferences.
    rank: str = "base",
) -> list[MatchOut]:
    """Scored postings, best first.

    `include_applied=false` hides postings already applied to, which is what
    the feed wants by default once a search is under way — the interesting
    question is what is left, not what is done.
    """
    if profile_id is not None and await session.get(Profile, profile_id) is None:
        raise ApiError(ErrorCode.NOT_FOUND, "profile not found")

    filters = SearchFilters(
        keywords=tuple(k.strip() for k in keywords.split(",") if k.strip()),
        role=_one_of(role, ROLE_FILTERS, "role") if role else None,
        locations=tuple(loc.strip() for loc in locations.split(",") if loc.strip()),
        remote=remote,
        work_arrangement=feed_filters.work_arrangement,
        employment_type=feed_filters.employment_type,
        source=feed_filters.source,
        min_seniority=min_seniority,
        max_seniority=max_seniority,
        posted_within_days=posted_within_days,
        include_closed=include_closed,
        us_only=get_settings().search_us_only if us_only is None else us_only,
        remote_outside_california=(
            get_settings().search_remote_outside_california
            if remote_outside_california is None
            else remote_outside_california
        ),
        allow_unknown_location=(
            get_settings().search_unstated_location
            if allow_unknown_location is None
            else allow_unknown_location
        ),
        allow_unknown_seniority=allow_unknown_seniority,
        min_salary=min_salary,
        salary_currency=salary_currency.upper(),
        salary_period=_one_of(salary_period, PERIODS, "salary_period"),
        include_unknown_salary=include_unknown_salary,
        salary_unstated_period_as_year=salary_unstated_period_as_year,
        wanted_skills=_skill_keys(wanted_skills, "wanted_skills"),
        lacking_skills=_skill_keys(lacking_skills, "lacking_skills"),
        include_unknown_skills=include_unknown_skills,
        max_education=(
            _one_of(max_education, EDUCATION_LEVELS, "max_education") if max_education else None
        ),
        include_unknown_education=include_unknown_education,
        sponsorship=(
            _one_of(sponsorship, SPONSORSHIP_FILTERS, "sponsorship") if sponsorship else None
        ),
        include_unknown_sponsorship=include_unknown_sponsorship,
        exclude_citizenship_restricted=exclude_citizenship_restricted,
    )

    for level in (min_seniority, max_seniority):
        if level is not None and level not in SENIORITY_ORDER:
            raise ApiError(
                ErrorCode.INVALID_REQUEST,
                f"unknown seniority {level!r}; expected one of {', '.join(SENIORITY_ORDER)}",
            )

    if rank not in ("base", "personalized"):
        raise ApiError(ErrorCode.INVALID_REQUEST, "rank must be base or personalized")

    is_full = _page_of(limit)
    if rank == "personalized" and (preferences := await preferences_for(session, profile_id)):
        # Personalized adjustments can promote a match from outside the base page.
        is_full = _personalized_page_of(limit, session, profile_id, headroom(preferences))
    kept, sources = await _match_candidates(
        session,
        filters,
        profile_id=profile_id,
        posting_id=posting_id,
        min_score=min_score,
        include_applied=include_applied,
        undecided_only=undecided_only,
        leads=leads,
        first_batch=limit,
        is_full=is_full,
    )
    personal = await _personalize(session, kept, profile_id)
    if rank == "personalized" and personal:
        kept.sort(
            key=lambda row: (
                locality_rank(locality_of(row[1].location)) if filters.us_only else 0,
                -personal[row[0].id][0],
            )
        )

    page = kept[:limit]
    # Same reasoning as `kept` above: this reads every posting's description
    # with a handful of regexes, which is CPU work, and this API is one process.
    # Bounded by the page rather than the corpus, so it is much cheaper than the
    # filter — but cheap work on the event loop still queues every other route
    # behind it.
    #
    # The experience demand is read in the same pass, for the same two reasons
    # the authorization is read live: a posting scored before the reading
    # existed would otherwise show nothing, and one definition means the filter
    # and the card cannot disagree.
    #
    # The keyword hits are read again for the page, not carried from the
    # filter: grouping can put a different listing of the same job on the card.
    readings = await run_in_threadpool(
        lambda: [
            (
                eligibility_of(posting).as_dict(),
                experience_of(posting),
                _keyword_hits(posting, filters.keywords),
                closing_date(posting.description_raw, seen_on=posting.first_seen_at.date()),
            )
            for _, posting in page
        ]
    )

    unanswered = await _boards_unanswered(session, page)
    coverage = await project_coverage.for_page(session, page)
    listings = await _with_copies(session, page, sources)
    companies = await typed_companies(session, [posting.id for _, posting in page])
    named = await employers(session, [posting.id for _, posting in page])

    feed: list[MatchOut] = []
    for (match, posting), reading in zip(page, readings, strict=True):
        authorization, demanded, hits, closes_on = reading
        reasons = match.reasons_json or {}
        feed.append(
            MatchOut(
                id=match.id,
                profile_id=match.profile_id,
                posting_id=posting.id,
                score=match.score,
                decision=match.decision,
                decided_at=match.decided_at,
                title=posting.title,
                company=companies.get(posting.id),
                employer=named.get(posting.id),
                location=posting.location,
                url=posting.url,
                ats_type=posting.ats_type,
                first_seen_at=posting.first_seen_at,
                published_at=posting.published_at,
                last_seen_at=posting.last_seen_at,
                lag_hours=_lag_hours(posting),
                closes_on=closes_on,
                closed=posting.closed_at is not None,
                is_lead=leads,
                board_unanswered=posting.company_id in unanswered,
                board_last_answered_at=(
                    unanswered.get(posting.company_id) if posting.company_id else None
                ),
                title_similarity=float(reasons.get("title_similarity") or 0.0),
                body_similarity=float(reasons.get("body_similarity") or 0.0),
                matched_terms=list(reasons.get("matched_terms") or []),
                missing_terms=list(reasons.get("missing_terms") or []),
                # `or None` rather than `or {}`: an empty dict is truthy in
                # the dashboard, so "no rubric" has to be falsy on the wire.
                legitimacy=dict(reasons["legitimacy"]) if reasons.get("legitimacy") else None,
                rubric=dict(reasons["rubric"]) if reasons.get("rubric") else None,
                excluded_by=list(reasons.get("excluded_by") or []),
                # Read live rather than from `reasons_json`. Two reasons: the
                # stored reasons were written by whichever rescore last ran, so
                # a posting scored before this existed would show nothing at
                # all — and "nothing" is the one rendering that must not happen
                # here, since a blank authorization line reads as "no
                # restrictions". It also means the filter and the card cannot
                # disagree: both call `filters.eligibility_of`.
                eligibility=authorization,
                # None when the posting states nothing, so the card renders no
                # line at all. An "unknown" here would be wrong in a way the
                # authorization line is not: a posting that does not mention
                # years has not left a question open, it has no requirement.
                experience=demanded.as_dict() if demanded.stated else None,
                compensation=_compensation(posting),
                requirements=posting.requirements_json,
                sources=listings[match.id],
                personalized_score=personal[match.id][0] if personal else None,
                adjustments=[item.as_dict() for item in personal[match.id][1]] if personal else [],
                keyword_hits=hits,
                project_coverage=(
                    ProjectCoverageOut(**asdict(coverage[match.id]))
                    if match.id in coverage
                    else None
                ),
            )
        )
    return feed


def _keyword_hits(posting: Posting, keywords: tuple[str, ...]) -> list[KeywordHitOut]:
    """Where each keyword matched this posting, with the words around it."""
    found = (find_keyword(parse_keyword(keyword), posting) for keyword in keywords)
    return [KeywordHitOut(**asdict(hit)) for hit in found if hit is not None]


async def _boards_unanswered(
    session: SessionDep, page: list[tuple[Match, Posting]]
) -> dict[uuid.UUID, datetime | None]:
    """When each failing board on this page last answered, by company.

    A failed fetch closes nothing, so a posting stays open for as long as its
    board stays down; the card is where that is said. One query per page.
    """
    company_ids = {posting.company_id for _, posting in page if posting.company_id}
    if not company_ids:
        return {}
    rows = await session.execute(
        select(CompanyCrawlState.company_id, CompanyCrawlState.last_success_at).where(
            CompanyCrawlState.company_id.in_(company_ids),
            CompanyCrawlState.consecutive_failures > 0,
        )
    )
    return {company_id: last_success for company_id, last_success in rows.all()}


async def _match_candidates(
    session: SessionDep,
    filters: SearchFilters,
    *,
    profile_id: uuid.UUID | None,
    posting_id: uuid.UUID | None = None,
    min_score: float,
    include_applied: bool,
    undecided_only: bool,
    leads: bool,
    first_batch: int = 1024,
    is_full: PageCheck | None = None,
) -> tuple[list[tuple[Match, Posting]], GroupSources]:
    """Rank lightweight rows first. Read full postings only until `is_full` says so.

    Without `is_full` every candidate is read, which is what a count needs.
    """
    conditions = [Match.score >= min_score, is_lead() if leads else ~is_unread()]
    if profile_id is not None:
        conditions.append(Match.profile_id == profile_id)
    if posting_id is not None:
        conditions.append(Match.posting_id == posting_id)
    if undecided_only:
        conditions.append(Match.decision.is_(None))
    if not filters.include_closed:
        conditions.append(Posting.closed_at.is_(None))

    applied = set() if include_applied else await _applied_urls(session)
    details = (
        select(Match, Posting)
        .join(Posting, Posting.id == Match.posting_id)
        .options(defer(Posting.description_embedding))
        .where(*conditions)
    )
    kept: list[tuple[Match, Posting]] = []
    sources: GroupSources = {}

    def select_batch(rows: list[tuple[Match, Posting]]) -> list[tuple[Match, Posting]]:
        return [
            (match, posting)
            for match, posting in rows
            if posting.url not in applied
            and (match.profile_id, posting.canonical_job_id) not in sources
            and filter_matches(posting, filters).kept
        ]

    batch_size = max(32, first_batch)
    runs = in_feed_order(
        session,
        conditions,
        by_place=filters.us_only,
        title_fits=partial(title_names_role, role=filters.role) if filters.role else None,
    )
    async for ranked in runs:
        offset = 0
        while offset < len(ranked):
            batch = ranked[offset : offset + batch_size]
            rows = await session.execute(
                details.where(Match.id.in_([row.match_id for row in batch]))
            )
            by_id = {match.id: (match, posting) for match, posting in rows}
            # IN does not preserve rank. Restore it before choosing a group's best copy.
            ordered = [by_id[row.match_id] for row in batch if row.match_id in by_id]
            selected = await run_in_threadpool(select_batch, ordered)
            # This checks all copies, including those outside this batch. Remember
            # processed groups so a later copy cannot fill a second slot.
            unique, groups = await _collapse_groups(
                session,
                selected,
                profile_id=profile_id,
                applied_urls=None if include_applied else applied,
                undecided_only=undecided_only,
            )
            sources.update(groups)
            kept.extend(unique)
            if is_full is not None and await is_full(kept, batch[-1]):
                return kept, sources
            offset += batch_size
            # Narrow searches should not need hundreds of database round trips.
            batch_size = min(1024, batch_size * 2)
    return kept, sources


def _page_of(size: int) -> PageCheck:
    """Full once it holds `size` cards: they arrive in the order they are shown."""

    async def is_full(kept: list[tuple[Match, Posting]], last: Ranked) -> bool:
        return len(kept) >= size

    return is_full


def _personalized_page_of(
    size: int, session: SessionDep, profile_id: uuid.UUID | None, most_added: float
) -> PageCheck:
    """Full once no unread match could be adjusted past the last card.

    Unread matches score no more than `last`, and gain at most `most_added`.
    Only within the nearest place, which is shown whole before any other.
    """

    async def is_full(kept: list[tuple[Match, Posting]], last: Ranked) -> bool:
        if last.place != NEAREST or len(kept) < size:
            return False
        personal = await _personalize(session, kept, profile_id)
        lowest = nlargest(size, (score for score, _ in personal.values()))[-1]
        return last.score + most_added < lowest

    return is_full


async def _applied_urls(session: SessionDep) -> set[str]:
    """Every link applied to, and the link of each posting applied to by a copy's."""
    applied = set(await session.scalars(select(Application.url)))
    through_copies = await session.scalars(
        select(Posting.url)
        .join(PostingCopy, PostingCopy.posting_id == Posting.id)
        .where(PostingCopy.url.in_(select(Application.url)))
    )
    return applied | set(through_copies)


async def _personalize(
    session: SessionDep, kept: list[tuple[Match, Posting]], profile_id: uuid.UUID | None
) -> dict[uuid.UUID, tuple[float, list[Applied]]]:
    """Personalized score per match, or empty when the owner has no preferences."""
    from packages.core.models import Company

    preferences = await preferences_for(session, profile_id)
    if not preferences or not kept:
        return {}
    company_ids = {posting.company_id for _, posting in kept if posting.company_id}
    names = {
        company_id: name
        for company_id, name in (
            await session.execute(
                select(Company.id, Company.name).where(Company.id.in_(company_ids))
            )
        ).all()
    }
    return {
        match.id: adjust(match.score, posting, names.get(posting.company_id), preferences)
        for match, posting in kept
    }


async def _with_copies(
    session: SessionDep, page: list[tuple[Match, Posting]], sources: GroupSources
) -> dict[uuid.UUID, list[dict[str, object]]]:
    """Each card's listings, with the links kept in `posting_copies`, by match id.

    A copy is the same post under another link and not a posting, so it carries
    the id of the one it copies and no decision of its own. A card that stands
    alone and has no copy lists nothing.
    """
    from packages.matching.canonical import copy_source_key, source_key

    grouped = {
        match.id: sources.get((match.profile_id, posting.canonical_job_id), [])
        for match, posting in page
    }
    posting_ids = {posting.id for _, posting in page} | {
        uuid.UUID(str(entry["posting_id"])) for listed in grouped.values() for entry in listed
    }
    if not posting_ids:
        return grouped

    urls: dict[str, list[str]] = {}
    for posting_id, url in (
        await session.execute(
            select(PostingCopy.posting_id, PostingCopy.url)
            .where(PostingCopy.posting_id.in_(posting_ids))
            .order_by(PostingCopy.first_seen_at, PostingCopy.url)
        )
    ).all():
        urls.setdefault(str(posting_id), []).append(url)

    listings: dict[uuid.UUID, list[dict[str, object]]] = {}
    for match, posting in page:
        own = grouped[match.id] or [
            {
                "posting_id": str(posting.id),
                "url": posting.url,
                "source": source_key(posting),
                "closed": posting.closed_at is not None,
                "decision": match.decision,
            }
        ]
        copies = [
            {**entry, "url": url, "source": copy_source_key(url), "decision": None}
            for entry in own
            for url in urls.get(str(entry["posting_id"]), [])
        ]
        listings[match.id] = [*own, *copies] if copies else grouped[match.id]
    return listings


async def _collapse_groups(
    session: SessionDep,
    kept: list[tuple[Match, Posting]],
    *,
    profile_id: uuid.UUID | None,
    applied_urls: set[str] | None,
    undecided_only: bool,
) -> tuple[list[tuple[Match, Posting]], GroupSources]:
    """One card per requisition and profile, carrying every source listing it.

    The best-ranked copy is the card; the others are listed on it, each with
    its own decision. Nothing is dropped from the database and no decision is
    rewritten. Two things are read across the whole group rather than the
    card alone, because they are facts about the requisition:

    - **applied** — a group any copy of which was applied to is hidden when
      applied postings are, or the same job would be offered again;
    - **decided** — the undecided feed hides a group any copy of which was
      already decided, or a skipped job would come back through its twin.
      Only the card's own profile counts: a skip under one is not the other's.
    """
    group_keys = {
        (match.profile_id, posting.canonical_job_id)
        for match, posting in kept
        if posting.canonical_job_id
    }
    group_ids = {group for _, group in group_keys}
    if not group_ids:
        return kept, {}

    members = (
        await session.execute(
            select(
                Posting.id,
                Posting.url,
                Posting.ats_type,
                Posting.canonical_job_id,
                Posting.closed_at,
            )
            .where(Posting.canonical_job_id.in_(group_ids))
            .order_by(Posting.first_seen_at)
        )
    ).all()
    decision_query = select(Match.profile_id, Match.posting_id, Match.decision).where(
        Match.posting_id.in_([member.id for member in members]), Match.decision.is_not(None)
    )
    if profile_id is not None:
        decision_query = decision_query.where(Match.profile_id == profile_id)
    decisions = {
        (owner_id, posting_id): decision
        for owner_id, posting_id, decision in (await session.execute(decision_query)).all()
    }

    from packages.matching.canonical import source_key

    listings: dict[uuid.UUID | None, list[Any]] = {}
    for member in members:
        listings.setdefault(member.canonical_job_id, []).append(member)

    sources: GroupSources = {
        (owner_id, group): [
            {
                "posting_id": str(member.id),
                "url": member.url,
                "source": source_key(member),
                "closed": member.closed_at is not None,
                "decision": decisions.get((owner_id, member.id)),
            }
            for member in listings.get(group, [])
        ]
        for owner_id, group in group_keys
    }

    seen: set[tuple[uuid.UUID, uuid.UUID | None]] = set()
    collapsed: list[tuple[Match, Posting]] = []
    for match, posting in kept:
        group = (match.profile_id, posting.canonical_job_id)
        if posting.canonical_job_id is not None:
            if group in seen:
                continue
            seen.add(group)
            listed = sources.get(group, [])
            if applied_urls is not None and any(entry["url"] in applied_urls for entry in listed):
                continue
            if undecided_only and any(entry["decision"] for entry in listed):
                continue
        collapsed.append((match, posting))
    return collapsed, sources


def _one_of(value: str, allowed: tuple[str, ...], name: str) -> str:
    if value not in allowed:
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            f"unknown {name} {value!r}; expected one of {', '.join(allowed)}",
        )
    return value


def _skill_keys(raw: str, name: str) -> tuple[str, ...]:
    """Typed skills to vocabulary keys. An unrecognized one is refused, not dropped.

    Dropping it would make "does not require Fortran" filter on nothing while
    the screen said it was filtering, which is worse than an error.
    """
    keys: list[str] = []
    unknown: list[str] = []
    for term in (part.strip() for part in raw.split(",")):
        if not term:
            continue
        key = normalize_skill(term)
        if key is None:
            unknown.append(term)
        elif key not in keys:
            keys.append(key)
    if unknown:
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            f"{name}: not in the skill vocabulary: {', '.join(unknown)}",
        )
    return tuple(keys)


def _compensation(posting: Posting) -> dict[str, object] | None:
    if posting.salary_min is None and posting.salary_max is None:
        return None
    stored = (posting.requirements_json or {}).get("compensation") or {}
    return {
        "minimum": posting.salary_min,
        "maximum": posting.salary_max,
        "currency": posting.salary_currency,
        "period": posting.salary_period,
        "quote": stored.get("quote"),
    }


@router.get("/find", response_model=list[FoundJobOut])
async def find(
    session: SessionDep,
    q: Annotated[str, Query(min_length=1, max_length=200)],
    limit: Annotated[int, Query(ge=1, le=25)] = 8,
) -> list[FoundJobOut]:
    """Open matches whose title and company hold every word, best scored first."""
    return await find_jobs(session, q, limit=limit)


@router.get("/summary", response_model=MatchSummaryOut)
async def summary(session: SessionDep, profile_id: uuid.UUID | None = None) -> MatchSummaryOut:
    """How many matches exist, and how many are still unrated.

    A separate route because `GET /matches` is a *page* — it caps at 200 and
    defaults to 50. The dashboard read that page length as a total and
    reported "50 matches" against a database holding 1,853. A count has to
    come from a count.
    """
    scoped = (
        select(
            func.count(),
            func.count().filter(Match.decision.is_(None)),
            func.count().filter(Match.decision == "interested"),
        )
        .select_from(Match)
        .join(Posting, Posting.id == Match.posting_id)
        .where(~is_unread())
    )
    if profile_id is not None:
        scoped = scoped.where(Match.profile_id == profile_id)

    total, undecided, interested = (await session.execute(scoped)).one()

    settings = get_settings()
    leads, _ = await _match_candidates(
        session,
        SearchFilters(
            us_only=settings.search_us_only,
            remote_outside_california=settings.search_remote_outside_california,
            allow_unknown_location=settings.search_unstated_location,
        ),
        profile_id=profile_id,
        min_score=0.0,
        include_applied=False,
        undecided_only=False,
        leads=True,
    )
    return MatchSummaryOut(
        total=total, undecided=undecided, interested=interested, leads=len(leads)
    )


DECISIONS = ("interested", "skipped")


@router.post("/{match_id}/decision", response_model=MatchDecisionOut)
async def decide(match_id: uuid.UUID, body: MatchDecision, session: SessionDep) -> Match:
    """Record what the owner thinks of a posting.

    Right is `interested`, left is `skipped`, and neither applies to anything
    — this is a verdict on the posting, not an instruction to the worker.
    Keeping it that way is what makes a fast feed safe to use: §2.3 says
    nothing submits without explicit approval, and a swipe is not that.

    Re-deciding is allowed and overwrites. A feed you cannot correct is one
    you use carefully and slowly, which defeats the point.
    """
    match = await session.get(Match, match_id)
    if match is None:
        raise ApiError(ErrorCode.NOT_FOUND, "match not found")

    if body.decision not in DECISIONS:
        raise ApiError(ErrorCode.INVALID_REQUEST, f"decision must be one of {', '.join(DECISIONS)}")

    if body.reason is not None:
        if body.decision != "skipped":
            raise ApiError(ErrorCode.INVALID_REQUEST, "a reason is recorded only for a skip")
        if body.reason not in SKIP_REASONS:
            raise ApiError(
                ErrorCode.INVALID_REQUEST, f"reason must be one of {', '.join(SKIP_REASONS)}"
            )

    match.decision = body.decision
    match.decided_at = datetime.now(UTC)
    # A change of mind clears the reason for the old verdict.
    match.skip_reason = body.reason if body.decision == "skipped" else None
    match.decision_note = body.note
    await session.commit()
    await session.refresh(match)
    update_candidates(get_settings().storage_root, match, body.display_rank)
    return match


@router.delete("/{match_id}/decision", response_model=MatchDecisionOut)
async def undo_decision(match_id: uuid.UUID, session: SessionDep) -> Match:
    """Undo "not for me": the job is undecided again, and its reason is gone.

    Undoing twice is fine. A job kept since is refused, so an old page cannot
    clear the newer answer.
    """
    match = await session.get(Match, match_id, with_for_update=True)
    if match is None:
        raise ApiError(ErrorCode.NOT_FOUND, "match not found")
    if match.decision == "interested":
        raise ApiError(ErrorCode.INVALID_STATE, "you kept this job since, so nothing was undone")

    match.decision = None
    match.decided_at = None
    match.skip_reason = None
    match.decision_note = None
    await session.commit()
    await session.refresh(match)
    update_candidates(get_settings().storage_root, match, None)
    return match


@router.get("/calibration", response_model=CalibrationOut)
async def calibration(session: SessionDep, profile_id: uuid.UUID | None = None) -> CalibrationOut:
    """What the owner's swipes say the threshold should be.

    This is the point of recording decisions. `min_match_score` ships at 0.75,
    and the first real scoring run over 10,922 postings produced a **maximum**
    of 0.271 — a threshold the metric cannot reach, so nothing would ever
    clear it. A number that cannot be met is not a safety setting, it is a
    silent off switch.

    Rather than picking a new constant by eye, this reads it off the swipes:
    the suggested threshold is the score below which the owner has skipped
    almost everything. Until there are enough decisions to say that, it
    returns null and says so — §15's whole complaint about Gate 5 is that a
    number derived from fixtures answers a question nobody asked.
    """
    query = select(Match).where(Match.decision.is_not(None))
    if profile_id is not None:
        query = query.where(Match.profile_id == profile_id)
    decided = list((await session.scalars(query)).all())

    interested = sorted(m.score for m in decided if m.decision == "interested")
    skipped = [m.score for m in decided if m.decision == "skipped"]

    suggested: float | None = None
    separation: float | None = None
    if len(interested) >= MIN_DECISIONS_TO_SUGGEST and skipped:
        # The 10th percentile of what was kept: low enough to admit most of
        # what the owner wants, and derived rather than chosen.
        index = max(int(len(interested) * 0.1) - 1, 0)
        suggested = round(interested[index], 3)
        separation = round((sum(interested) / len(interested)) - (sum(skipped) / len(skipped)), 3)

    return CalibrationOut(
        decided=len(decided),
        interested=len(interested),
        skipped=len(skipped),
        interested_mean=round(sum(interested) / len(interested), 3) if interested else None,
        skipped_mean=round(sum(skipped) / len(skipped), 3) if skipped else None,
        #: Positive means the scorer ranks what the owner keeps above what they
        #: discard. Zero or negative means it is not measuring what they want,
        #: which no threshold can fix.
        separation=separation,
        suggested_min_score=suggested,
        enough_data=suggested is not None,
    )
