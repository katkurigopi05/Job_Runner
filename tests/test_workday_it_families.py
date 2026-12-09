"""A big Workday board is read by job family, IT families only.

The owner reads IT roles only (2026-12-08). Of 41,986 open Workday postings,
6,118 were IT roles; TJX listed 2,180 with 4 IT, O'Reilly 2,891 with 15, and
each took about 100 pages a pass. A board of `IT_ONLY_FROM` postings or more
that names a job-family filter is now read family by family: a family whose
first page lists an IT or IT-adjacent title is read whole, and the others
stop after that page. Postings already held with an IT title are what keeps
it honest: when one of them is not listed, every family is read, so a closed
IT posting is still closed and none is closed by not being looked for.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest

from packages.crawler.fetch import PoliteFetcher
from packages.crawler.ratelimit import HostRateLimiter
from packages.crawler.workday import PAGE_SIZE, REPORTED_TOTAL_CEILING, WorkdayExtractor
from packages.crawler.workday_it import IT_ONLY_FROM, held_it_ids
from tests.test_workday import SLUG, FakeClock

FAMILY = "jobFamilyGroup"

#: Family -> how many postings, and the title each carries.
BOARD = {
    "tech": (45, "Software Engineer"),
    "store": (300, "Store Associate"),
    "dc": (200, "Warehouse Associate"),
    "hr": (12, "Recruiter"),
}


def _job(family: str, n: int, title: str) -> dict:
    req = f"{family.upper()}-{n:04d}"
    return {
        "title": f"{title} {n}",
        "externalPath": f"/job/San-Jose/{title.replace(' ', '-')}_{req}",
        "locationsText": "San Jose, CA",
        "postedOn": "Posted Today",
        "bulletFields": [req],
    }


def _rows(board: dict, chosen: tuple[str, ...]) -> list[dict]:
    return [
        _job(family, n, title)
        for family, (count, title) in board.items()
        if not chosen or family in chosen
        for n in range(count)
    ]


def _facets(board: dict, *, agreed: bool = True) -> list[dict]:
    total = sum(count for count, _ in board.values())
    return [
        {
            "facetParameter": FAMILY,
            "values": [{"id": f, "descriptor": f, "count": c} for f, (c, _) in board.items()],
        },
        {
            "facetParameter": "timeType",
            "values": [{"id": "ft", "count": total + (0 if agreed else 7)}],
        },
    ]


def _board(board: dict | None = None, *, facets: list[dict] | None = None):
    board = board if board is not None else BOARD
    listed = facets if facets is not None else _facets(board)
    calls: list[tuple[tuple[str, ...], int]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:")
        if request.method == "GET":
            return httpx.Response(200, json={"jobPostingInfo": {"jobDescription": "<p>x</p>"}})
        body = json.loads(request.content.decode())
        offset = int(body["offset"])
        chosen = tuple(body["appliedFacets"].get(FAMILY, ()))
        calls.append((chosen, offset))
        rows = _rows(board, chosen)[:REPORTED_TOTAL_CEILING]
        payload: dict = {
            "total": len(rows) if offset == 0 else 0,
            "jobPostings": rows[offset : offset + PAGE_SIZE],
        }
        if offset == 0 and not chosen:
            payload["facets"] = listed
        return httpx.Response(200, text=json.dumps(payload))

    clock = FakeClock()
    fetcher = PoliteFetcher(
        transport=httpx.MockTransport(handler),
        rate_limiter=HostRateLimiter(clock=clock, sleeper=clock.sleep),
    )
    return fetcher, calls


def _ids(family: str, count: int) -> frozenset[str]:
    return frozenset(f"{family.upper()}-{n:04d}" for n in range(count))


# --------------------------------------------------------------------------
# Reading
# --------------------------------------------------------------------------


async def test_only_the_it_family_is_read_whole() -> None:
    # Arrange
    fetcher, calls = _board()

    # Act
    pages = await WorkdayExtractor().collect(fetcher, SLUG, held_it=_ids("tech", 45))

    # Assert: tech in full, store and dc one page each, hr whole (one page).
    assert sorted(offset for chosen, offset in calls if chosen == ("tech",)) == [0, 20, 40]
    assert [offset for chosen, offset in calls if chosen == ("store",)] == [0]
    assert [offset for chosen, offset in calls if chosen == ("dc",)] == [0]
    assert len(pages.postings) == 45 + PAGE_SIZE + PAGE_SIZE + 12
    assert pages.partial is True
    assert pages.truncated is False


async def test_a_held_it_posting_not_listed_has_every_family_read() -> None:
    # Arrange: we hold TECH-0099, which the board no longer lists.
    fetcher, calls = _board()
    held = _ids("tech", 45) | {"TECH-0099"}

    # Act
    pages = await WorkdayExtractor().collect(fetcher, SLUG, held_it=held)

    # Assert: the whole board was read, so the missing one may be closed.
    assert len(pages.postings) == 45 + 300 + 200 + 12
    assert [offset for chosen, offset in calls if chosen == ("store",)][-1] == 280
    assert pages.partial is False
    assert pages.truncated is False


async def test_a_board_that_cannot_be_read_whole_is_not_read_again_every_pass() -> None:
    """A family past 2,000 cannot be read whole, so reading it proves nothing.

    Walmart's store family lists more than Workday will show. Falling back to
    every family there would close nothing and repeat on every pass, because
    the held posting would still be unlisted the next time.
    """
    # Arrange
    board = {"tech": (45, "Software Engineer"), "store": (2100, "Store Associate")}
    fetcher, calls = _board(board)

    # Act
    pages = await WorkdayExtractor().collect(fetcher, SLUG, held_it=frozenset({"TECH-0099"}))

    # Assert
    assert [offset for chosen, offset in calls if chosen == ("store",)] == [0]
    assert pages.partial is True
    assert pages.truncated is False


async def test_a_whole_read_without_an_agreeing_filter_closes_nothing() -> None:
    """Without two filters agreeing, a read of every family is not proof of a whole board."""
    fetcher, calls = _board(facets=_facets(BOARD, agreed=False))

    pages = await WorkdayExtractor().collect(fetcher, SLUG, held_it=frozenset({"TECH-0099"}))

    assert pages.partial is True
    assert [offset for chosen, offset in calls if chosen == ("store",)] == [0]


async def test_without_held_postings_the_board_is_read_as_before() -> None:
    """`held_it=None` is every caller but the crawl: discovery, the backfill."""
    fetcher, calls = _board()

    pages = await WorkdayExtractor().collect(fetcher, SLUG)

    assert all(not chosen for chosen, _ in calls)
    assert len(pages.postings) == 557
    assert pages.partial is False


async def test_a_board_under_the_threshold_is_read_whole() -> None:
    small = {"tech": (10, "Software Engineer"), "store": (IT_ONLY_FROM - 20, "Store Associate")}
    fetcher, calls = _board(small)

    pages = await WorkdayExtractor().collect(fetcher, SLUG, held_it=frozenset())

    assert all(not chosen for chosen, _ in calls)
    assert len(pages.postings) == IT_ONLY_FROM - 10
    assert pages.partial is False


async def test_a_board_with_no_family_filter_is_read_as_before() -> None:
    fetcher, calls = _board(facets=[])

    pages = await WorkdayExtractor().collect(fetcher, SLUG, held_it=frozenset())

    assert all(not chosen for chosen, _ in calls)
    assert pages.partial is False


async def test_a_family_with_a_product_manager_on_its_first_page_is_read() -> None:
    board = {"corp": (60, "Senior Product Manager"), "store": (400, "Store Associate")}
    fetcher, calls = _board(board)

    await WorkdayExtractor().collect(fetcher, SLUG, held_it=frozenset())

    assert sorted(offset for chosen, offset in calls if chosen == ("corp",)) == [0, 20, 40]


# --------------------------------------------------------------------------
# Through crawl_company
# --------------------------------------------------------------------------


async def test_a_partial_read_closes_nothing_and_is_not_suspect(db_session) -> None:
    from sqlalchemy import func, select

    from packages.core.models import Posting
    from packages.crawler.crawl import crawl_company
    from packages.crawler.extract import CompanySeed

    # Arrange: a whole first read stores every family.
    seed = CompanySeed(name="Acme", slug=SLUG, ats="workday", poll_interval_s=0)
    whole, _ = _board(facets=[])
    await crawl_company(db_session, seed, whole, force=True)

    # Act: the next read takes the IT family and one page of the others.
    fetcher, calls = _board()
    result = await crawl_company(db_session, seed, fetcher, force=True)

    # Assert
    open_count = await db_session.scalar(
        select(func.count()).select_from(Posting).where(Posting.closed_at.is_(None))
    )
    assert any(chosen == ("tech",) for chosen, _ in calls)
    assert result.closed_postings == 0
    assert result.status == "ok"
    assert open_count == 557


async def test_held_it_ids_are_the_open_it_postings(db_session) -> None:
    from packages.core.models import Company, Posting

    company = Company(name="Acme", slug=SLUG, ats_type="workday")
    db_session.add(company)
    await db_session.flush()
    for ext, title, closed in (
        ("A", "Data Engineer", False),
        ("B", "Store Associate", False),
        ("C", "Software Engineer", True),
        ("D", "Product Manager", False),
    ):
        db_session.add(
            Posting(
                company_id=company.id,
                ats_type="workday",
                external_id=ext,
                url=f"https://example.com/{ext}",
                title=title,
                location="San Jose, CA",
                closed_at=datetime.now(UTC) if closed else None,
            )
        )
    await db_session.flush()

    assert await held_it_ids(db_session, company.id) == frozenset({"A", "D"})


@pytest.mark.parametrize("enabled", [True, False])
def test_reading_it_families_can_be_switched_off(enabled) -> None:
    from packages.core.config import Settings

    assert Settings(crawler_workday_it_families=enabled).crawler_workday_it_families is enabled
    assert Settings().crawler_workday_it_families is True
