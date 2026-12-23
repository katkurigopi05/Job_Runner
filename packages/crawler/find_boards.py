"""Company name in, job board out.

Distinct from `resolve.py`, which takes an aggregator's link to a posting
and finds the employer's real form behind it. This starts from nothing but
a name.

`POST /detect` classifies a URL you already have. This answers the question
the owner actually asks: *here are 400 companies in the Bay Area — which of
them are hiring?* Nothing in the project could do that. The registry had to be
written by hand, one careers URL at a time, which is why it sat at 29 entries
for so long.

**How a name becomes a board.** Every ATS this project crawls addresses a
company by a slug in a URL — `boards-api.greenhouse.io/v1/boards/{slug}/jobs`
and so on. So a name is turned into a handful of plausible slugs, each is
tried against each vendor, and a company *resolves* when a board answers and
lists at least one posting. Nothing is inferred: a board either responded with
jobs or it did not.

**Why "at least one posting" and not "the board exists".** Greenhouse answers
200 with an empty list for slugs that were never anyone's. Treating existence
as success fills the registry with boards that parse to nothing on every cycle
forever, which is precisely the failure `make validate-seeds` was written to
clean up after — 21 of the original 50 entries turned out to be exactly that.

**Politeness is not optional and not reimplemented here.** Every request goes
through `PoliteFetcher`, so robots.txt and the per-host floor apply the same
as they do in a crawl. The four ATS API hosts sit at the 2s shared floor
(§2.6 as amended), and probing stays serialized *within* each host.

**Across hosts it is not.** This paragraph used to end "there is no version of
this that is faster and still within the rules", and that was wrong — it read
§2.6 as one global budget when the rule is written per host. Probing the four
vendors one after another paid the *sum* of four independent floors while
three of the four hosts sat idle. A 60-company sample spent 792s waiting,
spread as workable 361s, greenhouse 160s, ashby 136s, lever 135s; the slowest
host alone is 361s. `resolve_one` now fans out across vendors, so a company
costs the maximum rather than the total, and the owner's 3,802-row CSV went
from roughly 16 hours to roughly 4.

Nothing was relaxed to get that. Each host still refuses to be touched inside
its own floor, a 429 still backs that host off for everyone, and
`tests/test_ratelimit_concurrency.py` establishes that the limiter holds under
exactly this access pattern — written before the fan-out, to check rather than
assume.

The slug-validation idea, and the observation that a board with zero jobs is
not a resolution, are both from `santifer/career-ops`'s `discover-ats.mjs`
(MIT). See `docs/REFERENCE.md` §7.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import NamedTuple
from urllib.parse import urljoin, urlparse

import structlog

from packages.ats.registry import detect_ats
from packages.crawler import handoff
from packages.crawler.discover import slug_from_ats_url
from packages.crawler.extract import ExtractedPosting, extractor_for
from packages.crawler.fetch import Blocked, PoliteFetcher, fetch_log_host
from packages.crawler.job_systems import network_board, other_job_system
from packages.crawler.jsonld import job_postings
from packages.crawler.resolve import find_embedded

log = structlog.get_logger(__name__)


#: Hosts whose URLs are not evidence about anything. A real company list in
#: the wild had `google.com/search?q=site:acme.com+careers+jobs` in its careers
#: column for 3,864 of 3,869 rows — someone generated a search link per
#: company rather than finding the page. Following those would be a robots
#: violation and would learn nothing.
_NON_EVIDENCE_HOSTS = (
    "google.com",
    "bing.com",
    "duckduckgo.com",
    "search.yahoo.com",
    "linkedin.com",
)


def normalize_header(header: str) -> str:
    """`Company Name` and `Jobs/Careers URL` become `company_name`, `jobs_careers_url`.

    Spreadsheet headers are written for people. Matching them literally meant
    a file with `Company Name` fell through to the headerless path, which
    parsed the header row itself as a company.

    Lives here rather than in each reader because two copies drift, and
    `company_csv.py` needs the identical rule — a sheet it cannot match a
    column in is a sheet it refuses outright.
    """
    return re.sub(r"[^a-z0-9]+", "_", header.strip().lower()).strip("_")


def usable_url(url: str | None) -> str | None:
    """The URL if it could name a board, None if it is a search link.

    The test is on the parsed **hostname**, not the URL text. Matching the
    whole string dropped three kinds of legitimate URL: a tracking parameter
    (`?utm_source=google.com`), a referrer (`?ref=linkedin.com`), and a company
    whose own domain contains the word (`notgoogle.example`). A row rejected
    here is marked unusable by `company_csv.triage`, so a false positive
    silently discards a real careers page.
    """
    if not url:
        return None
    cleaned = url.strip()
    if not cleaned.lower().startswith(("http://", "https://")):
        return None
    try:
        hostname = urlparse(cleaned).hostname
    except ValueError:
        # `https://[` is an unterminated IPv6 literal and `urlparse` raises on
        # it. A company list is other people's typing, and `triage` reads
        # thousands of rows in a loop that catches nothing — so one malformed
        # cell would abort the sweep over every row after it.
        return None
    if hostname is None:
        return None
    # `google.com.` is the same host as `google.com` — the trailing dot is the
    # DNS root label, and browsers follow it. Compared unstripped it matches
    # nothing in the list, and this is the direction that costs something: a
    # search URL accepted as evidence, rather than a real page refused.
    hostname = hostname.rstrip(".")
    if any(hostname == host or hostname.endswith(f".{host}") for host in _NON_EVIDENCE_HOSTS):
        return None
    return cleaned


#: Characters permitted in a slug that will be interpolated into a URL. A
#: company name arrives from a CSV the owner did not necessarily write, so it
#: is untrusted input reaching a URL — the one place where "it is only a job
#: board" stops being a good enough reason to skip validation.
SLUG_RE = re.compile(r"^[A-Za-z0-9._-]+$")

#: Probed in this order. Greenhouse first because it is the largest and the
#: one whose fill path is proven here; Workable last because its widget
#: endpoint answers 200 with near-empty bodies for unknown accounts, so it
#: produces the most false starts.
VENDORS: tuple[str, ...] = ("greenhouse", "lever", "ashby", "workable")

#: Suffixes that are part of a legal name and never part of a board slug.
_NOISE = (
    "inc",
    "inc.",
    "llc",
    "ltd",
    "ltd.",
    "corp",
    "corp.",
    "corporation",
    "co",
    "co.",
    "company",
    "the",
    "labs",
    "technologies",
    "technology",
)


#: Companies resolved at once. Bounded only by politeness toward the
#: companies' *own* domains — one request each, so no host sees two — and by
#: local sockets. It cannot affect ATS pacing: those hosts are governed by the
#: rate limiter, which holds its floor however many coroutines are waiting.
DEFAULT_CONCURRENCY = 16


#: A first-word-only slug shorter than this is a fragment, not a company.
#: Three because two-letter slugs on a shared ATS host are overwhelmingly
#: already someone's, and a wrong board is worse here than a missed one: a
#: missed company is absent from the feed, while a wrong one puts another
#: employer's jobs in it under this company's name.
_MIN_FIRST_WORD = 3


def slug_candidates(name: str) -> list[str]:
    """Plausible board slugs for a company name, best guess first.

    Ashby slugs are case-sensitive (`AlephAlpha`, `DeepL`), so the original
    casing is kept as a candidate rather than lowercasing everything and
    quietly missing those boards.

    The first-word candidate is withheld when that word is too short to
    identify anyone — see `_MIN_FIRST_WORD`.
    """
    cleaned = re.sub(r"[^\w\s.-]", " ", name).strip()
    if not cleaned:
        return []

    words = [w for w in cleaned.split() if w]
    meaningful = [w for w in words if w.lower().strip(".") not in _NOISE] or words

    lowered = [w.lower() for w in meaningful]
    candidates = [
        "".join(lowered),  # "acmecorp"
        "-".join(lowered),  # "acme-corp"
    ]
    # "Acme Corp" → "acme", but only when the first word names the company.
    # `3 Data` produced the slug `3`, which is a real Greenhouse board
    # belonging to a healthcare provider, and `resolve_one` accepted it
    # because it answered with two live postings. Every check downstream
    # passed: the board exists, it is a board, it has jobs. Nothing anywhere
    # asks whether it is *this company's* board, so the registry would have
    # gained a row naming one employer and pointing at another — and the
    # crawler would then score that employer's postings as this one's.
    #
    # A short first word is the whole failure mode: it is a fragment rather
    # than an identity, and short slugs are exactly the ones already taken.
    # Nothing is lost for genuinely short names — `HP` reaches the same slug
    # through `"".join(lowered)` above.
    if len(lowered[0]) >= _MIN_FIRST_WORD:
        candidates.append(lowered[0])
    candidates.append("".join(meaningful))  # "AcmeCorp" — Ashby is case-sensitive

    seen: list[str] = []
    for candidate in candidates:
        stripped = candidate.strip("-.")
        if stripped and SLUG_RE.match(stripped) and stripped not in seen:
            seen.append(stripped)
    return seen


@dataclass(frozen=True)
class Resolved:
    """A company whose board answered with at least one open posting."""

    name: str
    ats: str
    slug: str
    board_url: str
    open_jobs: int
    #: Set only when actual board content names the candidate's website.
    confirmed_domain: str | None = None
    #: The lead read by the URL path; never set by a directory or name guess.
    source_url: str | None = None


BoardFilter = Callable[[Resolved], Awaitable[bool]]


@dataclass
class ResolveReport:
    resolved: list[Resolved] = field(default_factory=list)
    #: Names nothing answered for, with why. Reported rather than dropped: a
    #: company with a bespoke careers page is a real company we simply cannot
    #: reach yet, and silently losing it from a 400-row CSV hides that.
    unresolved: list[tuple[str, str]] = field(default_factory=list)
    #: Requests refused by robots.txt, kept apart from "not found" because
    #: they mean something entirely different about the company.
    blocked: list[tuple[str, str]] = field(default_factory=list)
    probes: int = 0

    def summary(self) -> str:
        return (
            f"{len(self.resolved)} resolved, {len(self.unresolved)} not found, "
            f"{len(self.blocked)} blocked, {self.probes} probes"
        )


async def _probe(
    fetcher: PoliteFetcher, vendor: str, slug: str
) -> tuple[int | None, str, str | None]:
    """Try one vendor and slug. Returns (job count, url, blocked reason)."""
    if vendor == "workday":
        postings, url, blocked, total = await _workday_probe(fetcher, slug)
        return total if postings is not None else None, url, blocked
    if vendor == "icims":
        from packages.crawler.icims import probe as icims_probe

        return await icims_probe(fetcher, slug)
    if vendor == "phenom":
        from packages.crawler.phenom import probe as phenom_probe

        return await phenom_probe(fetcher, slug)
    if vendor == "oracle":
        from packages.crawler.oracle import probe

        return await probe(fetcher, slug)
    if vendor == "rippling":
        return await _rippling_probe(fetcher, slug)
    postings, url, blocked = await fetch_board(fetcher, vendor, slug)
    return (None if postings is None else len(postings)), url, blocked


async def _rippling_probe(fetcher: PoliteFetcher, slug: str) -> tuple[int | None, str, str | None]:
    """The board's first page names its total; one request, not a full read."""
    from packages.crawler.rippling import RipplingExtractor, parse_page

    url = ""
    try:
        url = RipplingExtractor().board_url(slug)
        response = await fetcher.fetch(url)
        if not response.ok:
            return None, url, None
        rows, pages, total, _ = parse_page(response.text, slug)
        if pages == 1:
            # The whole board is on this page: count jobs, not job-location rows.
            return len({row.external_id for row in rows}), url, None
        # Several pages: the reported rows, which can count a job once per city.
        return total, url, None
    except Blocked as exc:
        return None, url, str(exc)
    except Exception as exc:  # noqa: BLE001 - one host cannot stop discovery
        log.debug("rippling_probe_failed", slug=slug, error=type(exc).__name__)
        return None, url, None


