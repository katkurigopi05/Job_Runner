"""A board whose open postings are all outside IT is polled weekly.

The owner reads IT roles only (2026-12-08: "we need only IT related jobs ...
rest useless for me"). On 2026-12-08, 85% of open Workday postings were not
IT roles, and Dollar Tree held 2,359 open postings and none of them IT, read
in full every pass. A successful crawl of such a board now puts its next poll
a week out (`CRAWLER_NO_IT_POLL_INTERVAL_S`). A board with an IT posting, or
with nothing stored yet, keeps its own interval, and a failing board's
backoff is unchanged.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from packages.core.enums import SourceStatus
from packages.core.models import Company, Posting
from packages.crawler.crawl import CompanyResult
from packages.crawler.runs import record_attempt

NOW = datetime(2026, 12, 8, 21, 0, tzinfo=UTC)
WEEK = timedelta(days=7)
HOUR = timedelta(seconds=3600)


async def _company(db_session, *titles: str, closed: tuple[str, ...] = ()) -> Company:
    company = Company(
        name=f"Board {len(titles)}-{len(closed)}-{titles[:1]}",
        slug="acme",
        ats_type="workday",
        poll_interval_s=3600,
        source_status=SourceStatus.VERIFIED.value,
    )
    db_session.add(company)
    await db_session.flush()
    rows = [(title, None) for title in titles] + [(title, NOW) for title in closed]
    for n, (title, closed_at) in enumerate(rows):
        db_session.add(
            Posting(
                company_id=company.id,
                ats_type="workday",
                external_id=f"R{n}",
                url=f"https://example.com/R{n}",
                title=title,
                location="San Jose, CA",
                closed_at=closed_at,
            )
        )
    await db_session.flush()
    return company


async def _next_poll(db_session, company: Company, result: CompanyResult | None = None):
    outcome = await record_attempt(
        db_session, company, result or CompanyResult(company=company.name), now=NOW
    )
    return outcome.next_due_at - NOW


async def test_a_board_with_no_it_posting_is_polled_in_a_week(db_session) -> None:
    # Arrange
    company = await _company(db_session, "Store Associate", "Cashier", "Assistant Manager")

    # Act
    wait = await _next_poll(db_session, company)

    # Assert
    assert wait == WEEK


async def test_one_it_posting_keeps_the_boards_own_interval(db_session) -> None:
    company = await _company(db_session, "Store Associate", "Software Engineer")

    assert await _next_poll(db_session, company) == HOUR


async def test_an_it_adjacent_posting_keeps_the_boards_own_interval(db_session) -> None:
    """Read generously: a product manager is a role the owner may want."""
    company = await _company(db_session, "Store Associate", "Senior Product Manager")

    assert await _next_poll(db_session, company) == HOUR


async def test_a_board_with_nothing_stored_keeps_its_own_interval(db_session) -> None:
    """Nothing stored is nothing known, not evidence that the board has no IT."""
    company = await _company(db_session)

    assert await _next_poll(db_session, company) == HOUR


async def test_a_closed_it_posting_does_not_count(db_session) -> None:
    company = await _company(db_session, "Store Associate", closed=("Data Engineer",))

    assert await _next_poll(db_session, company) == WEEK


async def test_a_failing_board_keeps_its_backoff(db_session) -> None:
    company = await _company(db_session, "Store Associate")

    wait = await _next_poll(db_session, company, CompanyResult(company="x", error="HTTP 500"))

    assert HOUR < wait < WEEK


async def test_the_weekly_poll_can_be_switched_off(db_session, monkeypatch) -> None:
    from packages.crawler import runs

    monkeypatch.setattr(runs, "no_it_poll_interval", lambda: timedelta(0))
    company = await _company(db_session, "Store Associate")

    assert await _next_poll(db_session, company) == HOUR


@pytest.mark.parametrize("value", [-1, 30 * 24 * 3600 + 1])
def test_the_interval_is_refused_outside_its_range(value) -> None:
    from packages.core.config import Settings

    with pytest.raises(ValueError):
        Settings(crawler_no_it_poll_interval_s=value)


def test_a_week_unless_set() -> None:
    from packages.core.config import Settings

    assert Settings().crawler_no_it_poll_interval_s == 7 * 24 * 3600
