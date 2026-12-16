"""On-demand public job search through Dice's documented MCP service."""

from __future__ import annotations

import asyncio
import json
from datetime import date
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

DICE_MCP = "https://mcp.dice.com/mcp"
PAGE_SIZE = 20
TIMEOUT_S = 12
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
        if self.workplace:
            args["workplace_types"] = [self.workplace]
        if self.employment:
            args["employment_types"] = [self.employment]
        return args | self.model_dump(
            include={"location", "posted_date", "willing_to_sponsor"}, exclude_none=True
        )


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


class DiceResults(BaseModel):
    jobs: list[DiceJob]
    page: int
    has_more: bool
    total: int | None


class DiceUnavailable(Exception):
    """A failed public search, with no raw upstream content in the API error."""


def _text(value: object, limit: int = 200) -> str | None:
    return (value.strip()[:limit] or None) if isinstance(value, str) else None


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
    if dice and (
        host not in {"dice.com", "www.dice.com"} or not url.path.startswith("/job-detail/")
    ):
        return None
    return value


def _posted(value: object) -> date | None:
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            pass
    return None


def _job(row: Any) -> DiceJob | None:
    if not isinstance(row, dict):
        return None
    ident = _text(row.get("id"))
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
            if isinstance(workplace, list) and kind in workplace
        ],
        employment=_text(row.get("employmentType"), 80),
        salary=_text(row.get("salary"), 120),
        posted_date=_posted(row.get("postedDate")),
        willing_to_sponsor=sponsorship if isinstance(sponsorship, bool) else None,
        posting_url=url,
        apply_url=_link(row.get("applyUrl")),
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


async def _call_search(arguments: dict[str, Any]) -> Any:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp.types import CallToolResult, TextContent

    async with (
        asyncio.timeout(TIMEOUT_S),
        streamable_http_client(DICE_MCP) as (read, write, *_),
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
        return _results(await _call_search(request.arguments()), request.page)
    except Exception:
        # Transport and tool text may contain the query or arbitrary remote data.
        raise DiceUnavailable from None