async def _workday_probe(
    fetcher: PoliteFetcher, slug: str
) -> tuple[list[ExtractedPosting] | None, str, str | None, int | None]:
    """One POST proves existence and reads the count, without a full crawl."""
    from packages.crawler.workday import PAGE_SIZE, WorkdayExtractor, parse_page

    url = ""
    try:
        endpoint = WorkdayExtractor().board_url(slug)
        host, _, site = slug.split("|")
        url = f"https://{host}/{site}"
        response = await fetcher.fetch(
            endpoint,
            method="POST",
            json={
                "appliedFacets": {},
                "limit": PAGE_SIZE,
                "offset": 0,
                "searchText": "",
            },
        )
        if not response.ok:
            return None, url, None, None
        postings, total = parse_page(response.text, host, site)
        if total is None or (total > 0 and not postings) or total < len(postings):
            return None, url, None, None
        return postings, url, None, total
    except Blocked as exc:
        return None, url, str(exc), None
    except Exception as exc:  # noqa: BLE001 - one host cannot stop discovery
        log.debug("workday_probe_failed", slug=slug, error=type(exc).__name__)
        return None, url, None, None


async def fetch_board(
    fetcher: PoliteFetcher, vendor: str, slug: str
) -> tuple[list[ExtractedPosting] | None, str, str | None]:
    """One board, parsed. Returns (postings, url, blocked reason).

    The postings rather than their count, for a caller that has to read them
    to decide whose board it is (`board_directory.confirms`). None when there
    is no board to read — an unknown vendor, a refusal, an error, a body that
    does not parse.
    """
    if vendor == "workday":
        postings, url, blocked, _ = await _workday_probe(fetcher, slug)
        return postings, url, blocked
    extractor = extractor_for(vendor)
    if extractor is None:
        return None, "", None

    from packages.crawler.html_board import HtmlBoardExtractor

    url = ""
    try:
        url = extractor.board_url(slug)
        if isinstance(extractor, HtmlBoardExtractor):
            pages = await extractor.collect(fetcher, slug)
            return pages.postings, url, None
        response = await fetcher.fetch(url)
    except Blocked as exc:
        return None, url, str(exc)
    except Exception as exc:  # noqa: BLE001 - one bad host must not stop the sweep
        log.debug("probe_failed", vendor=vendor, slug=slug, error=type(exc).__name__)
        return None, url, None

    if not response.ok:
        return None, url, None

    # Parsing rather than trusting the status: a 200 with an empty list is the
    # common answer for a slug that was never anyone's.
    try:
        postings = extractor.parse(response.text, slug)
    except Exception:  # noqa: BLE001 - a body we cannot parse is not a board
        return None, url, None

    if postings:
        handoff.keep(url, response)
    return postings, url, None


