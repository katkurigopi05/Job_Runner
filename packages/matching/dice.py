"""On-demand public job search through Dice's documented MCP service."""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections import OrderedDict
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx2
import structlog
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from packages.core.posting_identity import dice_detail_key

log = structlog.get_logger(__name__)

DICE_MCP = "https://mcp.dice.com/mcp"
PAGE_SIZE = 20
#: Dice answered in 2 to 7 s on 2026-12-28, on a busy Mac. 12 s left little room.
TIMEOUT_S = 25
SearchText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]


class DiceSearch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    keyword: SearchText
    location: SearchText | None = None
    workplace: Literal["Remote", "Hybrid", "On-Site"] | None = None
    employment: Literal["FULLTIME", "CONTRACTS", "PARTTIME", "THIRD_PARTY"] | None = None
    posted_date: Literal["ONE", "THREE", "SEVEN"] | None = None
    willing_to_sponsor: Literal[True] | None = None
    page: int = Field(default=1, ge=1, strict=True)

    def arguments(self) -> dict[str, Any]:
        args: dict[str, Any] = {
            "keyword": self.keyword,
            "jobs_per_page": PAGE_SIZE,
            "page_number": self.page,
        }
        if self.location is not None:
            args["location"] = self.location
        return args

    def accepts(self, job: DiceJob, *, today: date) -> bool:
        days = {"ONE": 1, "THREE": 3, "SEVEN": 7}.get(self.posted_date or "")
        return (
            (self.workplace is None or job.workplace_types == [self.workplace])
            and (self.employment is None or job.employment == self.employment)
            and (self.willing_to_sponsor is None or job.willing_to_sponsor is True)
            and (
                days is None
                or (job.posted_date is not None and 0 <= (today - job.posted_date).days <= days)
            )
        )

    @property
    def filters_locally(self) -> bool:
        return any((self.workplace, self.employment, self.posted_date, self.willing_to_sponsor))


class DiceJob(BaseModel):
    id: str
    title: str
    company: str | None
    location: str | None
    workplace_types: list[str]
    employment: str | None
    salary: str | None
    posted_date: date | None
    willing_to_sponsor: bool | None
    posting_url: str
    apply_url: str | None
    description: str | None = None


class DiceResults(BaseModel):
    jobs: list[DiceJob]
    page: int
    has_more: bool
    total: int | None


class DicePreview(DiceResults):
    result_set_id: UUID
    expires_at: datetime


class DiceSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["selection"]
    result_set_id: UUID
    dice_ids: list[Annotated[str, StringConstraints(min_length=1, max_length=200)]] = Field(
        min_length=1, max_length=PAGE_SIZE
    )

    @field_validator("dice_ids")
    @classmethod
    def distinct_ids(cls, ids: list[str]) -> list[str]:
        if len(set(ids)) != len(ids):
            raise ValueError("Dice IDs must be distinct")
        return ids


class DiceImportSearch(DiceSearch):
    page: int = Field(ge=1, strict=True)


class DicePage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["search"]
    search: DiceImportSearch


DiceImportRequest = Annotated[DiceSelection | DicePage, Field(discriminator="mode")]
Disposition = Literal["created", "already_imported", "matched_existing"]


class DiceImportedJob(BaseModel):
    dice_id: str
    posting_id: UUID
    disposition: Disposition


class DiceImportResult(BaseModel):
    jobs: list[DiceImportedJob]
    created: int
    already_imported: int
    matched_existing: int


