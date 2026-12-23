"""Read Phenom career sites: the public search widget, then each job's own page.

Phenom runs the branded careers sites of many large employers
(`careers.cisco.com`, `jobs.baesystems.com`). Every page on one carries a
settings object, `var phApp = phApp || {...}`, naming the site's `baseUrl`
(`https://careers.cisco.com/global/en/`), its widget endpoint and the
`refNum`, `locale`, `country` and `siteType` the endpoint expects. The search
page's own script calls that endpoint, `POST {origin}/widgets` with
`ddoKey: refineSearch`, for 100 jobs a page and the total. A job's text is on
its own page, `{baseUrl}job/{jobId}`, as a schema.org JobPosting, read a few
pages per crawl by `details.hydrate`.

The board is the `baseUrl`, and it is read from a page, never guessed: an
employer's own host names nothing by its shape. The settings are trusted only
when their endpoint and base share the page's host and the page loads
Phenom's CDN, so nothing is ever posted to a host the page did not come from.

Each site is the employer's own host, so §2.6's 5 s floor applies to it, and
both sites recorded on 2026-12-21 allow `/widgets`, search results and job
pages in `robots.txt` (they refuse `*/apply` and `*/px-widgets`, which this
does not read). A site with more than `MAX_PAGES` pages of jobs is read as
truncated, and nothing on it is closed.

Recorded 2026-12-21 from Cisco's public site; trimmed pages are in
`tests/fixtures/phenom`. Applying through Phenom is not supported, so a
Phenom posting is read and matched but applied to by hand.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import partial
from typing import Any
from urllib.parse import urlparse

import structlog

from packages.core.schemas_search import WorkArrangement
from packages.crawler.details import BoardPages, hydrate
from packages.crawler.extract import ExtractedPosting, parse_timestamp, posting_hash, strip_html
from packages.crawler.fetch import Blocked, PoliteFetcher
from packages.crawler.job_page import read_job_page

log = structlog.get_logger(__name__)

PAGE_SIZE = 100
#: 5,000 jobs, about four minutes at the 5 s floor. Past it the read is
#: truncated rather than unbounded.
MAX_PAGES = 50

_CDN_SUFFIX = ".phenompeople.com"
_CONFIG_RE = re.compile(r"var\s+phApp\s*=\s*phApp\s*\|\|\s*")
_DDO_RE = re.compile(r"phApp\.ddo\s*=\s*")
#: A site path such as `global/en` or `us/en`: locale segments, nothing more.
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_-]{1,20}$")
_SETTING_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

#: Phenom's `RemoteType`, by its label folded to lower case.
_REMOTE_TYPES: dict[str, tuple[WorkArrangement, bool]] = {
    "remote": ("remote", True),
    "hybrid": ("hybrid", False),
    "onsite": ("onsite", False),
    "onsite only": ("onsite", False),
    "on-site": ("onsite", False),
}

_DECODER = json.JSONDecoder()


class PhenomBoardError(RuntimeError):
    """The site could not be read whole, so nothing on it was closed."""


@dataclass(frozen=True)
class Tenant:
    """What one Phenom site's widget endpoint expects, read from its own page."""

    base: str
    refnum: str
    locale: str
    country: str
    site_type: str

    @property
    def endpoint(self) -> str:
        return f"{_origin(self.base)}/widgets"


def board_base(slug: str) -> str:
    """The site's base, `https://host/seg[/seg]`, or ValueError."""
    try:
        parsed = urlparse(slug.strip())
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"not a Phenom site: {slug!r}") from exc
    host = (parsed.hostname or "").lower()
    segments = [segment for segment in parsed.path.split("/") if segment]
    if (
        parsed.scheme != "https"
        or "." not in host
        or parsed.username
        or parsed.password
        or port not in (None, 443)
        or parsed.query
        or parsed.fragment
        or not 1 <= len(segments) <= 3
        or not all(_SEGMENT_RE.fullmatch(segment) for segment in segments)
    ):
        raise ValueError(f"not a Phenom site: {slug!r}")
    return f"https://{host}/{'/'.join(segments)}"


def _origin(base: str) -> str:
    return f"https://{urlparse(base).hostname}"