#: Board *roots*, as they appear in a company list. Deliberately separate
#: from `detect_ats` and `slug_from_ats_url`, which match a **posting** URL —
#: they need the `/jobs/{id}` tail and return None for a bare board. That is
#: right for their job (classifying a posting) and useless for this one: a
#: careers column holds `jobs.ashbyhq.com/ramp` far more often than it holds a
#: link to one specific role.
_BOARD_ROOT_RES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "greenhouse",
        re.compile(
            r"^https?://(?:www\.)?(?:job-)?boards\.greenhouse\.io/(?P<slug>[A-Za-z0-9._-]+)/?$",
            re.I,
        ),
    ),
    (
        # The embed forms: the iframe a company's own page usually shows, and
        # the script that writes it (`/js`). Three of 21 careers pages read
        # on 2026-10-19 loaded the script, and were recorded as naming no board.
        "greenhouse",
        re.compile(
            r"^https?://(?:job-)?boards\.greenhouse\.io/embed/job_board(?:/js)?"
            r"\?for=(?P<slug>[A-Za-z0-9._-]+)",
            re.I,
        ),
    ),
    (
        "lever",
        re.compile(
            r"^https?://jobs\.(?:eu\.)?lever\.co/(?P<slug>[A-Za-z0-9._-]+)/?$",
            re.I,
        ),
    ),
    (
        "ashby",
        re.compile(
            r"^https?://jobs\.ashbyhq\.com/(?P<slug>[A-Za-z0-9._-]+)/?$",
            re.I,
        ),
    ),
    (
        "workable",
        re.compile(
            r"^https?://(?:apply|jobs)\.workable\.com/(?P<slug>[A-Za-z0-9._-]+)/?$",
            re.I,
        ),
    ),
)


