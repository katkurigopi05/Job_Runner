"""robots.txt — CLAUDE.md §2.6.

Two decisions worth stating, because both cut against convenience:

- **An unreachable robots.txt means do not crawl; an unavailable one does
  not.** RFC 9309 draws the line at the status class, and so does this. A 5xx
  or a network failure is "unreachable" (§2.3.1.4) — the file is undefined and
  the crawler "MUST assume complete disallow", because a site having a bad day
  is not a site granting permission. Any 4xx is "unavailable" (§2.3.1.3): the
  server is telling us there is no rules file, and the crawler "MAY access any
  resources on the server".

  This distinction was 404-only once, which is stricter than the standard and
  cost real coverage: `api.ashbyhq.com` answers 401 for `/robots.txt`, so
  every Ashby board was refused here and that extractor crawled nothing.
- **Crawl-delay is honoured when it is longer than ours.** A site asking for
  more space gets it. A site asking for less does not, because §2.6's floor
  is configurable upward only.

What the file says once it has been read is `robots_rules.py`, which is where
the reasons `urllib.robotparser` no longer reads it are.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

import httpx
import structlog

from packages.crawler.robots_rules import Rules, parse

log = structlog.get_logger(__name__)

USER_AGENT = "jobrunner"

#: Re-read robots.txt at most this often per host.
CACHE_TTL_SECONDS = 3600.0

#: RFC 9309 §2.5: "Crawlers SHOULD impose a parsing limit to protect their
#: systems", and it "MUST be at least 500 kibibytes". This file already follows
#: §2.3.1.3 and §2.3.1.4 to the letter; the limit was the clause it missed, and
#: without it a single host serving a huge /robots.txt buffers the whole thing
#: into the worker. On the bespoke sweep that is thousands of unknown hosts.
#:
#: The RFC's floor is the value: content past it is not read, and what came
#: before is still parsed and obeyed. Truncating is the specified behaviour
#: here, unlike a page body, where a short read would silently mean "this
#: board has fewer postings today".
ROBOTS_PARSE_LIMIT_BYTES = 500 * 1024


@dataclass
class RobotsDecision:
    allowed: bool
    reason: str
    #: The site's own Crawl-delay, if it published one.
    crawl_delay: float | None = None


@dataclass
class _CachedRobots:
    rules: Rules | None
    fetched_at: float
    reachable: bool
    missing: bool = False


#: Sites whose rules every fetcher in this process knows. Each task builds its
#: own fetcher, so one shared ATS host was asked for its rules once a board.
MAX_SHARED_SITES = 1_000
_shared: dict[str, _CachedRobots] = {}


def _share(host: str, entry: _CachedRobots) -> None:
    """Keep rules that were read. Ones that were not are asked for again next time."""
    if not entry.reachable:
        return
    _shared.pop(host, None)
    _shared[host] = entry
    while len(_shared) > MAX_SHARED_SITES:
        _shared.pop(next(iter(_shared)))


def forget_shared() -> None:
    _shared.clear()


async def _read_capped(client: httpx.AsyncClient, url: str) -> tuple[httpx.Response, bytes]:
    """GET `url`, reading at most `ROBOTS_PARSE_LIMIT_BYTES` of the body.

    Streamed rather than fetched whole: `client.get` buffers everything before
    returning, so a cap applied afterwards protects the parser and not the
    memory, which is the half that matters on an unknown host.

    A status outside 2xx needs no body — every branch in `_load` decides on the
    code alone — so nothing is read for those.

    Bytes, undecoded: rules are matched on the octets they name
    (`robots_rules.py`), and decoding with `errors="replace"` turned a path
    written in another encoding into one the site does not serve.
    """
    async with client.stream("GET", url) as response:
        if not (200 <= response.status_code < 300):
            return response, b""
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_bytes():
            chunks.append(chunk)
            total += len(chunk)
            if total >= ROBOTS_PARSE_LIMIT_BYTES:
                log.info("robots_truncated", host=response.url.host, limit=ROBOTS_PARSE_LIMIT_BYTES)
                break
    return response, b"".join(chunks)[:ROBOTS_PARSE_LIMIT_BYTES]


def origin_key(url: str) -> str:
    """The scope robots.txt actually applies to — RFC 9309 §2.3, an origin.

    Deliberately *not* `ratelimit.host_key`. That one answers "which machine
    am I being polite to" and drops the port, because `:443` and the default
    port are one server. This answers "which robots.txt governs this URL", and
    the RFC scopes that to scheme, host and port together.

    `urlparse(url).netloc` was the key, and it is wrong in both directions. It
    omits the scheme, so `http://x` and `https://x` shared one entry and
    whichever was fetched first supplied the rules for both — two origins, one
    verdict. And it preserves case and the trailing root label, so `HOST`,
    `host` and `host.` were three entries, meaning three fetches of one file
    and three chances to disagree about it.
    """
    try:
        parsed = urlparse(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        # A malformed bracketed host. Its own key, so it cannot borrow a
        # verdict from a real origin; the fetch fails at the socket regardless.
        return url.strip().lower()
    if not hostname:
        return url.strip().lower()
    authority = hostname.rstrip(".")
    if port is not None:
        authority = f"{authority}:{port}"
    return f"{(parsed.scheme or 'https').lower()}://{authority}"


@dataclass
class RobotsCache:
    """Fetches and caches robots.txt per host."""

    user_agent: str = USER_AGENT
    ttl_seconds: float = CACHE_TTL_SECONDS
    transport: httpx.AsyncBaseTransport | None = None
    timeout: float = 15.0
    on_throttle: Callable[[httpx.Response], Awaitable[None]] | None = None
    _cache: dict[str, _CachedRobots] = field(default_factory=dict)
    _client: httpx.AsyncClient | None = field(default=None, init=False, repr=False)

    def _client_for_requests(self) -> httpx.AsyncClient:
        """The pooled client, built on first use.

        Lazy for the same reason as the fetcher's: an `AsyncClient` binds to
        the loop that first uses it, and a cache is constructed in ordinary
        synchronous code.

        Cached rules mean this is asked far less often than the fetcher's
        client, but "far less often" over 3,500 hosts is still 3,500
        handshakes a cache cycle.
        """
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                transport=self.transport,
                timeout=self.timeout,
                headers={"User-Agent": self.user_agent},
                follow_redirects=True,
            )
        return self._client

    @property
    def _is_live(self) -> bool:
        """Whether this reads real sites. A test's own transport shares nothing."""
        return self.transport is None

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    def _fresh(self, host: str) -> _CachedRobots | None:
        entry = self._cache.get(host) or (_shared.get(host) if self._is_live else None)
        if entry is None:
            return None
        if time.monotonic() - entry.fetched_at > self.ttl_seconds:
            return None
        return entry

    async def _load(self, url: str) -> _CachedRobots:
        host = origin_key(url)
        robots_url = urljoin(host, "/robots.txt")

        try:
            response, body = await _read_capped(self._client_for_requests(), robots_url)
        except Exception as exc:  # noqa: BLE001 - any failure means "unknown"
            log.warning("robots_unreachable", host=host, error=type(exc).__name__)
            entry = _CachedRobots(rules=None, fetched_at=time.monotonic(), reachable=False)
            self._cache[host] = entry
            return entry

        if response.status_code in (429, 503) and self.on_throttle is not None:
            await self.on_throttle(response)
            entry = _CachedRobots(rules=None, fetched_at=time.monotonic(), reachable=False)
            self._cache[host] = entry
            return entry

        if 400 <= response.status_code < 500:
            # RFC 9309 §2.3.1.3 "Unavailable": any 4xx means the file is
            # unavailable, and "the crawler MAY access any resources on the
            # server". 404 is the common case; 401 and 403 say the same thing
            # about the *rules file*, not about the content.
            #
            # This was 404-only, and the difference was not theoretical:
            # api.ashbyhq.com answers 401 for /robots.txt, so every Ashby board
            # was refused at this gate and one of four extractors crawled
            # nothing at all. Being stricter than the standard is not more
            # respectful when the site published no rules to respect.
            if response.status_code != 404:
                log.info("robots_unavailable", host=host, status=response.status_code)
            entry = _CachedRobots(
                rules=None, fetched_at=time.monotonic(), reachable=True, missing=True
            )
            self._cache[host] = entry
            return entry

        if response.status_code >= 500:
            # RFC 9309 §2.3.1.4 "Unreachable": a server error means the file is
            # undefined and the crawler "MUST assume complete disallow". This
            # is the case the permissive reading gets wrong — a site having a
            # bad day is not a site granting permission.
            log.warning("robots_error_status", host=host, status=response.status_code)
            entry = _CachedRobots(rules=None, fetched_at=time.monotonic(), reachable=False)
            self._cache[host] = entry
            return entry

        entry = _CachedRobots(rules=parse(body), fetched_at=time.monotonic(), reachable=True)
        self._cache[host] = entry
        return entry

    async def check(self, url: str) -> RobotsDecision:
        """Whether `url` may be fetched, and any Crawl-delay the site asks for."""
        entry = self._fresh(origin_key(url))
        if entry is None:
            entry = await self._load(url)
            if self._is_live:
                _share(origin_key(url), entry)

        if not entry.reachable:
            return RobotsDecision(
                allowed=False,
                reason=("robots.txt could not be read; refusing to assume the rules allow us"),
            )

        if entry.missing or entry.rules is None:
            return RobotsDecision(allowed=True, reason="no robots.txt published")

        allowed = entry.rules.allows(self.user_agent, url)

        return RobotsDecision(
            allowed=allowed,
            reason="allowed by robots.txt" if allowed else "disallowed by robots.txt",
            crawl_delay=entry.rules.crawl_delay(self.user_agent),
        )

    def clear(self) -> None:
        self._cache.clear()
