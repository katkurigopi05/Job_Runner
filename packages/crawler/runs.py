"""Durable crawl state: what a cycle did, and how each board is holding up.

`CrawlReport` and `CompanyResult` describe a cycle to whoever is watching it
run. This writes the same facts down, because at 3,500 companies nobody is
watching: a cycle outlives the process, and once companies are dispatched
individually no single process sees the whole of one.

The scheduling half is the part with teeth. CLAUDE.md §9 records that 21 of
the original 50 seeds had left Greenhouse and answered 404 from both the board
API and the rendered page. A fixed poll interval spends the same budget on
those as on a board that posts weekly, forever. `record_attempt` backs a
failing board off geometrically instead, and a single success clears it.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import String, cast, func, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.config import get_settings
from packages.core.enums import SourceStatus
from packages.core.models import Company, CompanyCrawlState, CrawlRun, Posting, QueueTask
from packages.crawler import issues
from packages.crawler.crawl import CompanyResult, CrawlReport, ResultHook
from packages.matching.it_titles import ADJACENT_GROUPS, is_it_role

log = structlog.get_logger(__name__)

#: How many consecutive failures still double the wait. Also the guard that
#: keeps the arithmetic finite: `2 ** consecutive_failures` on a board that
#: has failed a few hundred times overflows `timedelta` outright, turning a
#: dead board into a crashed cycle.
MAX_BACKOFF_DOUBLINGS = 5

#: The most that backing off may *add* to a company's own interval.
#:
#: Additive rather than an absolute ceiling, which is the version this started
#: as and which quietly did nothing: a ceiling of 12h applied to a company
#: already polled every 24h clamps every backed-off delay back to 24h, so the
#: boards configured to be checked least often would have been the only ones
#: that never backed off at all.
MAX_BACKOFF = timedelta(hours=12)

#: Outcomes that mean the board did not give us postings. `blocked` counts:
#: robots.txt saying no is a perfectly normal answer, and the right response
#: to a normal "no" is to ask much less often.
FAILURE_STATUSES = frozenset({"error", "blocked", "suspect"})

#: Outcomes that are not attempts at all — nothing was fetched, so nothing
#: about the board's health was learned and its schedule must not move.
NON_ATTEMPT_STATUSES = frozenset({"skipped"})


def backoff_for(poll_interval_s: int, consecutive_failures: int) -> timedelta:
    """How long to wait before trying a board that has failed this often.

    Zero failures gives the company's configured interval — the healthy case
    is unchanged. Each failure doubles it, up to the two caps above.

    This is a *crawl schedule*, not a rate limit. It only ever makes the
    crawler wait longer, so it cannot interact with the §2.6 floors: those are
    enforced in `ratelimit.HostRateLimiter` on the way to the socket and apply
    whatever this returns.
    """
    interval = timedelta(seconds=int(poll_interval_s))
    if consecutive_failures <= 0:
        return interval
    grown: timedelta = interval * (2 ** min(consecutive_failures, MAX_BACKOFF_DOUBLINGS))
    return min(grown, interval + MAX_BACKOFF)


#: Discovery backoff, in hours, by consecutive attempt. A careers page that
#: yielded nothing today is worth another look in days, not minutes — unlike a
#: board, which is polled hourly because its *contents* change. The last value
#: repeats, so a company is retried about weekly rather than abandoned: a site
#: without a board today may publish one next month.
DISCOVERY_BACKOFF_HOURS = (6, 24, 72, 168)


def discovery_backoff(attempts: int) -> timedelta:
    """How long before discovery tries this company again."""
    index = min(max(attempts, 1), len(DISCOVERY_BACKOFF_HOURS)) - 1
    return timedelta(hours=DISCOVERY_BACKOFF_HOURS[index])


async def start_run(session: AsyncSession, *, trigger: str, companies_total: int = 0) -> CrawlRun:
    """Open a run row. Does not commit."""
    run = CrawlRun(trigger=trigger, status="running", companies_total=companies_total)
    session.add(run)
    await session.flush()
    log.info("crawl_run_started", run_id=str(run.id), trigger=trigger, companies=companies_total)
    return run


def _run_id(run: CrawlRun | None) -> uuid.UUID | None:
    """Read a `CrawlRun`'s primary key without triggering a lazy load if expired."""
    if run is None:
        return None
    identity = sa_inspect(run).identity
    if identity and isinstance(identity[0], uuid.UUID):
        return identity[0]
    return run.id


