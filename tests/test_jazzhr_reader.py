from pathlib import Path

import pytest

from packages.crawler import jazzhr
from packages.crawler.extract import extractor_for
from packages.crawler.find_boards import board_root

FIXTURES = Path(__file__).parent / "fixtures/jazzhr"


def test_recorded_jazzhr_boards():
    reader = jazzhr.JazzHRExtractor()
    jobs = reader.parse((FIXTURES / "sendoso.html").read_text(), "sendoso")
    assert len(jobs) == 7
    assert jobs[0].external_id == "VE5lYFQqF5"
    assert jobs[0].work_arrangement == "remote"
    assert jobs[0].employment_type is None
    assert reader.parse((FIXTURES / "angaza.html").read_text(), "angaza") == []


def test_jazzhr_recognizes_the_board_and_refuses_individual_apply_links():
    assert isinstance(extractor_for("jazzhr"), jazzhr.JazzHRExtractor)
    assert board_root("https://sendoso.applytojob.com/apply/") == ("jazzhr", "sendoso")
    assert not board_root("https://sendoso.applytojob.com/apply/VE5lYFQqF5/Role")


@pytest.mark.parametrize("body", ["<h1>Verify you are human</h1>", '<div class="job-board-list">'])
def test_jazzhr_refuses_an_unexpected_or_incomplete_board(body):
    with pytest.raises(ValueError):
        jazzhr.JazzHRExtractor().parse(body, "sendoso")


async def test_crawl_replays_and_preserves_postings_until_a_verified_empty_board(db_session):
    import httpx
    from sqlalchemy import select

    from packages.core.models import Posting
    from packages.crawler.crawl import crawl_company
    from packages.crawler.extract import CompanySeed
    from packages.crawler.fetch import PoliteFetcher
    from packages.crawler.ratelimit import HostRateLimiter
    from tests.test_workday import FakeClock

    listing = (FIXTURES / "sendoso.html").read_text()
    body = listing
    clock = FakeClock()

    def respond(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(
                200, text=(FIXTURES / "robots-sendoso.applytojob.com.txt").read_text()
            )
        if request.url.query:
            return httpx.Response(503)
        return httpx.Response(200, text=body)

    seed = CompanySeed(name="Sendoso", slug="sendoso", ats="jazzhr", poll_interval_s=0)
    async with PoliteFetcher(
        transport=httpx.MockTransport(respond),
        rate_limiter=HostRateLimiter(clock=clock, sleeper=clock.sleep),
        record_metrics=False,
    ) as fetcher:
        first = await crawl_company(db_session, seed, fetcher, force=True)
        assert first.new_postings > 0 and not first.error
        replay = await crawl_company(db_session, seed, fetcher, force=True)
        assert replay.new_postings == 0 and not replay.error

        body = listing + '<a rel="next" href="?page=2">Next</a>'
        partial = await crawl_company(db_session, seed, fetcher, force=True)
        assert partial.error
        open_rows = select(Posting).where(Posting.closed_at.is_(None))
        assert len((await db_session.scalars(open_rows)).all()) == first.new_postings

        body = (FIXTURES / "angaza.html").read_text()
        empty = await crawl_company(db_session, seed, fetcher, force=True)
        assert not empty.error
        assert not (await db_session.scalars(open_rows)).all()


async def test_inactive_board_collects_a_confirmed_empty_page():
    import httpx

    from packages.crawler.fetch import PoliteFetcher

    def respond(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(
                200, text=(FIXTURES / "robots-angaza.applytojob.com.txt").read_text()
            )
        return httpx.Response(200, text=(FIXTURES / "angaza.html").read_text())

    async with PoliteFetcher(
        transport=httpx.MockTransport(respond), record_metrics=False
    ) as fetcher:
        pages = await jazzhr.JazzHRExtractor().collect(fetcher, "angaza")
    assert pages.confirmed_empty and pages.postings == []
