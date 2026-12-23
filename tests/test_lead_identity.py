"""A lead stays one job: its own text, one open row, the owner's decision, one refusal."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from packages.core.models import Application, Candidate, Company, Match, Posting, Profile, User
from packages.crawler import leads
from packages.crawler.crawl import _store
from packages.crawler.discover import ingest, verify_open
from tests.test_career_ops_map import CareerOpsMapSource, MapServer, _answer, _card
from tests.test_unchecked_leads import (
    JOB_URL,
    LEAD_URL,
    TEXT,
    _fetcher,
    _listing,
    _page,
    _posting,
    _rows,
    _waiting,
    feed,
)

__all__ = ["feed"]

NOW = datetime.now(UTC)
CARD_URL = "https://jobs.example.com/a"


def _pages(*jobs: dict) -> str:
    nodes = [{"@type": "JobPosting", "description": TEXT, **job} for job in jobs]
    return f'<script type="application/ld+json">{json.dumps(nodes)}</script>'


async def _stored(session) -> list[Posting]:
    session.expire_all()
    return list(await session.scalars(select(Posting).order_by(Posting.external_id)))


# -- blank text ----------------------------------------------------------------


@pytest.mark.parametrize("text", ["", " \n\t "])
async def test_a_cards_blank_text_is_stored_as_none(db_session, text) -> None:
    company = Company(name="Example Corp")
    db_session.add(company)
    await db_session.flush()
    card = _listing("career-ops-map:a", CARD_URL, description_raw=text)
    board = _listing("9", "https://jobs.example.com/9", description_raw=text)

    await _store(db_session, company, [card, board])

    rows = {p.external_id: p.description_raw for p in await _stored(db_session)}
    assert rows == {"career-ops-map:a": None, "9": text}, "an ordinary job's row is as it was"


# -- the page read is this job's -----------------------------------------------


@pytest.mark.parametrize(
    ("start", "end", "is_read"),
    [
        (CARD_URL, "https://jobs.example.com/b", False),
        (CARD_URL, "https://other.example.org/a", False),
        (CARD_URL, f"{CARD_URL}/?ref=map", True),
        (f"{CARD_URL}?id=1", f"{CARD_URL}?id=2", False),
        (LEAD_URL, JOB_URL, False),
        (LEAD_URL, "https://job-boards.greenhouse.io/examplecorp/jobs/701", True),
    ],
)
async def test_a_redirect_is_read_only_when_it_is_the_same_job(
    db_session, start, end, is_read
) -> None:
    await _waiting(db_session, ("a", "Engineer"))
    (await db_session.scalars(select(Posting))).one().url = start
    await db_session.flush()
    pages = {
        start: httpx.Response(302, headers={"Location": end}),
        end: httpx.Response(200, text=_page("Senior Engineer")),
    }

    result = await verify_open(db_session, _fetcher(pages))

    assert (result.checked, result.closed, result.read) == (1, 0, int(is_read))
    assert (await _stored(db_session))[0].description_raw == (TEXT if is_read else None)


@pytest.mark.parametrize(
    ("jobs", "is_read"),
    [
        (
            [
                {"title": "Engineer", "identifier": "X", "url": CARD_URL},
                {"title": "Engineer", "identifier": "X", "url": "https://jobs.example.com/b"},
            ],
            False,
        ),
        ([{"title": "Engineer", "identifier": "X", "url": CARD_URL}] * 2, True),
    ],
)
async def test_two_jobs_on_a_page_are_not_one(db_session, jobs, is_read) -> None:
    await _waiting(db_session, ("a", "Engineer"))

    result = await verify_open(
        db_session, _fetcher({CARD_URL: httpx.Response(200, text=_pages(*jobs))})
    )

    assert result.read == int(is_read)


async def test_a_page_that_states_another_employers_job_is_not_read(db_session) -> None:
    await _waiting(db_session, ("a", "Engineer"))
    (await db_session.scalars(select(Posting))).one().url = LEAD_URL
    await db_session.flush()
    page = _pages({"title": "Engineer", "url": JOB_URL})

    result = await verify_open(db_session, _fetcher({LEAD_URL: httpx.Response(200, text=page)}))

    assert result.read == 0


# -- closed rows ---------------------------------------------------------------


async def test_a_closed_posting_does_not_hide_or_clear_a_live_lead(
    client, worker_session, feed
) -> None:
    worker_session.add(
        Posting(url=LEAD_URL, title="Lead Engineer", external_id="701", closed_at=NOW)
    )
    await worker_session.commit()

    assert [r["title"] for r in await _rows(client, leads="true")] == ["Lead Engineer"]
    refused = await client.post("/applications", json={**feed["candidate"], "url": LEAD_URL})
    assert refused.status_code == 409, refused.text


async def test_a_closed_ordinary_job_alone_is_not_called_a_lead(db_session) -> None:
    db_session.add(Posting(url=JOB_URL, external_id="702", closed_at=NOW))
    await db_session.flush()

    assert not await leads.is_unchecked_job(db_session, JOB_URL)


@pytest.mark.parametrize(
    ("external_id", "closed", "new"),
    [("9", False, 0), ("9", True, 0), ("remotive:9", False, 0), ("remotive:9", True, 1)],
)
async def test_only_a_row_its_board_can_reopen_blocks_a_card_once_closed(
    db_session, external_id, closed, new
) -> None:
    card = _card("fresh")
    db_session.add(
        Posting(url=card["url"], external_id=external_id, closed_at=NOW if closed else None)
    )
    await db_session.flush()
    server = MapServer({"Software* Engineer*": [_answer([card])]})
    source = CareerOpsMapSource(titles=("Software Engineer",))

    report = await ingest(db_session, server.fetcher(), sources=(source,), resolve_ats=False)

    assert report.new_postings == new


# -- one lead per job, and the decision kept -----------------------------------


@pytest.fixture
async def profiles(db_session) -> list[uuid.UUID]:
    user = User(email="test@example.com")
    db_session.add(user)
    await db_session.flush()
    candidate = Candidate(user_id=user.id, name="Test Person", email="test@example.com")
    db_session.add(candidate)
    await db_session.flush()
    rows = [Profile(candidate_id=candidate.id, label=name) for name in ("one", "two")]
    db_session.add_all(rows)
    await db_session.flush()
    return [row.id for row in rows]


async def _company_lead(session, card: str, days: int, url: str = LEAD_URL) -> Posting:
    company = Company(name=f"Example {card}")
    session.add(company)
    await session.flush()
    row = _posting(card, url=url, company_id=company.id, first_seen_at=NOW - timedelta(days=days))
    session.add(row)
    await session.flush()
    return row


def _decided(profile: uuid.UUID, posting: Posting, decision: str | None, days: int = 0) -> Match:
    return Match(
        profile_id=profile,
        posting_id=posting.id,
        score=0.5,
        decision=decision,
        decided_at=NOW - timedelta(days=days) if decision else None,
        skip_reason="location" if decision == "skipped" else None,
        decision_note=f"note {decision}" if decision else None,
    )


async def _open_with_decisions(session) -> tuple[list[str | None], dict]:
    opened = [p for p in await _stored(session) if p.closed_at is None]
    matches = await session.scalars(select(Match).where(Match.decision.is_not(None)))
    ids = {p.id: p.external_id for p in opened}
    return [p.external_id for p in opened], {
        m.profile_id: (ids.get(m.posting_id), m.decision, m.skip_reason, m.decision_note)
        for m in matches
    }


@pytest.mark.parametrize("already_held", [False, True])
@pytest.mark.parametrize("second_url", [LEAD_URL, f"{LEAD_URL}?ref=1"])
async def test_a_board_leaves_no_second_lead_and_keeps_the_newest_decision(
    db_session, profiles, already_held, second_url
) -> None:
    board = Company(name="Example Corp")
    db_session.add(board)
    await db_session.flush()
    listing = _listing("701", LEAD_URL, description_raw=TEXT)
    if already_held:
        await _store(db_session, board, [listing])
    older = await _company_lead(db_session, "old", 9)
    newer = await _company_lead(db_session, "new", 3, second_url)
    one, two = profiles
    db_session.add_all(
        [
            _decided(one, older, "interested", days=5),
            _decided(one, newer, "skipped", days=1),
            _decided(two, newer, "interested", days=2),
        ]
    )
    await db_session.flush()

    for _ in range(2):  # and the next crawl changes nothing
        await db_session.refresh(board)
        await _store(db_session, board, [listing])
        assert await _open_with_decisions(db_session) == (
            ["701"],
            {
                one: ("701", "skipped", "location", "note skipped"),
                two: ("701", "interested", None, "note interested"),
            },
        )


@pytest.mark.parametrize(("lead_days", "kept"), [(1, "skipped"), (9, "interested")])
async def test_a_decision_on_the_boards_own_row_is_weighed_too(
    db_session, profiles, lead_days, kept
) -> None:
    board = Company(name="Example Corp")
    db_session.add(board)
    await db_session.flush()
    listing = _listing("701", LEAD_URL, description_raw=TEXT)
    await _store(db_session, board, [listing])
    held = (await db_session.scalars(select(Posting))).one()
    lead = await _company_lead(db_session, "a", 9)
    db_session.add_all(
        [
            _decided(profiles[0], held, "interested", days=5),
            _decided(profiles[0], lead, "skipped", days=lead_days),
            _decided(profiles[1], held, None),
            _decided(profiles[1], lead, "skipped", days=lead_days),
        ]
    )
    await db_session.flush()

    await _store(db_session, board, [listing])

    opened, decisions = await _open_with_decisions(db_session)
    assert opened == ["701"]
    assert [decisions[p][:2] for p in profiles] == [("701", kept), ("701", "skipped")]


async def test_a_map_job_already_read_is_left_as_it_is(db_session, profiles) -> None:
    board = Company(name="Example Corp")
    db_session.add(board)
    await db_session.flush()
    listing = _listing("701", LEAD_URL, description_raw=TEXT)
    await _store(db_session, board, [listing])
    read = await _company_lead(db_session, "a", 9)
    read.description_raw = TEXT
    db_session.add(_decided(profiles[0], read, "interested"))
    await db_session.flush()

    await _store(db_session, board, [listing])

    opened, decisions = await _open_with_decisions(db_session)
    assert opened == ["701", "career-ops-map:a"]
    assert decisions[profiles[0]][0] == "career-ops-map:a"


# -- ways past the refusal -----------------------------------------------------


@pytest.mark.parametrize(
    ("lead_url", "asked", "is_refused"),
    [
        (LEAD_URL, f"{LEAD_URL}?ref=1", True),
        (LEAD_URL, f"{LEAD_URL}/?ref=1&utm_source=x", True),
        (LEAD_URL, "https://job-boards.greenhouse.io/examplecorp/jobs/701?ref=1", True),
        (f"{LEAD_URL}?ref=map", LEAD_URL, True),
        (f"{LEAD_URL}?ref=map", f"{LEAD_URL}?ref=1", True),
        (CARD_URL, f"{CARD_URL}?ref=1", True),
        (LEAD_URL, f"{JOB_URL}?ref=1", False),
        (LEAD_URL, f"{LEAD_URL}9", False),
        (f"{CARD_URL}?gh_jid=1", f"{CARD_URL}?gh_jid=2", False),
        (f"{CARD_URL}?gh_jid=1", f"{CARD_URL}?gh_jid=1&ref=1", True),
        (CARD_URL, "https://", False),
        (CARD_URL, "https://[bad", False),
    ],
)
async def test_the_same_job_by_another_link_is_refused(
    db_session, lead_url, asked, is_refused
) -> None:
    db_session.add(_posting(url=lead_url))
    await db_session.flush()

    assert await leads.is_unchecked_job(db_session, asked) is is_refused


async def test_an_open_checked_copy_by_another_link_allows_it(db_session) -> None:
    db_session.add_all([_posting(url=LEAD_URL), Posting(url=f"{LEAD_URL}?src=board")])
    await db_session.flush()

    assert not await leads.is_unchecked_job(db_session, f"{LEAD_URL}?ref=1")


async def test_the_api_refuses_a_lead_by_a_changed_link(client, feed) -> None:
    body = {**feed["candidate"], "url": f"{LEAD_URL}?ref=1"}
    assert (await client.post("/applications", json=body)).status_code == 409

    unknown = {**feed["candidate"], "url": "https://boards.greenhouse.io/examplecorp/jobs/999"}
    assert (await client.post("/applications", json=unknown)).status_code == 201


class _Opened(Exception):
    """The worker went on to the employer's site."""


