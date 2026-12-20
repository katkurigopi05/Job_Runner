from pathlib import Path

import httpx
import pytest

from packages.crawler import teamtailor
from packages.crawler.fetch import Blocked, PoliteFetcher
from packages.crawler.find_boards import board_root
from packages.crawler.ratelimit import HostRateLimiter
from tests.test_workday import FakeClock

FIXTURES = Path(__file__).parent / "fixtures/teamtailor"
HOST = "jobs.getaccept.com"


def test_recorded_teamtailor_boards():
    reader = teamtailor.TeamtailorExtractor()
    jobs = reader.parse((FIXTURES / "getaccept.html").read_text(), HOST)
    assert [job.external_id for job in jobs] == ["8892686", "1768402"]
    assert (jobs[0].title, jobs[0].location, jobs[0].work_arrangement) == (
        "Account Manager",
        "Malmö",
        "hybrid",
    )
    assert reader.parse((FIXTURES / "zignal-labs.html").read_text(), HOST) == []
    assert board_root("https://zignallabs.na.teamtailor.com/jobs") == (
        "teamtailor",
        "zignallabs.na.teamtailor.com",
    )
    assert not board_root("https://zignallabs.na.teamtailor.com/jobs/123-role")


async def test_teamtailor_pagination_and_same_host_redirect_obey_robots():
    requests = []
    clock = FakeClock()

    def respond(request):
        requests.append((request.url.path, request.url.query, clock.now))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /jobs/\nCrawl-delay: 7")
        if request.url.query:
            return httpx.Response(302, headers={"Location": "/jobs/"})
        body = (FIXTURES / "getaccept.html").read_text()
        return httpx.Response(200, text=body + '<a rel="next" href="?page=2">Next</a>')

    async with PoliteFetcher(
        transport=httpx.MockTransport(respond),
        rate_limiter=HostRateLimiter(clock=clock, sleeper=clock.sleep),
        record_metrics=False,
    ) as fetcher:
        with pytest.raises(Blocked):
            await teamtailor.TeamtailorExtractor().collect(fetcher, HOST)
    assert [(path, query) for path, query, _ in requests] == [
        ("/robots.txt", b""),
        ("/jobs", b""),
        ("/jobs", b"page=2"),
    ]
    assert requests[2][2] - requests[1][2] >= 7


async def test_teamtailor_resolves_a_verified_custom_board_and_reads_both_pages():
    from packages.crawler.find_boards import Resolved, resolve_site

    path = FIXTURES / "getaccept.html"
    board = path.read_text()
    marker = '<script src="https://assets-aws.teamtailor-cdn.com/assets/careersite-3c6a5fdc.js"></script>'
    clock = FakeClock()

    def respond(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(
                200, text=(FIXTURES / "robots-jobs.getaccept.com.txt").read_text()
            )
        if request.url.query:
            return httpx.Response(200, text=board.replace("8892686", "8892687"))
        return httpx.Response(200, text=marker + board + '<a rel="next" href="?page=2">Next</a>')

    async with PoliteFetcher(
        transport=httpx.MockTransport(respond),
        rate_limiter=HostRateLimiter(clock=clock, sleeper=clock.sleep),
        record_metrics=False,
    ) as fetcher:
        result, _ = await resolve_site(
            "GetAccept", fetcher, url=f"https://{HOST}/jobs", guess=False
        )
    assert isinstance(result, Resolved)
    assert (result.ats, result.slug, result.open_jobs) == ("teamtailor", HOST, 3)
