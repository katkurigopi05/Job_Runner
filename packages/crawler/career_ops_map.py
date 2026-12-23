"""The career-ops Map as a discovery source: postings somebody else has already read.

career-ops (https://github.com/career-ops-hq/career-ops) runs a public index of
job postings, rebuilt daily from its registry of about 60,000 employer boards,
and answers one JSON-RPC call, `tools/call` of `search_postings`, at
`https://mcp.career-ops.org/mcp`. Free, no account. One search returns up to 50
postings from every employer at once, which is why a career-ops scan with the
Map is fast: the boards were read before anyone asked.

**What leaves the machine** is each search's `arguments` and nothing else: the
title words of one `CAREER_OPS_MAP_TITLES` entry, `CAREER_OPS_MAP_COUNTRY`, a
first-seen date, a page size and the server's own cursor. Never a résumé, the
profile or an application. `request_body` is the one place a request is built
and refuses any other key, every request is logged as sent
(`career_ops_map_request`), and the run's `SourceResult.sent` says it in words.
Off unless the owner names titles (owner approved 2026-12-21).

Requests go through the crawler's own `PoliteFetcher`, so robots.txt, the
per-host floor (5 s, CLAUDE.md §2.6) and a `429` back-off apply as to any host;
career-ops itself waits 1.1 s. At most `MAX_REQUESTS` a run. A card is a lead
like any aggregator posting: discovery resolves it to the employer's own form
and stores it through `crawl._store`, so the location rules decide as for any
board (`packages/crawler/AGENTS.md`). Cards carry no description.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlparse

import structlog
from sqlalchemy import select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.config import Settings
from packages.core.models import CareerOpsMapSearchState
from packages.crawler.aggregators import (
    DEFAULT_LIMIT,
    AggregatorPosting,
    SourceResult,
    aggregator_posting,
)
from packages.crawler.extract import parse_timestamp
from packages.crawler.fetch import Blocked, PoliteFetcher

log = structlog.get_logger(__name__)

SOURCE_NAME = "career-ops-map"
MAP_ENDPOINT = "https://mcp.career-ops.org/mcp"
MAP_TOOL = "search_postings"
#: Postings per page: the server's own maximum.
PAGE_SIZE = 50
#: Pages per search, whatever the server's cursor says.
MAX_PAGES_PER_SEARCH = 4
#: Requests per run, over every search together: career-ops' own cap.
MAX_REQUESTS = 24
#: How far back a search never read in full asks: career-ops' first window.
FIRST_SEEN_WINDOW = timedelta(days=7)
#: After a full read, the next asks from this long before that read began.
FIRST_SEEN_OVERLAP = timedelta(days=1)
#: A read older than this starts again, whatever its cursor still answers.
MAX_READ_AGE = timedelta(days=14)
#: Words per title, and characters per query, the server takes.
MAX_QUERY_WORDS = 10
MAX_QUERY_CHARS = 200

#: The only keys a request may carry. Anything else is a bug.
ARGUMENT_KEYS = frozenset({"query", "candidate_country", "first_seen_since", "limit", "cursor"})

_CONTROL = re.compile(r"[\u0000-\u001f\u007f-\u009f]")
_ENDS_IN_LETTER_OR_DIGIT = re.compile(r"[^\W_]$")
_LAST_SEGMENT = re.compile(r"(?:[^\W_]|[+#])*$")
_AND = re.compile(r"\s+\+\s+")


class MapStop(Exception):
    """The server refused the search, is busy, or asked not to be called again."""


class MapBusy(MapStop):
    """The server cannot answer now, which says nothing about the request."""


_BUSY = re.compile(r"\b(?:busy|paused)\b", re.IGNORECASE)


def _refusal(value: object) -> MapStop:
    reason = _said(value)
    error = MapBusy if _BUSY.search(reason) else MapStop
    return error(f"refused: {reason}")


@dataclass(frozen=True)
class MapPage:
    postings: list[AggregatorPosting]
    next_cursor: str | None


# --------------------------------------------------------------------------
# What is sent
# --------------------------------------------------------------------------


def titles_from_setting(raw: str) -> tuple[str, ...]:
    """`CAREER_OPS_MAP_TITLES` as titles, in the owner's order, each once."""
    titles: list[str] = []
    for part in raw.split(","):
        title = part.strip()
        if title and title.lower() not in {t.lower() for t in titles}:
            titles.append(title)
    return tuple(titles)