@pytest.mark.parametrize("review", [None, {"otp": "123456"}, {"owner_approved": True}])
@pytest.mark.parametrize("url", [LEAD_URL, f"{LEAD_URL}?ref=1"])
async def test_the_worker_parks_a_lead_before_opening_the_page(
    worker_session, feed, monkeypatch, review, url
) -> None:
    from apps.worker import apply_job

    def opened(*_args):
        raise _Opened

    monkeypatch.setattr(apply_job, "browser_page", opened)
    candidate = await worker_session.get(Candidate, uuid.UUID(feed["candidate"]["candidate_id"]))
    profile = await worker_session.get(Profile, uuid.UUID(feed["candidate"]["profile_id"]))
    application = Application(
        candidate_id=candidate.id,
        profile_id=profile.id,
        url=url,
        status="running",
        review_json=review,
    )
    worker_session.add(application)
    await worker_session.flush()

    await apply_job._run_pipeline(worker_session, application, candidate, profile)
    assert application.status == "needs_review"

    lead = await worker_session.get(Posting, feed["lead"])
    lead.description_raw, application.status = TEXT, "running"
    await worker_session.flush()
    with pytest.raises(_Opened):
        await apply_job._run_pipeline(worker_session, application, candidate, profile)
    await worker_session.rollback()