async def finish_run(
    session: AsyncSession, run: CrawlRun, report: CrawlReport, *, status: str = "completed"
) -> CrawlRun:
    """Close a run row with the totals from `report`. Does not commit."""
    # A per-company rollback during the cycle expires every persistent object
    # in the session, including `run`. Reload before reading `companies_total`.
    state = sa_inspect(run)
    if state.persistent and (state.expired or state.expired_attributes):
        await session.refresh(run)
    run.status = status
    run.finished_at = datetime.now(UTC)
    run.companies_fetched = report.fetched
    run.companies_skipped = len(report.blocked)
    run.companies_failed = len(report.failed)
    run.postings_new = sum(result.new_postings for result in report.results)
    run.postings_updated = sum(result.updated_postings for result in report.results)
    run.postings_closed = sum(result.closed_postings for result in report.results)
    run.suspect_companies = list(report.suspect)
    # `companies_total` is set when the run opens, but a run assembled from
    # dispatched tasks does not know its size up front. Never shrink it: a
    # smaller count here would hide a cycle that stopped early, which is the
    # one thing this column exists to make visible.
    run.companies_total = max(run.companies_total, len(report.results))
    await session.flush()
    log.info("crawl_run_finished", run_id=str(run.id), status=status, summary=report.summary())
    return run


async def get_state(session: AsyncSession, company_id: uuid.UUID) -> CompanyCrawlState | None:
    state: CompanyCrawlState | None = await session.scalar(
        select(CompanyCrawlState).where(CompanyCrawlState.company_id == company_id)
    )
    return state


async def ensure_state(session: AsyncSession, company_id: uuid.UUID) -> CompanyCrawlState:
    """The state row for a company, created if this is its first sight.

    `ON CONFLICT DO NOTHING` rather than read-then-insert: two workers can
    reach a newly promoted company at the same time, and the unique constraint
    would otherwise turn that race into a failed cycle.
    """
    await session.execute(
        pg_insert(CompanyCrawlState)
        .values(company_id=company_id)
        .on_conflict_do_nothing(index_elements=["company_id"])
    )
    state = await get_state(session, company_id)
    assert state is not None  # just inserted, or already there
    return state


@dataclass
class AttemptOutcome:
    """What `record_attempt` decided, so a caller can log or assert on it."""

    status: str
    consecutive_failures: int
    next_due_at: datetime | None
    #: False when the result was not an attempt and state was left alone.
    recorded: bool = True


#: What a crawl failure with no error text of its own was.
_CRAWL_REASONS = {
    "board_gone": "the board no longer exists",
    "board_error": "the board failed",
    "board_blocked": "the board disallows crawling",
    "board_reads_empty": "the board parsed to nothing while open postings are held for it",
}


def no_it_poll_interval() -> timedelta:
    """How long a board holding no IT role waits (`CRAWLER_NO_IT_POLL_INTERVAL_S`)."""
    return timedelta(seconds=get_settings().crawler_no_it_poll_interval_s)


async def _holds_only_non_it(session: AsyncSession, company_id: uuid.UUID) -> bool:
    """Open postings are stored for the company, and none is an IT role.

    Read generously, with every IT-adjacent group (product and program, UX,
    hardware): a board is left alone only when nothing on it could be wanted.
    """
    titles = await session.scalars(
        select(Posting.title).where(Posting.company_id == company_id, Posting.closed_at.is_(None))
    )
    held = False
    for title in titles:
        if is_it_role(title, include=ADJACENT_GROUPS):
            return False
        held = True
    return held


async def _healthy_interval(
    session: AsyncSession, company: Company, interval: timedelta
) -> timedelta:
    """The board's own interval, or `no_it_poll_interval()` if it holds no IT role.

    The owner reads IT roles only (2026-12-08). A board with nothing stored
    keeps its interval: that is nothing known, not a board without IT roles.
    """
    rare = no_it_poll_interval()
    if rare <= interval or not await _holds_only_non_it(session, company.id):
        return interval
    log.info("crawl_board_holds_no_it_roles", company=company.name, next_poll_in=str(rare))
    return rare


