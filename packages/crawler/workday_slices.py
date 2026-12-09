"""Reading a Workday board past the 2,000 postings Workday will list.

Workday stops counting at 2,000 and stops listing there too, so a bigger board
read page by page is cut short and nothing on it may be closed. Its first page
also names its filters (job family, time type, location...), each value with
a count, and a list request can apply one value. On 2026-12-08 NVIDIA said
2,000; its 15 job families (the largest 1,608) added up to 2,653, and so did
its worker types and its time types. Read one family at a time, every slice is
under the ceiling and the whole board is read.

Two filters adding up to the same total is the evidence that every posting
carries exactly one value of each, so a read whose distinct postings match it
is whole and may close what left. Without that agreement the board is read as
before, cut at 2,000. Same endpoint, same pace, same robots.txt; only
`appliedFacets` differs.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any

import structlog

from packages.crawler.details import BoardPages
from packages.crawler.fetch import PoliteFetcher
from packages.crawler.workday import PAGE_SIZE, REPORTED_TOTAL_CEILING, walk_listing

log = structlog.get_logger(__name__)

#: Pages a split board may take: about 21 minutes at the 5 s floor, inside
#: `crawl_company`'s 30-minute limit with room for its detail reads and a
#: backoff. A board needing more is read as before, cut at 2,000.
MAX_SLICED_PAGES = 250

Values = tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class SlicePlan:
    """A filter, and the count of each of its values, to read a board by."""

    parameter: str
    values: Values

    @property
    def expected(self) -> int:
        return sum(count for _, count in self.values)

    @property
    def pages(self) -> int:
        return sum(-(-count // PAGE_SIZE) for _, count in self.values)


def _values(facet: Any) -> tuple[str, Values] | None:
    """A flat filter's name and counted values; None for anything else.

    A nested filter (`locationMainGroup` holds `locations`) has no counts of
    its own and is skipped, as is any value of a shape not seen before.
    """
    if not isinstance(facet, dict):
        return None
    name, values = facet.get("facetParameter"), facet.get("values")
    if not isinstance(name, str) or not isinstance(values, list) or not values:
        return None
    pairs: list[tuple[str, int]] = []
    for value in values:
        if not isinstance(value, dict):
            return None
        value_id, count = value.get("id"), value.get("count")
        if not isinstance(value_id, str) or type(count) is not int or count < 0:
            return None
        if count:
            pairs.append((value_id, count))
    return (name, tuple(pairs)) if pairs else None


def filters_of(payload: Any) -> dict[str, Values]:
    """A first page's flat filters, by name, each with its counted values."""
    facets = payload.get("facets") if isinstance(payload, dict) else None
    if not isinstance(facets, list):
        return {}
    return dict(found for facet in facets if (found := _values(facet)) is not None)


def agreed_total(filters: dict[str, Values], name: str) -> int | None:
    """`name`'s total, when another filter adds up to the same.

    Two filters agreeing is the evidence that every posting carries exactly one
    value of each, so a read of every value is a read of the whole board.
    """
    total = sum(count for _, count in filters[name])
    agreeing = [
        other
        for other, values in filters.items()
        if other != name and sum(count for _, count in values) == total
    ]
    return total if agreeing else None


def slice_plan(payload: Any, *, host: str) -> SlicePlan | None:
    """The filter to read a board at Workday's ceiling by, or None.

    Every value of it lists fewer than the ceiling, its counts add up to the
    ceiling or more, and another filter adds up to the same total. Of those,
    the one needing fewest pages.
    """
    filters = filters_of(payload)
    totals = Counter(sum(count for _, count in values) for values in filters.values())
    covering = [
        SlicePlan(name, values)
        for name, values in filters.items()
        if max(count for _, count in values) < REPORTED_TOTAL_CEILING
        and sum(count for _, count in values) >= REPORTED_TOTAL_CEILING
        and totals[sum(count for _, count in values)] >= 2
    ]
    if not covering:
        log.info("workday_no_filter_covers_board", host=host, filters=sorted(filters))
        return None
    plan = min(covering, key=lambda p: (p.pages, p.parameter))
    if plan.pages > MAX_SLICED_PAGES:
        log.warning(
            "workday_slices_over_budget",
            host=host,
            parameter=plan.parameter,
            pages=plan.pages,
            budget=MAX_SLICED_PAGES,
        )
        return None
    return plan


async def read_slices(
    fetcher: PoliteFetcher, url: str, host: str, site: str, plan: SlicePlan
) -> BoardPages:
    """Every value of `plan`'s filter, walked like a board and merged.

    Raises `WorkdayBoardError` if any page fails, like a whole-board walk. The
    read closes nothing (`truncated`) unless every slice listed what its
    filter counted and the distinct postings add up to the filters' total.
    """
    merged = BoardPages()
    seen: set[str] = set()
    for value, count in plan.values:
        part, listed = await walk_listing(fetcher, url, host, site, {plan.parameter: [value]})
        if listed != count:
            log.warning(
                "workday_slice_count_changed",
                host=host,
                parameter=plan.parameter,
                counted=count,
                listed=listed,
            )
        merged.truncated = merged.truncated or part.truncated or listed != count
        merged.bodies.extend(part.bodies)
        merged.waited_seconds += part.waited_seconds
        for posting in part.postings:
            if posting.external_id not in seen:
                seen.add(posting.external_id)
                merged.postings.append(posting)
    if len(seen) != plan.expected:
        log.warning(
            "workday_slices_disagree",
            host=host,
            parameter=plan.parameter,
            read=len(seen),
            expected=plan.expected,
        )
        merged.truncated = True
    return merged
