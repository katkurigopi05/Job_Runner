"""A worker does not stand in one host's line while other work is waiting.

On 2026-12-22, 836 of 1,117 waiting company checks asked Ashby first. Nothing
looked at Ashby's line before that request, so every worker joined it (190 s
long at 100 workers) while 280 companies that needed only their own site waited
behind them. And each new board was read twice, by the check and by the crawl
it queued, so Ashby's 30 requests a minute went half as far as they could.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from itertools import pairwise

import httpx
import pytest_asyncio
from sqlalchemy import select

from packages.core.enums import QueueTaskStatus, SourceStatus
from packages.core.models import Company, Posting, QueueTask
from packages.core.queue import enqueue
from packages.crawler import handoff
from packages.crawler.board_directory import BoardDirectory, DirectoryEntry
from packages.crawler.dispatch import CRAWL_COMPANY_TASK_KIND, DISCOVER_COMPANY_TASK_KIND
from packages.crawler.fetch import FetchResult
from packages.crawler.ratelimit import MIN_SHARED_API_DELAY_SECONDS

ASHBY = "api.ashbyhq.com"
LINE_S = 60.0


def _ashby_board(slug: str) -> str:
    job = {
        "id": f"{slug}-1",
        "title": "Software Engineer",
        "location": "Remote",
        "jobUrl": f"https://jobs.ashbyhq.com/{slug}/{slug}-1",
        "descriptionPlain": "Python and Postgres",
        "isListed": True,
    }
    return json.dumps({"jobs": [job]})


@pytest_asyncio.fixture
async def worker(committing_sessionmaker, monkeypatch):
    """The real worker loop on the test database. `asked` is every page requested."""
    import packages.core.db as core_db
    from apps.worker import crawl_company_job, discover_company_job
    from packages.crawler.fetch import build_fetcher as real_build

    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:")
        asked.append(str(request.url))
        if request.url.host == ASHBY:
            return httpx.Response(200, text=_ashby_board(request.url.path.rsplit("/", 1)[-1]))
        return httpx.Response(200, text="<html><body>No openings.</body></html>")

    async def no_wait(_seconds: float) -> None:
        return None

    def offline(*args, **kwargs):
        fetcher = real_build(
            *args, **{**kwargs, "transport": httpx.MockTransport(answer), "shared": True}
        )
        fetcher.rate_limiter.sleeper = no_wait
        return fetcher

    monkeypatch.setattr(core_db, "get_sessionmaker", lambda: committing_sessionmaker)
    monkeypatch.setattr(crawl_company_job, "build_fetcher", offline)
    monkeypatch.setattr(discover_company_job, "build_fetcher", offline)
    return committing_sessionmaker, asked


async def _company(session, name: str, *, website: str | None, **values) -> Company:
    company = Company(
        name=name,
        supplied_website=website,
        source_status=values.pop("source_status", SourceStatus.HINT.value),
        **values,
    )
    session.add(company)
    await session.flush()
    return company


async def _queue(sessions, kind: str, *companies: Company, age_s: float = 60) -> None:
    async with sessions() as session:
        for index, company in enumerate(companies):
            await enqueue(
                session,
                kind,
                {"company_id": str(company.id), "force": True},
                run_after=datetime.now(UTC) - timedelta(seconds=age_s - index),
            )
        await session.commit()


async def _task_of(sessions, company: Company, kind: str) -> QueueTask | None:
    async with sessions() as session:
        return await session.scalar(
            select(QueueTask).where(
                QueueTask.kind == kind,
                QueueTask.payload_json["company_id"].astext == str(company.id),
            )
        )


async def _busy(sessions, host: str = ASHBY, seconds: float = LINE_S) -> None:
    from packages.crawler.host_budget import SharedHostRateLimiter

    await SharedHostRateLimiter(sessions=sessions).penalize(host, seconds)


def _lists_on_ashby(monkeypatch, *names: str) -> None:
    from apps.worker import discover_company_job

    entries = [DirectoryEntry(vendor="ashby", slug=n.lower(), company=n) for n in names]
    monkeypatch.setattr(discover_company_job, "load_directory", lambda: BoardDirectory(entries))


async def _run_once() -> bool:
    from apps.worker import run as worker_run

    return await worker_run.run_once(worker_id="solo")


async def test_a_company_check_leaves_a_busy_ashby_line_for_the_next_job(
    worker, monkeypatch
) -> None:
    sessions, asked = worker
    _lists_on_ashby(monkeypatch, "Acme")
    async with sessions() as session:
        acme = await _company(session, "Acme", website="https://acme.com")
        globex = await _company(session, "Globex", website="https://globex.com")
        await session.commit()
    await _queue(sessions, DISCOVER_COMPANY_TASK_KIND, acme, globex)
    await _busy(sessions)

    assert await _run_once()
    assert asked == [], "nothing is requested before the job is put back"
    waiting = await _task_of(sessions, acme, DISCOVER_COMPANY_TASK_KIND)
    assert waiting.status == QueueTaskStatus.PENDING.value
    assert waiting.attempts == 0

    assert await _run_once()
    assert asked, "the same worker went on to the company with a free site"
    hosts = {httpx.URL(url).host for url in asked}
    assert hosts <= {"globex.com", "www.globex.com"}, hosts


async def test_jobs_for_one_busy_host_each_get_their_own_turn(worker, monkeypatch) -> None:
    """All sent back to one moment, they would come due together and meet again."""
    sessions, _ = worker
    names = ["Acme", "Globex", "Initech", "Umbrella"]
    _lists_on_ashby(monkeypatch, *names)
    async with sessions() as session:
        companies = [
            await _company(session, name, website=f"https://{name.lower()}.com") for name in names
        ]
        await session.commit()
    await _queue(sessions, DISCOVER_COMPANY_TASK_KIND, *companies)
    await _busy(sessions)

    for _ in names:
        assert await _run_once()

    turns = [
        (await _task_of(sessions, company, DISCOVER_COMPANY_TASK_KIND)).run_after
        for company in companies
    ]
    gaps = [(later - earlier).total_seconds() for earlier, later in pairwise(turns)]
    assert all(gap >= MIN_SHARED_API_DELAY_SECONDS * 0.9 for gap in gaps), gaps
    assert all(gap <= MIN_SHARED_API_DELAY_SECONDS * 2 for gap in gaps), gaps


async def test_a_free_turn_in_the_line_is_taken_before_its_end(worker, monkeypatch) -> None:
    """Counted from its length, the line grew at the end and left holes.

    On 2026-12-22 nothing was due for 17 minutes with 2,800 checks waiting.
    """
    sessions, _ = worker
    _lists_on_ashby(monkeypatch, "Acme")
    start = datetime.now(UTC) + timedelta(seconds=LINE_S)
    seconds = [0, 2, 4, *range(600, 700, 2)]
    async with sessions() as session:
        for index, later in enumerate(seconds):
            await enqueue(
                session,
                DISCOVER_COMPANY_TASK_KIND,
                {"company_id": f"00000000-0000-0000-0000-{index:012d}", "waiting_for": ASHBY},
                run_after=start + timedelta(seconds=later),
            )
        acme = await _company(session, "Acme", website="https://acme.com")
        await session.commit()
    await _queue(sessions, DISCOVER_COMPANY_TASK_KIND, acme)
    await _busy(sessions)

    assert await _run_once()

    turn = (await _task_of(sessions, acme, DISCOVER_COMPANY_TASK_KIND)).run_after
    assert 5 <= (turn - start).total_seconds() <= 9


def _board_link(slug: str) -> str:
    return f"https://jobs.ashbyhq.com/{slug}"


async def test_a_link_that_names_a_board_reads_that_board_and_no_other(worker, monkeypatch) -> None:
    """Read as a website, the link named the job system's own board, asked for first.

    2,106 of the 2,107 Greenhouse boards confirmed on 2026-12-22 cost two requests.
    """
    sessions, asked = worker
    _lists_on_ashby(monkeypatch, "ashbyhq", "Acme")
    async with sessions() as session:
        acme = await _company(
            session, "Acme", website=None, supplied_career_url=_board_link("acme-robots")
        )
        await session.commit()
    await _queue(sessions, DISCOVER_COMPANY_TASK_KIND, acme)

    assert await _run_once()

    assert [httpx.URL(url).path.rsplit("/", 1)[-1] for url in asked] == ["acme-robots"]
    async with sessions() as session:
        stored = await session.get(Company, acme.id)
    assert (stored.source_status, stored.slug) == (SourceStatus.VERIFIED.value, "acme-robots")


async def test_a_link_that_names_a_board_waits_its_turn_without_a_worker(worker) -> None:
    """The line to join is the board's API, not the page the link opens."""
    sessions, asked = worker
    async with sessions() as session:
        acme = await _company(
            session, "Acme", website=None, supplied_career_url=_board_link("acme")
        )
        await session.commit()
    await _queue(sessions, DISCOVER_COMPANY_TASK_KIND, acme)
    await _busy(sessions)

    assert await _run_once()

    waiting = await _task_of(sessions, acme, DISCOVER_COMPANY_TASK_KIND)
    assert (asked, waiting.status) == ([], QueueTaskStatus.PENDING.value)
    assert waiting.payload_json["waiting_for"] == ASHBY