def _object_after(body: str, pattern: re.Pattern[str]) -> dict[str, Any] | None:
    match = pattern.search(body)
    if match is None:
        return None
    try:
        found, _ = _DECODER.raw_decode(body, match.end())
    except (json.JSONDecodeError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


def _host(url: object) -> str | None:
    if not isinstance(url, str):
        return None
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    return (parsed.hostname or "").lower() if parsed.scheme == "https" else None


def tenant(body: str, page_url: str) -> Tenant:
    """The site's settings, trusted only when they name the page's own host."""
    config = _object_after(body, _CONFIG_RE)
    if config is None:
        raise PhenomBoardError("page has no Phenom settings")
    host = _host(page_url)
    cdn = _host(config.get("cdnUrl")) or ""
    if not host or not (cdn == _CDN_SUFFIX[1:] or cdn.endswith(_CDN_SUFFIX)):
        raise PhenomBoardError("settings do not load Phenom's CDN")
    if _host(config.get("widgetApiEndpoint")) != host or _host(config.get("baseUrl")) != host:
        raise PhenomBoardError("settings name another host")
    if config.get("widgetApiEndpoint") != f"https://{host}/widgets":
        raise PhenomBoardError("widget endpoint is not the site's /widgets")
    settings = [config.get(key) for key in ("refNum", "locale", "country", "siteType")]
    if not all(isinstance(value, str) and _SETTING_RE.fullmatch(value) for value in settings):
        raise PhenomBoardError("settings are incomplete")
    try:
        base = board_base(str(config["baseUrl"]))
    except ValueError as exc:
        raise PhenomBoardError("settings name no site path") from exc
    refnum, locale, country, site_type = (str(value) for value in settings)
    return Tenant(base=base, refnum=refnum, locale=locale, country=country, site_type=site_type)


def from_page(body: str, page_url: str) -> str | None:
    """The site a page belongs to, when it is a Phenom page on its own host."""
    try:
        return tenant(body, page_url).base
    except PhenomBoardError:
        return None


def search_url(slug: str) -> str:
    return f"{board_base(slug)}/search-results"


def widgets_body(site: Tenant, offset: int) -> dict[str, Any]:
    """One page of the search, as the site's own search page asks for it."""
    return {
        "lang": site.locale,
        "country": site.country,
        "refNum": site.refnum,
        "siteType": site.site_type,
        "deviceType": "desktop",
        "pageName": "search-results",
        "ddoKey": "refineSearch",
        "jobs": True,
        "counts": False,
        "from": offset,
        "size": PAGE_SIZE,
        "keywords": "",
        "sortBy": "",
        "subsearch": "",
        "selected_fields": {},
        "all_fields": [],
    }


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _offices(job: dict[str, Any], remote: bool | None) -> list[dict[str, Any]]:
    listed = job.get("multi_location")
    places = [p for p in listed if _text(p)] if isinstance(listed, list) else []
    if not places:
        place = _text(job.get("location")) or _text(job.get("cityStateCountry"))
        places = [place] if place else []
    return [{"raw": place.strip(), "source_remote": remote} for place in dict.fromkeys(places)]


def _posting(job: object, base: str) -> ExtractedPosting | None:
    if not isinstance(job, dict):
        return None
    job_id = job.get("jobId")
    job_id = str(job_id) if type(job_id) is int else _text(job_id)
    title = _text(job.get("title"))
    if not job_id or not _SETTING_RE.fullmatch(job_id) or not title:
        return None
    mode = _REMOTE_TYPES.get((_text(job.get("RemoteType")) or "").lower())
    offices = _offices(job, mode[1] if mode else None)
    posting = ExtractedPosting(
        external_id=job_id,
        url=f"{base}/job/{job_id}",
        title=title,
        location="; ".join(office["raw"] for office in offices) or None,
        source_locations=offices,
        ats_type="phenom",
        work_arrangement=mode[0] if mode else None,
        published_at=parse_timestamp(job.get("postedDate")),
    )
    posting.content_hash = posting_hash(posting)
    return posting


def parse_search(payload: object, slug: str) -> tuple[list[ExtractedPosting], int, int]:
    """A `refineSearch` answer: its postings, the jobs that could not be read, the total."""
    base = board_base(slug)
    if not isinstance(payload, dict) or payload.get("status") != 200:
        raise PhenomBoardError("not a Phenom search answer")
    total = payload.get("totalHits")
    data = payload.get("data")
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if type(total) is not int or total < 0 or not isinstance(jobs, list):
        raise PhenomBoardError("Phenom search answer has no jobs or total")
    postings: list[ExtractedPosting] = []
    for job in jobs:
        posting = _posting(job, base)
        if posting is not None:
            postings.append(posting)
    return postings, len(jobs) - len(postings), total


def page_results(body: str, page_url: str) -> dict[str, Any] | None:
    """The search page's own `refineSearch` answer, when it is a Phenom page on its host."""
    try:
        tenant(body, page_url)
    except PhenomBoardError:
        return None
    ddo = _object_after(body, _DDO_RE)
    results = ddo.get("eagerLoadRefineSearch") if ddo else None
    return results if isinstance(results, dict) else None


def first_page(body: str, slug: str) -> tuple[list[ExtractedPosting], int]:
    """The jobs the search page carries itself, and the site's total."""
    ddo = _object_after(body, _DDO_RE)
    if ddo is None:
        raise PhenomBoardError("search page carries no results")
    postings, _, total = parse_search(ddo.get("eagerLoadRefineSearch"), slug)
    return postings, total


def is_board_page(body: str, page_url: str) -> bool:
    """Whether a page is a Phenom search page on its own host (`validate`'s question)."""
    try:
        site = tenant(body, page_url)
        first_page(body, site.base)
    except (PhenomBoardError, ValueError):
        return False
    return True


def _described(job: object, listing: ExtractedPosting) -> str | None:
    """This listing's text from the job a page's own data holds, or None."""
    if not isinstance(job, dict) or str(job.get("jobId")) != listing.external_id:
        return None
    description = job.get("description")
    return strip_html(description) if isinstance(description, str) else None


def _page_job(body: str) -> object:
    """The job in a job page's own data (`phApp.ddo`), when it carries one."""
    found: object = _object_after(body, _DDO_RE)
    for key in ("jobDetail", "data", "job"):
        found = found.get(key) if isinstance(found, dict) else None
    return found


def read_detail(body: str, listing: ExtractedPosting) -> ExtractedPosting:
    """The posting's text from its page's JobPosting, else from the page's own data."""
    found = read_job_page(body, listing, lambda page: _described(_page_job(page), listing))
    if found is None:
        raise PhenomBoardError("Phenom job page has no description")
    return found


def detail_url_for(company_slug: str, item: ExtractedPosting) -> str:
    """The job's own page, refused unless it is on this site."""
    base = board_base(company_slug)
    if not item.url.startswith(f"{base}/job/") or "?" in item.url or "#" in item.url:
        raise PhenomBoardError("posting is not on this site")
    return item.url


async def _site(fetcher: PoliteFetcher, slug: str) -> tuple[Tenant, BoardPages, int]:
    """Read the search page: the site's settings, what it carries, its total."""
    url = search_url(slug)
    response = await fetcher.fetch(url)
    pages = BoardPages(waited_seconds=response.waited)
    if not response.ok:
        raise PhenomBoardError(f"{url}: HTTP {response.status}")
    site = tenant(response.text, response.final_url or response.url)
    if site.base != board_base(slug):
        raise PhenomBoardError("search page belongs to another site")
    _, total = first_page(response.text, slug)
    # Not kept in `pages.bodies`: the page carries per-request tokens, and the
    # bodies are hashed to tell whether the board changed.
    return site, pages, total


@dataclass
class PhenomExtractor:
    """The search page, then 100 jobs a request; job pages a few per crawl."""

    ats: str = "phenom"

    def board_url(self, company_slug: str) -> str:
        return search_url(company_slug)

    def parse(self, body: str, company_slug: str) -> list[ExtractedPosting]:
        return first_page(body, company_slug)[0]

    async def collect(self, fetcher: PoliteFetcher, company_slug: str) -> BoardPages:
        """Read every page, or mark the read truncated so nothing closes."""
        site, pages, total = await _site(fetcher, company_slug)
        seen: set[str] = set()
        if total == 0:
            log.info("phenom_site_read", site=company_slug, postings=0, total=0)
            return pages
        for page in range(MAX_PAGES):
            response = await fetcher.fetch(
                site.endpoint, method="POST", json=widgets_body(site, page * PAGE_SIZE)
            )
            pages.waited_seconds += response.waited
            if not response.ok:
                raise PhenomBoardError(f"{site.endpoint}: HTTP {response.status}")
            try:
                answer = json.loads(response.text)
            except json.JSONDecodeError as exc:
                raise PhenomBoardError("Phenom widget answer is not JSON") from exc
            refine = answer.get("refineSearch") if isinstance(answer, dict) else None
            postings, unreadable, reported = parse_search(refine, company_slug)
            pages.bodies.append(response.text)
            fresh = [p for p in postings if p.external_id not in seen]
            seen.update(p.external_id for p in fresh)
            pages.postings.extend(fresh)
            # A skipped or repeated job, or a total that moved, is not proof
            # that an unseen posting closed.
            if unreadable or len(fresh) != len(postings) or reported != total:
                pages.truncated = True
            if not postings or (page + 1) * PAGE_SIZE >= total:
                break
        else:
            pages.truncated = True
        pages.truncated = pages.truncated or len(seen) != total
        log.info("phenom_site_read", site=company_slug, postings=len(seen), total=total)
        return pages

    async def hydrate(
        self,
        fetcher: PoliteFetcher,
        company_slug: str,
        pages: BoardPages,
        previous: dict[str, ExtractedPosting],
        cursor: str | None,
        pending_cursor: str | None,
        *,
        max_age_days: int,
    ) -> tuple[str | None, str | None]:
        return await hydrate(
            fetcher,
            pages,
            previous,
            cursor,
            detail_url=partial(detail_url_for, company_slug),
            read_detail=read_detail,
            max_age_days=max_age_days,
            pending_cursor=pending_cursor,
            strict=False,
            board_error=PhenomBoardError,
        )


async def probe(fetcher: PoliteFetcher, slug: str) -> tuple[int | None, str, str | None]:
    """One request: the search page names the site's settings and its total."""
    url = ""
    try:
        url = search_url(slug)
        _, _, total = await _site(fetcher, slug)
        return total, url, None
    except Blocked as exc:
        return None, url, str(exc)
    except (PhenomBoardError, ValueError):
        return None, url, None