class DiceResultCache:
    def __init__(self, *, capacity: int = 128, ttl_seconds: int = 600) -> None:
        self._capacity = capacity
        self._ttl = ttl_seconds
        self._sets: OrderedDict[UUID, tuple[float, dict[str, DiceJob]]] = OrderedDict()

    def store(self, results: DiceResults) -> DicePreview:
        token = uuid4()
        now = time.monotonic()
        while self._sets and (
            len(self._sets) >= self._capacity or next(iter(self._sets.values()))[0] <= now
        ):
            self._sets.popitem(last=False)
        self._sets[token] = (now + self._ttl, {job.id: job for job in results.jobs})
        return DicePreview(
            **results.model_dump(),
            result_set_id=token,
            expires_at=datetime.now(UTC) + timedelta(seconds=self._ttl),
        )

    def selection(self, request: DiceSelection) -> list[DiceJob]:
        entry = self._sets.get(request.result_set_id)
        if entry is None or entry[0] <= time.monotonic():
            self._sets.pop(request.result_set_id, None)
            raise LookupError("Dice result set is missing or expired")
        rows = entry[1]
        if any(dice_id not in rows for dice_id in request.dice_ids):
            raise ValueError("A selected Dice ID is absent from this result set")
        return [rows[dice_id] for dice_id in request.dice_ids]


result_cache = DiceResultCache()


class DiceUnavailable(Exception):
    """A failed public search, with no raw upstream content in the API error."""


class DiceRateLimited(Exception):
    def __init__(self, retry_after: int) -> None:
        self.retry_after = retry_after


class _DisplayText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._hidden: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"} and self._hidden is None:
            self._hidden = tag

    def handle_endtag(self, tag: str) -> None:
        if tag == self._hidden:
            self._hidden = None

    def handle_data(self, data: str) -> None:
        if self._hidden is None:
            self.parts.append(data)


def _text(value: object, limit: int = 200) -> str | None:
    if not isinstance(value, str):
        return None
    parser = _DisplayText()
    parser.feed(value[: limit * 2])
    parser.close()
    cleaned = "".join(c for c in " ".join(parser.parts) if c.isprintable() or c.isspace())
    return " ".join(cleaned.split())[:limit] or None


def _link(value: object, *, dice: bool = False) -> str | None:
    if not isinstance(value, str) or len(value) > 2048:
        return None
    if any(ord(char) <= 32 or char.isspace() or char == "\\" for char in value):
        return None
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        if (
            url.scheme != "https"
            or url.username is not None
            or url.port not in (None, 443)
            or "." not in host
            or not host.split(".")[-1].isalpha()
            or host.endswith((".localhost", ".local", ".internal"))
        ):
            return None
    except ValueError:
        return None
    if dice and dice_detail_key(value) is None:
        return None
    return value


def _posted(value: object) -> date | None:
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            pass
    return None


def _employment(value: object) -> str | None:
    if isinstance(value, str) and value in {"FULLTIME", "PARTTIME", "CONTRACTS", "THIRD_PARTY"}:
        return value
    return None


def _job(row: Any) -> DiceJob | None:
    if not isinstance(row, dict):
        return None
    raw_id = row.get("id")
    ident = (
        raw_id
        if isinstance(raw_id, str) and 0 < len(raw_id) <= 200 and raw_id.isprintable()
        else None
    )
    title = _text(row.get("title"))
    url = _link(row.get("detailsPageUrl"), dice=True)
    if not ident or not title or not url:
        return None
    location = row.get("jobLocation")
    workplace = row.get("workplaceTypes")
    sponsorship = row.get("willingToSponsor")
    return DiceJob(
        id=ident,
        title=title,
        company=_text(row.get("companyName")),
        location=_text(location.get("displayName")) if isinstance(location, dict) else None,
        workplace_types=[
            kind
            for kind in ("Remote", "Hybrid", "On-Site")
            if isinstance(workplace, list)
            and workplace
            and all(value in ("Remote", "Hybrid", "On-Site") for value in workplace)
            and kind in workplace
        ],
        employment=_employment(row.get("employmentType")),
        salary=_text(row.get("salary"), 120),
        posted_date=_posted(row.get("postedDate")),
        willing_to_sponsor=sponsorship if isinstance(sponsorship, bool) else None,
        posting_url=url,
        apply_url=_link(row.get("applyUrl")),
        description=_text(row.get("description"), 60_000) or _text(row.get("summary"), 60_000),
    )


def _pagination_count(meta: dict[str, Any], live_key: str, documented_key: str) -> int | None:
    count = meta.get(live_key, meta.get(documented_key))
    return count if type(count) is int and count >= 0 else None