async def test_the_worker_runs_a_pasted_link_nobody_stored(
    worker_session, feed, monkeypatch
) -> None:
    from apps.worker import apply_job

    def opened(*_args):
        raise _Opened

    monkeypatch.setattr(apply_job, "browser_page", opened)
    application = Application(
        candidate_id=uuid.UUID(feed["candidate"]["candidate_id"]),
        profile_id=uuid.UUID(feed["candidate"]["profile_id"]),
        url="https://boards.greenhouse.io/examplecorp/jobs/999",
        status="running",
    )
    worker_session.add(application)
    await worker_session.flush()

    with pytest.raises(_Opened):
        await apply_job._run_pipeline(worker_session, application, None, None)
    await worker_session.rollback()


@pytest.mark.parametrize(
    ("one", "other", "same"),
    [
        (
            "https://careers.example.com/jobs#/job/123",
            "https://careers.example.com/jobs#/job/456",
            False,
        ),
        ("https://careers.example.com/jobs#!/123", "https://careers.example.com/jobs#!/456", False),
        ("https://careers.example.com/jobs#/job/123", "https://careers.example.com/jobs", False),
        (
            "https://careers.example.com/jobs#/job/123",
            "https://careers.example.com/jobs#/job/123/",
            True,
        ),
        (
            "https://careers.example.com/jobs/123#apply",
            "https://careers.example.com/jobs/123",
            True,
        ),
    ],
)
def test_a_route_after_the_hash_names_the_job(one, other, same) -> None:
    assert leads.is_same_job(one, other) is same
    assert leads.is_same_job(other, one) is same
