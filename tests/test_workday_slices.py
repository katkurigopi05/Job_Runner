"""A Workday board past 2,000 postings is read one filter value at a time.

Workday stops counting at 2,000 and stops listing there too. On 2026-12-08
NVIDIA said 2,000 while its own filters added up to 2,653: its 15 job
families (the largest 1,608), its worker types and its time types each
summed to 2,653. Read family by family, every slice is under the ceiling,
and two filters agreeing on the same total is what lets the read close
postings that left. Thirty boards had been stuck at the ceiling.
"""

from __future__ import annotations

import json

import httpx
import pytest

from packages.crawler.fetch import PoliteFetcher
from packages.crawler.ratelimit import HostRateLimiter
from packages.crawler.workday import (
    PAGE_SIZE,
    REPORTED_TOTAL_CEILING,
    WorkdayBoardError,
    WorkdayExtractor,
)
from packages.crawler.workday_slices import MAX_SLICED_PAGES, slice_plan
from tests.test_workday import SLUG, FakeClock, _job

FAMILY = "jobFamilyGroup"
TIME = "timeType"


def _family(n: int, families: int) -> str:
    return f"fam{n % families}"


def _facets(total: int, families: int, *, time_total: int | None = None) -> list[dict]:
    counts: dict[str, int] = {}
    for n in range(total):
        counts[_family(n, families)] = counts.get(_family(n, families), 0) + 1
    return [
        {
            "facetParameter": FAMILY,
            "values": [{"descriptor": k, "id": k, "count": v} for k, v in counts.items()],
        },
        {
            "facetParameter": TIME,
            "values": [{"descriptor": "Full time", "id": "ft", "count": time_total or total}],
        },
        {
            "facetParameter": "locationMainGroup",
            "values": [{"facetParameter": "locations", "values": []}],
        },
    ]


def _board(
    total: int,
    families: int,
    *,
    facets: list[dict] | None = None,
    fail: tuple[str, int] | None = None,
    short: str | None = None,
    also_in: dict[int, str] | None = None,
):
    """A tenant of `total` postings that, like Workday, lists at most 2,000.

    `fail` answers 500 for one family at one offset; `short` makes one family
    list one posting fewer than its filter counts; `also_in` lists a posting
    under a second family too.
    """
    calls: list[tuple[tuple[str, ...], int]] = []
    listed = facets if facets is not None else _facets(total, families)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:")
        body = json.loads(request.content.decode())
        offset = int(body["offset"])
        chosen = tuple(body["appliedFacets"].get(FAMILY, ()))
        calls.append((chosen, offset))
        if fail is not None and chosen == (fail[0],) and offset == fail[1]:
            return httpx.Response(500, text="boom")
        rows = [
            n
            for n in range(total)
            if not chosen or _family(n, families) in chosen or (also_in or {}).get(n) in chosen
        ]
        if short is not None and chosen == (short,):
            rows = rows[:-1]
        rows = rows[:REPORTED_TOTAL_CEILING]
        jobs = [_job(n) for n in rows[offset : offset + PAGE_SIZE]]
        payload: dict = {"total": len(rows) if offset == 0 else 0, "jobPostings": jobs}
        if offset == 0 and not chosen:
            payload["facets"] = listed
        return httpx.Response(200, text=json.dumps(payload))

    clock = FakeClock()
    fetcher = PoliteFetcher(
        transport=httpx.MockTransport(handler),
        rate_limiter=HostRateLimiter(clock=clock, sleeper=clock.sleep),
    )
    return fetcher, calls


# --------------------------------------------------------------------------
# Reading by filter
# --------------------------------------------------------------------------


async def test_a_board_past_the_ceiling_is_read_whole_by_family() -> None:
    # Arrange: 2,653 postings in 15 families, as NVIDIA had.
    fetcher, calls = _board(2653, 15)

    # Act
    pages = await WorkdayExtractor().collect(fetcher, SLUG)

    # Assert
    assert len({p.external_id for p in pages.postings}) == 2653
    assert len(pages.postings) == 2653
    assert pages.truncated is False
    assert {chosen for chosen, _ in calls[1:]} == {(f"fam{i}",) for i in range(15)}


async def test_the_unfiltered_board_is_read_only_once() -> None:
    # Arrange
    fetcher, calls = _board(2653, 15)

    # Act
    await WorkdayExtractor().collect(fetcher, SLUG)

    # Assert: its first page names the filters; its other 99 are never asked for.
    assert [offset for chosen, offset in calls if not chosen] == [0]