def board_root(url: str) -> tuple[str, str] | None:
    """`(vendor, slug)` when the URL is a board's front page."""
    # Read-only board recognition is deliberately independent of ATS form
    # detection: no Workday URL becomes supported by the apply path.
    from packages.crawler import (
        breezy,
        jazzhr,
        jobvite,
        oracle,
        paylocity,
        rippling,
        teamtailor,
    )
    from packages.crawler.workday import slug_for

    workday_slug = slug_for(url)
    if workday_slug:
        return "workday", workday_slug
    # Any page on a Breezy subdomain, or under a Rippling board, names the
    # board: a careers page links to one posting more often than to the list.
    for vendor, read in (
        ("breezy", breezy.slug_for),
        ("rippling", rippling.slug_for),
        ("paylocity", paylocity.slug_for),
        ("oracle", oracle.slug_for),
        ("jazzhr", jazzhr.slug_for),
        ("jobvite", jobvite.slug_for),
        ("teamtailor", teamtailor.slug_for),
    ):
        slug = read(url)
        if slug:
            return vendor, slug
    for vendor, pattern in _BOARD_ROOT_RES:
        match = pattern.match(url.strip())
        if match:
            slug = match.group("slug")
            if SLUG_RE.match(slug):
                return vendor, slug
    return None


#: Hrefs that look like a careers page. Deliberately generous about the words
#: and strict about the count: see `MAX_CAREERS_HOPS`.
_CAREERS_HREF_RE = re.compile(
    r"""href=["']([^"'#?]*(?:career|careers|jobs|join-us|joinus|work-with-us|
        open-roles|openings|opportunities)[^"']*)["']""",
    re.I | re.X,
)

#: Files, not pages. A careers link is matched by words in its address, and a
#: stylesheet at `.../wp-job-openings/assets/css/general.min.css` has them: on
#: 2026-10-19 one company's careers page was recorded as that file.
_FILE_PATH_RE = re.compile(
    r"\.(?:css|js|mjs|json|xml|png|jpe?g|gif|svg|webp|avif|ico|woff2?|ttf|eot|"
    r"pdf|docx?|zip|mp4|webm)$",
    re.I,
)

#: How many careers links to follow from a supplied page. **One.**
#:
#: Each hop is a second request to the *company's own host*, where §2.6's
#: ordinary 60s floor applies — the shared-API amendment covers multi-tenant ATS
#: endpoints, not `acme.com`. So the first hop costs a minute on that host, and
#: a second would cost another. Across thousands of distinct hosts those waits
#: overlap and cost nothing in aggregate; within one company they are the whole
#: duration of its discovery task.
#:
#: One hop is what the common shape needs: a home page linking to `/careers`,
#: with the board embedded there. A site that buries it deeper is reported
#: unresolved rather than paid for by a crawl.
MAX_CAREERS_HOPS = 1

#: Where a careers page usually is, tried in order when a site links none.
#: Each is a request to the company's own host, at §2.6's 60s floor, so the
#: list is short and stops at the first that exists. On a 40-company sample
#: of the owner's failed sheet, `/careers` and `/jobs` were the two that
#: answered; deeper guesses were not measured and are not tried.
COMMON_CAREERS_PATHS: tuple[str, ...] = ("/careers", "/jobs")

_CAREERS_ADDRESS_RE = re.compile(
    r"(?:^|[/.-])(?:career|careers|jobs|join-us|joinus|work-with-us|open-roles|openings)"
    r"(?:$|[/.?#-])",
    re.I,
)