def title_query(title: str) -> str | None:
    """A title as the Map's whole-word query, as career-ops builds it, or None.

    A longer word becomes a prefix (`engineer*`), as a title filter matches a
    substring; a word of three letters or fewer (`AI`, `ML`, `C++`) stays whole.
    """
    words = [w for term in _AND.split(title.strip()) for w in term.split()]
    if not words or len(words) > MAX_QUERY_WORDS:
        return None
    query = " ".join(f"{w}*" if _can_be_prefix(w) else w for w in words)
    return query if len(query) <= MAX_QUERY_CHARS else None


def _can_be_prefix(word: str) -> bool:
    last = _LAST_SEGMENT.search(word)
    return (
        len(word) > 3
        and bool(_ENDS_IN_LETTER_OR_DIGIT.search(word))
        and last is not None
        and len(last.group()) >= 2
    )


def request_body(arguments: Mapping[str, object], request_id: int) -> dict[str, Any]:
    """The JSON-RPC body of one search page. Refuses any key not in `ARGUMENT_KEYS`."""
    unknown = set(arguments) - ARGUMENT_KEYS
    if unknown:
        raise ValueError(f"career-ops Map: arguments not allowed: {sorted(unknown)}")
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": MAP_TOOL, "arguments": dict(arguments)},
    }


# --------------------------------------------------------------------------
# What comes back
# --------------------------------------------------------------------------


def parse_page(body: str) -> MapPage:
    """One answer as postings and the next cursor.

    Raises `MapStop` when the server refused or paused, and `ValueError` (or
    `json.JSONDecodeError`) for an answer of a shape it does not know.
    """
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise ValueError("not a JSON-RPC object")
    if isinstance(payload.get("error"), dict):
        raise _refusal(payload["error"].get("message"))
    result = payload.get("result")
    if not isinstance(result, dict):
        raise ValueError("no result")
    content = _content(result)
    if content.get("paused") is True:
        raise MapBusy("paused for now")
    if result.get("isError") is True:
        raise _refusal(content.get("error") or " ".join(_text_blocks(result)))
    cards = content.get("results")
    if not isinstance(cards, list):
        raise ValueError("no results list")
    postings = [p for p in (card_posting(card) for card in cards) if p is not None]
    if not postings and not all(_is_delisted(card) for card in cards):
        raise ValueError("no readable card")
    cursor = content.get("next_cursor")
    if not isinstance(cursor, str) or not cursor:
        return MapPage(postings, None)
    if _CONTROL.search(cursor):
        raise ValueError("control characters in the cursor")
    return MapPage(postings, cursor)


def _content(result: dict[str, Any]) -> dict[str, Any]:
    """`structuredContent`, or the text block that is a JSON object."""
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    for text in _text_blocks(result):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return {}


def _text_blocks(result: dict[str, Any]) -> list[str]:
    blocks = result.get("content") or []
    return [b["text"] for b in blocks if isinstance(b, dict) and isinstance(b.get("text"), str)]


def _said(value: object) -> str:
    """Server text fit to print: no control characters, 200 at most."""
    text = _CONTROL.sub(" ", value).strip() if isinstance(value, str) else ""
    return text[:200] or "no reason given"


def _is_delisted(card: object) -> bool:
    return isinstance(card, dict) and card.get("listed") is False