async def record_attempt(
    session: AsyncSession,
    company: Company,
    result: CompanyResult,
    *,
    run: CrawlRun | None = None,
    run_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> AttemptOutcome:
    """Fold one `CompanyResult` into that company's crawl state.

    Does not commit. Returns what it decided rather than nothing, because the
    interesting part — how long this board is now being left alone — is
    otherwise only visible by reading the row back.
    """
    status = result.status
    state = await ensure_state(session, company.id)

    if status in NON_ATTEMPT_STATUSES:
        # "Not due yet" and "no extractor for X" both land here. Neither
        # touched the network, so neither is evidence about the board, and
        # moving `next_due_at` on them would let a company that is merely not
        # due postpone itself indefinitely.
        return AttemptOutcome(status, state.consecutive_failures, state.next_due_at, recorded=False)

    current = now or datetime.now(UTC)
    failing_before = state.consecutive_failures
    state.last_attempt_at = current
    state.last_status = status
    state.last_error = result.error or (result.skipped_reason if result.blocked else None)
    resolved_run_id = run_id if run_id is not None else _run_id(run)
    if resolved_run_id is not None:
        state.last_run_id = resolved_run_id

    if status in FAILURE_STATUSES:
        state.consecutive_failures += 1
    else:
        state.consecutive_failures = 0
        state.last_success_at = current

    interval = backoff_for(company.poll_interval_s, state.consecutive_failures)
    if not state.consecutive_failures:
        interval = await _healthy_interval(session, company, interval)
    state.next_due_at = current + interval
    await session.flush()

    # A board that keeps failing is noted for the deep dive, and the note
    # closes when it answers again (`issues.py`). Backing off alone retried a
    # moved board every few hours for ever, and told no one.
    category = issues.crawl_category(result)
    if category and state.consecutive_failures >= issues.CRAWL_FAILURES_BEFORE_NOTED:
        await issues.note(
            session,
            company.id,
            stage="crawl",
            category=category,
            reason=state.last_error or _CRAWL_REASONS[category],
            now=current,
        )
    elif failing_before and not state.consecutive_failures:
        await issues.resolve(session, company.id, stage="crawl", by="crawl", now=current)

    if state.consecutive_failures:
        log.info(
            "crawl_board_backoff",
            company=company.name,
            status=status,
            failures=state.consecutive_failures,
            next_due_at=state.next_due_at.isoformat(),
        )
    return AttemptOutcome(status, state.consecutive_failures, state.next_due_at)


async def due_companies(
    session: AsyncSession, *, limit: int, now: datetime | None = None
) -> list[Company]:
    """Companies whose next poll is owed, soonest first.

    One indexed range scan over `next_due_at`, which is why that column is
    materialized rather than computed from `last_polled_at + poll_interval_s`:
    the interval varies per row, so the computed form cannot use an index and
    reads the whole registry every tick.

    A NULL `next_due_at` means never crawled and sorts first — `NULLS FIRST`
    is Postgres's default for ascending order, but it is stated here because
    the behaviour is load-bearing rather than incidental.

    **Outer, not inner.** An inner join reads perfectly well and is wrong in
    the worst available way: a company with no state row does not come back
    *at all*, so it is never crawled and never appears in any report of what
    went wrong. The migration backfills every company that existed when it
    ran, which makes the bug invisible in exactly the situation a test would
    catch it — it only bites companies created afterwards, which is to say
    every company added by an import or promoted by discovery, which is to say
    all 3,500 of them. A missing row now reads as "due now", the same answer
    `is_due` gives for a company that has never been polled.

    The join costs the index its clean range scan for those rows. That is the
    right trade at this size — a registry of thousands is a scan measured in
    milliseconds — and the wrong one to revisit by narrowing the join back.
    """
    current = now or datetime.now(UTC)
    # Companies with open jobs that directly require a technology the owner's
    # projects declare go first, most such jobs first; the schedule orders the
    # rest. Only the order changes, never how often a board is polled.
    from packages.matching.skill_links import company_project_matches

    matches = company_project_matches()
    rows = await session.scalars(
        select(Company)
        .outerjoin(CompanyCrawlState, CompanyCrawlState.company_id == Company.id)
        .outerjoin(matches, matches.c.company_id == Company.id)
        .where(
            fetchable(),
            CompanyCrawlState.company_id.is_(None)
            | CompanyCrawlState.next_due_at.is_(None)
            | (CompanyCrawlState.next_due_at <= current),
        )
        .order_by(
            func.coalesce(matches.c.n, 0).desc(),
            CompanyCrawlState.next_due_at.asc().nullsfirst(),
        )
        .limit(limit)
    )
    return list(rows.all())


def fetchable() -> Any:
    """The condition a company must meet before its board is worth fetching.

    Three facts, all required, and the reason they are one function is that
    "can we fetch this" is asked by the scheduler, the dispatcher and the
    dashboard, and three copies would disagree.

    A candidate imported from a spreadsheet has a name and a website and no
    board. Sending it to `crawl_company` would fetch nothing, fail, and retry
    on a backoff — queue noise standing in for the registry problem it actually
    is. Before `source_status` existed there was nothing to test: `careers_url`
    held a verified board and a Google search link in the same column.
    """
    return (
        (Company.source_status == SourceStatus.VERIFIED.value)
        & Company.slug.is_not(None)
        & Company.ats_type.is_not(None)
    )


#: One company, one discovery task. Defined here, where the schedule asks
#: which companies already have one; `dispatch` re-exports it.
DISCOVER_COMPANY_TASK_KIND = "discover_company"


async def due_for_discovery(
    session: AsyncSession, *, limit: int, now: datetime | None = None
) -> list[Company]:
    """Companies that need a board found, soonest first.

    The mirror of `due_companies`, on its own column. Discovery needs its own
    schedule because a company with no board never comes due under
    `next_due_at` — it is not fetchable — so it would never be retried at all.

    A NULL `discovery_next_at` means "as soon as possible", and a company with
    no state row at all is included for the reason the fetch query includes
    one: a row the import created moments ago must not be invisible.

    **A company with a discovery task waiting or running is not due.** The
    dispatcher marks one taken for an hour (`dispatch_discovery`), and on
    2026-10-19 the queue was five hours long, so every tick queued each
    still-waiting company again: 3,974 tasks for 2,621 companies. Once its
    task is done, failed for good or cancelled, the company is due again on
    its own schedule.
    """
    current = now or datetime.now(UTC)
    queued = select(QueueTask.payload_json["company_id"].astext).where(
        QueueTask.kind == DISCOVER_COMPANY_TASK_KIND,
        QueueTask.status.in_(("pending", "running")),
        QueueTask.payload_json["company_id"].astext.is_not(None),
    )
    rows = await session.scalars(
        select(Company)
        .outerjoin(CompanyCrawlState, CompanyCrawlState.company_id == Company.id)
        .where(
            Company.source_status.in_(
                (SourceStatus.HINT.value, SourceStatus.UNVERIFIED.value, SourceStatus.FAILED.value)
            ),
            CompanyCrawlState.company_id.is_(None)
            | CompanyCrawlState.discovery_next_at.is_(None)
            | (CompanyCrawlState.discovery_next_at <= current),
            # NOT IN over a subquery that never yields NULL, hashed once.
            cast(Company.id, String).not_in(queued),
        )
        .order_by(CompanyCrawlState.discovery_next_at.asc().nullsfirst())
        .limit(limit)
    )
    return list(rows.all())


def state_recorder(session: AsyncSession, run: CrawlRun | None = None) -> ResultHook:
    """A `crawl.ResultHook` that folds each outcome into crawl state.

    Handed to `crawl_all`, so the crawl module never has to know that crawl
    state exists — see `crawl.crawl_company` on why the dependency runs this
    way round.
    """

    run_id = _run_id(run)

    async def record(company: Company | None, result: CompanyResult) -> None:
        if company is None:
            # The seed named an ATS with no extractor, so nothing was ever
            # upserted. There is no row to record health against, and the
            # missing extractor is a registry problem rather than a board one.
            return
        await record_attempt(session, company, result, run=run, run_id=run_id)

    return record