def looks_like_careers(url: str) -> bool:
    """Whether a URL is itself a careers page: `acme.com/careers`, `jobs.acme.com`."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    first_label = host.split(".", 1)[0]
    return first_label in {"careers", "jobs"} or bool(_CAREERS_ADDRESS_RE.search(parsed.path))


#: Second-level labels under a two-letter country code that a company cannot
#: own on its own: `acme.co.uk` is a site, `co.uk` is not.
_SHARED_SECOND_LEVEL = frozenset({"co", "com", "org", "net", "ac", "gov", "edu"})


def site_of(host: str) -> str:
    """The part of a host a company owns: `careers.acme.com` is `acme.com`.

    Deliberately small rather than a public-suffix list: it only has to keep
    `careers.acme.com` together with `acme.com`, and `acme.co.uk` apart from
    `other.co.uk`. A host it gets wrong is followed or not, never fetched
    outside the floor.
    """
    labels = host.lower().rstrip(".").split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SHARED_SECOND_LEVEL:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def careers_links(html: str, base: str) -> list[str]:
    """Absolute, deduplicated careers-ish links from a page, in document order.

    The company's own site only, subdomains included: `careers.acme.com` and
    `jobs.acme.com` are where a careers page most often lives, and an exact
    host match skipped both. A careers link to another domain is usually the
    ATS itself — which `find_embedded` has already had its chance at, and
    `job_systems` names — or a job-board aggregator, and following either from
    here would fetch a host nobody decided to crawl.
    """
    try:
        base_host = (urlparse(base).hostname or "").lower()
    except ValueError:
        return []

    found: list[str] = []
    seen: set[str] = set()
    for href in _CAREERS_HREF_RE.findall(html):
        absolute = urljoin(base, href.strip())
        if not absolute.lower().startswith(("http://", "https://")):
            continue
        try:
            host = (urlparse(absolute).hostname or "").lower()
        except ValueError:
            continue
        if site_of(host) != site_of(base_host):
            continue
        if _FILE_PATH_RE.search(urlparse(absolute).path):
            continue
        key = absolute.rstrip("/").lower()
        if key in seen or key == base.rstrip("/").lower():
            continue
        seen.add(key)
        found.append(absolute)
    return found


@dataclass(frozen=True)
class SiteReading:
    """What a company's own site said: a board, or why it said nothing.

    The reason is kept because the misses are not one thing. On the owner's
    sheet a robots refusal, a dead site and a page with no board were all
    recorded as "did not lead to a supported board", and the 2026-10-05 retry
    found three sites readable again that all disallow us — not boardless.
    """

    board: tuple[str, str] | None = None
    #: robots.txt refused the page we needed.
    blocked: str | None = None
    #: The page could not be fetched: an exception type or an HTTP status.
    unreachable: str | None = None
    #: The company's own page was read.
    read: bool = False
    #: The careers page found on the company's site, after redirects.
    careers_page: str | None = None
    #: A job system the careers page is built on that is not a supported
    #: board (`job_systems`), and the link that named it.
    job_system: str | None = None
    job_system_url: str | None = None
    #: schema.org JobPostings on the careers page: jobs a bespoke reader could
    #: take (`jsonld.py`) where discovery takes none.
    structured_jobs: int = 0
    #: The usual careers addresses tried when the site linked none.
    tried: tuple[str, ...] = ()
    #: Every supported board a page named, as `vendor/slug`, when none of them
    #: was taken as this company's: a portfolio or aggregator page.
    boards_named: tuple[str, ...] = ()
    #: The multi-company job-board system the page is built on
    #: (`job_systems.NETWORK_BOARDS`).
    network_board: str | None = None

    @property
    def category(self) -> str:
        """Which fix a company that was not verified needs. One word each.

        `other_job_system` wants a reader for that system; `structured_jobs`
        the bespoke reader; `careers_page_unreadable`, `no_careers_page` and
        `multi_company_board` a person, or a correct URL on the sheet.
        `blocked` and `unreachable` are the site's answer, and stay as they
        are (§2.5).
        """
        if self.blocked:
            # Only a robots.txt that says no is the site's refusal. One that
            # could not be read at all is treated as a refusal too (RFC 9309),
            # and is nearly always a site that is down or gone: on the owner's
            # sheet, 678 of 739 "blocked" companies were connection errors and
            # timeouts, against 61 robots.txt files that disallowed us.
            return "blocked" if "disallow" in self.blocked.lower() else "unreachable"
        if self.unreachable:
            return "unreachable"
        if self.board:
            return "board_empty"
        if self.boards_named or self.network_board:
            return "multi_company_board"
        if self.job_system:
            return "other_job_system"
        if self.structured_jobs:
            return "structured_jobs"
        if self.careers_page:
            return "careers_page_unreadable"
        if self.read:
            return "no_careers_page"
        return "no_website"


async def from_url(
    url: str, fetcher: PoliteFetcher, *, follow_guessed_paths: bool = True
) -> SiteReading:
    """`(vendor, slug)` for a URL the owner supplied, or why there is none.

    Two shapes arrive in a company list, and they need different handling.

    **The URL is already a board** — `job-boards.greenhouse.io/acme`. The slug
    is right there, so nothing is guessed and nothing is fetched.

    **The URL is the company's own careers page** — `acme.com/careers`. Those
    pages are overwhelmingly a wrapper around a supported ATS, with the real
    form linked or embedded, so the page is fetched once and read for one.
    `find_embedded` already does exactly this for aggregator links; the
    problem is the same one, arriving from a spreadsheet instead.

    This is strictly better than guessing a slug from the name: `acme.com`
    might be `acmecorp`, `acme-inc`, or `getacme` on Greenhouse, and only the
    page knows which.
    """
    if board := board_named_by(url):
        return SiteReading(board=board)

    try:
        response = await fetcher.fetch(url)
    except Blocked as exc:
        log.info("careers_page_blocked", host=fetch_log_host(url))
        return SiteReading(blocked=str(exc))
    except Exception as exc:  # noqa: BLE001 - a careers page is a hint, not a dependency
        log.debug("careers_page_failed", host=fetch_log_host(url), reason=type(exc).__name__)
        return SiteReading(unreachable=type(exc).__name__)

    if not response.ok:
        return SiteReading(unreachable=f"HTTP {response.status}")

    base = response.final_url or response.url
    redirected_board = board_root(base)
    if redirected_board:
        return SiteReading(board=redirected_board, read=True, careers_page=base)
    home = _read_page(response.text, base)
    if home.board:
        return SiteReading(board=home.board, read=True)
    named, network = home.named, home.network

    # What the page itself shows, kept whatever happens next: a link to a job
    # system we cannot read, and jobs published as structured data.
    careers_page = response.url if looks_like_careers(response.url) else None
    system = other_job_system(response.text)
    structured = len(job_postings(response.text))

    # The supplied URL was a home page with no board on it. The board is
    # usually one link away — `/careers` — and following it is the difference
    # between resolving a company from evidence and falling back to guessing a
    # slug from its name. A site that links no careers page at all often has
    # one at the usual address, so those are tried, in order, until one exists.
    links = careers_links(response.text, base)[:MAX_CAREERS_HOPS]
    usual = follow_guessed_paths and not links and careers_page is None
    candidates = [urljoin(response.url, path) for path in COMMON_CAREERS_PATHS] if usual else links
    tried: list[str] = []
    hop_blocked: str | None = None
    for link in candidates:
        if usual:
            tried.append(link)
        try:
            page = await fetcher.fetch(link)
        except Blocked as exc:
            log.info("careers_page_blocked", host=fetch_log_host(link))
            # The careers page is where the board would be, so a refusal there
            # is a refusal of the answer, not a page that named nothing.
            hop_blocked = hop_blocked or str(exc)
            continue
        except Exception as exc:  # noqa: BLE001 - a careers page is a hint
            log.debug("careers_page_failed", host=fetch_log_host(link), reason=type(exc).__name__)
            continue
        if not page.ok:
            continue
        page_url = page.final_url or page.url
        linked_board = board_root(page_url)
        if linked_board:
            return SiteReading(board=linked_board, read=True, careers_page=page_url)
        said = _read_page(page.text, page_url)
        if said.board:
            log.info("board_found_via_careers_link", host=fetch_log_host(link))
            return SiteReading(board=said.board, read=True, careers_page=page.url)
        # The first careers page that exists is the company's. Its own links
        # outrank the home page's, which may be a footer to a sister company.
        careers_page = page.url
        system = other_job_system(page.text) or system
        structured = len(job_postings(page.text))
        named, network = said.named, said.network
        break
    if named or network:
        # A job system linked from a portfolio page is some other company's.
        system = None
    return SiteReading(
        blocked=hop_blocked,
        read=True,
        careers_page=careers_page,
        job_system=system[0] if system else None,
        job_system_url=system[1] if system else None,
        structured_jobs=structured,
        tried=tuple(tried) if careers_page is None else (),
        boards_named=named,
        network_board=network,
    )


#: Any supported-ATS URL as it appears in a page's markup — href, iframe src,
#: canonical link, or plain text. Deliberately host-only: what the path has to
#: look like is decided afterwards by `slug_from_ats_url` and `board_root`,
#: which are the two definitions already in the tree.
_ATS_URL_IN_PAGE_RE = re.compile(
    r"""https?://(?:www\.)?(?:
        (?:job-)?boards\.greenhouse\.io
        |jobs\.(?:eu\.)?lever\.co
        |jobs\.ashbyhq\.com
        |apply\.workable\.com
        |[a-z0-9-]+\.wd[0-9]+\.myworkdayjobs\.com
        |[a-z0-9-]+\.breezy\.hr
        |ats\.rippling\.com
        |recruiting\.paylocity\.com
        |[a-z0-9-]+\.applytojob\.com
        |jobs\.jobvite\.com
        |[a-z0-9.-]+\.teamtailor\.com
        |[a-z0-9.-]+\.oraclecloud\.com(?::443)?
    )/[^\s"'<>\\)\]]*""",
    re.I | re.X,
)


