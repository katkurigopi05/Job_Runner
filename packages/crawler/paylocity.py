"""Read Paylocity boards: one page holds the whole list, each job's page its text.

`https://recruiting.paylocity.com/Recruiting/Jobs/All/<board id>` carries
every open posting in a `window.pageData` script (title, place, date, job id),
not paginated, and with an empty `Description`. The text is on the job's own
page, `/Recruiting/Jobs/Details/<job id>`, as a schema.org JobPosting, read a
few pages per crawl by `details.hydrate`.

The board id is a GUID, so a board is found from a link, never guessed. A job
link names no board, which is why `job_systems` still names Paylocity for a
careers page that carries only those. An id that is no one's board redirects
to `/Recruiting/Jobs/JobNotFound`, a 200 with no `pageData`, so a page without
it is refused rather than read as an empty board.

Every Paylocity board shares one host, and it is not one of
`ratelimit.SHARED_API_HOSTS`, so §2.6's 5 s floor holds across all of them.
`robots.txt` answers 404 (allowed), as on 2026-12-21.

Recorded 2026-12-21 from a public board; trimmed pages are in
`tests/fixtures/paylocity`. Applying through Paylocity forms is not
supported, so a Paylocity posting is read and matched but applied to by hand.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import partial
from typing import Any
from urllib.parse import urlparse

import structlog

from packages.crawler import jsonld
from packages.crawler.details import BoardPages, hydrate
from packages.crawler.extract import ExtractedPosting, parse_timestamp, posting_hash, strip_html
from packages.crawler.fetch import PoliteFetcher

log = structlog.get_logger(__name__)

HOST = "recruiting.paylocity.com"
BOARD_PATH = "/Recruiting/Jobs/All/"
DETAIL_PATH = "/Recruiting/Jobs/Details/"

#: A board id: a GUID, as every Paylocity board link carries one.
BOARD_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

#: The board's list. Non-greedy to the first `};` that closes the script, as
#: career-ops reads it; the object holds no script tag of its own.
_PAGE_DATA_RE = re.compile(r"window\.pageData\s*=\s*(\{.*?\});\s*</script>", re.S)


class PaylocityBoardError(RuntimeError):
    """The list could not be read whole, so the board was not read at all."""


def board_id(company_slug: str) -> str:
    slug = company_slug.strip().lower()
    if not BOARD_ID_RE.fullmatch(slug):
        raise ValueError(f"not a Paylocity board id: {company_slug!r}")
    return slug


def page_data(body: str) -> dict[str, Any]:
    """The board's `pageData` object, or `PaylocityBoardError`."""
    match = _PAGE_DATA_RE.search(body)
    if match is None:
        raise PaylocityBoardError("Paylocity page has no pageData")
    try:
        data = json.loads(match.group(1))
    except (json.JSONDecodeError, RecursionError) as exc:
        raise PaylocityBoardError("Paylocity pageData is not JSON") from exc
    if not isinstance(data, dict) or not isinstance(data.get("Jobs"), list):
        raise PaylocityBoardError("Paylocity pageData has no Jobs list")
    return data


def is_board_page(body: str) -> bool:
    """Whether a page is a Paylocity board, empty or not (`validate`'s question)."""
    try:
        page_data(body)
    except PaylocityBoardError:
        return False
    return True


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _location(job: dict[str, Any]) -> str | None:
    """The place the board displays, with the country it records.

    `LocationName` rather than the structured city: it is what the employer
    shows, and on 2026-12-21 one structured city was misspelt beneath a
    correct `LocationName`. A board told not to display a place gives none.
    """
    if job.get("ShouldDisplayLocation") is False:
        return None
    found = job.get("JobLocation")
    structured: dict[str, Any] = found if isinstance(found, dict) else {}
    country = _text(structured.get("Country"))
    shown = _text(job.get("LocationName"))
    if shown is None:
        parts = (_text(structured.get("City")), _text(structured.get("State")))
        shown = ", ".join(part for part in parts if part) or None
    place = ", ".join(part for part in (shown, country) if part) or None
    if job.get("IsRemote") is True:
        # Read by `matching.locality` like any board's "Remote (...)".
        return f"Remote ({place})" if place else "Remote"
    return place


