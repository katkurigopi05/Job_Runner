"""Paylocity boards: a recorded public board and job page, every request replayed offline."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from packages.core.models import Posting
from packages.crawler import paylocity
from packages.crawler.crawl import crawl_company
from packages.crawler.extract import CompanySeed, extractor_for
from packages.crawler.fetch import PoliteFetcher
from packages.crawler.find_boards import Resolved, board_root, resolve_site
from packages.crawler.job_systems import other_job_system
from packages.crawler.ratelimit import MIN_DELAY_SECONDS, HostRateLimiter
from packages.crawler.validate import _api_is_board
from tests.test_board_shape import _response
from tests.test_workday import FakeClock

FIXTURES = Path(__file__).parent / "fixtures" / "paylocity"
BOARD = (FIXTURES / "cpt-board.html").read_text()
DETAIL = (FIXTURES / "cpt-detail.html").read_text()
BOARD_ID = "0136e448-2ebc-4615-ba54-adf9d180d4fb"
BOARD_URL = f"https://recruiting.paylocity.com/Recruiting/Jobs/All/{BOARD_ID}"
FIRST = "4749225"
NOT_FOUND = "<html><head><title>Job Not Found</title></head><body></body></html>"


def _with_jobs(jobs: list[object]) -> str:
    """The recorded board with its Jobs list replaced."""
    data = paylocity.page_data(BOARD)
    return re.sub(
        r"window\.pageData = \{.*\};",
        lambda _: f"window.pageData = {json.dumps({**data, 'Jobs': jobs})};",
        BOARD,
        flags=re.S,
    )


def _job(**changes: object) -> dict:
    return {**paylocity.page_data(BOARD)["Jobs"][0], **changes}


def _board(*, robots: str = "", robots_status: int = 404, board: str = BOARD):
    """Serve the recorded board, the recorded page for the first job, 'not found' for the rest."""
    calls: list[tuple[str, float]] = []
    clock = FakeClock()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(robots_status, text=robots)
        calls.append((request.url.path, clock.now))
        if request.url.path == f"/Recruiting/Jobs/All/{BOARD_ID}":
            return httpx.Response(200, text=board)
        if request.url.path == f"/Recruiting/Jobs/Details/{FIRST}":
            return httpx.Response(200, text=DETAIL)
        return httpx.Response(200, text=NOT_FOUND)

    fetcher = PoliteFetcher(
        transport=httpx.MockTransport(handler),
        rate_limiter=HostRateLimiter(clock=clock, sleeper=clock.sleep),
    )
    return fetcher, calls


def test_the_recorded_board_reads_each_job_with_its_place_and_date():
    postings, unreadable = paylocity.parse_list(BOARD, BOARD_ID)

    assert unreadable == 0 and len(postings) == 3
    first, remote, norfolk = postings
    assert first.external_id == FIRST
    assert first.url == f"https://recruiting.paylocity.com/Recruiting/Jobs/Details/{FIRST}"
    assert first.title == "DevOps Engineer, AI Systems"
    assert first.location == "Orlando, FL, USA"
    assert first.published_at == datetime(
        2026, 12, 21, 15, 28, 12, tzinfo=timezone(timedelta(hours=-6))
    )
    assert first.description_raw is None and first.ats_type == "paylocity"
    assert remote.location == "Remote (Tupelo, MS, USA)"
    # The structured city reads "Norkfolk"; the board displays "Norfolk, VA".
    assert norfolk.location == "Norfolk, VA, USA"


def test_an_internal_posting_is_left_out_and_a_broken_one_is_counted():
    board = _with_jobs(
        [
            _job(),
            _job(JobId=2, IsInternal=True),
            _job(JobId=0),
            _job(JobId="3"),
            _job(JobId=4, JobTitle="  "),
            "not a job",
        ]
    )

    postings, unreadable = paylocity.parse_list(board, BOARD_ID)

    assert [p.external_id for p in postings] == [FIRST]
    assert unreadable == 4


def test_a_place_the_board_hides_is_not_written():
    board = _with_jobs([_job(ShouldDisplayLocation=False)])

    assert paylocity.parse_list(board, BOARD_ID)[0][0].location is None


def test_a_place_without_its_display_name_is_built_from_its_parts():
    board = _with_jobs([_job(LocationName=None)])

    assert paylocity.parse_list(board, BOARD_ID)[0][0].location == "Orlando, FL, USA"


def test_the_job_page_gives_the_text_and_changes_the_hash():
    listing = paylocity.parse_list(BOARD, BOARD_ID)[0][0]

    result = paylocity.read_detail(DETAIL, listing)

    assert result.description_raw and len(result.description_raw) > 500
    assert "<p" not in result.description_raw
    assert result.published_at == listing.published_at  # the list's exact time wins
    assert result.content_hash != listing.content_hash


def test_a_job_page_without_a_job_posting_is_read_from_its_own_text():
    """The shape of a public job page on 2026-12-22: no JobPosting block at all."""
    listing = paylocity.parse_list(BOARD, BOARD_ID)[0][0]
    page = """<div class="job-preview-header">Engineer</div><div class="job-preview-details">
      <div class="mobile-apply-btn"><a href="/Apply/1">Apply</a></div>
      <div class="job-listing-header">Description</div>
      <div><p><strong>Position Summary</strong></p><p>Build <b>AI</b> apps.</p>
      <ul><li>Python</li></ul></div>
      <div class="job-listing-header">Requirements</div>
      <div><p>U.S. citizen or green card holder</p></div>
      <div class="preview-bottom-apply-btn"><a href="/Apply/1">Apply</a></div></div>
      <div>Privacy</div>"""

    result = paylocity.read_detail(page, listing)

    assert (result.description_raw or "").splitlines() == [
        "Description",
        "Position Summary",
        "Build AI apps.",
        "Python",
        "Requirements",
        "U.S. citizen or green card holder",
    ]
    assert result.content_hash != listing.content_hash


def test_a_page_without_a_job_posting_is_refused():
    listing = paylocity.parse_list(BOARD, BOARD_ID)[0][0]
    with pytest.raises(paylocity.PaylocityBoardError):
        paylocity.read_detail(NOT_FOUND, listing)


@pytest.mark.parametrize(
    "body",
    [
        NOT_FOUND,
        "<script>window.pageData = {not json};</script>",
        '<script>window.pageData = {"Jobs": null};</script>',
        "<script>window.pageData = [1];</script>",
    ],
)
def test_a_page_that_is_not_a_board_is_refused(body):
    with pytest.raises(paylocity.PaylocityBoardError):
        paylocity.parse_list(body, BOARD_ID)
    assert not paylocity.is_board_page(body)


@pytest.mark.parametrize(
    "url,slug",
    [
        (BOARD_URL, BOARD_ID),
        (
            BOARD_URL.upper().replace(
                "HTTPS://RECRUITING.PAYLOCITY.COM", "https://recruiting.paylocity.com"
            ),
            BOARD_ID,
        ),
        (f"{BOARD_URL}?department=IT", BOARD_ID),
        (f"http://recruiting.paylocity.com/recruiting/jobs/all/{BOARD_ID}/", BOARD_ID),
        (f"https://recruiting.paylocity.com/Recruiting/Jobs/Details/{FIRST}", None),
        (f"https://recruiting.paylocity.com.evil.net/Recruiting/Jobs/All/{BOARD_ID}", None),
        (f"https://www.paylocity.com/Recruiting/Jobs/All/{BOARD_ID}", None),
        ("https://recruiting.paylocity.com/Recruiting/Jobs/All/not-a-guid", None),
        (f"ftp://recruiting.paylocity.com/Recruiting/Jobs/All/{BOARD_ID}", None),
    ],
)
def test_a_board_is_named_by_its_board_link_only(url, slug):
    assert paylocity.slug_for(url) == slug
    assert board_root(url) == (("paylocity", slug) if slug else None)


@pytest.mark.parametrize("slug", ["evil.com/x", BOARD_ID + "0", "0136e448", "", "../x"])
def test_a_slug_that_is_not_a_board_id_is_refused(slug):
    with pytest.raises(ValueError):
        paylocity.PaylocityExtractor().board_url(slug)


def test_a_job_page_off_paylocity_is_never_fetched():
    listing = paylocity.parse_list(BOARD, BOARD_ID)[0][0]
    moved = listing.model_copy(update={"url": "https://evil.example/Recruiting/Jobs/Details/1"})
    with pytest.raises(paylocity.PaylocityBoardError):
        paylocity.detail_url_for(BOARD_ID, moved)


def test_a_board_link_is_a_board_a_job_link_is_still_paylocity():
    job = f"https://recruiting.paylocity.com/Recruiting/Jobs/Details/{FIRST}"

    assert other_job_system(f'<a href="{BOARD_URL}">Jobs</a>') is None
    assert other_job_system(f'<a href="{job}">Apply</a>') == ("Paylocity", job)


def test_the_board_is_a_board_shape_even_when_empty():
    assert _api_is_board(_response(BOARD), "paylocity")
    assert _api_is_board(_response(_with_jobs([])), "paylocity")
    assert not _api_is_board(_response(NOT_FOUND), "paylocity")


async def test_discovery_verifies_a_paylocity_board_with_one_request():
    fetcher, calls = _board()

    result, _ = await resolve_site("Command Post Technologies", fetcher, url=BOARD_URL, guess=False)

    assert isinstance(result, Resolved)
    assert (result.ats, result.slug, result.open_jobs) == ("paylocity", BOARD_ID, 3)
    assert [path for path, _ in calls] == [f"/Recruiting/Jobs/All/{BOARD_ID}"]


async def test_a_board_id_that_is_no_ones_board_is_never_verified():
    fetcher, _ = _board(board=NOT_FOUND)

    result, _ = await resolve_site("Nobody", fetcher, url=BOARD_URL, guess=False)

    assert not isinstance(result, Resolved)


async def test_a_crawl_stores_the_board_and_reads_job_pages_within_budget(db_session):
    seed = CompanySeed(
        name="Command Post Technologies", slug=BOARD_ID, ats="paylocity", poll_interval_s=0
    )
    fetcher, calls = _board()

    result = await crawl_company(db_session, seed, fetcher, force=True)

    assert result.new_postings == 3 and not result.error
    # One board page, then a page for each of the three: within the five-page budget.
    assert calls[0][0] == f"/Recruiting/Jobs/All/{BOARD_ID}" and len(calls) == 4
    assert all(b[1] - a[1] >= MIN_DELAY_SECONDS for a, b in zip(calls, calls[1:], strict=False))
    rows = {row.external_id: row for row in (await db_session.scalars(select(Posting))).all()}
    assert rows[FIRST].description_raw and len(rows[FIRST].description_raw) > 500
    # A job page that failed leaves its posting stored, waiting for its text.
    assert sum(row.description_raw is None for row in rows.values()) == 2


async def test_robots_refusing_job_pages_skips_the_board(db_session):
    seed = CompanySeed(
        name="Command Post Technologies", slug=BOARD_ID, ats="paylocity", poll_interval_s=0
    )
    fetcher, _ = _board(
        robots="User-agent: *\nDisallow: /Recruiting/Jobs/Details/", robots_status=200
    )

    result = await crawl_company(db_session, seed, fetcher, force=True)

    assert result.blocked
    assert (await db_session.scalars(select(Posting))).all() == []


def test_the_reader_is_found_by_name():
    assert isinstance(extractor_for("paylocity"), paylocity.PaylocityExtractor)


# --------------------------------------------------------------------------
# An owner-supplied lead (`careers_correction_job`)
# --------------------------------------------------------------------------


def test_a_real_or_empty_board_is_a_credible_listing():
    from apps.worker.careers_correction_job import _board_json, _credible_listing

    for body in (BOARD, _with_jobs([])):
        payload = _board_json("paylocity", _response(body))
        assert _credible_listing("paylocity", payload)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {"Jobs": None},
        {"Jobs": ["job"]},
        {"Jobs": [{"JobTitle": "No id"}]},
        {"Jobs": [{"JobId": "4749225"}]},
        {"Jobs": [{"JobId": 0}]},
    ],
)
def test_a_malformed_listing_is_not_credible(payload):
    from apps.worker.careers_correction_job import _credible_listing

    assert not _credible_listing("paylocity", payload)


def test_a_redirect_to_not_found_establishes_no_board():
    from apps.worker.careers_correction_job import _board_json

    moved = replace(
        _response(BOARD), final_url="https://recruiting.paylocity.com/Recruiting/Jobs/JobNotFound"
    )
    assert _board_json("paylocity", moved) is None
    assert _board_json("paylocity", _response(NOT_FOUND)) is None
