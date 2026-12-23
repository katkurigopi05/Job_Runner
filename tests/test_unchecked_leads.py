"""A career-ops Map card is a lead until the employer's own page or board is read."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from packages.core.config import get_settings
from packages.core.models import Application, Company, Match, Posting
from packages.crawler import leads
from packages.crawler.crawl import ASYNCPG_PARAMETER_LIMIT, _close_missing, _store
from packages.crawler.discover import ingest, verify_open
from packages.crawler.extract import ExtractedPosting, posting_hash
from packages.crawler.fetch import PoliteFetcher
from packages.crawler.ratelimit import HostRateLimiter
from tests.test_career_ops_map import (
    CareerOpsMapSource,
    FakeClock,
    MapServer,
    _answer,
    _card,
)

LEAD_URL = "https://boards.greenhouse.io/examplecorp/jobs/701"
JOB_URL = "https://boards.greenhouse.io/examplecorp/jobs/702"
TEXT = "Build fictional billing services in Python with a small team."
PLACE = "San Jose, CA"


def _posting(card: str = "a", **values) -> Posting:
    fields = {
        "external_id": f"career-ops-map:{card}",
        "ats_type": "unknown",
        "url": f"https://jobs.example.com/{card}",
        "title": "Software Engineer",
        "location": PLACE,
        "content_hash": f"hash-{card}",
    }
    return Posting(**{**fields, **values})


def _listing(external_id: str, url: str, **values) -> ExtractedPosting:
    fields = {"title": "Software Engineer", "location": PLACE, "ats_type": "greenhouse"}
    item = ExtractedPosting(external_id=external_id, url=url, **{**fields, **values})
    item.content_hash = posting_hash(item)
    return item


def _page(title: str, text: str = TEXT) -> str:
    job = {"@type": "JobPosting", "title": title, "description": f"<p>{text}</p>"}
    return f'<html><script type="application/ld+json">{json.dumps(job)}</script></html>'


def _fetcher(pages: dict[str, httpx.Response], asked: list[str] | None = None) -> PoliteFetcher:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(404)
        if asked is not None:
            asked.append(url)
        return pages.get(url, httpx.Response(200, text="<html>A job</html>"))

    clock = FakeClock()
    return PoliteFetcher(
        transport=httpx.MockTransport(handler),
        rate_limiter=HostRateLimiter(clock=clock, sleeper=clock.sleep),
    )


# -- 1 and 2: what a lead is, and where the feed shows it ---------------------


@pytest.fixture
async def feed(client, worker_session, complete_candidate) -> dict:
    """One ordinary job, one lead, one Map posting whose employer page was read."""
    lead = _posting("lead", url=LEAD_URL, title="Lead Engineer")
    postings = [
        Posting(url=JOB_URL, title="Ordinary Engineer", location=PLACE, external_id="702"),
        lead,
        _posting("read", title="Checked Engineer", description_raw=TEXT),
    ]
    worker_session.add_all(postings)
    await worker_session.flush()
    for posting, score in zip(postings, (0.4, 0.9, 0.3), strict=True):
        worker_session.add(
            Match(
                profile_id=uuid.UUID(complete_candidate["profile_id"]),
                posting_id=posting.id,
                score=score,
                reasons_json={},
            )
        )
    await worker_session.commit()
    return {"lead": lead.id, "candidate": complete_candidate}


async def _rows(client, **params) -> list[dict]:
    response = await client.get("/matches", params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def test_the_feed_leaves_leads_out_and_counts_them(client, feed) -> None:
    rows = await _rows(client)

    assert [(r["title"], r["is_lead"]) for r in rows] == [
        ("Ordinary Engineer", False),
        ("Checked Engineer", False),
    ]
    assert (await client.get("/matches/summary")).json() == {
        "total": 2,
        "undecided": 2,
        "interested": 0,
        "leads": 1,
    }


async def test_one_filter_shows_only_leads(client, feed) -> None:
    rows = await _rows(client, leads="true")

    assert [(r["title"], r["is_lead"]) for r in rows] == [("Lead Engineer", True)]


@pytest.mark.parametrize("text", ["", " \n\t "])
async def test_blank_text_is_no_description(client, worker_session, feed, text) -> None:
    lead = await worker_session.get(Posting, feed["lead"])
    lead.description_raw = text
    await worker_session.commit()

    assert [r["is_lead"] for r in await _rows(client, leads="true")] == [True]


async def test_a_card_whose_job_another_source_holds_is_not_a_lead(
    client, worker_session, feed
) -> None:
    worker_session.add(Posting(url=LEAD_URL, title="Lead Engineer", external_id="701"))
    await worker_session.commit()

    assert await _rows(client, leads="true") == []
    assert (await client.get("/matches/summary")).json()["leads"] == 0


async def test_the_lead_count_is_what_the_filter_shows(client, worker_session, feed) -> None:
    lead = await worker_session.get(Posting, feed["lead"])
    lead.location, lead.country_code = "Toronto, Canada", "CA"
    await worker_session.commit()

    assert await _rows(client, leads="true") == []
    assert (await client.get("/matches/summary")).json()["leads"] == 0


# -- 3: refused in the API ----------------------------------------------------


async def test_a_lead_cannot_be_applied_to_until_checked(client, worker_session, feed) -> None:
    body = {**feed["candidate"], "url": LEAD_URL}
    refused = await client.post("/applications", json=body)

    assert refused.status_code == 409, refused.text
    assert "not been checked with the employer" in refused.text
    assert (await worker_session.scalars(select(Application))).all() == []

    lead = await worker_session.get(Posting, feed["lead"])
    lead.description_raw = TEXT
    await worker_session.commit()
    assert (await client.post("/applications", json=body)).status_code == 201


async def test_an_application_already_open_on_a_lead_is_not_sent_or_tailored(
    client, worker_session, feed
) -> None:
    application = Application(
        candidate_id=uuid.UUID(feed["candidate"]["candidate_id"]),
        profile_id=uuid.UUID(feed["candidate"]["profile_id"]),
        url=LEAD_URL,
        posting_id=feed["lead"],
        status="needs_review",
    )
    worker_session.add(application)
    await worker_session.commit()
    path = f"/applications/{application.id}"

    for route, body in (
        ("review", {"approve": True}),
        ("tailoring/compare", {}),
        ("tailoring/select", {"resume_id": str(uuid.uuid4())}),
    ):
        refused = await client.post(f"{path}/{route}", json=body)
        assert refused.status_code == 409, refused.text
        assert "not been checked with the employer" in refused.text
    assert (await client.get(path)).json()["status"] == "needs_review"

    rejected = await client.post(f"{path}/review", json={"approve": False})
    assert rejected.status_code == 200, "the owner can still turn it down"


# -- 4: the employer's listing takes the lead over ----------------------------


@pytest.mark.parametrize("same_company", [True, False])
@pytest.mark.parametrize(
    "url", [LEAD_URL, "https://example.wd5.myworkdayjobs.com/en-US/Careers/job/San-Jose/SE_R701"]
)
async def test_the_board_takes_over_its_lead(db_session, same_company, url) -> None:
    board = Company(name="Example Corp")
    other = Company(name="Example Corp, Inc.")
    db_session.add_all([board, other])
    await db_session.flush()
    lead = _posting(
        url=url,
        company_id=(board if same_company else other).id,
        last_seen_at=datetime.now(UTC) - timedelta(days=1),
    )
    db_session.add(lead)
    await db_session.flush()
    lead_id, board_id, now = lead.id, board.id, datetime.now(UTC)
    db_session.expunge(lead)

    listing = _listing("701", url, description_raw=TEXT)
    await _store(db_session, board, [listing], now=now)
    await _close_missing(db_session, board, [listing], seen_at=now)
    await _store(db_session, board, [listing])

    db_session.expire_all()
    stored = (await db_session.scalars(select(Posting))).all()
    assert [
        (p.id, p.company_id, p.external_id, p.ats_type, p.description_raw, p.closed_at)
        for p in stored
    ] == [(lead_id, board_id, "701", "greenhouse", TEXT, None)]


async def test_a_card_for_a_job_already_held_is_not_stored(db_session) -> None:
    company = Company(name="Example Corp")
    db_session.add(company)
    await db_session.flush()
    card = _card("held")
    await _store(db_session, company, [_listing("held", card["url"], description_raw=TEXT)])
    server = MapServer({"Software* Engineer*": [_answer([card])]})

    report = await ingest(
        db_session,
        server.fetcher(),
        sources=(CareerOpsMapSource(titles=("Software Engineer",)),),
        resolve_ats=False,
    )

    assert report.new_postings == 0
    assert len((await db_session.scalars(select(Posting))).all()) == 1


# -- 4 and 5: the existing re-check reads leads, the best first ---------------


@pytest.fixture
def titles(monkeypatch) -> None:
    monkeypatch.setenv("CAREER_OPS_MAP_TITLES", "Machine Learning Engineer, Data Engineer")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


async def _waiting(db_session, *cards: tuple[str, str], **values) -> None:
    company = Company(name="Example Corp")
    db_session.add(company)
    await db_session.flush()
    for age, (card, title) in enumerate(cards):
        seen = datetime.now(UTC) - timedelta(days=30 - age)
        db_session.add(
            _posting(
                card,
                title=title,
                company_id=company.id,
                first_seen_at=seen,
                last_seen_at=seen,
                **values,
            )
        )
    await db_session.flush()


async def test_the_recheck_reads_the_employers_text(db_session, titles) -> None:
    await _waiting(db_session, ("a", "Data Engineer"))
    asked: list[str] = []
    pages = {"https://jobs.example.com/a": httpx.Response(200, text=_page("Data Engineer"))}

    result = await verify_open(db_session, _fetcher(pages, asked))

    assert (result.checked, result.closed, result.read) == (1, 0, 1)
    assert asked == ["https://jobs.example.com/a"], "one request, as before"
    db_session.expire_all()
    posting = (await db_session.scalars(select(Posting))).one()
    assert posting.description_raw == TEXT
    assert posting.location == PLACE


@pytest.mark.parametrize(
    "page",
    [
        _page("Store Manager"),
        "<html>Apply now</html>",
        pytest.param(_page("Data Engineer", "a\x00b"), id="text the database refuses"),
    ],
)
async def test_a_page_that_does_not_state_this_job_leaves_a_lead(db_session, titles, page) -> None:
    await _waiting(db_session, ("a", "Data Engineer"))
    pages = {"https://jobs.example.com/a": httpx.Response(200, text=page)}

    result = await verify_open(db_session, _fetcher(pages))

    assert (result.checked, result.closed, result.read) == (1, 0, 0)
    db_session.expire_all()
    assert (await db_session.scalars(select(Posting))).one().description_raw is None


async def test_the_best_leads_are_checked_first_within_the_limit(db_session, titles) -> None:
    await _waiting(
        db_session,
        ("far", "Office Coordinator"),
        ("near", "Senior Data Engineer"),
        ("best", "Data Engineer"),
    )
    asked: list[str] = []

    await verify_open(db_session, _fetcher({}, asked), limit=2)
    assert asked == ["https://jobs.example.com/best", "https://jobs.example.com/near"]

    # Seen open a moment ago, so the next run goes on to the one still waiting.
    asked.clear()
    await verify_open(db_session, _fetcher({}, asked), limit=2)
    assert asked == ["https://jobs.example.com/far"]


async def test_a_new_lead_is_checked_in_the_run_that_found_it(db_session, titles) -> None:
    card = _card("fresh")
    server = MapServer({"Software* Engineer*": [_answer([card])]})
    source = CareerOpsMapSource(titles=("Software Engineer",))
    await ingest(db_session, server.fetcher(), sources=(source,), resolve_ats=False)
    asked: list[str] = []

    assert (await verify_open(db_session, _fetcher({}, asked))).checked == 1
    assert asked == [card["url"]]


@pytest.mark.parametrize("status", [200, 403])
async def test_a_lead_just_asked_about_waits_whatever_the_answer(
    db_session, titles, status
) -> None:
    await _waiting(db_session, ("a", "Data Engineer"))
    pages = {"https://jobs.example.com/a": httpx.Response(status, text="<html>A job</html>")}
    asked: list[str] = []

    await verify_open(db_session, _fetcher(pages, asked))
    first = len(asked)
    result = await verify_open(db_session, _fetcher(pages, asked))

    assert first
    assert (result.checked, len(asked)) == (0, first)


async def test_a_board_past_the_databases_value_limit_takes_over_its_lead(db_session) -> None:
    board = Company(name="Example Corp")
    db_session.add(board)
    await db_session.flush()
    lead = _posting(url=LEAD_URL, company_id=board.id)
    db_session.add(lead)
    await db_session.flush()
    lead_id = lead.id
    host = "https://boards.greenhouse.io/examplecorp/jobs"
    listed = [
        ExtractedPosting(external_id=str(i), url=f"{host}/{i}", ats_type="greenhouse")
        for i in range(ASYNCPG_PARAMETER_LIMIT + 1)
    ]

    await leads.adopt(db_session, board, listed)

    db_session.expire_all()
    assert (await db_session.get(Posting, lead_id)).external_id == "701"


async def test_leads_do_not_take_every_check_from_other_postings(db_session, titles) -> None:
    await _waiting(db_session, *((f"l{i}", "Data Engineer") for i in range(4)))
    old = datetime.now(UTC) - timedelta(days=20)
    db_session.add_all(
        _posting(
            external_id=f"remotive:{i}", url=f"https://jobs.example.com/r{i}", first_seen_at=old
        )
        for i in range(4)
    )
    await db_session.flush()
    asked: list[str] = []

    await verify_open(db_session, _fetcher({}, asked), limit=4)

    assert [url.rsplit("/", 1)[1][0] for url in asked] == ["l", "l", "r", "r"]


# -- 3: the worker's own gate -------------------------------------------------


async def test_auto_submit_parks_a_lead(worker_session, feed, monkeypatch) -> None:
    from apps.worker import apply_job
    from packages.ats.base import FillReport
    from packages.core.models import Profile

    monkeypatch.setenv("AUTO_SUBMIT", "true")
    get_settings.cache_clear()
    sent: list[str] = []

    async def submit(_session, application, *_args, **_kwargs) -> None:
        sent.append(application.url)

    monkeypatch.setattr(apply_job, "_submit", submit)
    profile = await worker_session.get(Profile, uuid.UUID(feed["candidate"]["profile_id"]))
    profile.auto_submit, profile.min_match_score = True, 0.5
    application = Application(
        candidate_id=uuid.UUID(feed["candidate"]["candidate_id"]),
        profile_id=profile.id,
        url=LEAD_URL,
        posting_id=feed["lead"],
        status="running",
    )
    worker_session.add(application)
    await worker_session.flush()

    await apply_job._decide(worker_session, application, profile, FillReport(), None, None)
    assert (application.status, sent) == ("needs_review", [])

    lead = await worker_session.get(Posting, feed["lead"])
    lead.description_raw, application.status = TEXT, "running"
    await worker_session.flush()
    await apply_job._decide(worker_session, application, profile, FillReport(), None, None)
    assert sent == [LEAD_URL]
    await worker_session.rollback()
    get_settings.cache_clear()
