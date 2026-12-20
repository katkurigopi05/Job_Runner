from pathlib import Path

import httpx
import pytest

from packages.crawler import jobvite
from packages.crawler.fetch import PoliteFetcher
from packages.crawler.find_boards import board_root, fetch_board
from packages.crawler.ratelimit import HostRateLimiter
from tests.test_workday import FakeClock

FIXTURES = Path(__file__).parent / "fixtures/jobvite"


def test_recorded_jobvite_board():
    reader = jobvite.JobviteExtractor()
    jobs = reader.parse((FIXTURES / "egnyte.html").read_text(), "egnyte")
    assert len(jobs) == 24
    assert (jobs[0].external_id, jobs[0].location) == ("orIXAfwq", "Mountain View, California")
    assert board_root("https://jobs.jobvite.com/egnyte/jobs") == ("jobvite", "egnyte")
    assert not board_root("https://jobs.jobvite.com/egnyte/job/orIXAfwq")


@pytest.mark.parametrize("retired", [False, True])
async def test_jobvite_robots_404_and_retired_board(retired):
    requests = []
    clock = FakeClock()

    def respond(request):
        requests.append((request.url.host, request.url.path))
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if retired:
            return httpx.Response(302, headers={"Location": "http://search.jobvite.com?invalid=1"})
        return httpx.Response(200, text=(FIXTURES / "egnyte.html").read_text())

    async with PoliteFetcher(
        transport=httpx.MockTransport(respond),
        rate_limiter=HostRateLimiter(clock=clock, sleeper=clock.sleep),
        record_metrics=False,
    ) as fetcher:
        jobs, _, blocked = await fetch_board(fetcher, "jobvite", "egnyte")
    assert not blocked
    assert requests == [("jobs.jobvite.com", "/robots.txt"), ("jobs.jobvite.com", "/egnyte/jobs")]
    if retired:
        assert jobs is None
    else:
        assert jobs is not None and len(jobs) == 24
