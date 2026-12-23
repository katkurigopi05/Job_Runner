"""Bounded search and page reads for public interview research."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from html.parser import HTMLParser
from urllib.parse import urlsplit, urlunsplit

import httpx
from pydantic import SecretStr

from packages.core import search_allowance
from packages.core.config import Settings, get_settings
from packages.core.schemas import WebSource
from packages.crawler.fetch import PoliteFetcher
from packages.crawler.ratelimit import HostRateLimiter
from packages.interview.plan import evidence
from packages.interview.schema import Evidence, Snapshot, SourceKind

_LIMITER = HostRateLimiter()
SENIOR = re.compile(r"\b(?:staff|principal|senior|sr\.?|lead)\b", re.I)
JUNIOR = re.compile(r"\b(?:new.grad(?:uate)?|junior|entry.level|intern|early.career)\b", re.I)
FIRSTHAND = re.compile(r"\bI (?:interviewed|applied|was asked|had an interview)\b", re.I)


def public_url(raw: str) -> str:
    parts = urlsplit(raw)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.port not in {None, 80 if parts.scheme == "http" else 443}
    ):
        raise ValueError("Expected a public HTTP or HTTPS address.")
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path or "/", parts.query, ""))


class PublicTransport(httpx.AsyncBaseTransport):
    """Pin each request, including redirects and robots, to a public DNS answer."""

    def __init__(self) -> None:
        self.last_url = ""
        self.inner = httpx.AsyncHTTPTransport(
            trust_env=False, limits=httpx.Limits(max_keepalive_connections=0)
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        url = httpx.URL(public_url(str(request.url)))
        port = url.port or (443 if url.scheme == "https" else 80)
        answers = await asyncio.get_running_loop().getaddrinfo(
            url.host, port, type=socket.SOCK_STREAM
        )
        addresses = [ipaddress.ip_address(answer[4][0]) for answer in answers]
        if not addresses or any(not addr.is_global or addr.is_multicast for addr in addresses):
            raise ValueError("Only publicly routable page addresses are supported.")
        pinned = httpx.Request(
            request.method,
            url.copy_with(host=str(addresses[0])),
            headers={**request.headers, "host": url.netloc.decode()},
            extensions={**request.extensions, "sni_hostname": url.host},
        )
        response = await self.inner.handle_async_request(pinned)
        self.last_url = str(url)
        return response

    async def aclose(self) -> None:
        await self.inner.aclose()


class Page(HTMLParser):
    hidden = 0
    published: date | None = None

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"style", "script", "noscript", "template"}:
            self.hidden += 1
        if tag == "meta":
            meta = dict(attrs)
            if (meta.get("property") or meta.get("name")) in {
                "article:published_time",
                "datePublished",
                "date",
            }:
                with contextlib.suppress(ValueError):
                    self.published = date.fromisoformat((meta.get("content") or "")[:10])

    def handle_endtag(self, tag: str) -> None:
        if self.hidden and tag in {"style", "script", "noscript", "template"}:
            self.hidden -= 1

    def handle_data(self, data: str) -> None:
        if not self.hidden and data.strip():
            self.parts.append(data.strip())


def scope(text: str, expected: Snapshot) -> tuple[str | None, str]:
    senior, junior = SENIOR.search(text), JUNIOR.search(text)
    level = senior[0] if senior else junior[0] if junior else None
    if senior and JUNIOR.search(expected.role):
        return level, "Weak match. This source describes a senior role."
    if junior and SENIOR.search(expected.role):
        return level, "Weak match. This source describes an early-career role."
    return level, ""


def public_query(snapshot: Snapshot, intent: str) -> str:
    fields = [snapshot.company, snapshot.role, snapshot.location]
    clean = []
    for field in fields:
        field = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|https?://\S+", "", field)
        field = re.sub(r"(?:\+?[0-9][ .()-]*){7,}", "", field)
        clean.append(re.sub(r"[^\w &./+-]", " ", field)[:90])
    suffix = (
        "official interview hiring process"
        if intent == "official"
        else "candidate interview experience"
    )
    # Only use a round phrase when it appears in the public posting itself.
    public_round = re.search(
        r"\b(technical screen|coding interview|phone screen|onsite interview)\b",
        snapshot.posting_description,
        re.I,
    )
    if intent == "format":
        suffix = "interview format coding assessment"
    parts = [*clean, public_round[0] if public_round else "", suffix]
    return " ".join(part.strip() for part in parts if part.strip())


async def brave_results(query: str, *, count: int = 4) -> list[WebSource]:
    token = get_settings().interview_brave_api_key
    if not token or not query:
        return []
    # Spent before the call, and kept if it fails: raises SearchRefused, sending nothing.
    await search_allowance.reserve("brave")
    async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False) as client:
        response = await client.get(
            "https://api.search.brave.com/res/v1/web/search",
            params={"q": query, "count": count, "text_decorations": "false"},
            headers={"X-Subscription-Token": token.get_secret_value()},
        )
        response.raise_for_status()
        data = response.json()
    web = data.get("web", {}) if isinstance(data, dict) else None
    if not isinstance(web, dict):
        raise ValueError("Invalid Brave Search response")
    return search_sources(web.get("results", []), count=count, snippet_field="description")


#: "basic" costs 1 credit, "advanced" 2 (`search_allowance.TAVILY_CREDITS`).
TAVILY_DEPTH = "basic"


async def tavily_results(
    key: SecretStr | None, query: str, *, count: int, domain: str | None = None
) -> list[WebSource]:
    if not query.strip():
        return []
    payload = {
        "query": query,
        "max_results": count,
        "search_depth": TAVILY_DEPTH,
        "auto_parameters": False,
        "include_answer": False,
        "include_raw_content": False,
        "include_domains": [domain] if domain else [],
    }
    headers = (
        {"Authorization": f"Bearer {key.get_secret_value()}"}
        if key
        else {"X-Tavily-Access-Mode": "keyless"}
    )
    # Billed by depth, read from what is sent; raises SearchRefused, sending nothing.
    credits = search_allowance.tavily_credits(str(payload["search_depth"]))
    await search_allowance.reserve("tavily", credits)
    async with httpx.AsyncClient(timeout=15, follow_redirects=False, trust_env=False) as client:
        response = await client.post(
            "https://api.tavily.com/search",
            json=payload,
            headers=headers,
        )
        response.raise_for_status()
        data = response.json()
    if not isinstance(data, dict):
        raise ValueError("Invalid Tavily Search response")
    return search_sources(data.get("results"), count=count, snippet_field="content")


SearchFn = Callable[..., Awaitable[list[WebSource]]]


class WebSearch:
    """Brave first, then Tavily, each held to its free monthly allowance (§11).

    When Brave's allowance is used up, or Brave answers 402 or 429, this search
    and every later one through the same object go to Tavily, and `notices`
    says why. It is refused (SearchRefused) only when neither provider can
    search, and it returns nothing when neither is configured.
    """

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        brave: SearchFn | None = None,
        tavily: SearchFn | None = None,
    ) -> None:
        settings = settings or get_settings()
        self.use_brave = bool(settings.interview_brave_api_key)
        self.tavily_key = settings.tavily_api_key
        self.use_tavily = bool(self.tavily_key or settings.tavily_keyless)
        self._brave = brave or brave_results
        self._tavily = tavily or tavily_results
        self.providers: set[str] = set()
        #: Why a provider was skipped: shown with the answer.
        self.notices: list[str] = []

    @property
    def available(self) -> bool:
        return self.use_brave or self.use_tavily

    async def results(
        self, query: str, *, count: int = 4, domain: str | None = None
    ) -> list[WebSource]:
        if self.use_brave:
            brave_query = f"site:{domain} " + " ".join(query.split()[:74]) if domain else query
            try:
                results = await self._brave(brave_query[:600], count=count)
            except search_allowance.SearchRefused as exc:
                if not self.use_tavily:
                    raise
                self.use_brave = False
                self.notices.append(exc.message)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in {402, 429} or not self.use_tavily:
                    raise
                self.use_brave = False
            else:
                self.providers.add("brave")
                return results
        if not self.use_tavily:
            return []
        results = await self._tavily(self.tavily_key, query, count=count, domain=domain)
        self.providers.add("tavily")
        return results


def search_sources(rows: object, *, count: int, snippet_field: str) -> list[WebSource]:
    if not isinstance(rows, list):
        raise ValueError("Invalid search results")
    results: dict[str, WebSource] = {}
    for row in rows[:count]:
        if not isinstance(row, dict) or not isinstance(row.get("url"), str):
            continue
        try:
            url = public_url(row["url"])
        except ValueError:
            continue
        title = " ".join(str(row.get("title") or url).split())[:200]
        snippet = " ".join(str(row.get(snippet_field) or "").split())[:1000]
        results.setdefault(url, WebSource(url=url, title=title, snippet=snippet))
    return list(results.values())


async def search(snapshot: Snapshot, intent: str, web: WebSearch | None = None) -> list[str]:
    """Result URLs for one research intent: Brave, then Tavily (`WebSearch`)."""
    if not snapshot.company:
        return []
    web = web or WebSearch()
    return [item.url for item in await web.results(public_query(snapshot, intent))]


async def read(raw: str, snapshot: Snapshot) -> Evidence | None:
    url = public_url(raw)
    transport = PublicTransport()
    async with PoliteFetcher(
        rate_limiter=_LIMITER,
        transport=transport,
        timeout=15,
        record_metrics=False,
    ) as fetcher:
        result = await fetcher.fetch(url)
    if not result.ok:
        return None
    page = Page()
    page.feed(result.text)
    final_url = transport.last_url or url
    origin = urlsplit(final_url).hostname or ""
    domain = (urlsplit("//" + snapshot.company_domain).hostname or "").lower()
    selected = [
        part
        for part in page.parts
        if re.search(r"\binterview|\bassessment|\btechnical screen", part, re.I)
    ]
    excerpt = " ".join(selected or page.parts)[:2400].strip()
    if not excerpt:
        return None
    kind: SourceKind
    if domain and (origin == domain or origin.endswith("." + domain)) and selected:
        kind = "official employer guidance"
    elif FIRSTHAND.search(excerpt):
        kind = "firsthand report"
    else:
        kind = "unverified public source"
    level, caveat = scope(excerpt, snapshot)
    role = (
        snapshot.role if snapshot.role and snapshot.role.casefold() in excerpt.casefold() else None
    )
    location = (
        snapshot.location
        if snapshot.location and snapshot.location.casefold() in excerpt.casefold()
        else None
    )
    round_name = (
        snapshot.details.round
        if snapshot.details.round and snapshot.details.round.casefold() in excerpt.casefold()
        else None
    )
    if not round_name:
        known_round = re.search(
            r"\b(?:round \d+|technical screen|phone screen|coding interview|"
            r"system design (?:interview|round)|final round)\b",
            excerpt,
            re.I,
        )
        round_name = known_round[0] if known_round else None
    if kind == "firsthand report" and not role:
        found_role = re.search(
            r"\bfor (?:a |an |the )?((?:senior |staff |junior |new.grad )?"
            r"(?:software engineer|applied ai engineer|ml engineer|agentic ai engineer))\b",
            excerpt,
            re.I,
        )
        role = found_role[1] if found_role else None
    mismatched_round = bool(
        round_name
        and snapshot.details.round
        and snapshot.details.round.casefold() != round_name.casefold()
    )
    if (
        kind == "firsthand report"
        and not caveat
        and (not role or not round_name or mismatched_round)
    ):
        caveat = "Weak match. The same role and round could not be verified."
    return evidence(
        kind,
        final_url,
        excerpt,
        url=final_url,
        published=page.published,
        retrieved=datetime.now(UTC).isoformat(),
        level=level,
        role=role,
        location=location,
        round=round_name,
        caveat=caveat,
        summary=" ".join(excerpt.split()[:35]),
    )
