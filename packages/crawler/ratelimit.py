"""Per-host rate limiting — CLAUDE.md §2.6.

Minimum 5s between requests to the same host, with our configured delay in
the 5–60s range. A site's Crawl-delay and 429/Retry-After may require more.

That is enforced structurally rather than by convention: `HostRateLimiter`
raises on a delay below the floor instead of quietly clamping. A silent clamp
would let a config change *look* like it took effect while the crawler kept
hammering someone's careers page, and the person who finds out is the site
owner, not us.

## Two kinds of host

§2.6 was written with one picture in mind: a company's own careers page,
served by that company's own infrastructure. Its original floor was 60s;
the owner lowered it to 5s on 2026-11-02 after measuring the backfill.

It is the wrong picture for a *multi-tenant ATS API*. Every Greenhouse board
on earth answers from `boards-api.greenhouse.io`; Lever and Ashby are the
same. Keying on host there does not spread load across the companies being
polled — it serializes all of them behind one counter, so the crawler's whole
reach becomes 60 boards an hour no matter how many companies are listed. The
limit stops protecting anyone and starts capping coverage instead.

So a host that is *known* to be a shared ATS API gets its own floor,
`MIN_SHARED_API_DELAY_SECONDS`. The rules that make this safe rather than a
loophole:

- The list is explicit. An unknown host is a company host and gets 5s by default. There
  is no heuristic that could promote one by accident.
- The shared floor is a floor too. It is refused below, never clamped, exactly
  like the main one.
- `penalize()` exists and is used. A 429 or a `Retry-After` backs that host off
  for as long as it asked, which is the actual contract these APIs publish.
  Polling faster is only defensible while you are also listening.

The clock is injectable so tests can prove the waiting without waiting.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlparse

import structlog

log = structlog.get_logger(__name__)

#: The floor from §2.6. Not a default — a hard minimum. 60 s until the owner
#: lowered it to 5 s on 2026-11-02, after a backfill read job pages at 5 s a
#: host with no 429 and refusals no higher than at 60 s.
MIN_DELAY_SECONDS = 5.0

#: The top of the range the owner set for our own delay (5 to 60 s a host).
#: A site's Crawl-delay or a 429 may still ask for more, and wins.
MAX_CONFIGURED_DELAY_SECONDS = 60.0

#: The floor for a shared ATS API. Lower than §2.6's, and still a floor.
#: Two seconds is well inside what these APIs serve without complaint, and
#: `penalize()` is what handles the case where one disagrees.
MIN_SHARED_API_DELAY_SECONDS = 2.0

#: Multi-tenant ATS hosts: one endpoint serving thousands of companies'
#: boards. Explicit by design — an unknown host is a company host.
SHARED_API_HOSTS: frozenset[str] = frozenset(
    {
        "boards-api.greenhouse.io",
        "api.lever.co",
        "api.ashbyhq.com",
        # One widget endpoint serving every Workable customer's board, so the
        # §2.6 criterion applies: a 60s floor here serializes every Workable
        # company behind one counter and protects nobody.
        "apply.workable.com",
    }
)

#: One service that answers for many companies' hosts as one site.
#:
#: Workday serves each company at its own host, `{tenant}.wdN.myworkdayjobs.com`,
#: so `host_key` gave every company its own counter, and on 2026-11-23 a pool
#: reached about 210 of them within a second. Cloudflare, in front of all of
#: them, answered 429 to every board, `robots.txt` included, and 210 boards each
#: knocked once more. A 429 from any company backs every one of them off, and
#: `defer.zone_boards_at_once()` bounds how many boards are read at once. Each
#: company keeps its own floor: pacing the zone as one host (2026-11-23 to
#: 2026-12-08) held all of Workday to 12 requests a minute. Why the 429s happen
#: is not only pace: see `packages/crawler/CLAUDE.md`.
#:
#: Explicit, like `SHARED_API_HOSTS`, so nothing joins by resembling a zone,
#: and its opposite: a zone is held to the ordinary floor, never the 2s one.
SHARED_ZONES: frozenset[str] = frozenset({"myworkdayjobs.com"})

#: Bounds `acquire`, so a non-advancing clock fails loudly instead of hanging.
_MAX_WAIT_ROUNDS = 100


def host_key(url: str) -> str:
    """The one name §2.6 counts requests against, for any spelling of a URL.

    "Minimum 5s between requests to the same host" is enforced by keying
    `_last_request` and `_blocked_until` on a string. If two spellings of one
    host produce two strings, they produce two counters, and the floor is
    whatever the floor is *times the number of spellings*.

    `urlparse(url).netloc` was that string, and it preserves everything that
    distinguishes a spelling from a host — the port, the case, the trailing
    root label, any userinfo. Four ways of writing `boards-api.greenhouse.io`
    gave four counters, and a `Retry-After` recorded against one of them left
    the other three ready immediately. §2.6 as amended permits the 2s shared
    floor only "while also listening", and a backoff that one spelling walks
    around is not listening.

    Reachable because not every URL is built from a slug: `bespoke.probe_page`
    and `find_boards.from_url` take them from a company CSV, and
    `resolve.find_embedded` takes them from an aggregator's own HTML.

    The port is deliberately dropped rather than kept. Politeness is about the
    machine on the far end, and `:443` and the default port are one server —
    the rule protects it, not an origin. That is the one place this key differs
    from an RFC 9309 origin, which robots.txt is scoped to.
    """
    try:
        hostname = urlparse(url).hostname  # lowercases, drops userinfo and port
    except ValueError:
        # A malformed bracketed host (`https://[`) raises. Counting it against
        # the raw string is right here: politeness must never be the reason a
        # sweep dies, and a URL this broken will fail at the socket anyway.
        hostname = None
    if not hostname:
        # No host to count against. Returning the raw string keeps a caller
        # that somehow reaches here on *some* counter rather than sharing one
        # bucket with every other unparseable URL.
        return url.strip().lower()
    return hostname.rstrip(".")


def budget_key(host: str) -> str:
    """The counter a 429 from `host` backs off: every host that shares it waits.

    The host itself, unless it lies under a `SHARED_ZONES` entry: then the
    zone. Pacing stays on the host, and each limiter folds a backoff on the
    zone into the host's wait (`zone_backoff_of`). robots.txt and redirects stay
    per host, because each company's robots.txt is its own and a redirect to
    another company is a new host however the two are counted.
    """
    for zone in SHARED_ZONES:
        if host == zone or host.endswith("." + zone):
            return zone
    return host


def zone_of(host: str) -> str | None:
    """The `SHARED_ZONES` entry `host` lies under, if any."""
    key = budget_key(host)
    return key if key != host else None


def floor_for(host: str) -> float:
    """The minimum delay this host may be polled at."""
    return MIN_SHARED_API_DELAY_SECONDS if host in SHARED_API_HOSTS else MIN_DELAY_SECONDS


class RateLimiter(Protocol):
    """What `PoliteFetcher` needs from whatever is enforcing §2.6.

    Two implementations: `HostRateLimiter`, which holds its counters in this
    process, and `packages.crawler.host_budget.SharedHostRateLimiter`, which
    holds them in Postgres so that several workers share one counter per host.

    Every mutating method is async. The in-process one never awaits inside
    them, and says so; the shape is set by the implementation that has to
    reach a database, because a call site cannot call two spellings.
    """

    async def acquire(self, host: str) -> float:
        """Wait until `host` may be requested. Returns how long it waited."""
        ...

    async def record(self, host: str) -> None:
        """Note a request that `acquire` did not already account for."""
        ...

    async def penalize(self, host: str, seconds: float) -> None:
        """Back `host` off for at least `seconds`. Only ever extends."""
        ...

    async def raise_delay(self, host: str, seconds: float) -> None:
        """Honour a site's `Crawl-delay` when it exceeds ours."""
        ...

    def delay_for(self, host: str) -> float:
        """The delay currently applied to `host`."""
        ...

    async def wait_for(self, host: str) -> float:
        """Seconds until `host` may be requested, reserving nothing.

        A *peek*, for scheduling only. It must never be used in place of
        `acquire`: between a peek and a request another worker can take the
        slot, so the floor is enforced by `acquire`'s atomic reservation and
        this only answers "is it worth claiming a worker for this right now".
        """
        ...


