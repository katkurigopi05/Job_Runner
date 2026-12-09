"""Reading a big Workday board by job family, IT families only.

The owner reads IT roles only (2026-12-08: "we need only IT related jobs ...
rest useless for me"). Of 41,986 open Workday postings, 6,118 were IT roles;
TJX listed 2,180 with 4 IT and O'Reilly 2,891 with 15, each about 100 pages
a pass. A board's first page names its job families with a count each, and
a list request can ask for one family (`workday_slices`).

So a board of `IT_ONLY_FROM` postings or more is read family by family. A
family whose first page lists an IT or IT-adjacent title is read whole; the
others stop at that first page, which is also where a newly posted job would
appear. Such a read is `partial`: it closes nothing, because the families it
did not read were not looked at.

What keeps it honest is what is already held. When an open IT posting we
hold is not in any family read, every family is read after all: either it
closed, and the whole read closes it, or it sits in a family whose first
page showed no IT role, and now it is seen. Without that, a partial read
could neither close a posting that left nor tell one that moved.
"""

from __future__ import annotations

import uuid

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Posting
from packages.crawler.details import BoardPages
from packages.crawler.extract import ExtractedPosting
from packages.crawler.fetch import FetchResult, PoliteFetcher
from packages.crawler.workday import (
    PAGE_SIZE,
    REPORTED_TOTAL_CEILING,
    list_page,
    parse_page,
    walk_listing,
)
from packages.crawler.workday_slices import SlicePlan, agreed_total, filters_of
from packages.matching.it_titles import ADJACENT_GROUPS, is_it_role

log = structlog.get_logger(__name__)

#: A board listing this many postings is read by family. 20 pages: below it,
#: one page per family saves too little over reading the board.
IT_ONLY_FROM = 400

#: Filters that name a posting's job family, in the order tried.
FAMILY_FILTERS = ("jobFamilyGroup", "jobFamily")

Family = tuple[SlicePlan, int | None]
Unread = list[tuple[str, int, FetchResult]]


def wanted(title: str | None) -> bool:
    """An IT or IT-adjacent title. Read generously: in doubt, a family is read."""
    return is_it_role(title, include=ADJACENT_GROUPS)


def family_filter(payload: object) -> Family | None:
    """The board's job-family filter, and its total if another filter agrees."""
    filters = filters_of(payload)
    for name in FAMILY_FILTERS:
        if name in filters:
            return SlicePlan(name, filters[name]), agreed_total(filters, name)
    return None


async def held_it_ids(session: AsyncSession, company_id: uuid.UUID) -> frozenset[str]:
    """External ids of the company's open postings with a wanted title."""
    rows = await session.execute(
        select(Posting.external_id, Posting.title).where(
            Posting.company_id == company_id,
            Posting.closed_at.is_(None),
            Posting.external_id.is_not(None),
        )
    )
    return frozenset(external_id for external_id, title in rows if wanted(title))


def _add(merged: BoardPages, seen: set[str], postings: list[ExtractedPosting]) -> None:
    for posting in postings:
        if posting.external_id not in seen:
            seen.add(posting.external_id)
            merged.postings.append(posting)


async def _read_family(
    fetcher: PoliteFetcher,
    where: tuple[str, str, str],
    applied: dict[str, list[str]],
    count: int,
    first: FetchResult,
    merged: BoardPages,
    seen: set[str],
) -> bool:
    """Walk one family into `merged`. True when it listed what its filter counted."""
    url, host, site = where
    part, listed = await walk_listing(fetcher, url, host, site, applied, first=first)
    _add(merged, seen, part.postings)
    merged.bodies.extend(part.bodies)
    merged.waited_seconds += part.waited_seconds
    if listed != count:
        log.warning("workday_family_count_changed", host=host, counted=count, listed=listed)
    return listed == count and not part.truncated


async def _sample(
    fetcher: PoliteFetcher,
    where: tuple[str, str, str],
    family: SlicePlan,
    merged: BoardPages,
    seen: set[str],
) -> tuple[Unread, bool]:
    """Read each family's first page; walk the ones showing a wanted title.

    Returns the families left unread, with their first pages, and whether
    every family walked listed what its filter counted.
    """
    url, host, site = where
    unread: Unread = []
    whole = True
    for value, count in family.values:
        applied = {family.parameter: [value]}
        first = await list_page(fetcher, url, applied, 0)
        sample, _ = parse_page(first.text, host, site)
        if count > PAGE_SIZE and not any(wanted(p.title) for p in sample):
            unread.append((value, count, first))
            continue
        whole = await _read_family(fetcher, where, applied, count, first, merged, seen) and whole
    return unread, whole


def _can_be_read_whole(plan: SlicePlan, total: int | None) -> bool:
    """Every family lists under the ceiling, and another filter agrees on the total.

    Otherwise reading every family closes nothing, and the held posting that
    sent the read there is still unlisted next pass, so it would repeat on
    every pass: Walmart's store family alone lists more than Workday shows.
    """
    return total is not None and all(count < REPORTED_TOTAL_CEILING for _, count in plan.values)


async def read_it_families(
    fetcher: PoliteFetcher,
    where: tuple[str, str, str],
    family: Family,
    held: frozenset[str],
) -> BoardPages:
    """The IT families of a board, or all of them when a held IT posting is missing.

    `where` is `(url, host, site)`. Raises `WorkdayBoardError` if a page fails.
    """
    plan, total = family
    host = where[1]
    merged = BoardPages()
    seen: set[str] = set()
    unread, whole = await _sample(fetcher, where, plan, merged, seen)

    missing = held - seen
    if unread and missing and not _can_be_read_whole(plan, total):
        log.info("workday_held_it_unlisted_board_unprovable", host=host, missing=len(missing))
    elif unread and missing:
        log.info("workday_held_it_unlisted", host=host, missing=len(missing), families=len(unread))
        for value, count, first in unread:
            applied = {plan.parameter: [value]}
            read = await _read_family(fetcher, where, applied, count, first, merged, seen)
            whole = read and whole
        unread = []

    for _, _, first in unread:
        _add(merged, seen, parse_page(first.text, host, where[2])[0])
        merged.bodies.append(first.text)
        merged.waited_seconds += first.waited
    merged.partial = bool(unread)
    if not unread and not (whole and total is not None and len(seen) == total):
        merged.truncated = True
    log.info(
        "workday_it_families_read",
        host=host,
        parameter=plan.parameter,
        families=len(plan.values),
        unread=len(unread),
        postings=len(merged.postings),
    )
    return merged
