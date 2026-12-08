"""One row per posting: a job listed again word for word is a copy, not a posting.

The owner's rule, 2026-12-07: "no single post should be stored more than
once". On that day 349 open postings were another listing's twin: same
company, title, place and description, under a requisition id of their own
(Accenture listed one job 49 times). Each was scored, embedded, counted and
shown as a job of its own.

What counts as the same post is the owner's choice of that day: the same
text, not only the same title. Listings whose text has not been read are not
compared, since two teams hiring the same title are two jobs.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from packages.core.models import Candidate, Company, Posting, PostingLabel, Profile, User
from packages.core.models_jobs import PostingCopy
from packages.crawler.copies import fold
from packages.crawler.crawl import _close_missing, _store
from packages.crawler.extract import ExtractedPosting

BODY = " ".join(f"Requirement {i}: build reliable data pipelines in Python." for i in range(24))
START = datetime(2026, 12, 7, 12, tzinfo=UTC)


def _listing(
    external_id: str,
    *,
    body: str | None = BODY,
    title: str = "Data Engineer",
    location: str = "San Francisco, CA",
) -> ExtractedPosting:
    return ExtractedPosting(
        ats_type="workday",
        external_id=external_id,
        url=f"https://acme.wd1.myworkdayjobs.com/jobs/job/{external_id}",
        title=title,
        location=location,
        description_raw=body,
        content_hash=f"{external_id}-{hash(body)}",
    )


async def _company(session) -> Company:
    company = Company(name=f"Acme {uuid.uuid4().hex[:6]}")
    session.add(company)
    await session.flush()
    return company


async def _poll(session, company, listings, at=START):
    """One full read of the board: store what it lists, close what it does not."""
    result = await _store(session, company, listings, now=at, us_only=False, max_age_days=0)
    await _close_missing(session, company, listings, seen_at=at)
    return result


async def _postings(session, company) -> list[Posting]:
    rows = await session.scalars(
        select(Posting).where(Posting.company_id == company.id).order_by(Posting.external_id)
    )
    return list(rows)


async def _copies(session, company) -> dict[str, str]:
    """Copy external id -> the external id of the posting it is a copy of."""
    rows = await session.execute(
        select(PostingCopy.external_id, Posting.external_id)
        .join(Posting, Posting.id == PostingCopy.posting_id)
        .where(Posting.company_id == company.id)
    )
    return dict(rows.tuples().all())


async def _grade(session, posting: Posting) -> None:
    user = User(email=f"o-{uuid.uuid4().hex[:8]}@example.com")
    session.add(user)
    await session.flush()
    candidate = Candidate(user_id=user.id, name="Owner", email="c@example.com")
    session.add(candidate)
    await session.flush()
    profile = Profile(candidate_id=candidate.id, label="p")
    session.add(profile)
    await session.flush()
    session.add(PostingLabel(profile_id=profile.id, posting_id=posting.id, relevance=2))
    await session.flush()


# --- the same text is stored once --------------------------------------------------------


async def test_a_job_listed_three_times_in_one_poll_is_stored_once(db_session) -> None:
    company = await _company(db_session)

    result = await _poll(db_session, company, [_listing("R1"), _listing("R2"), _listing("R3")])

    postings = await _postings(db_session, company)
    assert [p.external_id for p in postings] == ["R1"]
    assert await _copies(db_session, company) == {"R2": "R1", "R3": "R1"}
    assert result.new == [postings[0].id]


async def test_whitespace_alone_does_not_make_another_post(db_session) -> None:
    company = await _company(db_session)

    await _poll(db_session, company, [_listing("R1"), _listing("R2", body=f"  {BODY}\n\n")])

    assert len(await _postings(db_session, company)) == 1


async def test_the_next_poll_does_not_store_a_copy_again(db_session) -> None:
    company = await _company(db_session)
    listings = [_listing("R1"), _listing("R2")]
    await _poll(db_session, company, listings)

    later = START + timedelta(hours=6)
    result = await _poll(db_session, company, listings, at=later)

    postings = await _postings(db_session, company)
    assert [p.external_id for p in postings] == ["R1"]
    assert postings[0].closed_at is None
    assert result.new == []
    copy = await db_session.scalar(select(PostingCopy).where(PostingCopy.external_id == "R2"))
    assert copy is not None and copy.last_seen_at == later


async def test_text_read_later_folds_the_copy(db_session) -> None:
    """Workday lists no text; the backfill reads each page and stores it alone."""
    company = await _company(db_session)
    await _poll(db_session, company, [_listing("R1", body=None), _listing("R2", body=None)])
    assert len(await _postings(db_session, company)) == 2

    for external_id in ("R1", "R2"):
        await _store(db_session, company, [_listing(external_id)], now=START, us_only=False)

    assert [p.external_id for p in await _postings(db_session, company)] == ["R1"]
    assert await _copies(db_session, company) == {"R2": "R1"}


# --- what is not the same post ------------------------------------------------------------


async def test_other_text_is_another_post(db_session) -> None:
    company = await _company(db_session)

    await _poll(db_session, company, [_listing("R1"), _listing("R2", body=BODY + " Rust too.")])

    assert len(await _postings(db_session, company)) == 2


async def test_another_place_or_title_is_another_post(db_session) -> None:
    company = await _company(db_session)

    await _poll(
        db_session,
        company,
        [
            _listing("R1"),
            _listing("R2", location="Austin, TX"),
            _listing("R3", title="ML Engineer"),
        ],
    )

    assert len(await _postings(db_session, company)) == 3


async def test_listings_with_no_text_are_not_compared(db_session) -> None:
    """Two teams hiring the same title are two jobs until their text says otherwise."""
    company = await _company(db_session)

    await _poll(db_session, company, [_listing("R1", body=None), _listing("R2", body=None)])

    assert len(await _postings(db_session, company)) == 2
    assert await _copies(db_session, company) == {}


async def test_two_companies_never_share_a_post(db_session) -> None:
    first, second = await _company(db_session), await _company(db_session)

    await _poll(db_session, first, [_listing("R1")])
    await _poll(db_session, second, [_listing("R1")])

    assert len(await _postings(db_session, first)) == 1
    assert len(await _postings(db_session, second)) == 1


# --- a copy keeps the job open --------------------------------------------------------------


async def test_the_job_stays_open_on_a_copy_when_its_own_listing_goes(db_session) -> None:
    company = await _company(db_session)
    await _poll(db_session, company, [_listing("R1"), _listing("R2")])

    await _poll(db_session, company, [_listing("R2")], at=START + timedelta(hours=6))

    [posting] = await _postings(db_session, company)
    assert posting.closed_at is None
    assert posting.external_id == "R2"
    assert posting.url.endswith("/R2")
    assert posting.content_hash == _listing("R2").content_hash
    assert await _copies(db_session, company) == {}


async def test_a_copy_no_longer_listed_is_forgotten(db_session) -> None:
    company = await _company(db_session)
    await _poll(db_session, company, [_listing("R1"), _listing("R2")])

    await _poll(db_session, company, [_listing("R1")], at=START + timedelta(hours=6))

    [posting] = await _postings(db_session, company)
    assert posting.closed_at is None and posting.external_id == "R1"
    assert await _copies(db_session, company) == {}


async def test_the_job_closes_when_no_listing_of_it_is_left(db_session) -> None:
    company = await _company(db_session)
    await _poll(db_session, company, [_listing("R1"), _listing("R2")])

    other = _listing("R9", title="Platform Engineer")
    await _poll(db_session, company, [other], at=START + timedelta(hours=6))

    closed = [p for p in await _postings(db_session, company) if p.external_id == "R1"]
    assert closed[0].closed_at is not None
    assert await _copies(db_session, company) == {}


# --- the owner's records decide which row stays -------------------------------------------------


async def test_the_posting_the_owner_graded_is_the_one_kept(db_session) -> None:
    company = await _company(db_session)
    await _poll(db_session, company, [_listing("R1", body=None), _listing("R2", body=None)])
    graded = next(p for p in await _postings(db_session, company) if p.external_id == "R2")
    await _grade(db_session, graded)

    for external_id in ("R1", "R2"):
        await _store(db_session, company, [_listing(external_id)], now=START, us_only=False)

    assert [p.id for p in await _postings(db_session, company)] == [graded.id]
    assert await _copies(db_session, company) == {"R1": "R2"}


async def test_two_postings_the_owner_used_are_both_kept(db_session) -> None:
    company = await _company(db_session)
    await _poll(db_session, company, [_listing("R1", body=None), _listing("R2", body=None)])
    for posting in await _postings(db_session, company):
        await _grade(db_session, posting)

    for external_id in ("R1", "R2"):
        await _store(db_session, company, [_listing(external_id)], now=START, us_only=False)

    assert len(await _postings(db_session, company)) == 2
    assert await _copies(db_session, company) == {}


# --- folding what was stored before the rule ------------------------------------------------


async def test_fold_repairs_twins_stored_before_the_rule(db_session) -> None:
    company = await _company(db_session)
    for external_id, age in (("R1", 3), ("R2", 2), ("R3", 1)):
        db_session.add(
            Posting(
                company_id=company.id,
                ats_type="workday",
                external_id=external_id,
                url=f"https://example.com/{external_id}",
                title="Data Engineer",
                location="San Francisco, CA",
                description_raw=BODY,
                first_seen_at=START - timedelta(days=age),
                last_seen_at=START,
            )
        )
    await db_session.flush()
    ids = list(await db_session.scalars(select(Posting.id).where(Posting.company_id == company.id)))

    report = await fold(db_session, company.id, ids)

    [kept] = await _postings(db_session, company)
    assert kept.external_id == "R1"
    assert len(report.folded) == 2 and set(report.folded.values()) == {kept.id}
    assert report.left_for_owner == 0
    assert await _copies(db_session, company) == {"R2": "R1", "R3": "R1"}
    count = await db_session.scalar(select(func.count()).select_from(PostingCopy))
    assert count is not None and count >= 2


async def test_the_repair_folds_every_company_and_counts_it(db_session) -> None:
    from scripts.fold_posting_copies import fold_all

    first, second = await _company(db_session), await _company(db_session)
    for company in (first, second):
        for external_id in ("R1", "R2"):
            db_session.add(
                Posting(
                    company_id=company.id,
                    ats_type="greenhouse",
                    external_id=external_id,
                    url=f"https://example.com/{external_id}",
                    title="Data Engineer",
                    location="San Francisco, CA",
                    description_raw=BODY,
                    first_seen_at=START,
                    last_seen_at=START,
                )
            )
    await db_session.flush()

    summary = await fold_all(db_session)

    assert summary.companies >= 2 and summary.folded >= 2
    for company in (first, second):
        assert [p.external_id for p in await _postings(db_session, company)] == ["R1"]