def _results(payload: Any, page: int) -> DiceResults:
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise DiceUnavailable
    rows = payload["data"]
    jobs: dict[str, DiceJob] = {}
    for row in rows[:PAGE_SIZE]:
        if job := _job(row):
            jobs.setdefault(job.id, job)
    if rows and not jobs:
        raise DiceUnavailable
    meta = payload.get("metadata", payload.get("meta"))
    meta = meta if isinstance(meta, dict) else {}
    pages = _pagination_count(meta, "totalPages", "pageCount")
    return DiceResults(
        jobs=list(jobs.values()),
        page=page,
        has_more=pages is not None and page < pages,
        total=_pagination_count(meta, "total", "totalResults"),
    )


_search_lock = asyncio.Lock()
_search_after: float = 0
_search_failures = 0


def _retry_after(error: BaseException) -> int | None:
    if isinstance(error, BaseExceptionGroup):
        delays = [delay for item in error.exceptions if (delay := _retry_after(item)) is not None]
        return max(delays, default=None)
    if not isinstance(error, httpx2.HTTPStatusError) or error.response.status_code != 429:
        return None
    value = error.response.headers.get("Retry-After", "")
    try:
        return max(0, int(value))
    except ValueError:
        try:
            return max(
                0, math.ceil((parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds())
            )
        except (ValueError, TypeError, OverflowError):
            return 0


def _kinds(error: BaseException) -> list[str]:
    """What went wrong, by name only: a message may hold the query or remote text."""
    if isinstance(error, BaseExceptionGroup):
        return sorted({kind for item in error.exceptions for kind in _kinds(item)})
    if isinstance(error, httpx2.HTTPStatusError):
        return [f"HTTP {error.response.status_code}"]
    return [type(error).__name__]


async def _call_search(arguments: dict[str, Any]) -> Any:
    global _search_after, _search_failures
    now = time.monotonic()
    if _search_lock.locked() or now < _search_after:
        raise DiceRateLimited(max(1, math.ceil(_search_after - now)))
    async with _search_lock:
        _search_after = now + 5
        try:
            result = await _mcp_search(arguments)
        except Exception as exc:
            _search_failures = min(_search_failures + 1, 6)
            delay = min(300, 5 * 2 ** (_search_failures - 1))
            retry_after = _retry_after(exc)
            log.warning("dice_search_failed", kinds=_kinds(exc), wait_s=delay)
            _search_after = max(_search_after, time.monotonic() + max(delay, retry_after or 0))
            if retry_after is not None:
                raise DiceRateLimited(max(delay, retry_after)) from None
            raise DiceUnavailable from None
        _search_failures = 0
        return result


async def _mcp_search(arguments: dict[str, Any]) -> Any:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp.types import CallToolResult, TextContent

    async with (
        asyncio.timeout(TIMEOUT_S),
        httpx2.AsyncClient(follow_redirects=False, trust_env=False) as client,
        streamable_http_client(DICE_MCP, http_client=client) as (read, write, *_),
        ClientSession(read, write) as session,
    ):
        await session.initialize()
        result = await session.call_tool("search_jobs", arguments=arguments)
        if not isinstance(result, CallToolResult):
            raise DiceUnavailable
        wire = result.model_dump(by_alias=True)
        if wire.get("isError"):
            raise DiceUnavailable
        if (structured := wire.get("structuredContent")) is not None:
            return structured
        if len(result.content) == 1 and isinstance(result.content[0], TextContent):
            return json.loads(result.content[0].text)
        raise DiceUnavailable


async def search(request: DiceSearch) -> DiceResults:
    try:
        results = _results(await _call_search(request.arguments()), request.page)
        if request.filters_locally:
            today = datetime.now(UTC).date()
            results.jobs = [job for job in results.jobs if request.accepts(job, today=today)]
            results.total = None
        return results
    except DiceRateLimited:
        raise
    except Exception:
        # Transport and tool text may contain the query or arbitrary remote data.
        raise DiceUnavailable from None