async def test_a_retry_hours_away_does_not_push_the_line_back(worker, monkeypatch) -> None:
    sessions, _ = worker
    _lists_on_ashby(monkeypatch, "Acme", "Globex")
    async with sessions() as session:
        acme = await _company(session, "Acme", website="https://acme.com")
        globex = await _company(session, "Globex", website="https://globex.com")
        await enqueue(
            session,
            DISCOVER_COMPANY_TASK_KIND,
            {"company_id": str(globex.id), "waiting_for": ASHBY},
            run_after=datetime.now(UTC) + timedelta(hours=6),
        )
        await session.commit()
    await _queue(sessions, DISCOVER_COMPANY_TASK_KIND, acme)
    await _busy(sessions)

    assert await _run_once()

    turn = (await _task_of(sessions, acme, DISCOVER_COMPANY_TASK_KIND)).run_after
    assert turn < datetime.now(UTC) + timedelta(seconds=LINE_S + 10)


async def test_a_board_read_does_not_wait_behind_company_checks(worker) -> None:
    """Discovery yields to everything else (§24), in a host's line as in the queue."""
    sessions, _ = worker
    async with sessions() as session:
        for index in range(50):
            await enqueue(
                session,
                DISCOVER_COMPANY_TASK_KIND,
                {"company_id": f"00000000-0000-0000-0000-{index:012d}", "waiting_for": ASHBY},
                run_after=datetime.now(UTC) + timedelta(minutes=5),
            )
        acme = await _company(
            session,
            "Acme",
            website="https://acme.com",
            slug="acme",
            ats_type="ashby",
            source_status=SourceStatus.VERIFIED.value,
        )
        await session.commit()
    await _queue(sessions, CRAWL_COMPANY_TASK_KIND, acme)
    await _busy(sessions)

    assert await _run_once()

    turn = (await _task_of(sessions, acme, CRAWL_COMPANY_TASK_KIND)).run_after
    assert turn < datetime.now(UTC) + timedelta(seconds=LINE_S + 10)