def card_posting(card: object) -> AggregatorPosting | None:
    """One card as an aggregator posting, or None when it cannot be trusted."""
    if not isinstance(card, dict) or _is_delisted(card):
        return None
    employer = card.get("employer")
    company = _text(employer.get("name")) if isinstance(employer, dict) else ""
    card_id, title, url = _text(card.get("id")), _text(card.get("title")), _text(card.get("url"))
    if not card_id or not title or not company or not _is_web_url(url):
        return None
    if any(_CONTROL.search(value) for value in (card_id, title, company, url)):
        return None
    places = _places(card.get("locations"))
    return aggregator_posting(
        source=SOURCE_NAME,
        external_id=card_id,
        url=url,
        title=title,
        location="; ".join(places) or None,
        description=None,
        company_name=company,
        # Each listed place is its own office, judged on its own; the country
        # searched for says nothing about where this posting is.
        source_locations=[{"raw": place} for place in places],
        published_at=parse_timestamp(_text(card.get("posted_on")) or None),
    )


def _places(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [p for p in (_text(v) for v in value) if p and not _CONTROL.search(p)]


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _is_web_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.hostname)


# --------------------------------------------------------------------------
# The source
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class CareerOpsMapSource:
    titles: tuple[str, ...]
    country: str = "US"
    name: str = SOURCE_NAME

    states: dict[tuple[str, str], CareerOpsMapSearchState] = field(
        default_factory=dict, compare=False, repr=False
    )

    def _queries(self) -> dict[str, None]:
        return dict.fromkeys(q for q in map(title_query, self.titles) if q is not None)

    async def with_saved_searches(self, session: AsyncSession) -> CareerOpsMapSource:
        """This source with the searches no other run holds, locked until discovery commits.

        New rows are committed first: another run's insert of the same search
        would wait on an uncommitted one, which `skip_locked` cannot skip.
        """
        keys = sorted((query, self.country) for query in self._queries())
        if not keys:
            return self
        table_key = tuple_(CareerOpsMapSearchState.query, CareerOpsMapSearchState.country)
        await session.execute(
            insert(CareerOpsMapSearchState)
            .values([{"query": query, "country": country} for query, country in keys])
            .on_conflict_do_nothing(index_elements=["query", "country"])
        )
        await session.commit()
        rows = await session.scalars(
            select(CareerOpsMapSearchState)
            .where(table_key.in_(keys))
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        )
        states = {(row.query, row.country): row for row in rows}
        titles = tuple(t for t in self.titles if (title_query(t), self.country) in states)
        return replace(self, titles=titles, states=states)

    async def fetch(
        self, fetcher: PoliteFetcher, *, limit: int = DEFAULT_LIMIT, now: datetime | None = None
    ) -> SourceResult:
        """Read each search for up to four pages, giving the longest waiting first turn."""
        started_at = (now or datetime.now(UTC)).astimezone(UTC)
        searches = []
        for query in self._queries():
            key = (query, self.country)
            if key not in self.states:
                self.states[key] = CareerOpsMapSearchState(query=query, country=self.country)
            searches.append(self.states[key])
        searches.sort(key=lambda state: state.last_attempt_at or datetime.min.replace(tzinfo=UTC))

        found: dict[str, AggregatorPosting] = {}
        sent, failure = 0, None
        sent_dates: set[str] = set()
        for state in searches:
            budget = MAX_REQUESTS - sent
            if budget <= 0 or len(found) >= limit:
                break
            if state.read_started_at and started_at - state.read_started_at > MAX_READ_AGE:
                state.clear_progress()
            since_filter = _first_seen_since(state, started_at).strftime("%Y-%m-%dT%H:%M:%SZ")
            arguments = {
                "query": state.query,
                "candidate_country": state.country,
                "first_seen_since": since_filter,
                "limit": PAGE_SIZE,
            }
            state.last_attempt_at = started_at
            used, failure = await _read_search(
                fetcher, arguments, budget, state, found, limit, started_at
            )
            sent += used
            if used:
                sent_dates.add(since_filter)
            if failure is not None:
                break
        receipt = _receipt(len(searches), sent, self.country, sent_dates)
        log.info("career_ops_map_done", requests=sent, postings=len(found), failure=failure)
        if not searches:
            failure = "no search to run: another run holds them, or no title is usable"
        elif failure is None and not found:
            failure = "parsed cleanly but returned no postings"
        return SourceResult(self.name, postings=list(found.values()), failure=failure, sent=receipt)