def parse_list(body: str, company_slug: str) -> tuple[list[ExtractedPosting], int]:
    """The board's postings, and how many listed jobs could not be read.

    An internal posting is for the employer's own staff and is left out on
    purpose. A job without a positive id or a title is counted, so the caller
    can see the list was not read whole.
    """
    board_id(company_slug)
    postings: list[ExtractedPosting] = []
    unreadable = 0
    for job in page_data(body)["Jobs"]:
        if isinstance(job, dict) and job.get("IsInternal") is True:
            continue
        job_id = job.get("JobId") if isinstance(job, dict) else None
        title = _text(job.get("JobTitle")) if isinstance(job, dict) else None
        if type(job_id) is not int or job_id <= 0 or title is None:
            unreadable += 1
            continue
        posting = ExtractedPosting(
            external_id=str(job_id),
            url=f"https://{HOST}{DETAIL_PATH}{job_id}",
            title=title,
            location=_location(job),
            ats_type="paylocity",
            published_at=parse_timestamp(job.get("PublishedDate")),
        )
        posting.content_hash = posting_hash(posting)
        postings.append(posting)
    return postings, unreadable


def read_detail(body: str, listing: ExtractedPosting) -> ExtractedPosting:
    """The posting's text from its page's schema.org JobPosting."""
    for node in jsonld.job_postings(body):
        description = strip_html(
            node.get("description") if isinstance(node.get("description"), str) else None
        )
        if description:
            result = listing.model_copy(
                update={
                    "description_raw": description,
                    "published_at": listing.published_at or parse_timestamp(node.get("datePosted")),
                }
            )
            result.content_hash = posting_hash(result)
            return result
    raise PaylocityBoardError("Paylocity job page has no JobPosting description")


@dataclass
class PaylocityExtractor:
    """One list request per board; descriptions from job pages, a few per crawl."""

    ats: str = "paylocity"

    def board_url(self, company_slug: str) -> str:
        return f"https://{HOST}{BOARD_PATH}{board_id(company_slug)}"

    def parse(self, body: str, company_slug: str) -> list[ExtractedPosting]:
        postings, _ = parse_list(body, company_slug)
        return postings

    async def collect(self, fetcher: PoliteFetcher, company_slug: str) -> BoardPages:
        """Read the whole list, or raise: a partial list would close live postings."""
        url = self.board_url(company_slug)
        response = await fetcher.fetch(url)
        pages = BoardPages(waited_seconds=response.waited)
        if not response.ok:
            raise PaylocityBoardError(f"{url}: HTTP {response.status}")
        postings, unreadable = parse_list(response.text, company_slug)
        pages.bodies.append(response.text)
        pages.postings.extend(postings)
        # A skipped job is not proof that an unseen posting closed.
        pages.truncated = unreadable > 0
        log.info("paylocity_board_read", company=company_slug, postings=len(postings))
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
            board_error=PaylocityBoardError,
        )


def detail_url_for(company_slug: str, item: ExtractedPosting) -> str:
    """The job's own page, refused unless it is a Paylocity job page."""
    parsed = urlparse(item.url)
    job_id = parsed.path.removeprefix(DETAIL_PATH)
    if parsed.scheme != "https" or parsed.hostname != HOST or not job_id.isdigit():
        raise PaylocityBoardError("posting is not a Paylocity job page")
    return item.url


def slug_for(url: str) -> str | None:
    """The board id for a Paylocity board URL, or None.

    Only a board link names a board; a job link carries the job's id alone.
    """
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or host != HOST:
        return None
    if not parsed.path.lower().startswith(BOARD_PATH.lower()):
        return None
    candidate = parsed.path[len(BOARD_PATH) :].split("/", 1)[0].lower()
    return candidate if BOARD_ID_RE.fullmatch(candidate) else None
