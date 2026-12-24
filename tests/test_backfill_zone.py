"""Workday's job pages are asked for one company at a time.

Every Workday company is its own host behind one Cloudflare. The backfill
opened 48 of them in one second and was refused into stopping, six paced runs
of six in December 2026, so 31,104 open matches had no description. Four side
by side were refused too: they waited out each refusal together and asked
again in the same second.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace

from packages.crawler import backfill
from packages.crawler.backfill import ZONE_HOSTS, HostReport, longest_wait
from packages.crawler.details import DETAIL_REQUESTS_PER_CRAWL, BoardPages, hydrate
from packages.crawler.extract import ExtractedPosting

WORKDAY = [f"tenant{n}.wd5.myworkdayjobs.com" for n in range(12)]
OTHERS = [f"jobs{n}.example.com" for n in range(3)]


def _pages(n: int) -> list[SimpleNamespace]:
    return [SimpleNamespace(listing=SimpleNamespace(external_id=str(i))) for i in range(n)]


async def test_workday_waits_its_turn_and_holds_no_other_site_up(monkeypatch) -> None:
    reading: set[str] = set()
    most_workday = 0
    finished: list[str] = []

    async def pending(*_: object, **__: object) -> dict[str, list[SimpleNamespace]]:
        # The longest hosts start first, so every Workday host is asked for first.
        return {host: _pages(9) for host in WORKDAY} | {host: _pages(1) for host in OTHERS}

    async def fill(_fetcher, _session, host, items, **_: object) -> HostReport:
        nonlocal most_workday
        reading.add(host)
        most_workday = max(most_workday, len(reading.intersection(WORKDAY)))
        await asyncio.sleep(0.01)
        reading.discard(host)
        finished.append(host)
        return HostReport(host=host, pending=len(items), filled=len(items))

    @asynccontextmanager
    async def session() -> AsyncIterator[None]:
        yield None

    monkeypatch.setattr(backfill, "find_pending", pending)
    monkeypatch.setattr(backfill, "fill_host", fill)

    first_round = ZONE_HOSTS + len(OTHERS)
    report = await backfill.backfill(None, session, max_hosts=first_round)  # type: ignore[arg-type]

    assert most_workday == ZONE_HOSTS
    assert set(OTHERS) <= set(finished[:first_round])
    assert report.filled == 12 * 9 + 3


def test_the_estimate_counts_workday_as_one_site() -> None:
    assert longest_wait({}, 5) == 0
    assert longest_wait({"jobs.example.com": 100, "other.example.com": 90}, 5) == 500
    spread = {host: 100 for host in WORKDAY}
    assert longest_wait(spread, 5) == 5 * 1200 / ZONE_HOSTS
    assert longest_wait(spread | {"jobs.example.com": 5000}, 5) == 25_000


async def test_a_crawl_spends_its_job_pages_on_it_roles_in_the_area_first() -> None:
    def job(number: int, title: str, location: str) -> ExtractedPosting:
        return ExtractedPosting(
            external_id=f"{number:03d}",
            url=f"https://x.test/{number}",
            title=title,
            location=location,
        )

    asked: list[str] = []

    class Fetcher:
        async def fetch(self, url: str) -> SimpleNamespace:
            asked.append(url.rsplit("/", 1)[-1])
            return SimpleNamespace(ok=True, waited=0.0, text="", url=url, status=200)

    cashiers = [job(n, "Cashier", "San Jose, CA") for n in range(6)]
    abroad = job(7, "Software Engineer", "Berlin, Germany")
    wanted = [job(n, "Software Engineer", "San Jose, CA") for n in (8, 9)]

    await hydrate(
        Fetcher(),  # type: ignore[arg-type]
        BoardPages(postings=[*cashiers, abroad, *wanted]),
        {},
        None,
        detail_url=lambda item: item.url,
        read_detail=lambda _text, item: item,
        max_age_days=0,
    )

    assert asked == ["8", "9", "0", "1", "2"]
    assert len(asked) == DETAIL_REQUESTS_PER_CRAWL
