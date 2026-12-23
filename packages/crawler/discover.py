"""Discovery: ingest aggregator postings, and grow the registry from them.

Two jobs, and the second is the one that compounds.

**Ingest** stores what the aggregators returned, resolving each posting to a
real ATS form where it can. That gets postings from companies nobody listed
into the match feed today.

**Promotion** is the part that lasts. When a posting resolves to a Greenhouse,
Lever or Ashby board, that board's slug is a company the *crawler* can poll
directly from then on — first-hand, complete, and on our own schedule rather
than whenever an aggregator notices. So a resolved posting is not just a job;
it is a candidate registry entry, and promotion writes it to
`seeds/companies.yaml`.

The registry stops being 29 hand-picked companies and becomes 29 plus
everything discovery has found since. That is the actual answer to "find in
all companies": not one enormous list written up front, but a list that grows
itself from what the aggregators surface.

Promotion never removes an entry and never rewrites one the owner wrote. It
appends, and `validate.py` is what reports the dead ones — deleting somebody's
curated row because a fetch failed once is not a decision this module gets to
make.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple

import structlog
import yaml
from sqlalchemy import or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.config import Settings, get_settings
from packages.core.models import Company, Posting
from packages.crawler import jsonld, leads
from packages.crawler.aggregators import SOURCES, Source, SourceResult, fetch_all
from packages.crawler.career_ops_map import (
    SOURCE_NAME,
    CareerOpsMapSource,
    configured_source,
    titles_from_setting,
)
from packages.crawler.crawl import _store
from packages.crawler.extract import CompanySeed, ExtractedPosting, load_seed, posting_hash
from packages.crawler.fetch import PoliteFetcher
from packages.crawler.liveness import State, check
from packages.crawler.resolve import Resolution, resolve

log = structlog.get_logger(__name__)

#: The slug sits in the same position in all three board URLs.
_SLUG_RES = (
    re.compile(r"^https?://(?:boards|job-boards)\.greenhouse\.io/(?P<slug>[\w.-]+)/", re.I),
    re.compile(r"^https?://jobs\.lever\.co/(?P<slug>[\w.-]+)/", re.I),
    re.compile(r"^https?://jobs\.ashbyhq\.com/(?P<slug>[\w.-]+)/", re.I),
)


@dataclass
class DiscoveryReport:
    sources: list[SourceResult] = field(default_factory=list)
    new_postings: int = 0
    resolved: int = 0
    promoted: list[CompanySeed] = field(default_factory=list)
    #: Aggregator postings re-checked, and how many turned out to be gone.
    verified: int = 0
    closed_stale: int = 0
    #: Leads the re-check read at the employer, now ordinary jobs.
    leads_read: int = 0
    abroad: int = 0

    @property
    def seen(self) -> int:
        return sum(len(r.postings) for r in self.sources)

    @property
    def failed_sources(self) -> list[str]:
        return [r.source for r in self.sources if not r.ok]

    def summary(self) -> str:
        text = (
            f"{self.seen} postings from {len(self.sources) - len(self.failed_sources)}"
            f"/{len(self.sources)} sources, {self.new_postings} new, "
            f"{self.resolved} resolved to an ATS, {len(self.promoted)} companies promoted"
        )
        if self.verified:
            text += f", {self.verified} re-checked ({self.closed_stale} closed)"
        if self.leads_read:
            text += f", {self.leads_read} leads read at the employer"
        if self.abroad:
            text += f", {self.abroad} foreign postings not stored"
        failures = [f"{r.source}: {r.failure}" for r in self.sources if not r.ok]
        return f"{text} [{'; '.join(failures)}]" if failures else text


def slug_from_ats_url(url: str) -> str | None:
    """The company slug in a supported board URL, or None."""
    for pattern in _SLUG_RES:
        match = pattern.match(url)
        if match:
            return match.group("slug")
    return None


async def _company_for(session: AsyncSession, name: str) -> Company:
    company = await session.scalar(select(Company).where(Company.name == name))
    if company is None:
        company = Company(name=name)
        session.add(company)
        await session.flush()
    return company


def default_sources(settings: Settings | None = None) -> tuple[Source, ...]:
    """The free aggregators, and the career-ops Map once the owner has named titles for it."""
    map_source = configured_source(settings or get_settings())
    return (*SOURCES, map_source) if map_source is not None else SOURCES


async def ingest(
    session: AsyncSession,
    fetcher: PoliteFetcher,
    *,
    sources: tuple[Source, ...] | None = None,
    limit: int = 500,
    resolve_ats: bool = True,
) -> DiscoveryReport:
    """Fetch every aggregator, store what is new, resolve where it applies."""
    chosen = default_sources() if sources is None else sources
    prepared: list[Source] = []
    for source in chosen:
        if isinstance(source, CareerOpsMapSource):
            source = await source.with_saved_searches(session)
        prepared.append(source)
    report = DiscoveryReport(sources=await fetch_all(fetcher, tuple(prepared), limit=limit))

    for source_result in report.sources:
        for item in source_result.postings:
            existing = await session.scalar(
                select(Posting).where(Posting.external_id == item.posting.external_id)
            )
            if existing is not None:
                continue
            is_card = source_result.source == SOURCE_NAME
            if is_card and await leads.is_held(session, item.posting.url):
                continue

            resolution = Resolution(url=item.posting.url)
            if resolve_ats:
                resolution = await resolve(item.posting.url, fetcher, company_url=item.company_url)
                if is_card and await leads.is_held(session, resolution.url):
                    continue

            company = await _company_for(session, item.company_name)

            # Discovery follows the board writer's location/age policy too.
            # Unresolved ATS identities stay unknown until resolution proves one.
            stored = await _store(
                session,
                company,
                [
                    item.posting.model_copy(
                        update={
                            "ats_type": resolution.ats or "unknown",
                            "url": resolution.url,
                        }
                    )
                ],
            )
            report.new_postings += len(stored.new)
            report.abroad += stored.abroad
            if not stored.new:
                continue
            if is_card:
                # On a lead this is when the employer was last asked: not yet.
                await session.execute(
                    update(Posting)
                    .where(Posting.external_id == item.posting.external_id)
                    .values(last_seen_at=None)
                )

            if not resolution.applyable:
                continue
            report.resolved += 1

            slug = slug_from_ats_url(resolution.url)
            if slug and company.ats_type is None:
                # The company is now pollable first-hand. This is what makes
                # discovery compound instead of repeating itself.
                company.ats_type = resolution.ats
                company.careers_url = resolution.url

    await session.flush()
    log.info("discovery_done", summary=report.summary())
    return report


async def promote(
    session: AsyncSession, *, seed_path: str | None = None, write: bool = True
) -> list[CompanySeed]:
    """Append newly-pollable companies to the seed registry.

    Only companies discovery resolved to a supported board, and only ones the
    registry does not already carry. Existing entries are never touched.
    """
    existing = load_seed(seed_path)
    known = {(seed.ats, seed.slug) for seed in existing}
    known_names = {seed.name.lower() for seed in existing}

    candidates = (
        await session.scalars(
            select(Company).where(Company.ats_type.isnot(None), Company.careers_url.isnot(None))
        )
    ).all()

    additions: list[CompanySeed] = []
    for company in candidates:
        slug = slug_from_ats_url(company.careers_url or "")
        if slug is None or company.ats_type is None:
            continue
        if (company.ats_type, slug) in known or company.name.lower() in known_names:
            continue
        additions.append(CompanySeed(name=company.name, slug=slug, ats=company.ats_type))
        known.add((company.ats_type, slug))
        known_names.add(company.name.lower())

    if additions and write:
        _append_seeds(additions, seed_path)

    log.info("registry_promoted", added=len(additions))
    return additions


def _append_seeds(additions: list[CompanySeed], seed_path: str | None) -> None:
    """Rewrite the seed file with the additions appended.

    Read-modify-write of the whole document, because the file is a list and
    appending text to YAML by hand is how indentation bugs get in.
    """
    from packages.crawler.extract import default_seed_path

    path = Path(seed_path) if seed_path else default_seed_path()
    document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}

    rows = document.get("companies") if isinstance(document, dict) else document
    if not isinstance(rows, list):
        log.warning("seed_file_unexpected_shape", path=str(path))
        return

    rows.extend({"name": seed.name, "slug": seed.slug, "ats": seed.ats} for seed in additions)

    path.write_text(yaml.safe_dump(document, sort_keys=False, allow_unicode=True), encoding="utf-8")


class Recheck(NamedTuple):
    checked: int
    closed: int
    #: Leads whose employer page stated the job, and so became ordinary jobs.
    read: int


async def verify_open(
    session: AsyncSession,
    fetcher: PoliteFetcher,
    *,
    limit: int = 50,
    older_than: timedelta = timedelta(days=7),
) -> Recheck:
    """Re-check aggregator postings, closing the ones that are gone.

    Registry postings do not need this — the crawler re-reads their whole
    board every cycle, so a vanished posting is detected by absence. An
    aggregator posting has no board behind it, so without this it stays in the
    match feed forever regardless of whether the job still exists.

    Only `UNKNOWN` is ever ignored: a posting we could not fetch is not a
    posting that closed. Same rule as `_close_missing` in `crawl.py`, arrived
    at the same expensive way.

    Leads go first, those nearest the owner's titles before the rest, and the
    page already fetched is read for the job's text (`leads.py`).
    """
    closed = read = 0
    due = await _due_for_recheck(session, limit=limit, cutoff=datetime.now(UTC) - older_than)
    for posting in due:
        verdict, body, address = await check(posting.url, fetcher)
        if verdict.is_closed:
            await session.execute(
                update(Posting).where(Posting.id == posting.id).values(closed_at=datetime.now(UTC))
            )
            closed += 1
            log.info("posting_closed_on_recheck", url=posting.url, reason=verdict.reason)
        elif posting.unread:
            # Asked, whatever the answer: the next run goes on to the others,
            # and a page that refuses is not asked again every run.
            await session.execute(
                update(Posting)
                .where(Posting.id == posting.id)
                .values(last_seen_at=datetime.now(UTC))
            )
            if verdict.state is State.OPEN:
                read += await _read_lead(session, posting.id, body, address)

    await session.flush()
    return Recheck(len(due), closed, read)


async def _due_for_recheck(session: AsyncSession, *, limit: int, cutoff: datetime) -> list[Any]:
    """The aggregator postings to check now: leads, then the others oldest first.

    A lead is due until it has been asked about once, then again after the
    cutoff. The others wait for the cutoff first: their text is already here.
    Leads take at most half the checks while others are waiting. One whose
    page cannot be read stays a lead, and enough of those would otherwise stop
    every other posting from ever being found closed.
    """
    unread = leads.is_unread()
    columns = select(Posting.id, Posting.url, Posting.title, unread.label("unread")).where(
        Posting.closed_at.is_(None),
        # Aggregator postings carry a source-namespaced id; a board posting's
        # id comes from the ATS.
        Posting.external_id.contains(":"),
    )
    others = (
        await session.execute(
            columns.where(~unread, Posting.first_seen_at < cutoff)
            .order_by(Posting.first_seen_at)
            .limit(limit)
        )
    ).all()
    waiting = (
        await session.execute(
            columns.where(
                unread, or_(Posting.last_seen_at.is_(None), Posting.last_seen_at < cutoff)
            ).order_by(Posting.first_seen_at)
        )
    ).all()
    wanted = titles_from_setting(get_settings().career_ops_map_titles)
    best = sorted(waiting, key=lambda row: -leads.title_relevance(row.title, wanted))
    chosen = best[: max((limit + 1) // 2, limit - len(others))]
    return [*chosen, *others[: limit - len(chosen)]]


async def _read_lead(session: AsyncSession, posting_id: uuid.UUID, body: str, address: str) -> bool:
    """Store the text a lead's own page states. False leaves it a lead.

    `address` is where the page was read, after any redirect.
    """
    posting = await session.get(Posting, posting_id, populate_existing=True)
    if posting is None or posting.external_id is None or posting.company_id is None:
        return False
    company = await session.get(Company, posting.company_id)
    # One job, and this one: a withdrawn link can land on another job's page.
    if not leads.is_same_job(posting.url, address):
        return False
    stated = jsonld.distinct(body, page_url=address)
    if company is None or len(stated) != 1 or not stated[0].description_raw:
        return False
    page, words = stated[0], leads.title_words(posting.title)
    if leads.states_another_job(posting.url, page.url):
        return False
    page_words = leads.title_words(page.title)
    if not words or not page_words or not (words <= page_words or page_words <= words):
        return False
    listing = ExtractedPosting(
        external_id=posting.external_id,
        url=posting.url,
        title=posting.title,
        location=posting.location,
        listed_location=posting.listed_location,
        source_locations=posting.locations_json or [],
        description_raw=page.description_raw,
        ats_type=posting.ats_type,
        employment_type=page.employment_type,
        published_at=posting.published_at or page.published_at,
    )
    listing.content_hash = posting_hash(listing)
    try:
        async with session.begin_nested():
            await _store(session, company, [listing])
    except SQLAlchemyError as exc:  # one page's text must not lose the whole run
        log.warning("lead_not_stored", url=listing.url, error=type(exc).__name__)
        return False
    log.info("lead_checked_with_employer", url=listing.url)
    return True