async def test_a_board_under_the_ceiling_is_never_split() -> None:
    fetcher, calls = _board(1500, 15)

    pages = await WorkdayExtractor().collect(fetcher, SLUG)

    assert all(not chosen for chosen, _ in calls)
    assert len(pages.postings) == 1500
    assert pages.truncated is False


async def test_without_a_second_filter_agreeing_the_board_is_read_as_before() -> None:
    # Arrange: the families add up to 2,653, but nothing else says so.
    fetcher, calls = _board(2653, 15, facets=_facets(2653, 15, time_total=2700))

    # Act
    pages = await WorkdayExtractor().collect(fetcher, SLUG)

    # Assert
    assert all(not chosen for chosen, _ in calls)
    assert len(pages.postings) == REPORTED_TOTAL_CEILING
    assert pages.truncated is True


async def test_a_board_with_no_filters_is_read_as_before() -> None:
    fetcher, calls = _board(2653, 15, facets=[])

    pages = await WorkdayExtractor().collect(fetcher, SLUG)

    assert all(not chosen for chosen, _ in calls)
    assert pages.truncated is True


async def test_a_failed_slice_abandons_the_whole_board() -> None:
    fetcher, _ = _board(2653, 15, fail=("fam3", PAGE_SIZE))

    with pytest.raises(WorkdayBoardError):
        await WorkdayExtractor().collect(fetcher, SLUG)


async def test_a_slice_shorter_than_its_count_closes_nothing() -> None:
    # Arrange: one family lists one posting fewer than its filter counted.
    fetcher, _ = _board(2653, 15, short="fam4")

    # Act
    pages = await WorkdayExtractor().collect(fetcher, SLUG)

    # Assert
    assert len(pages.postings) == 2652
    assert pages.truncated is True


async def test_a_posting_under_two_families_is_kept_once_and_closes_nothing() -> None:
    # Arrange: posting 7 is listed under fam7 and fam2, so the families
    # count it twice and their total is not the board's.
    facets = _facets(2653, 15)
    for value in facets[0]["values"]:
        if value["id"] == "fam2":
            value["count"] += 1
    facets[1]["values"][0]["count"] = 2654
    fetcher, _ = _board(2653, 15, facets=facets, also_in={7: "fam2"})

    # Act
    pages = await WorkdayExtractor().collect(fetcher, SLUG)

    # Assert
    assert len(pages.postings) == 2653
    assert pages.truncated is True


# --------------------------------------------------------------------------
# Choosing the filter
# --------------------------------------------------------------------------


def _filter(name: str, *counts: int) -> dict:
    return {
        "facetParameter": name,
        "values": [{"id": f"{name}{i}", "count": c} for i, c in enumerate(counts)],
    }


def test_a_filter_with_a_value_at_the_ceiling_is_not_chosen() -> None:
    payload = {"facets": [_filter("workerSubType", 2155, 498), _filter(TIME, 2653)]}

    assert slice_plan(payload, host="nvidia.wd5.myworkdayjobs.com") is None


def test_the_filter_needing_fewest_pages_is_chosen() -> None:
    # Arrange: both cover 2,653; the second needs more pages for its many values.
    payload = {
        "facets": [
            _filter(FAMILY, 1608, 1045),
            _filter("locations", *([10] * 265), 3),
            _filter(TIME, 2653),
        ]
    }

    # Act
    plan = slice_plan(payload, host="nvidia.wd5.myworkdayjobs.com")

    # Assert
    assert plan is not None
    assert plan.parameter == FAMILY
    assert plan.expected == 2653


def test_a_board_needing_more_pages_than_a_task_allows_is_not_split() -> None:
    families = [1999] * (MAX_SLICED_PAGES // 100 + 1)
    payload = {"facets": [_filter(FAMILY, *families), _filter(TIME, sum(families))]}

    assert slice_plan(payload, host="walmart.wd5.myworkdayjobs.com") is None


@pytest.mark.parametrize(
    "facets",
    [
        "not a list",
        [{"facetParameter": FAMILY, "values": [{"id": "a", "count": "12"}]}],
        [{"facetParameter": FAMILY, "values": [{"id": 3, "count": 12}]}],
        [{"values": [{"id": "a", "count": 12}]}],
        [None],
    ],
)
def test_filters_of_an_unexpected_shape_are_not_used(facets) -> None:
    assert slice_plan({"facets": facets}, host="acme.wd5.myworkdayjobs.com") is None