#: Punctuation markup puts right up against a URL. No slug ends in any of it.
_TRAILING_PUNCTUATION = "\".,;:'"


def _boards_in(html: str) -> list[tuple[str, str]]:
    """Every distinct supported board a page names: posting links first, then
    board front pages, each in document order.

    Two shapes count, and only the first one used to.

    **A link to one posting** — `boards.greenhouse.io/acmeco/jobs/9001`.
    `find_embedded`'s pattern reads those, because that is what `resolve.py`
    needs: it is answering "where does this job apply", and a board front page
    is not an answer to that.

    **A link to the board itself** — `boards.greenhouse.io/acmeco`, or the
    `embed/job_board?for=` iframe. This is the commoner shape by far on a
    company's own careers page, which links "View all openings" rather than one
    role, and it was not matched at all. The cost of missing it is not a
    failure to resolve: `resolve_one` falls through to *guessing slugs from the
    company name*, so a page that stated its board outright produced a guess —
    measured, `acme.example` naming `boards.greenhouse.io/acmeco` resolved as
    slug `acme`, which is a different company's board if it is anybody's.

    `resolve.py`'s posting-level regex is deliberately left alone. Loosening it
    would let the apply path claim an ATS for a page that only links a board,
    which its own docstring explains is how a worker ends up filling a form
    that is not there.
    """
    postings: list[tuple[str, str]] = []
    fronts: list[tuple[str, str]] = []
    for candidate in _ATS_URL_IN_PAGE_RE.findall(html):
        link = candidate.rstrip(_TRAILING_PUNCTUATION)
        root = board_root(link)
        if root:
            fronts.append(root)
            continue
        posting = find_embedded(link)
        if posting:
            vendor, slug = detect_ats(posting), slug_from_ats_url(posting)
            if vendor and slug and SLUG_RE.match(slug):
                postings.append((vendor, slug))
    return list(dict.fromkeys(postings + fronts))


def names_a_board(html: str) -> bool:
    """Whether a page names any supported board, before deciding whose it is."""
    return bool(_boards_in(html))


class _Page(NamedTuple):
    """What one page said about boards."""

    #: The company's own board, if the page named one.
    board: tuple[str, str] | None
    #: Every board the page named, as `vendor/slug`, when none was taken.
    named: tuple[str, ...] = ()
    #: The multi-company job-board system the page is built on.
    network: str | None = None


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _read_page(html: str, site_url: str) -> _Page:
    """The company's own board on a page, or what the page named instead.

    A page naming one company's board — however many of its jobs, on however
    many systems — names that company's board. A page naming several
    companies' boards is a portfolio or aggregator page, and the first board on
    it is nobody's in particular: GGV Capital's careers link went to a Getro
    board listing Ibotta, Brightwheel, Cyderes and Wiz, and discovery took
    Cyderes's Lever board for GGV's own and stored its postings under GGV
    (2026-10-19).

    One of several is taken only when its slug is the site's own name —
    `acme.com` naming `ashby/acme` beside a partner's board — because then the
    page and the company's address agree. Nothing is taken from a page built on
    a network board system (`job_systems.NETWORK_BOARDS`), whose first screen
    may show one company's jobs and still be a portfolio.
    """
    from packages.crawler.icims import from_page
    from packages.crawler.phenom import from_page as phenom_site
    from packages.crawler.teamtailor import custom_board_from_page

    if site := phenom_site(html, site_url):
        # The page is the site. Its jobs' `applyUrl` names the ATS that takes
        # applications (Cisco's names its Workday board on every job), which
        # is where a form is, not a second board to weigh against this one.
        return _Page(("phenom", site))
    boards = _boards_in(html)
    if host := custom_board_from_page(html, site_url):
        boards.append(("teamtailor", host))
    if origin := from_page(html, site_url):
        boards.append(("icims", origin))
    named = tuple(f"{vendor}/{slug}" for vendor, slug in boards)
    network = network_board(html)
    if network or not boards:
        return _Page(None, named, network)
    if len({_plain(slug) for _, slug in boards}) == 1:
        return _Page(boards[0])
    own = _plain(site_of(urlparse(site_url).hostname or "").split(".")[0])
    for board in boards:
        if _plain(board[1]) == own:
            return _Page(board)
    return _Page(None, named)


