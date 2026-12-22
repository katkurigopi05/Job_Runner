"""Turn a career page into postings.

Greenhouse publishes a JSON board API, which is both kinder to the site and
far more stable than scraping rendered HTML — one request returns the whole
board instead of one per posting. Adapters that have no such API fall back to
HTML parsing.

Extraction never invents. A field the source did not provide comes back None
rather than guessed, for the same reason the résumé parser works that way:
downstream matching and tailoring treat these as facts.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Protocol

import structlog
import yaml
from pydantic import BaseModel, Field

from packages.ats.registry import detect_ats
from packages.core.schemas_search import EmploymentType, WorkArrangement

log = structlog.get_logger(__name__)

_WS_RE = re.compile(r"[ \t]+")


class ExtractedPosting(BaseModel):
    """One posting, as the board reported it."""

    external_id: str
    url: str
    title: str | None = None
    location: str | None = None
    listed_location: str | None = None
    source_locations: list[dict[str, Any]] = Field(default_factory=list)
    description_raw: str | None = None
    ats_type: str | None = None
    work_arrangement: WorkArrangement | None = None
    work_arrangement_conflict: bool = False
    employment_type: EmploymentType | None = None
    #: When the source says the posting went up. None when the board does not
    #: say — which is a fact worth keeping, not a reason to substitute now().
    published_at: datetime | None = None
    #: A source's age lower bound (e.g. Workday's "Posted 30+ Days Ago").
    #: Used for retention without inventing an exact publication timestamp.
    minimum_age_days: int | None = None
    #: Hash of the fields that matter, for change detection per posting.
    content_hash: str = ""


class PostingExtractor(Protocol):
    ats: str

    def board_url(self, company_slug: str) -> str: ...

    def parse(self, body: str, company_slug: str) -> list[ExtractedPosting]: ...


class _TextExtractor(HTMLParser):
    """Collect the visible text of an HTML fragment.

    The stdlib tokenizer rather than tag regexes, because a regex cannot know
    it is inside <script>: tracking code and stylesheet rules were landing in
    description_raw as if a human had written them. That text feeds embeddings
    and the fabrication guard, so junk in it is not cosmetic.
    """

    #: Elements whose contents are code, not prose.
    SKIP = frozenset({"script", "style", "noscript", "template", "svg"})

    #: Elements that end a line. Opening tags break too — a description that
    #: omits its closing </p> should not weld two paragraphs into one word.
    BLOCK = frozenset(
        {
            "p", "div", "br", "li", "ul", "ol", "tr", "table", "section",
            "article", "header", "footer", "blockquote", "pre", "hr",
            "h1", "h2", "h3", "h4", "h5", "h6",
        }
    )  # fmt: skip

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self._skipping += 1
        elif tag in self.BLOCK:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self._skipping = max(0, self._skipping - 1)
        elif tag in self.BLOCK:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self._parts.append(data)

    @property
    def text(self) -> str:
        return "".join(self._parts)


#: A second pass is needed because some boards send HTML that is *escaped*.
#: Greenhouse's `content` field is the common case: it arrives as
#: `&lt;p&gt;...`, and `convert_charrefs=True` turns those entities into real
#: tags while emitting them as text — so one pass converts entities into
#: markup instead of into prose, and returns `<p>...` looking like a job
#: description. That is what 8,427 Greenhouse postings were stored as, and it
#: reached the embeddings, the matched/missing term lists, and the job
#: description handed to the tailoring model.
#:
#: Bounded rather than `while`: a pathological input must not spin, and no
#: real posting is encoded more than twice.
MAX_STRIP_PASSES = 3

#: Cheap "does this still look like markup" test. Only decides whether to run
#: another pass — the parser does the actual work.
_TAGGISH_RE = re.compile(r"<\s*/?\s*[a-zA-Z][^>]*>")


def _one_pass(raw: str) -> str:
    parser = _TextExtractor()
    parser.feed(raw)
    parser.close()
    return parser.text


def strip_html(raw: str | None) -> str | None:
    """Plain text from an HTML fragment, whitespace normalized.

    Runs until the text stops looking like markup, because escaped HTML needs
    two passes: one to turn entities into tags, one to turn tags into prose.
    """
    if not raw:
        return None

    text = raw
    for _ in range(MAX_STRIP_PASSES):
        extracted = _one_pass(text)
        if extracted == text or not _TAGGISH_RE.search(extracted):
            text = extracted
            break
        text = extracted

    text = _WS_RE.sub(" ", text)
    lines = [line.strip() for line in text.splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    return cleaned or None


def parse_timestamp(value: Any) -> datetime | None:
    """A source timestamp, in whatever shape the board reports it.

    Greenhouse sends ISO 8601 with an offset; Lever sends epoch milliseconds.
    Anything unrecognized returns None rather than a guess: a wrong publication
    date makes the lag measurement lie, and a missing one is honest.
    """
    if value is None:
        return None

    if isinstance(value, int | float):
        # Milliseconds if it is far too large to be seconds.
        seconds = value / 1000 if value > 10_000_000_000 else float(value)
        try:
            return datetime.fromtimestamp(seconds, UTC)
        except (OverflowError, OSError, ValueError):
            return None

    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)

    return None


_WORK_ARRANGEMENTS: dict[str, WorkArrangement] = {
    "remote": "remote",
    "hybrid": "hybrid",
    "onsite": "onsite",
}
_EMPLOYMENT_TYPES: dict[str, EmploymentType] = {
    "fulltime": "full_time",
    "parttime": "part_time",
    "contract": "contract",
    "contractor": "contract",
    "intern": "internship",
    "internship": "internship",
}


def _label_key(value: object) -> str:
    return re.sub(r"[-_\s]+", "", value.casefold()) if isinstance(value, str) else ""


def workplace_label(value: object) -> WorkArrangement | None:
    return _WORK_ARRANGEMENTS.get(_label_key(value))


def employment_label(value: object) -> EmploymentType | None:
    labels = value if isinstance(value, list) else [value]
    mapped = {_EMPLOYMENT_TYPES.get(_label_key(label)) for label in labels}
    return mapped.pop() if len(mapped) == 1 else None


def posting_hash(posting: ExtractedPosting) -> str:
    from packages.crawler.fetch import content_hash

    source_location_facts = [
        (office.get("raw"), office.get("country_code"), office.get("source_remote"))
        for office in posting.source_locations
    ]
    return content_hash(
        "\x1f".join(
            [
                posting.external_id,
                posting.title or "",
                posting.location or "",
                posting.description_raw or "",
                *(["work_arrangement_conflict"] if posting.work_arrangement_conflict else []),
                *(
                    [json.dumps([posting.work_arrangement, posting.employment_type])]
                    if posting.work_arrangement or posting.employment_type
                    else []
                ),
                *(
                    [json.dumps(source_location_facts, sort_keys=True)]
                    if source_location_facts
                    else []
                ),
            ]
        )
    )


class GreenhouseExtractor:
    """Reads the public Greenhouse board API.

    `?content=true` returns full descriptions in the same call, so a whole
    board costs one request rather than one per posting.
    """

    ats = "greenhouse"

    BOARD_URL = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"

    def board_url(self, company_slug: str) -> str:
        return self.BOARD_URL.format(slug=company_slug)

    #: The board URL every Greenhouse posting has, whatever the employer's
    #: `absolute_url` points at. Slug and id are both in hand here, so this is
    #: always constructible without a fetch.
    CANONICAL_URL = "https://job-boards.greenhouse.io/{slug}/jobs/{job_id}"

    def _reachable_url(self, absolute_url: object, company_slug: str, job_id: object) -> str:
        """A URL the worker can actually drive.

        `absolute_url` is whatever the employer configured, and it is not
        always a board: Stripe returns `stripe.com/jobs/search?gh_jid=<id>` for
        all 635 of its postings. `detect_ats` claims none of those, the worker
        routes by URL, and so a board we poll first-hand produced postings that
        could only ever fail as `unsupported_site`.

        Kept as written whenever an adapter claims it — most employers leave it
        pointing at the board, and the employer's own URL is the friendlier one
        for a human opening it from the dashboard.
        """
        canonical = self.CANONICAL_URL.format(slug=company_slug, job_id=job_id)
        if not isinstance(absolute_url, str) or not absolute_url:
            return canonical

        if detect_ats(absolute_url) is None:
            log.info(
                "posting_url_resolved_to_board",
                company=company_slug,
                job_id=str(job_id),
            )
            return canonical

        return absolute_url

    def parse(self, body: str, company_slug: str) -> list[ExtractedPosting]:
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            log.warning("greenhouse_board_not_json", company=company_slug)
            return []

        jobs: list[dict[str, Any]] = payload.get("jobs") or []
        postings: list[ExtractedPosting] = []

        for job in jobs:
            job_id = job.get("id")
            if job_id is None:
                continue

            location = None
            raw_location = job.get("location")
            if isinstance(raw_location, dict):
                location = raw_location.get("name") or None
            elif isinstance(raw_location, str):
                location = raw_location or None

            posting = ExtractedPosting(
                external_id=str(job_id),
                url=self._reachable_url(job.get("absolute_url"), company_slug, job_id),
                title=job.get("title") or None,
                location=location,
                description_raw=strip_html(job.get("content")),
                ats_type=self.ats,
                published_at=parse_timestamp(job.get("first_published") or job.get("updated_at")),
            )
            posting.content_hash = posting_hash(posting)
            postings.append(posting)

        return postings


def _lever_location(categories: object) -> str | None:
    """Every location a Lever posting is open in, not just the first.

    Lever puts a single primary city in `categories.location` and the full set
    in `categories.allLocations`. Reading only the former hides every other
    eligible location from the hard filters — and hard filters *exclude*, so
    the mistake is silent: a role open in Paris and Milan looks Paris-only, and
    a Milan search drops it without ever reporting a reason.

    Real on this registry, not hypothetical: six of Qonto's 38 postings carry a
    second location our filters could not see.

    Found in `santifer/career-ops` (MIT), `providers/lever.mjs` — see
    docs/REFERENCE.md §7.
    """
    if not isinstance(categories, dict):
        return None

    primary = categories.get("location")
    extra = categories.get("allLocations")

    found: list[str] = []
    candidates = [primary, *(extra if isinstance(extra, list) else [])]
    for value in candidates:
        if not isinstance(value, str):
            continue
        cleaned = value.strip()
        # Case-insensitive dedupe: Lever repeats the primary inside
        # allLocations, and "Paris; Paris" reads as a data error.
        if cleaned and not any(cleaned.lower() == seen.lower() for seen in found):
            found.append(cleaned)

    return "; ".join(found) or None


class LeverExtractor:
    """Reads the public Lever postings API.

    `?mode=json` returns every posting with its full description in one call,
    the same shape of bargain Greenhouse's `content=true` makes.
    """

    ats = "lever"

    BOARD_URL = "https://api.lever.co/v0/postings/{slug}?mode=json"

    def board_url(self, company_slug: str) -> str:
        return self.BOARD_URL.format(slug=company_slug)

    def parse(self, body: str, company_slug: str) -> list[ExtractedPosting]:
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            log.warning("lever_board_not_json", company=company_slug)
            return []

        # Lever returns a bare list, not an object with a "jobs" key.
        if not isinstance(payload, list):
            log.warning("lever_board_unexpected_shape", company=company_slug)
            return []

        postings: list[ExtractedPosting] = []
        for job in payload:
            if not isinstance(job, dict):
                continue
            job_id = job.get("id")
            if not job_id:
                continue

            categories = job.get("categories")
            location = _lever_location(categories)

            # `description` is the opening blurb; `lists` carries the bullets
            # and `additional` the closing. Dropping the last two would hand
            # the matcher a posting stripped of its actual requirements.
            body_parts = [job.get("description") or ""]
            for block in job.get("lists") or []:
                if isinstance(block, dict):
                    body_parts.append(block.get("text") or "")
                    body_parts.append(block.get("content") or "")
            body_parts.append(job.get("additional") or "")

            posting = ExtractedPosting(
                external_id=str(job_id),
                url=job.get("hostedUrl")
                or job.get("applyUrl")
                or f"https://jobs.lever.co/{company_slug}/{job_id}",
                title=job.get("text") or None,
                location=location,
                description_raw=strip_html("\n".join(p for p in body_parts if p)),
                ats_type=self.ats,
                work_arrangement=workplace_label(job.get("workplaceType")),
                employment_type=employment_label(
                    categories.get("commitment") if isinstance(categories, dict) else None
                ),
                published_at=parse_timestamp(job.get("createdAt")),
            )
            posting.content_hash = posting_hash(posting)
            postings.append(posting)

        return postings


class AshbyExtractor:
    """Reads the public Ashby job-board API.

    `includeCompensation=true` is not requested: salary is not scored, and
    asking for less is the cheaper call.
    """

    ats = "ashby"

    BOARD_URL = "https://api.ashbyhq.com/posting-api/job-board/{slug}"

    def board_url(self, company_slug: str) -> str:
        return self.BOARD_URL.format(slug=company_slug)

    def parse(self, body: str, company_slug: str) -> list[ExtractedPosting]:
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            log.warning("ashby_board_not_json", company=company_slug)
            return []
        if not isinstance(payload, dict):
            log.warning("ashby_board_unexpected_shape", company=company_slug)
            return []

        postings: list[ExtractedPosting] = []
        for job in payload.get("jobs") or []:
            if not isinstance(job, dict):
                continue
            job_id = job.get("id")
            if not job_id:
                continue

            posting = ExtractedPosting(
                external_id=str(job_id),
                url=job.get("jobUrl")
                or job.get("applyUrl")
                or f"https://jobs.ashbyhq.com/{company_slug}/{job_id}",
                title=job.get("title") or None,
                location=job.get("location") or None,
                # descriptionHtml when present, descriptionPlain otherwise —
                # a board that sends only plain text is not an empty posting.
                description_raw=strip_html(job.get("descriptionHtml"))
                or (job.get("descriptionPlain") or "").strip(),
                ats_type=self.ats,
                work_arrangement=(
                    "remote"
                    if job.get("workplaceType") is None and job.get("isRemote") is True
                    else workplace_label(job.get("workplaceType"))
                ),
                employment_type=employment_label(job.get("employmentType")),
                published_at=parse_timestamp(job.get("publishedAt") or job.get("updatedAt")),
            )
            posting.content_hash = posting_hash(posting)
            postings.append(posting)

        return postings


class WorkableExtractor:
    """Reads Workable's public widget API.

    `?details=true` returns every open posting with its full description in one
    call — the same bargain Greenhouse's `content=true` and Lever's `mode=json`
    make.

    Two shapes differ from the others and both matter:

    The `url` field points at `apply.workable.com/j/<shortcode>` — no company
    segment. The adapter's URL pattern requires one
    (`apply.workable.com/<company>/j/<id>`), so a posting stored with the bare
    form would not route to an adapter when it came time to apply. The company
    form is reconstructed rather than trusted.

    Location arrives split across `city`, `state`, and `country` rather than as
    one string. Joining them is not cosmetic: the search filters match on
    location text, and a posting whose location is only "Amsterdam" fails a
    filter for the Netherlands.
    """

    ats = "workable"

    BOARD_URL = "https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true"

    def board_url(self, company_slug: str) -> str:
        return self.BOARD_URL.format(slug=company_slug)

    def parse(self, body: str, company_slug: str) -> list[ExtractedPosting]:
        try:
            payload = json.loads(body)
        except json.JSONDecodeError:
            log.warning("workable_board_not_json", company=company_slug)
            return []

        if not isinstance(payload, dict):
            log.warning("workable_board_unexpected_shape", company=company_slug)
            return []

        jobs = payload.get("jobs") or []
        postings: list[ExtractedPosting] = []

        for job in jobs:
            if not isinstance(job, dict):
                continue
            shortcode = job.get("shortcode")
            if not shortcode:
                continue

            location = ", ".join(
                part for part in (job.get("city"), job.get("state"), job.get("country")) if part
            )

            posting = ExtractedPosting(
                external_id=str(shortcode),
                # Reconstructed with the company segment — see the docstring.
                url=f"https://apply.workable.com/{company_slug}/j/{shortcode}/",
                title=job.get("title") or None,
                location=location or None,
                description_raw=strip_html(job.get("description")),
                ats_type=self.ats,
                published_at=parse_timestamp(job.get("published_on") or job.get("created_at")),
            )
            posting.content_hash = posting_hash(posting)
            postings.append(posting)

        return postings


#: The board APIs, whose URL is derivable from a company slug. Callers that
#: iterate this — `scripts/adhoc/find_sde_roles.py`, the registry-parity test —
#: mean exactly these. `jsonld` has no slug rule and is deliberately not in
#: here; `extractor_for` below is where it is reached.
EXTRACTORS: dict[str, PostingExtractor] = {
    GreenhouseExtractor.ats: GreenhouseExtractor(),
    LeverExtractor.ats: LeverExtractor(),
    AshbyExtractor.ats: AshbyExtractor(),
    WorkableExtractor.ats: WorkableExtractor(),
}


#: A bespoke careers page read through its schema.org data. Deliberately kept
#: out of `EXTRACTORS`: it takes a page URL where the four take a slug, so a
#: caller that iterates the board APIs and builds a URL from a slug would ask
#: it the one question it cannot answer.
#:
#: Imported on first use rather than at module scope because
#: `packages.crawler.jsonld` imports this module — at module scope the cycle
#: would break whichever of the two was imported first.
JSONLD_ATS = "jsonld"

_jsonld_extractor: PostingExtractor | None = None


#: Boards read with a list plus job pages (`crawler.details`), created on
#: first use: each module imports this one. Kept out of `EXTRACTORS`, whose
#: callers iterate slug-to-JSON board APIs.
#:
#: Workday is one of them. It used to be added to `EXTRACTORS` on first use,
#: so what that dict held depended on what had run before: a test that read a
#: Workday board earlier in the run made `test_board_shape` demand a board
#: shape Workday's POST endpoint does not have (CI, 2026-11-02).
_DETAIL_BOARDS: dict[str, PostingExtractor] = {}


def _detail_board(ats: str) -> PostingExtractor | None:
    if ats not in _DETAIL_BOARDS:
        if ats == "workday":
            from packages.crawler.workday import WorkdayExtractor

            _DETAIL_BOARDS[ats] = WorkdayExtractor()
        elif ats == "icims":
            from packages.crawler.icims import IcimsExtractor

            _DETAIL_BOARDS[ats] = IcimsExtractor()
        elif ats == "phenom":
            from packages.crawler.phenom import PhenomExtractor

            _DETAIL_BOARDS[ats] = PhenomExtractor()
        elif ats == "oracle":
            from packages.crawler.oracle import OracleExtractor

            _DETAIL_BOARDS[ats] = OracleExtractor()
        elif ats == "breezy":
            from packages.crawler.breezy import BreezyExtractor

            _DETAIL_BOARDS[ats] = BreezyExtractor()
        elif ats == "rippling":
            from packages.crawler.rippling import RipplingExtractor

            _DETAIL_BOARDS[ats] = RipplingExtractor()
        elif ats == "paylocity":
            from packages.crawler.paylocity import PaylocityExtractor

            _DETAIL_BOARDS[ats] = PaylocityExtractor()
        elif ats in {"jazzhr", "jobvite", "teamtailor"}:
            from packages.crawler.jazzhr import JazzHRExtractor
            from packages.crawler.jobvite import JobviteExtractor
            from packages.crawler.teamtailor import TeamtailorExtractor

            _DETAIL_BOARDS[ats] = {
                "jazzhr": JazzHRExtractor,
                "jobvite": JobviteExtractor,
                "teamtailor": TeamtailorExtractor,
            }[ats]()
        else:
            return None
    return _DETAIL_BOARDS[ats]


def extractor_for(ats: str) -> PostingExtractor | None:
    if ats in {
        "workday",
        "breezy",
        "rippling",
        "paylocity",
        "icims",
        "oracle",
        "phenom",
        "jazzhr",
        "jobvite",
        "teamtailor",
    }:
        return _detail_board(ats)
    global _jsonld_extractor
    if ats == JSONLD_ATS:
        if _jsonld_extractor is None:
            from packages.crawler.jsonld import JsonLdExtractor

            _jsonld_extractor = JsonLdExtractor()
        return _jsonld_extractor
    return EXTRACTORS.get(ats)


class CompanySeed(BaseModel):
    """One entry in the hand-picked company registry."""

    name: str
    slug: str
    ats: str = "greenhouse"
    careers_url: str | None = None
    domain: str | None = None
    #: Per-company override. Never goes below the global floor.
    poll_interval_s: int = 3600
    tags: list[str] = Field(default_factory=list)
    #: ISO date of the last `make validate-seeds --write`, or None for never.
    #:
    #: The registry grew from 50 to 119 by import, and the only 404 sweep ran
    #: against the original 50. Without this the two are indistinguishable in
    #: the file, and a board that yields nothing because it is dead reads
    #: exactly like one that yields nothing because there is nothing new.
    checked: str | None = None
    #: What that check found — a `validate.SeedState` value.
    state: str | None = None


class RetiredSeed(BaseModel):
    """An entry under `retired:` — a board the owner stopped polling, and why.

    `load_seed` never returns these, which is what keeps a dead board from
    being polled. They are read separately, by the one caller that needs the
    decision itself: `sync_registry`, so a database row created before the
    board was retired stops presenting it as a company that needs a URL.
    """

    #: Optional because the file has carried nameless retired entries before;
    #: a nameless one cannot be matched to a row and is reported, not guessed.
    name: str | None = None
    slug: str
    ats: str = "greenhouse"
    checked: str | None = None
    state: str | None = None
    api_status: int | None = None
    rendered_status: int | None = None


def default_seed_path() -> Path:
    """Where the registry lives. One definition, so writers and readers agree."""
    return Path(__file__).resolve().parents[2] / "seeds" / "companies.yaml"


class SeedFileError(ValueError):
    """The registry file exists but is not a registry."""


def load_seed(path: str | None = None) -> list[CompanySeed]:
    """Read the company registry from YAML.

    **A malformed file raises rather than reading as empty.** `data.get(
    "companies", [])` treated a typo'd top-level key, a file written as a bare
    list, and a genuinely empty registry as the same answer: zero companies.
    A crawl then reported "0 boards fetched, 0 postings emitted", which is
    indistinguishable from "nothing new since the last poll" — the registry
    could go silently dark and the only symptom would be a quiet match feed.

    `companies: []` is still legal and still returns nothing. The distinction
    is whether the key is *there*: present and empty is a decision, absent is
    a mistake.

    A missing file is not an error — a fresh checkout has no registry yet, and
    that is what the warning is for.

    The failure mode is one career-ops fixed the same week in a different file
    (`feat(verify-pipeline): flag a malformed follow-ups.md instead of reading
    it as empty`). See docs/REFERENCE.md §7.
    """
    location = Path(path) if path else default_seed_path()
    if not location.is_file():
        log.warning("company_seed_missing", path=str(location))
        return []

    raw = yaml.safe_load(location.read_text())
    if raw is None:
        raise SeedFileError(f"{location} is empty — expected a `companies:` list")
    if not isinstance(raw, dict):
        raise SeedFileError(
            f"{location} is a {type(raw).__name__}, not a mapping — "
            "expected `companies:` at the top"
        )
    if "companies" not in raw:
        raise SeedFileError(
            f"{location} has no `companies:` key (found: {', '.join(sorted(raw)) or 'nothing'})"
        )

    entries = raw["companies"] or []
    if not isinstance(entries, list):
        raise SeedFileError(
            f"{location}: `companies:` must be a list, not {type(entries).__name__}"
        )

    return [CompanySeed.model_validate(entry) for entry in entries]


def load_retired(path: str | None = None) -> list[RetiredSeed]:
    """Read the `retired:` section of the registry. Never polled; never returned by `load_seed`.

    A missing file or a missing section is an empty list — a registry that has
    never retired a board is normal. A section of the wrong shape raises, for
    the reason `load_seed` gives: malformed must not read as empty.
    """
    location = Path(path) if path else default_seed_path()
    if not location.is_file():
        return []
    raw = yaml.safe_load(location.read_text()) or {}
    if not isinstance(raw, dict):
        raise SeedFileError(f"{location} is not a mapping")
    entries = raw.get("retired") or []
    if not isinstance(entries, list):
        raise SeedFileError(f"{location}: `retired:` must be a list, not {type(entries).__name__}")
    return [RetiredSeed.model_validate(entry) for entry in entries]