class RateLimitTooLow(ValueError):
    """A configured delay below the floor. Refused, never clamped."""

    def __init__(self, requested: float, floor: float = MIN_DELAY_SECONDS) -> None:
        super().__init__(
            f"{requested}s between requests is below the {floor}s floor. "
            "This limit is configurable upward only (CLAUDE.md §2.6)."
        )


@dataclass
class HostRateLimiter:
    """Tracks the last request per host and makes callers wait their turn."""

    delay_seconds: float = MIN_DELAY_SECONDS
    #: Injectable for tests; defaults to the monotonic clock.
    clock: Callable[[], float] = time.monotonic
    #: Also injectable, and paired with `clock` — a fake sleeper is expected to
    #: advance the fake clock. Injecting rather than patching `asyncio.sleep`
    #: keeps the substitution local to one limiter instead of process-wide.
    sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep
    #: Per-host overrides. A host absent here uses `delay_seconds`, subject
    #: to its own floor. Refused below the floor, like everything else.
    host_delays: dict[str, float] = field(default_factory=dict)
    _last_request: dict[str, float] = field(default_factory=dict)
    #: Host -> clock time before which it must not be touched, set by a 429
    #: or a Retry-After. Outranks the ordinary delay; never shortens it.
    _blocked_until: dict[str, float] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.delay_seconds < MIN_DELAY_SECONDS:
            raise RateLimitTooLow(self.delay_seconds)
        for host, delay in self.host_delays.items():
            floor = floor_for(host)
            if delay < floor:
                raise RateLimitTooLow(delay, floor)

    def delay_for(self, host: str) -> float:
        """The delay actually applied to `host`.

        A shared ATS API uses its own floor unless overridden upward. A
        company host uses `delay_seconds`, which can never be below 5s.
        """
        if host in self.host_delays:
            return self.host_delays[host]
        if host in SHARED_API_HOSTS:
            return MIN_SHARED_API_DELAY_SECONDS
        return self.delay_seconds

    async def penalize(self, host: str, seconds: float) -> None:
        """Back off `host` for `seconds` — a 429, or a Retry-After header.

        Only ever extends. A server asking for a longer pause than we planned
        gets it; one asking for a shorter pause does not shorten ours.

        Async only to match `RateLimiter`. Nothing here awaits — the shared
        implementation has to reach the database, and one call site cannot
        call two spellings.
        """
        if seconds <= 0:
            return
        until = self.clock() + seconds
        self._blocked_until[host] = max(self._blocked_until.get(host, 0.0), until)
        log.info("rate_limit_penalty", host=host, seconds=round(seconds, 1))

    async def raise_delay(self, host: str, seconds: float) -> None:
        """Honour a site's own `Crawl-delay`, when it asks for more than ours.

        A method rather than `limiter.host_delays[host] = ...` at the call
        site, because the shared limiter has to write this where other workers
        can see it: a `Crawl-delay` one worker reads is a rule for all of them,
        and a dict on one process is not.

        Asking for *less* than we already apply is not an error, it simply
        changes nothing — §2.6 is configurable upward only.

        Nothing is refused here, and the absence of a floor check is the
        point rather than an omission. `delay_for` never returns less than the
        host's floor — `__post_init__` validates every override, and this
        method only ever writes a value larger than the one it just compared
        against — so anything that gets past the line above is already above
        the floor. A check there could not fire, and a safety check that
        cannot fire is worse than none: it reads as protection.
        """
        if seconds <= self.delay_for(host):
            return
        self.host_delays[host] = float(seconds)

    def time_until_ready(self, host: str) -> float:
        """Seconds a caller must wait before touching `host`. 0.0 if ready."""
        now = self.clock()

        # A 429 from another company in this host's zone holds this one too.
        zone = zone_of(host)
        blocked = self._blocked_until.get(host, 0.0)
        if zone is not None:
            blocked = max(blocked, self._blocked_until.get(zone, 0.0))
        penalty = max(0.0, blocked - now)

        last = self._last_request.get(host)
        ordinary = 0.0 if last is None else max(0.0, self.delay_for(host) - (now - last))

        return max(penalty, ordinary)

    def is_ready(self, host: str) -> bool:
        return self.time_until_ready(host) <= 0.0

    async def wait_for(self, host: str) -> float:
        """`time_until_ready`, under the async name the protocol requires."""
        return self.time_until_ready(host)

    def _mark(self, host: str) -> None:
        """The state change behind `record`, with no `async` in front of it.

        `acquire` calls this rather than `record` deliberately. The property
        `tests/test_ratelimit_concurrency.py` exists to protect is that there
        is no await between `acquire`'s final readiness check and the moment
        the request is recorded — with one, two coroutines could both pass the
        check and fire together, and the people who find out are at the far
        end. `await record(...)` on a coroutine that never suspends happens to
        be safe today, and is one added `await` inside `record` away from not
        being.
        """
        self._last_request[host] = self.clock()

    async def record(self, host: str) -> None:
        """Mark a request as just made. Call this even for failed requests.

        A 500 still cost the host a round trip; retrying immediately because
        it did not succeed is exactly the behaviour the floor exists to stop.
        """
        self._mark(host)

    async def acquire(self, host: str) -> float:
        """Wait until `host` may be requested. Returns how long it waited.

        Loops rather than sleeping once, because a sleep can return early.
        `_MAX_WAIT_ROUNDS` bounds it: with a clock that never advances this
        would otherwise spin forever, which is a hang rather than an error.
        """
        waited = 0.0
        for _ in range(_MAX_WAIT_ROUNDS):
            remaining = self.time_until_ready(host)
            if remaining <= 0:
                break
            log.debug("rate_limit_wait", host=host, seconds=round(remaining, 1))
            await self.sleeper(remaining)
            waited += remaining
        else:
            raise RuntimeError(
                f"rate limiter never became ready for {host}; the clock is not "
                "advancing (in tests, the fake sleeper must advance the fake clock)"
            )
        # `_mark`, not `await self.record(...)` — see `_mark`.
        self._mark(host)
        return waited

    def reset(self, host: str | None = None) -> None:
        if host is None:
            self._last_request.clear()
            self._blocked_until.clear()
        else:
            self._last_request.pop(host, None)
            self._blocked_until.pop(host, None)