async def resolve_one(
    name: str,
    fetcher: PoliteFetcher,
    *,
    url: str | None = None,
    vendors: tuple[str, ...] = VENDORS,
    guess: bool = True,
) -> Resolved | tuple[str, str]:
    """Find one company's board. Returns a Resolved, or (name, reason).

    `resolve_site` without what the site showed.
    """
    outcome, _ = await resolve_site(name, fetcher, url=url, vendors=vendors, guess=guess)
    return outcome


def board_named_by(url: str) -> tuple[str, str] | None:
    """`(vendor, slug)` when the URL alone says which board it is. Nothing is fetched."""
    root = board_root(url)
    if root:
        return root
    # A link to one specific posting also names the board.
    vendor, slug = detect_ats(url), slug_from_ats_url(url)
    return (vendor, slug) if vendor and slug and SLUG_RE.match(slug) else None


async def resolve_site(
    name: str,
    fetcher: PoliteFetcher,
    *,
    url: str | None = None,
    vendors: tuple[str, ...] = VENDORS,
    guess: bool = True,
    accept: BoardFilter | None = None,
) -> tuple[Resolved | tuple[str, str], SiteReading]:
    """Find one company's board: a Resolved or (name, reason), and the site's reading.

    The reading is what discovery records on a company it could not verify:
    the careers page it found, the job system that page is built on, and
    which fix the company needs (`SiteReading.category`).

    A `url` from the company list is tried first and, when it yields a vendor
    and slug, is the only thing tried. That is the point: the URL is evidence
    and the name is a guess, so falling back to guessing after the evidence
    said something would be choosing the worse answer.

    It falls through to name-guessing only when the URL yields nothing at all
    — a dead link, a page with no ATS behind it, a robots refusal — and only
    when `guess` is set. `discover_company_job` turns it off for a company with
    a website: on the owner's sheet it found nothing such a company's own site
    had not, at ~10 shared-host probes each.

    `accept` may reject a resolved namesake. Directory/site/guess callers
    then continue their remaining candidates, respecting the existing guess
    policy. A rejection is not an empty or unreachable board.
    """
    blocked_reason: str | None = None
    reading = SiteReading()

    if url:
        reading = await from_url(url, fetcher)
        blocked_reason = reading.blocked
        if reading.board:
            vendor, slug = reading.board
            count, board_url, blocked = await _probe(fetcher, vendor, slug)
            if count:
                site_board = Resolved(
                    name=name,
                    ats=vendor,
                    slug=slug,
                    board_url=board_url,
                    open_jobs=count,
                    source_url=url,
                )
                if accept is None or await accept(site_board):
                    return site_board, reading
                reading = replace(reading, board=None)
            if blocked:
                blocked_reason = blocked
                reading = replace(reading, blocked=blocked)
                if vendor in {"jazzhr", "jobvite", "teamtailor"}:
                    return (name, f"blocked: {blocked}"), reading
            # A board named by the company's own page but listing nothing is
            # the clearest "not hiring" this tool can produce. Reported as
            # such rather than sending the name-guesser looking for a
            # different company that happens to share a word.
            elif count == 0:
                return (name, f"board found ({vendor}/{slug}) but it lists no open roles"), reading
            elif vendor == "workday" and count is None:
                reading = replace(
                    reading, unreachable="Workday board unreachable or invalid response"
                )

    if not guess:
        if blocked_reason:
            return (name, f"blocked: {blocked_reason}"), reading
        if reading.unreachable:
            return (
                name,
                (
                    f"its own site could not be fetched ({reading.unreachable}); "
                    "name-guessing is off for a company with a website"
                ),
            ), reading
        if not url:
            return (name, "no website to read, and name-guessing is off"), reading
        return (
            name,
            f"{unreadable_reason(reading)}; name-guessing is off for a company with a website",
        ), reading

    candidates = slug_candidates(name)
    if not candidates:
        return (name, "no usable slug could be derived from the name"), reading

    # One task per vendor, run together; the slugs *within* a vendor stay
    # sequential because they share that vendor's host and therefore its floor.
    #
    # This is where the sweep's wall clock lives, and it used to be a nested
    # sequential loop paying the *sum* of four independent floors. On a
    # 60-company sample that was 792s of waiting spread over four hosts —
    # workable 361s, greenhouse 160s, ashby 136s, lever 135s — where the
    # slowest host alone is 361s. Fanning out costs the maximum instead of the
    # total, which took the owner's 3,802-row CSV from ~16 hours to ~4.
    #
    # §2.6 is untouched by this and is the reason it works: the rule is
    # written per host, each host still refuses to be touched inside its own
    # floor, and `tests/test_ratelimit_concurrency.py` establishes that the
    # limiter holds that line under exactly this pattern. Concurrency across
    # hosts is not a way around the limit — running four hosts at their own
    # pace is what the limit already permits, and doing it one at a time was
    # simply leaving three of them idle.
    async def probe_vendor(vendor: str) -> tuple[Resolved | None, str | None]:
        refused: str | None = None
        for slug in candidates:
            count, url, blocked = await _probe(fetcher, vendor, slug)
            if blocked:
                refused = blocked
                continue
            if count:
                found = Resolved(name=name, ats=vendor, slug=slug, board_url=url, open_jobs=count)
                if accept is None or await accept(found):
                    return found, None
        return None, refused

    outcomes = await asyncio.gather(*(probe_vendor(vendor) for vendor in vendors))

    # The one cost, recorded rather than buried: the sequential version
    # stopped at the first vendor that answered, and a fan-out cannot — all
    # four are probed even when greenhouse resolves. That is roughly 10% of
    # companies (the share that resolve at all) making up to three probes they
    # previously skipped. It buys no wall clock, since those hosts run in
    # parallel anyway, and it stays inside every floor; it is simply more
    # requests. Judged worth it because the alternative is cancelling
    # in-flight probes on first success, which makes the winner depend on
    # which host answered fastest rather than on `vendors` order — and a
    # registry whose rows change between identical runs is a worse problem
    # than a few extra polite requests.
    #
    # Resolved in `vendors` order, not in whichever finished first. Two
    # vendors can both answer for one name — a company that moved ATS and left
    # the old board up — and the sequential version returned the earlier
    # vendor. Preserving that keeps the result deterministic across runs, which
    # a registry written from it depends on.
    for found, refused in outcomes:
        if refused and not blocked_reason:
            blocked_reason = refused
        if found is not None:
            return found, reading

    if blocked_reason:
        return (name, f"blocked: {blocked_reason}"), replace(reading, blocked=blocked_reason)
    return (name, "no board found on any supported ATS"), reading