def _first_seen_since(state: CareerOpsMapSearchState, started_at: datetime) -> datetime:
    """The date a read asks from: the same on every run that continues it."""
    if state.last_full_read_started_at is not None:
        return state.last_full_read_started_at - FIRST_SEEN_OVERLAP
    return (state.read_started_at or started_at) - FIRST_SEEN_WINDOW


async def _read_search(
    fetcher: PoliteFetcher,
    arguments: Mapping[str, object],
    budget: int,
    state: CareerOpsMapSearchState,
    found: dict[str, AggregatorPosting],
    limit: int,
    started_at: datetime,
) -> tuple[int, str | None]:
    """Advance only after a readable page whose cards are included in the run."""
    page_cap = min(budget, MAX_PAGES_PER_SEARCH)
    used_cursors: set[str] = set()
    for used in range(page_cap):
        cursor = state.next_cursor
        page_arguments = {**arguments, **({"cursor": cursor} if cursor else {})}
        if cursor:
            used_cursors.add(cursor)
        log.info("career_ops_map_request", **page_arguments)
        try:
            response = await fetcher.fetch(
                MAP_ENDPOINT, method="POST", json=request_body(page_arguments, used + 1)
            )
        except Blocked as exc:
            return used, f"blocked: {exc}"
        except Exception as exc:  # noqa: BLE001 - one bad source must not end the run
            return used + 1, f"fetch failed: {type(exc).__name__}"
        if response.status == 429:
            return used + 1, "rate limited: HTTP 429"
        if response.status >= 500:
            return used + 1, f"http error: HTTP {response.status}"
        refusal = None if response.ok else f"http error: HTTP {response.status}"
        try:
            page = parse_page(response.text)
        except MapBusy as exc:
            return used + 1, str(exc)
        except MapStop as exc:
            refusal = str(exc)
        except (ValueError, TypeError, KeyError) as exc:
            if refusal is None:
                return used + 1, f"unreadable payload: {type(exc).__name__}"
        if refusal is not None:
            # A saved cursor refused on its first use is dead, however that is worded.
            if used == 0 and cursor:
                state.clear_progress()
            return used + 1, refusal

        state.read_started_at = state.read_started_at or started_at
        already_returned = set(state.page_seen_ids or [])
        seen = already_returned.copy()
        for item in page.postings:
            external_id = item.posting.external_id
            if external_id in already_returned:
                continue
            if external_id not in found and len(found) >= limit:
                state.page_seen_ids = sorted(seen)
                return used + 1, None
            found[external_id] = item
            seen.add(external_id)

        state.page_seen_ids = []
        state.next_cursor = page.next_cursor
        if page.next_cursor in used_cursors:
            # Pages past a loop were never seen, so this is not a full read.
            log.warning("career_ops_map_cursor_repeated", query=state.query)
            state.clear_progress()
            return used + 1, None
        if page.next_cursor is None:
            state.last_full_read_started_at = state.read_started_at
            state.clear_progress()
            return used + 1, None
        if len(found) >= limit:
            return used + 1, None
    return page_cap, None


def _receipt(searches: int, sent: int, country: str, dates: set[str]) -> str:
    date_filter = f" and first seen since {', '.join(sorted(dates))}" if dates else ""
    return (
        f"Sent to the career-ops Map: {sent} requests over {searches} searches by job "
        f"title, each with country {country}{date_filter}. "
        "No résumé, profile or application was sent."
    )


def configured_source(settings: Settings) -> CareerOpsMapSource | None:
    """The Map source when the owner has named titles for it, else None."""
    titles = titles_from_setting(settings.career_ops_map_titles)
    if not titles:
        return None
    return CareerOpsMapSource(titles=titles, country=settings.career_ops_map_country)


__all__ = [
    "ARGUMENT_KEYS",
    "MAP_ENDPOINT",
    "MAX_PAGES_PER_SEARCH",
    "MAX_REQUESTS",
    "PAGE_SIZE",
    "SOURCE_NAME",
    "CareerOpsMapSource",
    "MapPage",
    "MapStop",
    "card_posting",
    "configured_source",
    "parse_page",
    "request_body",
    "title_query",
    "titles_from_setting",
]
