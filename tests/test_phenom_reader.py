"""Phenom career sites: a recorded public site, every request replayed offline."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select

from packages.core.models import Posting
from packages.crawler import phenom
from packages.crawler.crawl import crawl_company
from packages.crawler.extract import CompanySeed, extractor_for
from packages.crawler.fetch import PoliteFetcher
from packages.crawler.find_boards import Resolved, resolve_site
from packages.crawler.ratelimit import MIN_DELAY_SECONDS, HostRateLimiter
from packages.crawler.validate import _api_is_board
from tests.test_board_shape import _response
from tests.test_workday import FakeClock

FIXTURES = Path(__file__).parent / "fixtures" / "phenom"
SEARCH = (FIXTURES / "cisco-search.html").read_text()
WIDGETS = json.loads((FIXTURES / "cisco-widgets.json").read_text())
JOB = (FIXTURES / "cisco-job.html").read_text()
BASE = "https://careers.cisco.com/global/en"
SEARCH_URL = f"{BASE}/search-results"
FIRST = "2029137"


def _job(index: int) -> dict:
    return {**WIDGETS["refineSearch"]["data"]["jobs"][2], "jobId": f"9{index:05d}"}


def _answer(jobs: list[object], total: int) -> dict:
    return {
        "refineSearch": {
            "status": 200,
            "hits": len(jobs),
            "totalHits": total,
            "data": {"jobs": jobs},
        }
    }


def _search_page(total: int = 3, jobs: list[object] | None = None) -> str:
    """The recorded search page, reporting `total` jobs and carrying `jobs`."""
    ddo = re.search(r"phApp\.ddo = (\{.*\}); /\*", SEARCH, re.S)
    assert ddo is not None
    results = json.loads(ddo.group(1))["eagerLoadRefineSearch"]
    carried = results["data"]["jobs"] if jobs is None else jobs
    edited = {**results, "totalHits": total, "hits": len(carried), "data": {"jobs": carried}}
    return SEARCH.replace(ddo.group(1), json.dumps({"eagerLoadRefineSearch": edited}))


class Site:
    """The recorded site: its search page, widget pages from a script, one job page."""

    def __init__(
        self, widgets: list[dict] | None = None, *, total: int = 3, robots: str = ""
    ) -> None:
        self.widgets = widgets if widgets is not None else [WIDGETS]
        self.total = total
        self.robots = robots
        self.calls: list[tuple[str, str, float]] = []
        self.bodies: list[dict] = []
        self.clock = FakeClock()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/robots.txt":
            return httpx.Response(200 if self.robots else 404, text=self.robots)
        self.calls.append((request.method, path, self.clock.now))
        if path == "/global/en/search-results":
            return httpx.Response(200, text=_search_page(self.total))
        if path == "/widgets" and request.method == "POST":
            body = json.loads(request.content)
            self.bodies.append(body)
            page = body["from"] // phenom.PAGE_SIZE
            return httpx.Response(200, json=self.widgets[min(page, len(self.widgets) - 1)])
        if path == f"/global/en/job/{FIRST}":
            return httpx.Response(200, text=JOB)
        return httpx.Response(404)

    def fetcher(self) -> PoliteFetcher:
        return PoliteFetcher(
            transport=httpx.MockTransport(self),
            rate_limiter=HostRateLimiter(clock=self.clock, sleeper=self.clock.sleep),
        )


# --------------------------------------------------------------------------
# Which site a page belongs to
# --------------------------------------------------------------------------


def test_the_settings_name_the_site_and_what_its_widget_expects():
    site = phenom.tenant(SEARCH, SEARCH_URL)

    assert site.base == BASE
    assert (site.refnum, site.locale, site.country, site.site_type) == (
        "CISCISGLOBAL",
        "en_global",
        "global",
        "external",
    )
    assert site.endpoint == "https://careers.cisco.com/widgets"


def test_any_page_on_the_site_names_it():
    assert phenom.from_page(JOB, f"{BASE}/job/{FIRST}") == BASE
    assert phenom.from_page(SEARCH, "https://careers.cisco.com/") == BASE


def _settings(**changes: object) -> str:
    config = re.search(r"var phApp = phApp \|\| (\{.*?\}); phApp\.ddo", SEARCH, re.S)
    assert config is not None
    edited = {**json.loads(config.group(1)), **changes}
    return SEARCH.replace(config.group(1), json.dumps(edited))


@pytest.mark.parametrize(
    "page, url",
    [
        (SEARCH, "https://careers.example.com/global/en/search-results"),
        (_settings(cdnUrl="https://cdn.example.com/x"), SEARCH_URL),
        (_settings(cdnUrl="https://phenompeople.com.evil.net/x"), SEARCH_URL),
        (_settings(widgetApiEndpoint="https://evil.example/widgets"), SEARCH_URL),
        (_settings(widgetApiEndpoint="https://careers.cisco.com/other"), SEARCH_URL),
        (_settings(baseUrl="https://evil.example/global/en/"), SEARCH_URL),
        (_settings(baseUrl="https://careers.cisco.com/"), SEARCH_URL),
        (_settings(refNum=None), SEARCH_URL),
        (_settings(locale="en global"), SEARCH_URL),
        ("<html><title>Careers</title></html>", SEARCH_URL),
        (SEARCH, "http://careers.cisco.com/global/en/search-results"),
    ],
    ids=[
        "served from another host",
        "no Phenom CDN",
        "a CDN lookalike",
        "endpoint on another host",
        "endpoint not /widgets",
        "base on another host",
        "base without a site path",
        "no refNum",
        "a locale with a space",
        "no settings",
        "plain http",
    ],
)
def test_settings_that_point_anywhere_but_the_page_are_refused(page, url):
    """Nothing is ever posted to a host the page did not come from."""
    with pytest.raises(phenom.PhenomBoardError):
        phenom.tenant(page, url)
    assert phenom.from_page(page, url) is None


@pytest.mark.parametrize(
    "slug, base",
    [
        (BASE, BASE),
        (f"{BASE}/", BASE),
        ("https://Jobs.BAESystems.com/global/en", "https://jobs.baesystems.com/global/en"),
        ("https://careers.example.com/us", "https://careers.example.com/us"),
    ],
)
def test_a_site_is_an_https_host_and_its_locale_path(slug, base):
    assert phenom.board_base(slug) == base


@pytest.mark.parametrize(
    "slug",
    [
        "http://careers.cisco.com/global/en",
        "https://careers.cisco.com",
        "https://careers.cisco.com/global/en?x=1",
        "https://user@careers.cisco.com/global/en",
        "https://careers.cisco.com:8443/global/en",
        "https://careers.cisco.com/a/b/c/d",
        "https://careers.cisco.com/global/e n",
        "https://localhost/global/en",
        "",
    ],
)
def test_anything_else_is_not_a_site(slug):
    with pytest.raises(ValueError):
        phenom.board_base(slug)


# --------------------------------------------------------------------------
# What a page of jobs says
# --------------------------------------------------------------------------


def test_the_search_page_carries_jobs_with_every_office_and_how_they_work():
    postings, total = phenom.first_page(SEARCH, BASE)

    assert total == 3 and len(postings) == 3
    first, remote, onsite = postings
    assert first.external_id == FIRST and first.url == f"{BASE}/job/{FIRST}"
    assert first.title == "Principal Designer, Networking"
    assert [office["raw"] for office in first.source_locations] == [
        "San Francisco, California, United States of America",
        "Austin, Texas, United States of America",
        "New York, New York, United States of America",
    ]
    assert first.location.count(";") == 2
    assert first.work_arrangement == "hybrid"
    assert {office["source_remote"] for office in first.source_locations} == {False}
    assert first.published_at == datetime(2026, 12, 1, tzinfo=UTC)
    assert first.description_raw is None and first.ats_type == "phenom"
    assert remote.work_arrangement == "remote"
    assert remote.source_locations[0]["source_remote"] is True
    assert onsite.work_arrangement == "onsite"


def test_a_job_without_an_id_or_title_is_counted_not_guessed():
    jobs = [
        _job(1),
        {**_job(2), "jobId": ""},
        {**_job(3), "jobId": "../x"},
        {**_job(4), "title": " "},
        "not a job",
    ]

    postings, unreadable, total = phenom.parse_search(_answer(jobs, 5)["refineSearch"], BASE)

    assert [p.external_id for p in postings] == ["900001"]
    assert (unreadable, total) == (4, 5)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"status": 500, "totalHits": 0, "data": {"jobs": []}},
        {"status": 200, "totalHits": None, "data": {"jobs": []}},
        {"status": 200, "totalHits": 3, "data": {"jobs": None}},
        {"status": 200, "totalHits": -1, "data": {"jobs": []}},
    ],
)
def test_an_answer_that_is_not_a_search_is_refused(payload):
    with pytest.raises(phenom.PhenomBoardError):
        phenom.parse_search(payload, BASE)


def test_a_place_and_its_mode_without_a_list_of_offices():
    job = {**_job(1), "multi_location": [], "RemoteType": "Something new"}

    posting = phenom.parse_search(_answer([job], 1)["refineSearch"], BASE)[0][0]

    assert posting.location == "Milpitas, California, United States of America"
    assert posting.work_arrangement is None
    assert posting.source_locations[0]["source_remote"] is None


def test_the_widget_is_asked_what_the_sites_own_page_asks():
    body = phenom.widgets_body(phenom.tenant(SEARCH, SEARCH_URL), 200)

    assert {k: body[k] for k in ("lang", "country", "refNum", "siteType", "ddoKey")} == {
        "lang": "en_global",
        "country": "global",
        "refNum": "CISCISGLOBAL",
        "siteType": "external",
        "ddoKey": "refineSearch",
    }
    assert (body["from"], body["size"], body["keywords"]) == (200, 100, "")


def test_the_job_page_gives_the_text_and_changes_the_hash():
    listing = phenom.first_page(SEARCH, BASE)[0][0]

    result = phenom.read_detail(JOB, listing)

    assert result.description_raw and len(result.description_raw) > 500
    assert "<p" not in result.description_raw
    assert result.published_at == listing.published_at
    assert result.content_hash != listing.content_hash


def _script_filled_page(job: dict) -> str:
    """A job page whose JobPosting block is empty until its script runs.

    The shape seen on 2026-12-22 on careers.icf.com, jobs.sutterhealth.org and
    three other sites: the block is there with nothing in it, and the job is in
    the page's own data.
    """
    data = {"jobDetail": {"status": 200, "data": {"job": job}}}
    return (
        '<html><script type="application/ld+json"></script>'
        '<script type="application/ld+json">{"@type": "WebPage", "name": "A job"}</script>'
        f"<script>phApp.ddo = {json.dumps(data)}; /* end */</script></html>"
    )


def test_a_job_page_filled_by_script_is_read_from_the_pages_own_data():
    listing = phenom.first_page(SEARCH, BASE)[0][0]
    page = _script_filled_page(
        {"jobId": listing.external_id, "description": "<p>Build data pipelines in Python.</p>"}
    )

    result = phenom.read_detail(page, listing)

    assert result.description_raw == "Build data pipelines in Python."
    assert result.published_at == listing.published_at
    assert result.content_hash != listing.content_hash


@pytest.mark.parametrize(
    "job",
    [
        {"jobId": "another-job", "description": "<p>Not this job.</p>"},
        {"jobId": FIRST, "description": "<p> </p>"},
        {"jobId": FIRST, "description": None},
        {"jobId": FIRST},
        {"description": "<p>No id.</p>"},
        None,
        ["not a job"],
    ],
)
def test_page_data_that_is_not_this_jobs_text_is_refused(job):
    listing = phenom.first_page(SEARCH, BASE)[0][0]
    with pytest.raises(phenom.PhenomBoardError):
        phenom.read_detail(_script_filled_page(job), listing)


def test_a_page_without_a_job_posting_is_refused():
    listing = phenom.first_page(SEARCH, BASE)[0][0]
    with pytest.raises(phenom.PhenomBoardError):
        phenom.read_detail(SEARCH, listing)


@pytest.mark.parametrize(
    "url",
    [
        f"https://evil.example/global/en/job/{FIRST}",
        f"https://careers.cisco.com/us/en/job/{FIRST}",
        f"{BASE}/apply?jobSeqNo={FIRST}",
        f"{BASE}/job/{FIRST}?redirect=x",
    ],
)
def test_a_job_page_off_the_site_is_never_fetched(url):
    listing = phenom.first_page(SEARCH, BASE)[0][0]
    with pytest.raises(phenom.PhenomBoardError):
        phenom.detail_url_for(BASE, listing.model_copy(update={"url": url}))


def test_the_search_page_is_a_board_shape_and_a_job_page_is_not():
    assert _api_is_board(replace(_response(SEARCH), url=SEARCH_URL), "phenom")
    empty = _search_page(0, jobs=[])
    assert _api_is_board(replace(_response(empty), url=SEARCH_URL), "phenom")
    assert not _api_is_board(replace(_response(JOB), url=f"{BASE}/job/{FIRST}"), "phenom")
    assert not _api_is_board(_response(SEARCH), "phenom"), "served from another host"


# --------------------------------------------------------------------------
# A read
# --------------------------------------------------------------------------


async def test_a_site_is_read_100_jobs_a_request_until_its_total():
    pages = [
        _answer([_job(i) for i in range(start, min(start + 100, 250))], 250)
        for start in (0, 100, 200)
    ]
    site = Site(pages, total=250)

    read = await phenom.PhenomExtractor().collect(site.fetcher(), BASE)

    assert [(method, path) for method, path, _ in site.calls] == [
        ("GET", "/global/en/search-results"),
        ("POST", "/widgets"),
        ("POST", "/widgets"),
        ("POST", "/widgets"),
    ]
    assert [body["from"] for body in site.bodies] == [0, 100, 200]
    assert len(read.postings) == 250 and not read.truncated
    assert all(
        b[2] - a[2] >= MIN_DELAY_SECONDS for a, b in zip(site.calls, site.calls[1:], strict=False)
    )


@pytest.mark.parametrize(
    "pages",
    [
        # The total moved between pages.
        [
            _answer([_job(i) for i in range(100)], 150),
            _answer([_job(i) for i in range(100, 150)], 151),
        ],
        # The second page repeated the first.
        [_answer([_job(i) for i in range(100)], 150), _answer([_job(i) for i in range(50)], 150)],
        # The second page came back empty.
        [_answer([_job(i) for i in range(100)], 150), _answer([], 150)],
    ],
)
async def test_a_site_that_disagrees_with_itself_closes_nothing(pages):
    read = await phenom.PhenomExtractor().collect(Site(pages, total=150).fetcher(), BASE)

    assert read.truncated


async def test_a_site_past_the_page_cap_is_read_as_truncated(monkeypatch):
    monkeypatch.setattr(phenom, "MAX_PAGES", 2)
    pages = [_answer([_job(i) for i in range(s, s + 100)], 1000) for s in range(0, 1000, 100)]
    site = Site(pages, total=1000)

    read = await phenom.PhenomExtractor().collect(site.fetcher(), BASE)

    assert len(site.bodies) == 2 and read.truncated


async def test_a_site_with_no_jobs_is_asked_nothing_more():
    site = Site([_answer([], 0)], total=0)

    read = await phenom.PhenomExtractor().collect(site.fetcher(), BASE)

    assert site.bodies == [] and read.postings == [] and not read.truncated


def test_the_site_is_the_board_even_where_its_jobs_apply_through_workday():
    """Cisco's real page names its Workday board in every job's applyUrl (2026-12-21)."""
    from packages.crawler.find_boards import _read_page

    workday = "https://cisco.wd5.myworkdayjobs.com/en-US/Cisco_Careers/job/x/y_2029137"
    jobs = [{**job, "applyUrl": workday} for job in WIDGETS["refineSearch"]["data"]["jobs"]]

    page = _read_page(_search_page(3, jobs=jobs), SEARCH_URL)

    assert page.board == ("phenom", BASE)


async def test_discovery_names_the_site_from_its_page_and_counts_its_jobs():
    site = Site()

    result, _ = await resolve_site("Cisco", site.fetcher(), url=SEARCH_URL, guess=False)

    assert isinstance(result, Resolved)
    assert (result.ats, result.slug, result.open_jobs) == ("phenom", BASE, 3)
    assert {path for _, path, _ in site.calls} == {"/global/en/search-results"}


async def test_a_crawl_stores_the_site_and_reads_job_pages_within_budget(db_session):
    seed = CompanySeed(name="Cisco", slug=BASE, ats="phenom", poll_interval_s=0)
    site = Site()

    result = await crawl_company(db_session, seed, site.fetcher(), force=True)

    assert result.new_postings == 3 and not result.error
    # The search page, one widget page, then a page for each of the three jobs.
    assert [path for _, path, _ in site.calls][:2] == ["/global/en/search-results", "/widgets"]
    assert len(site.calls) == 5
    rows = {row.external_id: row for row in (await db_session.scalars(select(Posting))).all()}
    assert rows[FIRST].description_raw and len(rows[FIRST].description_raw) > 500
    # A job page that failed leaves its posting stored, waiting for its text.
    assert sum(row.description_raw is None for row in rows.values()) == 2


async def test_robots_refusing_the_widget_skips_the_site(db_session):
    seed = CompanySeed(name="Cisco", slug=BASE, ats="phenom", poll_interval_s=0)
    site = Site(robots="User-agent: *\nDisallow: /widgets")

    result = await crawl_company(db_session, seed, site.fetcher(), force=True)

    assert result.blocked
    assert (await db_session.scalars(select(Posting))).all() == []


def test_the_reader_is_found_by_name():
    assert isinstance(extractor_for("phenom"), phenom.PhenomExtractor)


# --------------------------------------------------------------------------
# An owner-supplied lead (`careers_correction_job`)
# --------------------------------------------------------------------------


def test_the_search_page_is_a_credible_listing():
    from apps.worker.careers_correction_job import _board_json, _credible_listing

    payload = _board_json("phenom", replace(_response(SEARCH), url=SEARCH_URL))

    assert _credible_listing("phenom", payload)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"status": 200, "totalHits": 3, "data": {"jobs": []}},
        {"status": 200, "totalHits": 1, "data": {"jobs": [{"title": "No id"}]}},
        {"status": 500, "totalHits": 0, "data": {"jobs": []}},
        {"status": 200, "totalHits": 0, "data": None},
    ],
)
def test_a_malformed_listing_is_not_credible(payload):
    from apps.worker.careers_correction_job import _credible_listing

    assert not _credible_listing("phenom", payload)


def test_a_page_from_another_host_or_a_redirect_establishes_no_site():
    from apps.worker.careers_correction_job import _board_json

    assert _board_json("phenom", _response(SEARCH)) is None
    moved = replace(_response(SEARCH), url=SEARCH_URL, final_url="https://careers.cisco.com/")
    assert _board_json("phenom", moved) is None