def unreadable_reason(reading: SiteReading) -> str:
    """What a company's own site showed when it named no supported board.

    Said in terms of the fix: the job system to write a reader for, the jobs
    a bespoke reader could take, the page a person should look at, or that no
    careers page exists where one usually is.
    """
    page = reading.careers_page
    if reading.boards_named or reading.network_board:
        return _multi_company_reason(reading)
    if reading.job_system:
        where = f"careers page {page}" if page else "its site"
        return (
            f"{where} uses {reading.job_system} ({reading.job_system_url}), "
            "which is not a supported board yet"
        )
    if reading.structured_jobs:
        jobs = reading.structured_jobs
        return (
            f"careers page {page} lists {jobs} job{'' if jobs == 1 else 's'} as structured "
            "data, which discovery does not read yet"
        )
    if page:
        return f"careers page {page} names no supported board or job system"
    tried = " and ".join(urlparse(link).path for link in reading.tried)
    if tried:
        return f"no careers page found: its site links none, and {tried} do not exist"
    return "its own site names no supported board and links no careers page"


def _multi_company_reason(reading: SiteReading) -> str:
    """Why a page naming several companies' boards named none of them."""
    where = f"careers page {reading.careers_page}" if reading.careers_page else "its site"
    named = reading.boards_named
    listing = ", ".join(named[:3]) + (f" and {len(named) - 3} more" if len(named) > 3 else "")
    if reading.network_board:
        head = f"{where} is a {reading.network_board} job board for several companies"
        head += f", listing {listing}" if named else ""
    else:
        companies = len({_plain(board.split("/", 1)[1]) for board in named})
        head = f"{where} lists jobs from {companies} different companies' boards ({listing})"
    return f"{head}, so none is taken as this company's own"


async def resolve_all(
    names: list[str] | list[tuple[str, str | None]],
    fetcher: PoliteFetcher | None = None,
    *,
    vendors: tuple[str, ...] = VENDORS,
    on_result: object = None,
    concurrency: int = DEFAULT_CONCURRENCY,
) -> ResolveReport:
    """Resolve a list of company names, or (name, url) pairs.

    Accepts both shapes because a company list arrives either way: a bare
    column of names, or names beside the careers URLs someone already
    collected. The pair form resolves far more of them — see `from_url`.

    **Companies run concurrently, and that is not a way around §2.6.** This
    was sequential, on the reasoning that concurrency "would spend its time
    queued behind the same 2s floor". That is true of the ATS probes and false
    of everything else a company costs: `from_url` fetches the company's *own*
    domain, and 3,802 companies are 3,802 distinct hosts with no shared floor
    between them. Serialising those meant the four ATS hosts sat idle waiting
    on one careers page at a time — including the ~15% that time out.

    The shared hosts are still governed entirely by the limiter, which holds
    its floor no matter how many coroutines ask (see
    `tests/test_ratelimit_concurrency.py`). Raising `concurrency` cannot make
    the crawler poll any ATS faster; it only stops it idling between probes.

    Results are collected in input order even though they finish out of
    order, so a registry written from two identical runs is identical.
    `on_result` still fires as each lands, because it is a progress display.
    """
    active = fetcher or PoliteFetcher()
    report = ResolveReport()

    entries: list[tuple[str, str | None]] = []
    for entry in names:
        stripped, url = (entry, None) if isinstance(entry, str) else entry
        stripped = stripped.strip()
        if stripped:
            entries.append((stripped, url))

    limit = asyncio.Semaphore(max(1, concurrency))

    async def run(index: int, name: str, url: str | None) -> tuple[int, object]:
        async with limit:
            return index, await resolve_one(name, active, url=url, vendors=vendors)

    outcomes: list[object] = [None] * len(entries)
    tasks = [run(i, name, url) for i, (name, url) in enumerate(entries)]

    for finished in asyncio.as_completed(tasks):
        index, outcome = await finished
        outcomes[index] = outcome
        if callable(on_result):
            on_result(entries[index][0], outcome)

    for outcome in outcomes:
        report.probes += 1
        if isinstance(outcome, Resolved):
            report.resolved.append(outcome)
        elif isinstance(outcome, tuple) and outcome[1].startswith("blocked:"):
            report.blocked.append(outcome)
        elif isinstance(outcome, tuple):
            report.unresolved.append(outcome)

    log.info("resolve_complete", summary=report.summary())
    return report
