"""A site's robots.txt is read once an hour, not once a task.

Each task builds its own fetcher, and each fetcher read the file again: one
extra request a company check, which the per-host spacing never counted.
"""

from __future__ import annotations

import httpx
import pytest

from packages.crawler import robots
from packages.crawler.fetch import build_fetcher

URL = "https://boards.example/v1/acme"


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], dict[str, int]]:
    """A fake site behind the real, transport-less fetcher. `asked` is every path."""
    asked: list[str] = []
    status = {"robots": 200}

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(status["robots"], text="User-agent: *\nDisallow: /private")
        return httpx.Response(200, text="{}")

    real = httpx.AsyncClient

    def offline(**kwargs: object) -> httpx.AsyncClient:
        return real(**{**kwargs, "transport": httpx.MockTransport(answer)})  # type: ignore[arg-type]

    monkeypatch.setattr(httpx, "AsyncClient", offline)
    robots.forget_shared()
    yield asked, status
    robots.forget_shared()


async def _check(url: str = URL) -> bool:
    async with build_fetcher(shared=False) as fetcher:
        assert fetcher.robots is not None
        return (await fetcher.robots.check(url)).allowed


async def test_a_second_task_reuses_the_rules_and_still_obeys_them(site) -> None:
    asked, _ = site

    assert await _check()
    assert await _check()
    assert not await _check("https://boards.example/private/acme")

    assert asked == ["/robots.txt"]


async def test_rules_that_could_not_be_read_are_asked_for_again(site) -> None:
    """A Mac that was offline must not refuse every site for an hour."""
    asked, status = site
    status["robots"] = 503

    assert not await _check()
    status["robots"] = 200
    assert await _check()

    assert asked == ["/robots.txt", "/robots.txt"]


async def test_rules_are_read_again_after_an_hour(site, monkeypatch: pytest.MonkeyPatch) -> None:
    asked, _ = site
    clock = [1000.0]
    monkeypatch.setattr(robots.time, "monotonic", lambda: clock[0])

    assert await _check()
    clock[0] += robots.CACHE_TTL_SECONDS + 1
    assert await _check()

    assert asked == ["/robots.txt", "/robots.txt"]


async def test_the_shared_rules_are_bounded(site, monkeypatch: pytest.MonkeyPatch) -> None:
    asked, _ = site
    monkeypatch.setattr(robots, "MAX_SHARED_SITES", 2)

    for name in ("a", "b", "c", "c", "a"):
        await _check(f"https://{name}.example/x")

    assert len(asked) == 4, "a was dropped for c, and read again"
