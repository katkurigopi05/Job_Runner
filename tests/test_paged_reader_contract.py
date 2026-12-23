"""Paged reader and crawl behavior using recorded shapes and offline requests."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from types import ModuleType
from typing import Protocol
from unittest.mock import AsyncMock

import httpx
import pytest

from packages.core.models import Company
from packages.crawler import crawl, html_board, icims, oracle, phenom, rippling, teamtailor, workday
from packages.crawler.details import BoardPages
from packages.crawler.extract import CompanySeed, PostingExtractor
from packages.crawler.fetch import PoliteFetcher
from packages.crawler.ratelimit import HostRateLimiter
from tests import test_icims_reader as icims_fixtures
from tests import test_oracle_reader as oracle_fixtures
from tests import test_phenom_reader as phenom_fixtures
from tests import test_rippling_reader as rippling_fixtures
from tests import test_teamtailor_reader as teamtailor_fixtures
from tests.test_workday import SLUG, FakeClock, _job

PAGE_SIZE = 2
RENAMED = "Senior Contract Engineer"
PageBody = Callable[[tuple[int, ...], int, int, int, bool], str]


def _title(number: int, renamed: bool) -> str:
    return RENAMED if renamed and number == 1 else f"Contract Engineer {number}"


def _workday(jobs, page, total, count, renamed):
    return json.dumps(
        {
            "total": 0 if page else total,
            "jobPostings": [_job(n) | {"title": _title(n, renamed)} for n in jobs],
        }
    )


def _rippling(jobs, page, total, count, renamed):
    match = rippling._NEXT_DATA_RE.search(rippling_fixtures.PAGE_0)
    assert match is not None
    data = json.loads(match[1])
    board = rippling._job_posts(data)
    template = board["items"][0]
    board.update(
        totalItems=total,
        totalPages=count,
        items=[template | {"id": str(n), "name": _title(n, renamed)} for n in jobs],
    )
    return (
        rippling_fixtures.PAGE_0[: match.start(1)]
        + json.dumps(data)
        + rippling_fixtures.PAGE_0[match.end(1) :]
    )


def _oracle(jobs, page, total, count, renamed):
    data = json.loads(oracle_fixtures.LIST)
    board = data["items"][0]
    template = board["requisitionList"][0]
    board.update(
        TotalJobsCount=total,
        Offset=page * PAGE_SIZE,
        requisitionList=[template | {"Id": str(n), "Title": _title(n, renamed)} for n in jobs],
    )
    return json.dumps(data)


def _phenom(jobs, page, total, count, renamed):
    return json.dumps(
        phenom_fixtures._answer(
            [phenom_fixtures._job(n) | {"title": _title(n, renamed)} for n in jobs], total
        )
    )


def _icims(jobs, page, total, count, renamed):
    template = json.loads(icims_fixtures.LIST)["jobs"][0]["data"]
    return json.dumps(
        {
            "totalCount": total,
            "jobs": [
                {"data": template | {"req_id": str(n), "slug": str(n), "title": _title(n, renamed)}}
                for n in jobs
            ],
        }
    )


def _teamtailor(jobs, page, total, count, renamed):
    directory = teamtailor_fixtures.FIXTURES
    if not jobs:
        return (directory / "zignal-labs.html").read_text()
    first, second = jobs
    body = (directory / "getaccept.html").read_text()
    pairs = {
        "8892686": str(1000 + first),
        "1768402": str(1000 + second),
        "Account Manager": _title(first, renamed),
    }
    body = re.sub("|".join(pairs), lambda match: pairs[match[0]], body)
    # Preserve the recorded first row verbatim (including its URL and labels)
    # when it repeats. Other rows keep their own recorded shape.
    if page + 1 < count:
        body += f'<a rel="next" href="?page={page + 2}">Next</a>'
    return body


class PagedExtractor(PostingExtractor, Protocol):
    async def collect(self, fetcher: PoliteFetcher, company_slug: str) -> BoardPages: ...


@dataclass(frozen=True)
class Reader:
    extractor: PagedExtractor
    slug: str
    module: ModuleType
    body: PageBody
    page_number: Callable[[httpx.Request], int]
    error: type[Exception]
    cap: str = "MAX_PAGES"
    confirmed_empty: bool = False
    overlap_gap: str | None = None

    def fetcher(
        self,
        monkeypatch,
        jobs=((1, 2), (3, 4), (5, 6)),
        *,
        later_status=200,
        renamed=False,
        totals=None,
    ):
        if hasattr(self.module, "PAGE_SIZE"):
            monkeypatch.setattr(self.module, "PAGE_SIZE", PAGE_SIZE)
        seen = []
        total = sum(map(len, jobs))
        clock = FakeClock()

        def respond(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(200, text="User-agent: *\nDisallow:")
            if self.module is phenom and request.url.path == "/global/en/search-results":
                return httpx.Response(200, text=phenom_fixtures._search_page(total))
            page = self.page_number(request)
            seen.append(page)
            if page == 1 and later_status != 200:
                return httpx.Response(later_status)
            says = totals[page] if totals else total
            return httpx.Response(200, text=self.body(jobs[page], page, says, len(jobs), renamed))

        return PoliteFetcher(
            transport=httpx.MockTransport(respond),
            rate_limiter=HostRateLimiter(clock=clock, sleeper=clock.sleep),
            record_metrics=False,
        ), seen


def _oracle_page(request):
    match = re.search(r"\boffset=(\d+)", request.url.params["finder"])
    assert match is not None
    return int(match[1]) // PAGE_SIZE


READERS = (
    Reader(
        workday.WorkdayExtractor(),
        SLUG,
        workday,
        _workday,
        lambda req: json.loads(req.content)["offset"] // PAGE_SIZE,
        workday.WorkdayBoardError,
        overlap_gap="Workday returns repeated IDs in its truncated result",
    ),
    Reader(
        rippling.RipplingExtractor(),
        "branch",
        rippling,
        _rippling,
        lambda req: int(req.url.params.get("page", "0")),
        rippling.RipplingBoardError,
    ),
    Reader(
        oracle.OracleExtractor(),
        oracle_fixtures.SLUG,
        oracle,
        _oracle,
        _oracle_page,
        oracle.OracleBoardError,
    ),
    Reader(
        phenom.PhenomExtractor(),
        phenom_fixtures.BASE,
        phenom,
        _phenom,
        lambda req: json.loads(req.content)["from"] // PAGE_SIZE,
        phenom.PhenomBoardError,
    ),
    Reader(
        icims.IcimsExtractor(),
        icims_fixtures.ORIGIN,
        icims,
        _icims,
        lambda req: int(req.url.params["page"]) - 1,
        icims.IcimsBoardError,
    ),
    Reader(
        teamtailor.TeamtailorExtractor(),
        teamtailor_fixtures.HOST,
        html_board,
        _teamtailor,
        lambda req: int(req.url.params.get("page", "1")) - 1,
        ValueError,
        cap="_MAX_PAGES",
        confirmed_empty=True,
    ),
)


def _cases(*, check_overlap=False):
    return [
        pytest.param(
            reader,
            id=reader.extractor.ats,
            marks=(
                pytest.mark.xfail(strict=True, raises=AssertionError, reason=reader.overlap_gap)
                if check_overlap and reader.overlap_gap
                else ()
            ),
        )
        for reader in READERS
    ]


@pytest.fixture(params=_cases())
def reader(request) -> Reader:
    return request.param


@pytest.fixture
def writes(monkeypatch):
    store = AsyncMock(return_value=crawl.StoreResult())
    close = AsyncMock(return_value=(1, False))
    monkeypatch.setattr(crawl, "_store", store)
    monkeypatch.setattr(crawl, "_close_missing", close)
    return store, close


async def _poll(reader, fetcher):
    name, ats = "Contract board", reader.extractor.ats
    async with fetcher:
        return await crawl._poll_paged(
            AsyncMock(),
            CompanySeed(name=name, ats=ats, slug=reader.slug),
            fetcher,
            Company(name=name),
            crawl.CompanyResult(name),
            reader.extractor.collect,
        )


async def test_walks_every_page(reader, monkeypatch):
    fetcher, seen = reader.fetcher(monkeypatch)
    async with fetcher:
        pages = await reader.extractor.collect(fetcher, reader.slug)

    assert seen == [0, 1, 2]
    assert len({p.external_id for p in pages.postings}) == len(pages.postings) == 6
    assert not (pages.truncated or pages.partial or pages.confirmed_empty)


@pytest.mark.parametrize("reader", _cases(check_overlap=True))
async def test_keeps_a_job_from_two_pages_once(reader, monkeypatch):
    fetcher, seen = reader.fetcher(monkeypatch, ((1, 2), (1, 4), (5, 6)))
    async with fetcher:
        pages = await reader.extractor.collect(fetcher, reader.slug)

    assert seen == [0, 1, 2]
    assert len({p.external_id for p in pages.postings}) == len(pages.postings) == 5


@pytest.mark.parametrize("name", ["oracle", "icims"])
async def test_a_job_posted_mid_read_hides_no_later_page(name, monkeypatch, writes):
    """It raises the total and pushes one job onto the next page."""
    reader = next(reader for reader in READERS if reader.extractor.ats == name)
    fetcher, seen = reader.fetcher(monkeypatch, ((1, 2), (2, 3), (4, 5)), totals=(5, 6, 6))
    result = await _poll(reader, fetcher)

    assert seen == [0, 1, 2]
    store, close = writes
    assert len(store.await_args.args[2]) == 5
    assert result.closed_postings == 0
    close.assert_not_awaited()


@pytest.mark.parametrize("status", [403, 500])
async def test_reports_a_failed_later_page(reader, monkeypatch, writes, status):
    fetcher, seen = reader.fetcher(monkeypatch, later_status=status)
    result = await _poll(reader, fetcher)

    assert seen == [0, 1]
    assert result.error == f"fetch failed: {reader.error.__name__}"
    assert result.closed_postings == 0
    store, close = writes
    store.assert_not_awaited()
    close.assert_not_awaited()


async def test_cut_short_board_closes_nothing(reader, monkeypatch, writes):
    monkeypatch.setattr(reader.module, reader.cap, 1)
    fetcher, seen = reader.fetcher(monkeypatch)
    result = await _poll(reader, fetcher)

    assert seen == [0]
    assert result.suspect_parse or result.error
    assert result.closed_postings == 0
    _, close = writes
    close.assert_not_awaited()


async def test_only_an_explicit_empty_state_is_confirmed(reader, monkeypatch):
    fetcher, seen = reader.fetcher(monkeypatch, ((),))
    async with fetcher:
        pages = await reader.extractor.collect(fetcher, reader.slug)

    assert seen == ([] if reader.module is phenom else [0])
    assert not (pages.postings or pages.truncated or pages.partial)
    assert pages.confirmed_empty is reader.confirmed_empty


async def test_a_new_title_keeps_the_jobs_id(reader, monkeypatch):
    before_fetcher, _ = reader.fetcher(monkeypatch, ((1, 2),))
    after_fetcher, _ = reader.fetcher(monkeypatch, ((1, 2),), renamed=True)
    async with before_fetcher, after_fetcher:
        before = await reader.extractor.collect(before_fetcher, reader.slug)
        after = await reader.extractor.collect(after_fetcher, reader.slug)

    assert before.postings[0].title == _title(1, False)
    assert after.postings[0].title == RENAMED
    assert after.postings[0].external_id == before.postings[0].external_id


@pytest.mark.parametrize(
    "pages", [((1, 2), (1, 2), (1, 2)), ((1, 2), (3, 4), (3, 4)), ((1, 2), (3, 4), (5, 5))]
)
async def test_rippling_page_sent_twice_closes_nothing(monkeypatch, writes, pages):
    reader = next(reader for reader in READERS if reader.module is rippling)
    fetcher, seen = reader.fetcher(monkeypatch, pages)
    result = await _poll(reader, fetcher)

    assert seen == [0, 1, 2]
    assert result.suspect_parse and result.closed_postings == 0
    _, close = writes
    close.assert_not_awaited()


async def test_rippling_empty_intermediate_page_closes_nothing(monkeypatch, writes):
    reader = next(reader for reader in READERS if reader.module is rippling)
    # The board says there is a third page even though the first page
    # already accounts for every reported row.
    fetcher, seen = reader.fetcher(monkeypatch, ((1, 2), (), ()))
    result = await _poll(reader, fetcher)

    assert seen == [0, 1]
    assert result.suspect_parse
    assert result.closed_postings == 0
    _, close = writes
    close.assert_not_awaited()