async def test_a_new_board_is_read_once_to_check_it_and_save_its_jobs(worker, monkeypatch) -> None:
    sessions, asked = worker
    _lists_on_ashby(monkeypatch, "Acme")
    async with sessions() as session:
        acme = await _company(session, "Acme", website="https://acme.com")
        await session.commit()
    await _queue(sessions, DISCOVER_COMPANY_TASK_KIND, acme)

    assert await _run_once(), "the check"
    # A line that forms in between holds nothing up: the page is already here.
    await _busy(sessions)
    assert await _run_once(), "the board's first crawl"

    assert len(asked) == 1, asked
    async with sessions() as session:
        titles = (await session.scalars(select(Posting.title))).all()
    assert titles == ["Software Engineer"]
    assert (
        await _task_of(sessions, acme, CRAWL_COMPANY_TASK_KIND)
    ).status == QueueTaskStatus.DONE.value


def _page(text: str = "{}") -> FetchResult:
    return FetchResult(url="u", status=200, text=text, content_hash="h", waited=9.0, network=1.0)


def test_a_kept_page_is_used_once_and_carries_no_wait() -> None:
    handoff.keep("https://a.example", _page())

    first = handoff.take("https://a.example")

    assert first is not None
    assert (first.waited, first.network) == (0.0, 0.0), "counted when it was fetched"
    assert handoff.take("https://a.example") is None


def test_a_kept_page_goes_stale(monkeypatch) -> None:
    clock = [100.0]
    monkeypatch.setattr(handoff, "_clock", lambda: clock[0])
    handoff.keep("https://a.example", _page())

    clock[0] += handoff.HOLD_S + 1

    assert not handoff.holds("https://a.example")
    assert handoff.take("https://a.example") is None


def test_kept_pages_are_bounded_and_the_oldest_goes_first(monkeypatch) -> None:
    monkeypatch.setattr(handoff, "MAX_KEPT_CHARS", 10)
    handoff.keep("https://a.example", _page("aaaa"))
    handoff.keep("https://b.example", _page("bbbb"))
    handoff.keep("https://c.example", _page("cccc"))
    handoff.keep("https://huge.example", _page("x" * 11))

    held = [name for name in "abc" if handoff.holds(f"https://{name}.example")]

    assert held == ["b", "c"]
    assert not handoff.holds("https://huge.example")
