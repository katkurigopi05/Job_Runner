"""A closing date is shown only when the posting states one plainly."""

from __future__ import annotations

import time
import uuid
from datetime import date

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Company, Match, Posting
from packages.matching.closing import closing_date

SEEN = date(2026, 12, 20)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Application deadline: March 16, 2027", date(2027, 3, 16)),
        ("Please apply by February 1st, 2026.", date(2026, 2, 1)),
        ("Applications close on Jan. 11, 2027.", date(2027, 1, 11)),
        ("The application closes Friday, 3 January 2027", date(2027, 1, 3)),
        ("Closing date - 2/18/2027", date(2027, 2, 18)),
        ("Posting End Date: 12/31/26", date(2026, 12, 31)),
        ("Job Posting Close Date\n2027-01-14", date(2027, 1, 14)),
        ("Accepting applications until 5pm December 31st 2026", date(2026, 12, 31)),
        ("We are accepting applications through Sept 3, 2027.", date(2027, 9, 3)),
        ("Applications will be accepted through 11:59 p.m. ET on May 2, 2027", date(2027, 5, 2)),
        ("Applications accepted through\xa0May 2, 2027", date(2027, 5, 2)),
        ("<b>Application Deadline</b>:&nbsp;<span>May 2, 2027</span>", date(2027, 5, 2)),
        ("The application deadline for this position is May 2, 2027", date(2027, 5, 2)),
    ],
)
def test_reads_each_stated_form(text: str, expected: date) -> None:
    assert closing_date(text, seen_on=SEEN) == expected


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "Apply by March 16.",
        "Application deadline: March 16, 2027. Applications close March 20, 2027.",
        "Apply by March 16, 2027 for round one, or March 30, 2027 for round two.",
        "Start date: June 1, 2027",
        "Program dates: June 1, 2027 to August 1, 2027",
        "Application deadline: rolling. Start date: June 1, 2027",
        "Apply by the start date of June 1, 2027",
        "Apply by the date stated below. Posted January 4, 2027",
        "Applications are accepted on a rolling basis.",
        "Applications will be accepted at least until January 14, 2027.",
        "We are not accepting applications until January 14, 2027.",
        "Applications close 30 days after January 14, 2027.",
        "Closing date: 18/2/2027",
        "Closing date: 2/30/2027",
        "Closing date: March 16, 2029",
    ],
)
def test_refuses_what_is_not_a_plain_closing_date(text: str | None) -> None:
    assert closing_date(text, seen_on=SEEN) is None


def test_the_same_date_twice_is_one_date() -> None:
    text = "Apply by March 16, 2027. Closing date: 3/16/2027"
    assert closing_date(text, seen_on=SEEN) == date(2027, 3, 16)


def test_a_later_date_with_its_own_label_does_not_hide_the_deadline() -> None:
    text = "Application deadline: March 16, 2027, start date: June 1, 2027"
    assert closing_date(text, seen_on=SEEN) == date(2027, 3, 16)


def test_400_days_ahead_is_the_limit() -> None:
    assert closing_date("Apply by 2028-01-24", seen_on=SEEN) == date(2028, 1, 24)
    assert closing_date("Apply by 2028-01-25", seen_on=SEEN) is None


@pytest.mark.parametrize(
    "piece",
    ["apply by ", "application deadline: <", " ", "applications   ", "1/", "apply by 1/2/27 "],
)
def test_a_long_text_is_read_quickly(piece: str) -> None:
    text = (piece * 50_000)[:50_000]
    started = time.perf_counter()
    closing_date(text, seen_on=SEEN)
    assert time.perf_counter() - started < 1.0


async def test_the_feed_returns_the_closing_date(
    client: AsyncClient, worker_session: AsyncSession, complete_candidate
) -> None:
    profile_id = uuid.UUID(complete_candidate["profile_id"])
    company = Company(name=f"Acme {uuid.uuid4().hex[:6]}")
    worker_session.add(company)
    await worker_session.flush()
    texts = {"Backend Engineer": "Apply by {}.", "Data Engineer": "Start date: {}."}
    stated = date.today().replace(day=1)
    for title, text in texts.items():
        posting = Posting(
            company_id=company.id,
            url=f"https://boards.greenhouse.io/acme/jobs/{uuid.uuid4().hex[:8]}",
            title=title,
            description_raw=text.format(stated.isoformat()),
        )
        worker_session.add(posting)
        await worker_session.flush()
        worker_session.add(
            Match(profile_id=profile_id, posting_id=posting.id, score=0.5, reasons_json={})
        )
    await worker_session.commit()

    rows = (await client.get("/matches", params={"profile_id": str(profile_id)})).json()

    assert {row["title"]: row["closes_on"] for row in rows} == {
        "Backend Engineer": stated.isoformat(),
        "Data Engineer": None,
    }
