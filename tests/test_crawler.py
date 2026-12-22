"""Crawler — Gate 5, and the §2.6 politeness rules.

§2.6 is a correctness requirement, not a preference: "respects robots.txt and
rate limits. Minimum 60s between requests to the same host. Configurable up,
never down." The tests that matter most here are the ones proving the crawler
*cannot* be configured to misbehave.

Nothing reaches the network. Boards come from recorded fixtures via
httpx.MockTransport, and the rate limiter's clock is injected so the waiting
is proven without waiting.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from packages.crawler.crawl import CompanyResult, crawl_all, crawl_company, is_due
from packages.crawler.extract import (
    AshbyExtractor,
    CompanySeed,
    GreenhouseExtractor,
    LeverExtractor,
    SeedFileError,
    _lever_location,
    load_seed,
    posting_hash,
    strip_html,
)
from packages.crawler.fetch import Blocked, PoliteFetcher, build_fetcher, content_hash
from packages.crawler.ratelimit import (
    MIN_DELAY_SECONDS,
    MIN_SHARED_API_DELAY_SECONDS,
    HostRateLimiter,
    RateLimitTooLow,
    floor_for,
)
from packages.crawler.robots import RobotsCache
from packages.crawler.validate import SeedState, validate_seeds


class FakeClock:
    """A clock that only advances when its sleeper is awaited.

    Paired deliberately: a frozen clock with a real sleeper makes `acquire`
    wait forever, which is how the first version of these tests hung.
    """

    def __init__(self, start: float = 0.0) -> None:
        self.now = start
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def limiter(clock: FakeClock | None = None, **kwargs) -> HostRateLimiter:
    fake = clock or FakeClock()
    return HostRateLimiter(clock=fake, sleeper=fake.sleep, **kwargs)


# --------------------------------------------------------------------------
# Rate limiting — the floor is structural
# --------------------------------------------------------------------------


def test_delay_below_the_floor_is_refused() -> None:
    """§2.6 — configurable up, never down. Refused, not clamped."""
    with pytest.raises(RateLimitTooLow, match="configurable upward only"):
        HostRateLimiter(delay_seconds=MIN_DELAY_SECONDS - 1)


def test_delay_at_or_above_the_floor_is_accepted() -> None:
    assert HostRateLimiter(delay_seconds=MIN_DELAY_SECONDS).delay_seconds == MIN_DELAY_SECONDS
    assert HostRateLimiter(delay_seconds=300.0).delay_seconds == 300.0


def test_first_request_to_a_host_is_immediate() -> None:
    lim = limiter()
    assert lim.is_ready("example.com")
    assert lim.time_until_ready("example.com") == 0.0


async def test_second_request_must_wait_the_full_delay() -> None:
    clock = FakeClock(1000.0)
    lim = limiter(clock)

    await lim.record("example.com")
    assert lim.time_until_ready("example.com") == MIN_DELAY_SECONDS

    clock.now += MIN_DELAY_SECONDS - 1
    assert lim.time_until_ready("example.com") == pytest.approx(1.0)

    clock.now += 1.0
    assert lim.is_ready("example.com")


async def test_hosts_are_tracked_independently() -> None:
    lim = limiter()
    await lim.record("a.com")
    assert not lim.is_ready("a.com")
    assert lim.is_ready("b.com")


async def test_a_failed_request_still_counts() -> None:
    """A 500 cost the host a round trip; retrying instantly is the abuse."""
    lim = limiter()
    await lim.record("example.com")  # caller records regardless of status
    assert not lim.is_ready("example.com")


async def test_acquire_waits_then_records() -> None:
    clock = FakeClock()
    lim = limiter(clock)

    await lim.acquire("example.com")
    waited = await lim.acquire("example.com")

    assert waited == pytest.approx(MIN_DELAY_SECONDS)
    assert clock.slept == [MIN_DELAY_SECONDS]


async def test_acquire_fails_loudly_on_a_stopped_clock() -> None:
    """A frozen clock must raise, not spin — that hang cost real debugging."""
    stopped = FakeClock()

    async def never_advance(seconds: float) -> None:
        return None

    lim = HostRateLimiter(clock=stopped, sleeper=never_advance)
    await lim.record("example.com")

    with pytest.raises(RuntimeError, match="clock is not advancing"):
        await lim.acquire("example.com")


def test_build_fetcher_never_goes_below_the_floor() -> None:
    """Even a config file asking for 1s produces a compliant limiter."""
    fetcher = build_fetcher(delay_seconds=1.0)
    assert fetcher.rate_limiter is not None
    assert fetcher.rate_limiter.delay_seconds == MIN_DELAY_SECONDS


# --------------------------------------------------------------------------
# robots.txt
# --------------------------------------------------------------------------


def _robots_transport(body: str, status: int = 200, fail: bool = False):
    def handler(request: httpx.Request) -> httpx.Response:
        if fail:
            raise httpx.ConnectError("boom", request=request)
        if request.url.path == "/robots.txt":
            return httpx.Response(status, text=body)
        return httpx.Response(200, text="page")

    return httpx.MockTransport(handler)


async def test_disallowed_path_is_blocked() -> None:
    cache = RobotsCache(transport=_robots_transport("User-agent: *\nDisallow: /jobs"))
    decision = await cache.check("https://example.com/jobs/1")
    assert not decision.allowed
    assert "disallowed" in decision.reason


async def test_allowed_path_passes() -> None:
    cache = RobotsCache(transport=_robots_transport("User-agent: *\nDisallow: /admin"))
    assert (await cache.check("https://example.com/jobs/1")).allowed


async def test_missing_robots_means_unrestricted() -> None:
    """A 404 is a real answer: the standard reads it as no rules."""
    cache = RobotsCache(transport=_robots_transport("", status=404))
    decision = await cache.check("https://example.com/jobs")
    assert decision.allowed
    assert "no robots.txt" in decision.reason


async def test_unreachable_robots_blocks_rather_than_assumes() -> None:
    """If we cannot read the rules, we do not get to assume they favour us."""
    cache = RobotsCache(transport=_robots_transport("", fail=True))
    decision = await cache.check("https://example.com/jobs")
    assert not decision.allowed
    assert "could not be read" in decision.reason


async def test_server_error_on_robots_blocks() -> None:
    cache = RobotsCache(transport=_robots_transport("", status=503))
    assert not (await cache.check("https://example.com/jobs")).allowed


@pytest.mark.parametrize("status", [401, 403, 410, 451])
async def test_any_4xx_on_robots_means_no_rules_were_published(status: int) -> None:
    """RFC 9309 §2.3.1.3 — a 4xx is "unavailable", and the crawler MAY proceed.

    This was 404-only, which is stricter than the standard and cost real
    coverage: api.ashbyhq.com answers 401 for /robots.txt, so every Ashby
    board was refused at this gate and that extractor crawled nothing at all.
    Being stricter than the standard is not more respectful when the site
    published no rules to respect.
    """
    cache = RobotsCache(transport=_robots_transport("", status=status))

    decision = await cache.check("https://example.com/jobs")

    assert decision.allowed
    assert "no robots.txt" in decision.reason


@pytest.mark.parametrize("status", [500, 502, 503])
async def test_any_5xx_on_robots_still_blocks(status: int) -> None:
    """RFC 9309 §2.3.1.4 — a 5xx means undefined, and "MUST assume complete
    disallow". A site having a bad day is not a site granting permission."""
    cache = RobotsCache(transport=_robots_transport("", status=status))

    assert not (await cache.check("https://example.com/jobs")).allowed


async def test_crawl_delay_is_read() -> None:
    cache = RobotsCache(transport=_robots_transport("User-agent: *\nCrawl-delay: 120\nDisallow:"))
    decision = await cache.check("https://example.com/jobs")
    assert decision.crawl_delay == 120.0


async def test_robots_is_cached_per_host() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, text="User-agent: *\nDisallow:")

    cache = RobotsCache(transport=httpx.MockTransport(handler))
    await cache.check("https://example.com/a")
    await cache.check("https://example.com/b")

    assert calls["n"] == 1


# --------------------------------------------------------------------------
# The fetcher enforces both gates
# --------------------------------------------------------------------------


def _board_transport(payload: dict, robots: str = "User-agent: *\nDisallow:"):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=robots)
        return httpx.Response(200, text=json.dumps(payload))

    return httpx.MockTransport(handler)


def _status_transport(status: int):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:")
        return httpx.Response(status, text="not found")

    return httpx.MockTransport(handler)


def _job(job_id: int, title: str = "Senior Backend Engineer", content: str | None = None):
    # Its own requisition line: two jobs with the same title, place and text
    # are one post, stored once (owner, 2026-12-07; packages/crawler/copies.py).
    if content is None:
        content = f"<p>Python</p><p>Requisition {job_id}</p>"
    return {
        "id": job_id,
        "title": title,
        "absolute_url": f"https://boards.greenhouse.io/acme/jobs/{job_id}",
        "location": {"name": "Remote"},
        "content": content,
    }


async def test_fetch_refuses_a_disallowed_url() -> None:
    fetcher = PoliteFetcher(
        transport=_board_transport({"jobs": []}, robots="User-agent: *\nDisallow: /"),
        rate_limiter=limiter(),
    )
    with pytest.raises(Blocked):
        await fetcher.fetch("https://boards-api.greenhouse.io/v1/boards/acme/jobs")


async def test_fetch_returns_a_content_hash() -> None:
    fetcher = PoliteFetcher(
        transport=_board_transport({"jobs": [_job(1)]}),
        rate_limiter=limiter(),
    )
    result = await fetcher.fetch("https://boards-api.greenhouse.io/v1/boards/acme/jobs")

    assert result.ok
    assert result.content_hash == content_hash(result.text)


async def test_site_crawl_delay_raises_ours_but_never_lowers_it() -> None:
    """A site asking for more space gets it; asking for less changes nothing."""
    slow = PoliteFetcher(
        transport=_board_transport(
            {"jobs": []}, robots="User-agent: *\nCrawl-delay: 300\nDisallow:"
        ),
        rate_limiter=limiter(),
    )
    await slow.fetch("https://example.com/board")
    assert slow.rate_limiter is not None
    # Recorded against the host that asked, not globally.
    assert slow.rate_limiter.delay_for("example.com") == 300.0
    assert slow.rate_limiter.delay_seconds == MIN_DELAY_SECONDS

    fast = PoliteFetcher(
        transport=_board_transport({"jobs": []}, robots="User-agent: *\nCrawl-delay: 1\nDisallow:"),
        rate_limiter=limiter(),
    )
    await fast.fetch("https://example.com/board")
    assert fast.rate_limiter is not None
    assert fast.rate_limiter.delay_for("example.com") == MIN_DELAY_SECONDS


# --------------------------------------------------------------------------
# Extraction
# --------------------------------------------------------------------------


def test_greenhouse_board_url() -> None:
    assert "acme" in GreenhouseExtractor().board_url("acme")


def test_greenhouse_parses_a_board() -> None:
    body = json.dumps({"jobs": [_job(1), _job(2, title="Data Engineer")]})
    postings = GreenhouseExtractor().parse(body, "acme")

    assert len(postings) == 2
    assert postings[0].external_id == "1"
    assert postings[0].title == "Senior Backend Engineer"
    assert postings[0].location == "Remote"
    assert postings[0].ats_type == "greenhouse"


def test_greenhouse_survives_malformed_json() -> None:
    assert GreenhouseExtractor().parse("not json", "acme") == []


def test_missing_fields_stay_none_rather_than_guessed() -> None:
    body = json.dumps({"jobs": [{"id": 7, "absolute_url": "https://x/7"}]})
    posting = GreenhouseExtractor().parse(body, "acme")[0]
    assert posting.title is None
    assert posting.location is None
    assert posting.description_raw is None


def test_strip_html() -> None:
    assert strip_html("<p>Hello <b>world</b></p>") == "Hello world"
    assert strip_html("<p>a</p><p>b</p>") == "a\nb"
    assert strip_html("&amp;") == "&"
    assert strip_html(None) is None
    assert strip_html("<div></div>") is None


def test_script_and_style_are_not_description_text() -> None:
    """Code inside a posting is not something a human wrote about the job.

    description_raw feeds embeddings and the fabrication guard, so a tracking
    snippet landing in it is treated downstream as a fact from the source.
    """
    assert strip_html("<p>Real text.</p><script>var trackingId=42;</script>") == "Real text."
    assert strip_html("<style>.a{color:red}</style><p>Real text.</p>") == "Real text."
    assert strip_html("<noscript>Enable JS</noscript><p>Real.</p>") == "Real."


def test_unclosed_block_still_separates_words() -> None:
    """Boards do emit unclosed <p>. Welding two paragraphs invents a word."""
    assert (
        strip_html("<div><p>Unclosed <strong>bold<p>Next para</div>") == "Unclosed bold\nNext para"
    )


def test_inline_tags_do_not_split_words() -> None:
    assert strip_html("<p>We use <strong>Python</strong> and <em>Go</em>.</p>") == (
        "We use Python and Go."
    )


def test_posting_hash_changes_with_content() -> None:
    a = GreenhouseExtractor().parse(json.dumps({"jobs": [_job(1)]}), "acme")[0]
    b = GreenhouseExtractor().parse(json.dumps({"jobs": [_job(1, content="<p>Rust</p>")]}), "acme")[
        0
    ]
    assert posting_hash(a) != posting_hash(b)


def test_seed_registry_loads() -> None:
    """The registry is hand-picked, and every entry is one this project can use.

    This asserted `len(seeds) >= 40` and passed while 21 of the 50 entries were
    dead boards. Size is not health: a 404 board yields zero postings, which
    reads identically to "nothing new since the last poll", so the count stayed
    reassuring while discovery covered barely half the list.

    Liveness needs the network and belongs in `make validate-seeds`. What can
    be checked offline is that entries are well-formed, unique, and for an ATS
    there is an adapter for.
    """
    seeds = load_seed()

    from packages.crawler.extract import extractor_for

    assert len(seeds) >= 20, "the registry should be hand-picked, not empty"
    assert all(s.slug for s in seeds)

    # Every entry must be an ATS we can actually read. This used to assert
    # "greenhouse", which stopped being the invariant the moment the Lever and
    # Ashby extractors landed — the real rule was always "there is an
    # extractor for this", and that is what an import can violate.
    unreadable = [s.name for s in seeds if extractor_for(s.ats) is None]
    assert not unreadable, f"no extractor for: {unreadable}"

    # Keyed on the pair: "acme" on Greenhouse and "acme" on Lever are two
    # different boards, and deduplicating on the slug alone would drop one.
    pairs = [(s.ats, s.slug) for s in seeds]
    assert len(pairs) == len(set(pairs)), "a duplicate entry polls the same board twice"


async def test_seed_validation_checks_rendered_board_after_api_404() -> None:
    statuses = {
        ("boards-api.greenhouse.io", "api-only"): 200,
        ("boards-api.greenhouse.io", "rendered-only"): 404,
        ("job-boards.greenhouse.io", "rendered-only"): 200,
        ("boards-api.greenhouse.io", "missing"): 404,
        ("job-boards.greenhouse.io", "missing"): 404,
    }
    request_times: dict[str, list[float]] = {}
    clock = FakeClock()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        request_times.setdefault(request.url.host, []).append(clock.now)
        if request.url.host.startswith("boards-api"):
            slug = request.url.path.split("/")[-2]
            body = json.dumps({"jobs": []})
        else:
            slug = request.url.path.strip("/")
            body = "<title>Jobs</title>"
        return httpx.Response(statuses[(request.url.host, slug)], text=body)

    fetcher = PoliteFetcher(transport=httpx.MockTransport(handler), rate_limiter=limiter(clock))
    seeds = [
        CompanySeed(name="API", slug="api-only"),
        CompanySeed(name="Rendered", slug="rendered-only"),
        CompanySeed(name="Missing", slug="missing"),
    ]

    results = await validate_seeds(seeds, fetcher)

    assert [result.state for result in results] == [
        SeedState.API,
        SeedState.RENDERED_ONLY,
        SeedState.MISSING,
    ]
    # The API host is the shared multi-tenant one; the rendered board is
    # not, and still gets the full §2.6 floor. Both are asserted here so a
    # future edit cannot quietly promote the second one.
    api_gap = MIN_SHARED_API_DELAY_SECONDS
    assert request_times["boards-api.greenhouse.io"] == [0.0, api_gap, api_gap * 2]
    rendered_times = request_times["job-boards.greenhouse.io"]
    assert rendered_times[1] - rendered_times[0] >= MIN_DELAY_SECONDS


async def test_seed_validation_keeps_recorded_unsupported_ats() -> None:
    """An ATS we cannot read is reported, never rewritten or dropped.

    Stood in for by `taleo` rather than `workday`, which is what this said
    until Workday gained an extractor. The test is about what happens to a
    registry row naming an ATS with no reader, so it needs one that really
    has none.
    """
    fetcher = PoliteFetcher(transport=httpx.MockTransport(lambda request: httpx.Response(500)))

    results = await validate_seeds([CompanySeed(name="Moved", slug="moved", ats="taleo")], fetcher)

    assert results[0].state is SeedState.OTHER_ATS


async def test_seed_validation_survives_a_blocked_host() -> None:
    """One unreadable robots.txt must not abandon the rest of the list."""
    fetcher = PoliteFetcher(transport=httpx.MockTransport(lambda request: httpx.Response(500)))

    results = await validate_seeds(
        [CompanySeed(name="Blocked", slug="blocked", ats="lever")], fetcher
    )

    assert results[0].state is SeedState.BLOCKED


# --------------------------------------------------------------------------
# Gate 5 — change detection
# --------------------------------------------------------------------------


@pytest.fixture
def seed() -> CompanySeed:
    return CompanySeed(name="Acme", slug="acme", poll_interval_s=0)


async def test_first_crawl_emits_postings(db_session, seed) -> None:
    fetcher = PoliteFetcher(
        transport=_board_transport({"jobs": [_job(1), _job(2)]}),
        rate_limiter=limiter(),
    )

    result = await crawl_company(db_session, seed, fetcher, force=True)

    assert result.fetched
    assert result.new_postings == 2
    assert result.emitted == 2


async def test_second_crawl_emits_nothing(db_session, seed) -> None:
    """Gate 5: a second run over unchanged boards emits zero postings."""
    payload = {"jobs": [_job(1), _job(2)]}
    fetcher = PoliteFetcher(
        transport=_board_transport(payload),
        rate_limiter=limiter(),
    )

    first = await crawl_company(db_session, seed, fetcher, force=True)
    second = await crawl_company(db_session, seed, fetcher, force=True)

    assert first.emitted == 2
    assert second.emitted == 0


async def test_an_edited_posting_is_emitted_again(db_session, seed) -> None:
    fetcher_a = PoliteFetcher(
        transport=_board_transport({"jobs": [_job(1)]}),
        rate_limiter=limiter(),
    )
    await crawl_company(db_session, seed, fetcher_a, force=True)

    fetcher_b = PoliteFetcher(
        transport=_board_transport({"jobs": [_job(1, content="<p>Now with Rust</p>")]}),
        rate_limiter=limiter(),
    )
    second = await crawl_company(db_session, seed, fetcher_b, force=True)

    assert second.updated_postings == 1


async def test_a_removed_posting_is_closed(db_session, seed) -> None:
    fetcher_a = PoliteFetcher(
        transport=_board_transport({"jobs": [_job(1), _job(2)]}),
        rate_limiter=limiter(),
    )
    await crawl_company(db_session, seed, fetcher_a, force=True)

    fetcher_b = PoliteFetcher(
        transport=_board_transport({"jobs": [_job(1)]}),
        rate_limiter=limiter(),
    )
    second = await crawl_company(db_session, seed, fetcher_b, force=True)

    assert second.closed_postings == 1


async def test_an_empty_board_does_not_close_everything(db_session, seed) -> None:
    """A parse that yields nothing is treated as a broken extractor.

    HTTP 200 with a payload we cannot read is indistinguishable from an
    employer closing every requisition at once, and the two call for opposite
    responses. Guessing "they closed" drops the postings out of the match feed
    with no error raised anywhere, so the crawler declines to guess.
    """
    fetcher_a = PoliteFetcher(
        transport=_board_transport({"jobs": [_job(1), _job(2)]}),
        rate_limiter=limiter(),
    )
    await crawl_company(db_session, seed, fetcher_a, force=True)

    # The shape changed; the extractor now reads nothing out of a 200.
    fetcher_b = PoliteFetcher(
        transport=_board_transport({"results": [{"id": 1}]}),
        rate_limiter=limiter(),
    )
    second = await crawl_company(db_session, seed, fetcher_b, force=True)

    assert second.closed_postings == 0
    assert second.suspect_parse


async def test_a_suspect_parse_is_retried_rather_than_cached(db_session, seed) -> None:
    """The board hash is not recorded, so the next cycle re-reads and re-warns."""
    await crawl_company(
        db_session,
        seed,
        PoliteFetcher(transport=_board_transport({"jobs": [_job(1)]}), rate_limiter=limiter()),
        force=True,
    )
    broken = PoliteFetcher(transport=_board_transport({"results": []}), rate_limiter=limiter())

    first = await crawl_company(db_session, seed, broken, force=True)
    again = await crawl_company(db_session, seed, broken, force=True)

    assert first.suspect_parse
    # Had the hash been recorded, this second pass would short-circuit on
    # "unchanged" and report nothing at all.
    assert again.suspect_parse


async def test_a_genuinely_empty_board_with_nothing_open_is_not_suspect(db_session, seed) -> None:
    """No open postings means nothing to protect, and nothing to warn about."""
    fetcher = PoliteFetcher(transport=_board_transport({"jobs": []}), rate_limiter=limiter())

    result = await crawl_company(db_session, seed, fetcher, force=True)

    assert not result.suspect_parse
    assert result.closed_postings == 0


async def test_suspect_boards_are_named_in_the_report(db_session, seed) -> None:
    await crawl_company(
        db_session,
        seed,
        PoliteFetcher(transport=_board_transport({"jobs": [_job(1)]}), rate_limiter=limiter()),
        force=True,
    )
    report = await crawl_all(
        db_session,
        [seed],
        PoliteFetcher(transport=_board_transport({"results": []}), rate_limiter=limiter()),
        force=True,
    )

    assert report.suspect == ["Acme"]
    assert "suspect" in report.summary()


async def test_poll_interval_is_respected(db_session) -> None:
    seed = CompanySeed(name="Acme", slug="acme", poll_interval_s=86400)
    fetcher = PoliteFetcher(
        transport=_board_transport({"jobs": [_job(1)]}),
        rate_limiter=limiter(),
    )

    await crawl_company(db_session, seed, fetcher, force=True)
    second = await crawl_company(db_session, seed, fetcher)

    assert second.skipped_reason == "not due yet"


async def test_blocked_company_is_skipped_not_fatal(db_session, seed) -> None:
    """Being told no is a normal outcome; the cycle carries on."""
    fetcher = PoliteFetcher(
        transport=_board_transport({"jobs": []}, robots="User-agent: *\nDisallow: /"),
        rate_limiter=limiter(),
    )

    report = await crawl_all(db_session, [seed], fetcher, force=True)

    assert report.emitted == 0
    assert report.blocked == ["Acme"]


async def test_404_board_is_reported_not_counted_as_empty(db_session, seed) -> None:
    """A dead API board must be visible in worker output, not look healthy."""
    fetcher = PoliteFetcher(transport=_status_transport(404), rate_limiter=limiter())

    report = await crawl_all(db_session, [seed], fetcher, force=True)

    assert report.fetched == 1
    assert report.failed == ["Acme"]
    assert report.results[0].error == "HTTP 404"
    assert "Acme: HTTP 404" in report.summary()


async def test_empty_200_board_is_not_a_failure(db_session, seed) -> None:
    fetcher = PoliteFetcher(transport=_board_transport({"jobs": []}), rate_limiter=limiter())

    report = await crawl_all(db_session, [seed], fetcher, force=True)

    assert report.emitted == 0
    assert report.failed == []


async def test_unknown_ats_is_skipped(db_session) -> None:
    """`taleo` rather than `workday`, which this used before Workday gained an
    extractor — and which then passed for the wrong reason, because the slug
    error it started raising happened to contain the word being asserted on."""
    seed = CompanySeed(name="Acme", slug="acme", ats="taleo")
    fetcher = PoliteFetcher(
        transport=_board_transport({"jobs": []}),
        rate_limiter=limiter(),
    )

    result = await crawl_company(db_session, seed, fetcher, force=True)

    assert result.skipped_reason is not None
    assert "taleo" in result.skipped_reason


async def test_full_cycle_respects_the_rate_limit(db_session) -> None:
    """Gate 5: a cycle over the registry never exceeds the per-host limit."""
    clock = FakeClock()
    seeds = [CompanySeed(name=f"C{i}", slug=f"c{i}", poll_interval_s=0) for i in range(5)]
    fetcher = PoliteFetcher(
        transport=_board_transport({"jobs": [_job(1)]}), rate_limiter=limiter(clock)
    )

    report = await crawl_all(db_session, seeds, fetcher, force=True)

    assert report.fetched == 5
    # Same host every time, so four waits between five fetches. That host is
    # the shared Greenhouse API, which has its own floor — the cycle is fast
    # because the floor is lower, never because a floor was skipped.
    floor = floor_for("boards-api.greenhouse.io")
    assert floor == MIN_SHARED_API_DELAY_SECONDS
    assert clock.slept == [floor] * 4
    assert all(s >= floor for s in clock.slept)


def test_is_due_without_a_previous_poll(db_session) -> None:
    from packages.core.models import Company

    assert is_due(Company(name="Never polled", poll_interval_s=3600))


# --------------------------------------------------------------------------
# The legacy cycle locks the company row only after the board fetch
# --------------------------------------------------------------------------


class _HeldBoard:
    """A board fetch that waits until the test lets it answer."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        self.started.set()
        await self.release.wait()
        return httpx.Response(200, json=self.payload)

    def fetcher(self) -> PoliteFetcher:
        return PoliteFetcher(
            transport=httpx.MockTransport(self.handler),
            rate_limiter=limiter(),
            record_metrics=False,
        )


async def _held_crawl(
    committing_sessionmaker: async_sessionmaker[AsyncSession],
    seed: CompanySeed,
    board: _HeldBoard,
) -> asyncio.Task[CompanyResult]:
    """Start a committing legacy crawl and return once its fetch is in flight."""

    async def crawl() -> CompanyResult:
        async with committing_sessionmaker() as session:
            result = await crawl_company(session, seed, board.fetcher(), force=True)
            await session.commit()
            return result

    task = asyncio.create_task(crawl())
    await asyncio.wait_for(board.started.wait(), timeout=5)
    return task


async def _existing(
    committing_sessionmaker: async_sessionmaker[AsyncSession], **values: Any
) -> uuid.UUID:
    from packages.core.models import Company

    async with committing_sessionmaker() as session:
        company = Company(
            name="Acme",
            ats_type="greenhouse",
            slug="acme",
            careers_url="https://acme.com/old-careers",
            domain="old.acme.com",
            poll_interval_s=0,
            **values,
        )
        session.add(company)
        await session.commit()
        return company.id


async def test_legacy_crawl_does_not_hold_the_company_row_during_the_fetch(
    committing_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    """A changed seed value used to be flushed, and the row locked, before the fetch."""
    from packages.core.models import Company

    company_id = await _existing(committing_sessionmaker)
    seed = CompanySeed(
        name="Acme", slug="acme", careers_url="https://acme.com/careers", poll_interval_s=0
    )
    board = _HeldBoard({"jobs": [_job(1)]})
    task = await _held_crawl(committing_sessionmaker, seed, board)
    try:
        async with committing_sessionmaker() as other:
            locked = await other.scalar(
                select(Company).where(Company.id == company_id).with_for_update(nowait=True)
            )
            assert locked is not None
            await other.rollback()
    finally:
        board.release.set()
        result = await asyncio.wait_for(task, timeout=5)
    assert result.new_postings == 1


async def test_owner_correction_during_the_fetch_survives_the_legacy_crawl(
    committing_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    from packages.core.models import Company, Posting

    company_id = await _existing(committing_sessionmaker)
    seed = CompanySeed(
        name="Acme", slug="acme", careers_url="https://acme.com/careers", poll_interval_s=0
    )
    board = _HeldBoard({"jobs": [_job(1)]})
    task = await _held_crawl(committing_sessionmaker, seed, board)
    corrected_at = datetime.now(UTC)
    try:
        async with committing_sessionmaker() as owner:
            company = await owner.get(Company, company_id, with_for_update={"nowait": True})
            assert company is not None
            company.careers_url = "https://jobs.lever.co/acme-real"
            company.ats_type = "lever"
            company.slug = "acme-real"
            company.source_verified_at = corrected_at
            company.source_evidence = {"method": "careers_correction"}
            await owner.commit()
    finally:
        board.release.set()
        result = await asyncio.wait_for(task, timeout=5)

    assert result.skipped_reason == "active board changed"
    async with committing_sessionmaker() as check:
        company = await check.get(Company, company_id)
        assert company is not None
        assert company.careers_url == "https://jobs.lever.co/acme-real"
        assert (company.ats_type, company.slug) == ("lever", "acme-real")
        assert company.domain == "old.acme.com"
        assert company.source_evidence == {"method": "careers_correction"}
        assert company.last_polled_at is None
        assert (await check.scalars(select(Posting))).all() == []


async def test_changed_seed_values_are_still_applied_after_the_fetch(
    committing_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    from packages.core.models import Company

    company_id = await _existing(committing_sessionmaker)
    seed = CompanySeed(
        name="Acme",
        slug="acme",
        careers_url="https://acme.com/careers",
        domain="acme.com",
        poll_interval_s=7200,
    )
    board = _HeldBoard({"jobs": [_job(1)]})
    task = await _held_crawl(committing_sessionmaker, seed, board)
    board.release.set()
    result = await asyncio.wait_for(task, timeout=5)

    assert result.new_postings == 1
    async with committing_sessionmaker() as check:
        company = await check.get(Company, company_id)
        assert company is not None
        assert company.careers_url == "https://acme.com/careers"
        assert company.domain == "acme.com"
        assert company.poll_interval_s == 7200
        assert company.last_polled_at is not None


async def test_changed_seed_values_are_applied_when_the_poll_is_skipped(
    db_session: AsyncSession,
) -> None:
    from packages.core.models import Company

    db_session.add(
        Company(
            name="Acme",
            ats_type="greenhouse",
            slug="acme",
            poll_interval_s=86400,
            last_polled_at=datetime.now(UTC),
        )
    )
    await db_session.flush()
    seed = CompanySeed(name="Acme", slug="acme", domain="acme.com", poll_interval_s=90000)
    fetcher = PoliteFetcher(transport=_board_transport({"jobs": []}), rate_limiter=limiter())

    result = await crawl_company(db_session, seed, fetcher)

    assert result.skipped_reason == "not due yet"
    company = await db_session.scalar(select(Company).where(Company.name == "Acme"))
    assert company is not None
    assert (company.domain, company.poll_interval_s) == ("acme.com", 90000)


# --------------------------------------------------------------------------
# Per-company commits in a crawl cycle (brief 172)
# --------------------------------------------------------------------------


async def test_crawl_cycle_releases_company_lock_before_polling_the_next(
    worker_session: AsyncSession,
    committing_sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """After Alpha is polled and while Beta is mid-fetch, Alpha's row is unlocked."""
    from apps.worker import crawl_job
    from packages.core.models import Company, CrawlRun, Posting
    from packages.core.queue import claim_task, enqueue

    alpha = Company(name="Alpha", ats_type="greenhouse", slug="alpha", poll_interval_s=0)
    beta = Company(name="Beta", ats_type="greenhouse", slug="beta", poll_interval_s=0)
    worker_session.add_all([alpha, beta])
    await worker_session.flush()
    alpha_id = alpha.id

    seed_file = tmp_path / "companies.yaml"
    seed_file.write_text(
        "companies:\n"
        '  - name: "Alpha"\n    slug: "alpha"\n    ats: "greenhouse"\n    poll_interval_s: 0\n'
        '  - name: "Beta"\n    slug: "beta"\n    ats: "greenhouse"\n    poll_interval_s: 0\n'
    )
    await enqueue(worker_session, "crawl", {"seed_path": str(seed_file), "force": True})
    claimed = await claim_task(worker_session, worker_id="crawl-worker", kinds=["crawl"])
    assert claimed is not None
    await worker_session.commit()

    beta_started = asyncio.Event()
    beta_release = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if "/alpha/" in request.url.path:
            return httpx.Response(200, json={"jobs": [_job(1, title="Alpha Engineer")]})
        beta_started.set()
        await beta_release.wait()
        return httpx.Response(200, json={"jobs": [_job(2, title="Beta Engineer")]})

    fetcher = PoliteFetcher(
        transport=httpx.MockTransport(handler), rate_limiter=limiter(), record_metrics=False
    )
    monkeypatch.setattr(crawl_job, "build_fetcher", lambda *a, **k: fetcher)

    cycle = asyncio.create_task(crawl_job.handle_crawl(worker_session, claimed))
    try:
        await asyncio.wait_for(beta_started.wait(), timeout=5)
        async with committing_sessionmaker() as other:
            locked = await other.scalar(
                select(Company).where(Company.id == alpha_id).with_for_update(nowait=True)
            )
            assert locked is not None
            assert locked.last_polled_at is not None
            alpha_postings = (
                await other.scalars(select(Posting).where(Posting.company_id == alpha_id))
            ).all()
            assert len(alpha_postings) == 1
            await other.rollback()
    finally:
        beta_release.set()
        await asyncio.wait_for(cycle, timeout=5)
        await worker_session.commit()

    async with committing_sessionmaker() as check:
        run = (await check.scalars(select(CrawlRun))).one()
        assert run.status == "completed"
        assert run.companies_total == 2
        assert run.companies_fetched == 2
        assert run.companies_failed == 0
        assert run.postings_new == 2


async def test_crawl_cycle_rolls_back_when_claim_generation_changes(
    worker_session: AsyncSession,
    committing_sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from sqlalchemy import update

    from apps.worker import crawl_job
    from packages.core.models import Company, CrawlRun, QueueTask
    from packages.core.queue import ClaimOwnershipLost, claim_task, enqueue

    seed_file = tmp_path / "companies.yaml"
    seed_file.write_text(
        "companies:\n"
        '  - name: "Alpha"\n    slug: "alpha"\n    ats: "greenhouse"\n'
        '  - name: "Beta"\n    slug: "beta"\n    ats: "greenhouse"\n'
    )
    await enqueue(worker_session, "crawl", {"seed_path": str(seed_file), "force": True})
    claimed = await claim_task(worker_session, worker_id="crawl-worker", kinds=["crawl"])
    assert claimed is not None
    await worker_session.commit()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if "/beta/" in request.url.path:
            async with committing_sessionmaker() as other:
                await other.execute(
                    update(QueueTask)
                    .where(QueueTask.id == claimed.task_id)
                    .values(attempts=QueueTask.attempts + 1)
                )
                await other.commit()
        return httpx.Response(200, json={"jobs": [_job(1, title="Role")]})

    fetcher = PoliteFetcher(
        transport=httpx.MockTransport(handler), rate_limiter=limiter(), record_metrics=False
    )
    monkeypatch.setattr(crawl_job, "build_fetcher", lambda: fetcher)

    with pytest.raises(ClaimOwnershipLost):
        await crawl_job.handle_crawl(worker_session, claimed)

    async with committing_sessionmaker() as check:
        assert (await check.scalars(select(Company.name))).all() == ["Alpha"]
        run = (await check.scalars(select(CrawlRun))).one()
        assert run.status == "aborted"
        assert run.companies_fetched == 1
        assert run.companies_failed == 0
        assert run.postings_new == 1


async def test_crawl_cycle_rolls_back_one_raising_company_and_keeps_others(
    worker_session: AsyncSession,
    committing_sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """One company raising mid-write rolls back alone; others commit and run counts match."""
    from apps.worker import crawl_job
    from packages.core.models import Company, CompanyCrawlState, CrawlRun, Posting
    from packages.core.queue import claim_task, enqueue
    from packages.crawler import crawl as crawl_mod

    alpha = Company(name="Alpha", ats_type="greenhouse", slug="alpha", poll_interval_s=0)
    beta = Company(name="Beta", ats_type="greenhouse", slug="beta", poll_interval_s=0)
    gamma = Company(name="Gamma", ats_type="greenhouse", slug="gamma", poll_interval_s=0)
    worker_session.add_all([alpha, beta, gamma])
    await worker_session.flush()
    beta_id = beta.id

    seed_file = tmp_path / "companies.yaml"
    seed_file.write_text(
        "companies:\n"
        '  - name: "Alpha"\n    slug: "alpha"\n    ats: "greenhouse"\n    poll_interval_s: 0\n'
        '  - name: "Beta"\n    slug: "beta"\n    ats: "greenhouse"\n    poll_interval_s: 0\n'
        '  - name: "Gamma"\n    slug: "gamma"\n    ats: "greenhouse"\n    poll_interval_s: 0\n'
    )
    await enqueue(worker_session, "crawl", {"seed_path": str(seed_file), "force": True})
    claimed = await claim_task(worker_session, worker_id="crawl-worker", kinds=["crawl"])
    assert claimed is not None
    await worker_session.commit()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        slug = request.url.path.split("/")[3]
        return httpx.Response(200, json={"jobs": [_job(1, title=f"{slug} engineer")]})

    fetcher = PoliteFetcher(
        transport=httpx.MockTransport(handler), rate_limiter=limiter(), record_metrics=False
    )
    monkeypatch.setattr(crawl_job, "build_fetcher", lambda *a, **k: fetcher)

    real_close_missing = crawl_mod._close_missing

    async def boom_on_beta(session: AsyncSession, company: Any, *args: Any, **kwargs: Any) -> Any:
        if company.name == "Beta":
            raise RuntimeError("boom during write")
        return await real_close_missing(session, company, *args, **kwargs)

    monkeypatch.setattr(crawl_mod, "_close_missing", boom_on_beta)

    await crawl_job.handle_crawl(worker_session, claimed)
    await worker_session.commit()

    async with committing_sessionmaker() as check:
        postings = list((await check.scalars(select(Posting))).all())
        assert sorted(p.title or "" for p in postings) == ["alpha engineer", "gamma engineer"]

        beta_row = await check.get(Company, beta_id)
        assert beta_row is not None
        assert beta_row.last_polled_at is None, "Beta's partial writes must be rolled back"

        run = (await check.scalars(select(CrawlRun))).one()
        assert run.status == "completed"
        assert run.companies_total == 3
        assert run.companies_fetched == 2
        assert run.companies_failed == 1
        assert run.postings_new == 2

        beta_state = await check.scalar(
            select(CompanyCrawlState).where(CompanyCrawlState.company_id == beta_id)
        )
        assert beta_state is not None
        assert beta_state.last_status == "error"
        assert beta_state.consecutive_failures == 1
        assert beta_state.last_run_id == run.id
        assert beta_state.last_error is not None and "RuntimeError" in beta_state.last_error


async def test_first_company_raising_preserves_run_row_and_continues(
    worker_session: AsyncSession,
    committing_sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If the very first company raises under commit_each, the run row survives."""
    from packages.core.models import Company, CrawlRun, Posting
    from packages.crawler import crawl as crawl_mod
    from packages.crawler.crawl import CrawlReport
    from packages.crawler.runs import finish_run, start_run, state_recorder

    worker_session.add_all(
        [
            Company(name="Alpha", ats_type="greenhouse", slug="alpha", poll_interval_s=0),
            Company(name="Beta", ats_type="greenhouse", slug="beta", poll_interval_s=0),
        ]
    )
    await worker_session.commit()

    seeds = [
        CompanySeed(name="Alpha", slug="alpha", poll_interval_s=0),
        CompanySeed(name="Beta", slug="beta", poll_interval_s=0),
    ]
    fetcher = PoliteFetcher(
        transport=_board_transport({"jobs": [_job(1, title="Role")]}),
        rate_limiter=limiter(),
        record_metrics=False,
    )

    real_close_missing = crawl_mod._close_missing

    async def boom_on_alpha(session: AsyncSession, company: Any, *args: Any, **kwargs: Any) -> Any:
        if company.name == "Alpha":
            raise RuntimeError("first company blew up")
        return await real_close_missing(session, company, *args, **kwargs)

    monkeypatch.setattr(crawl_mod, "_close_missing", boom_on_alpha)

    # Deliberately do not commit `start_run` before calling `crawl_all`.
    run = await start_run(worker_session, trigger="manual", companies_total=2)
    report = CrawlReport()
    await crawl_all(
        worker_session,
        seeds,
        fetcher,
        force=True,
        on_result=state_recorder(worker_session, run),
        report=report,
        commit_each=True,
    )
    await finish_run(worker_session, run, report)
    await worker_session.commit()

    async with committing_sessionmaker() as check:
        stored = await check.get(CrawlRun, run.id)
        assert stored is not None
        assert stored.status == "completed"
        assert stored.companies_total == 2
        assert stored.companies_fetched == 1
        assert stored.companies_failed == 1
        assert stored.postings_new == 1
        postings = list((await check.scalars(select(Posting))).all())
        assert len(postings) == 1


async def test_raising_new_company_keeps_one_failed_attempt(
    worker_session: AsyncSession,
    committing_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    from packages.core.models import Company, CompanyCrawlState, Posting
    from packages.crawler.runs import start_run, state_recorder

    seed = CompanySeed(name="Alpha", slug="alpha")
    fetcher = PoliteFetcher(
        transport=_board_transport({"jobs": [_job(1, title="Role")]}),
        rate_limiter=limiter(),
        record_metrics=False,
    )
    run = await start_run(worker_session, trigger="manual", companies_total=1)
    run_id = run.id
    record = state_recorder(worker_session, run)
    rolled_back_id: uuid.UUID | None = None

    async def fail_after_write(company: Company | None, result: CompanyResult) -> None:
        nonlocal rolled_back_id
        if result.fetched:
            assert company is not None
            rolled_back_id = company.id
            await record(company, result)
            await worker_session.flush()
            raise RuntimeError("poll transaction failed")
        await record(company, result)

    report = await crawl_all(
        worker_session, [seed], fetcher, on_result=fail_after_write, commit_each=True
    )

    assert report.failed == ["Alpha"]
    assert rolled_back_id is not None
    async with committing_sessionmaker() as check:
        company = (await check.scalars(select(Company))).one()
        assert company.id != rolled_back_id
        assert company.last_polled_at is None
        assert company.board_hash is None
        assert (await check.scalars(select(Posting))).all() == []
        state = (await check.scalars(select(CompanyCrawlState))).one()
        assert state.company_id == company.id
        assert state.last_status == "error"
        assert state.consecutive_failures == 1
        assert state.last_success_at is None
        assert state.last_run_id == run_id


async def test_crawl_all_recreates_missing_company_after_rollback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock, Mock

    from packages.core.models import Company
    from packages.crawler import crawl as crawl_mod

    session = AsyncMock(spec=AsyncSession)
    session.in_transaction = Mock(return_value=False)
    session.scalar.return_value = None
    seed = CompanySeed(name="Alpha", slug="alpha")
    fetcher = PoliteFetcher(rate_limiter=limiter(), record_metrics=False)
    monkeypatch.setattr(
        crawl_mod, "crawl_company", AsyncMock(side_effect=RuntimeError("poll failed"))
    )

    async def record(company: Company | None, result: CompanyResult) -> None:
        session.rollback.assert_awaited_once()
        session.commit.assert_not_awaited()

    on_result = AsyncMock(side_effect=record)
    report = await crawl_all(session, [seed], fetcher, on_result=on_result, commit_each=True)

    on_result.assert_awaited_once()
    assert on_result.await_args is not None
    company, result = on_result.await_args.args
    assert isinstance(company, Company)
    assert company.name == "Alpha"
    assert company.slug == "alpha"
    session.add.assert_called_once_with(company)
    assert result is report.results[0]
    assert report.failed == ["Alpha"]
    session.commit.assert_awaited_once()


async def test_aborted_crawl_cycle_commits_aborted_run_with_progress(
    worker_session: AsyncSession,
    committing_sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """An aborting cycle still closes and commits the run as `aborted` with partial counts."""
    from apps.worker import crawl_job
    from packages.core.models import CrawlRun
    from packages.core.queue import claim_task, enqueue

    seed_file = tmp_path / "companies.yaml"
    seed_file.write_text(
        "companies:\n"
        '  - name: "Alpha"\n    slug: "alpha"\n    ats: "greenhouse"\n    poll_interval_s: 0\n'
        '  - name: "Beta"\n    slug: "beta"\n    ats: "greenhouse"\n    poll_interval_s: 0\n'
    )
    await enqueue(worker_session, "crawl", {"seed_path": str(seed_file), "force": True})
    claimed = await claim_task(worker_session, worker_id="crawl-worker", kinds=["crawl"])
    assert claimed is not None
    await worker_session.commit()

    fetcher = PoliteFetcher(
        transport=_board_transport({"jobs": [_job(1, title="Role")]}),
        rate_limiter=limiter(),
        record_metrics=False,
    )
    monkeypatch.setattr(crawl_job, "build_fetcher", lambda *a, **k: fetcher)

    async def abort_after_first(
        session: AsyncSession,
        seeds: list[CompanySeed],
        f: PoliteFetcher,
        *,
        report: Any = None,
        **kwargs: Any,
    ) -> Any:
        await crawl_all(session, seeds[:1], f, report=report, **kwargs)
        raise RuntimeError("cycle aborted")

    monkeypatch.setattr(crawl_job, "crawl_all", abort_after_first)

    with pytest.raises(RuntimeError, match="cycle aborted"):
        await crawl_job.handle_crawl(worker_session, claimed)
    # Mirror `apps/worker/run.py`, which rolls back the session when a handler raises.
    await worker_session.rollback()

    async with committing_sessionmaker() as check:
        run = (await check.scalars(select(CrawlRun))).one()
        assert run.status == "aborted"
        assert run.companies_total == 2
        assert run.companies_fetched == 1
        assert run.postings_new == 1


@pytest.mark.parametrize("failure_point", ["cancelled", "deadline", "finalize", "commit"])
async def test_crawl_cycle_closes_interrupted_run(
    monkeypatch: pytest.MonkeyPatch, failure_point: str
) -> None:
    from unittest.mock import AsyncMock

    from apps.worker import crawl_job
    from packages.core.models import CrawlRun, QueueTask
    from packages.core.queue import ClaimedTask
    from packages.crawler.crawl import CrawlReport

    session = AsyncMock(spec=AsyncSession)
    claimed = ClaimedTask(task=QueueTask(payload_json={}), reclaimed=False, previous_owner=None)
    run = CrawlRun(id=uuid.uuid4())
    result = CompanyResult(company="Alpha", fetched=True, new_postings=1)
    failure = RuntimeError("finalization failed")
    cancelled = asyncio.CancelledError("worker cancelled")
    deadline = asyncio.timeout(None)

    async def poll(*args: Any, report: CrawlReport, **kwargs: Any) -> None:
        report.results.append(result)
        if failure_point == "cancelled":
            raise cancelled
        if failure_point == "deadline":
            deadline.reschedule(asyncio.get_running_loop().time())
            await asyncio.Future[None]()

    finish = AsyncMock(side_effect=[failure, None] if failure_point == "finalize" else None)
    if failure_point == "commit":
        session.commit.side_effect = [None, failure, None]
    monkeypatch.setattr(crawl_job, "load_seed", lambda _: [CompanySeed(name="Alpha", slug="alpha")])
    monkeypatch.setattr(crawl_job, "start_run", AsyncMock(return_value=run))
    monkeypatch.setattr(crawl_job, "state_recorder", lambda *args: None)
    monkeypatch.setattr(crawl_job, "build_fetcher", lambda: AsyncMock())
    monkeypatch.setattr(crawl_job, "crawl_all", poll)
    monkeypatch.setattr(crawl_job, "finish_run", finish)

    expected = {
        "cancelled": asyncio.CancelledError,
        "deadline": TimeoutError,
        "finalize": RuntimeError,
        "commit": RuntimeError,
    }
    with pytest.raises(expected[failure_point]) as raised:
        async with deadline:
            await crawl_job.handle_crawl(session, claimed)

    if failure_point != "deadline":
        assert raised.value is (cancelled if failure_point == "cancelled" else failure)
    session.rollback.assert_awaited_once()
    assert session.commit.await_count == (3 if failure_point == "commit" else 2)
    finish.assert_awaited_with(session, run, CrawlReport(results=[result]), status="aborted")


@pytest.mark.parametrize("poll_failed", [False, True])
async def test_crawl_all_stops_when_company_commit_loses_claim(
    monkeypatch: pytest.MonkeyPatch, poll_failed: bool
) -> None:
    from unittest.mock import AsyncMock, Mock

    from packages.core.queue import ClaimOwnershipLost
    from packages.crawler import crawl as crawl_mod
    from packages.crawler.crawl import CrawlReport

    session = AsyncMock(spec=AsyncSession)
    session.in_transaction = Mock(return_value=False)
    seeds = [CompanySeed(name="Alpha", slug="alpha"), CompanySeed(name="Beta", slug="beta")]
    fetcher = PoliteFetcher(rate_limiter=limiter(), record_metrics=False)
    poll = AsyncMock(
        return_value=CompanyResult(company="Alpha"),
        side_effect=RuntimeError("poll failed") if poll_failed else None,
    )
    monkeypatch.setattr(crawl_mod, "crawl_company", poll)
    lost = ClaimOwnershipLost("claim changed")
    before_commit = AsyncMock(side_effect=lost)
    report = CrawlReport()

    with pytest.raises(ClaimOwnershipLost) as raised:
        await crawl_all(
            session,
            seeds,
            fetcher,
            report=report,
            commit_each=True,
            on_result=AsyncMock(),
            before_commit=before_commit,
        )

    assert raised.value is lost
    assert report.results == []
    poll.assert_awaited_once()
    before_commit.assert_awaited_once()
    assert session.rollback.await_count == (2 if poll_failed else 1)
    session.commit.assert_not_awaited()


async def test_crawl_all_default_leaves_transaction_and_errors_to_caller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    from packages.crawler import crawl as crawl_mod

    session = AsyncMock(spec=AsyncSession)
    seeds = [CompanySeed(name="Alpha", slug="alpha"), CompanySeed(name="Beta", slug="beta")]
    fetcher = PoliteFetcher(rate_limiter=limiter(), record_metrics=False)
    poll = AsyncMock(side_effect=RuntimeError("poll failed"))
    monkeypatch.setattr(crawl_mod, "crawl_company", poll)

    with pytest.raises(RuntimeError, match="poll failed"):
        await crawl_all(session, seeds, fetcher)

    poll.assert_awaited_once_with(session, seeds[0], fetcher, force=False, on_result=None)
    session.begin_nested.assert_not_called()
    session.commit.assert_not_awaited()
    session.rollback.assert_not_awaited()


# --------------------------------------------------------------------------
# The worker seam — handle_crawl wired to the real cycle
# --------------------------------------------------------------------------


async def test_crawl_cycle_matches_pending_postings_without_new_emissions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    from apps.worker import crawl_job
    from packages.core.models import CrawlRun, QueueTask
    from packages.core.queue import ClaimedTask
    from packages.matching.incremental import MatchingReport

    session = AsyncMock(spec=AsyncSession)
    claimed = ClaimedTask(task=QueueTask(payload_json={}), reclaimed=False, previous_owner=None)
    match_pending = AsyncMock(return_value=MatchingReport())
    monkeypatch.setattr(crawl_job, "load_seed", lambda _: [CompanySeed(name="Alpha", slug="alpha")])
    monkeypatch.setattr(crawl_job, "start_run", AsyncMock(return_value=CrawlRun(id=uuid.uuid4())))
    monkeypatch.setattr(crawl_job, "state_recorder", lambda *args: None)
    monkeypatch.setattr(crawl_job, "build_fetcher", lambda: AsyncMock())
    monkeypatch.setattr(crawl_job, "crawl_all", AsyncMock())
    monkeypatch.setattr(crawl_job, "finish_run", AsyncMock())
    monkeypatch.setattr(crawl_job, "run_matching_pass", match_pending)

    await crawl_job.handle_crawl(session, claimed)

    match_pending.assert_awaited_once_with(session)


async def test_crawl_handler_runs_a_cycle_and_scores(
    worker_session, committing_sessionmaker, monkeypatch, tmp_path
) -> None:
    """handle_crawl → crawl_all → embed → score, with only the socket faked.

    This closes the same seam that bit the apply pipeline: unit tests of the
    crawler would not notice handle_crawl drifting away from it.
    """
    from apps.worker import crawl_job
    from packages.core.models import Candidate as CandidateModel
    from packages.core.models import Match, Posting, Profile, User
    from packages.core.queue import claim_task, enqueue

    seed_file = tmp_path / "companies.yaml"
    seed_file.write_text(
        'companies:\n  - name: "Acme"\n    slug: "acme"\n'
        '    ats: "greenhouse"\n    poll_interval_s: 0\n'
    )

    clock = FakeClock()
    fetcher = PoliteFetcher(
        transport=_board_transport(
            {"jobs": [_job(1, title="Senior Backend Engineer", content="<p>Python</p>")]}
        ),
        rate_limiter=limiter(clock),
    )
    monkeypatch.setattr(crawl_job, "build_fetcher", lambda *a, **k: fetcher)

    user = User(email="crawl-owner@example.com")
    worker_session.add(user)
    await worker_session.flush()
    candidate = CandidateModel(user_id=user.id, name="Owner", email="crawl@example.com")
    worker_session.add(candidate)
    await worker_session.flush()
    worker_session.add(Profile(candidate_id=candidate.id, label="backend"))
    await enqueue(worker_session, "crawl", {"seed_path": str(seed_file), "force": True})
    claimed = await claim_task(worker_session, worker_id="crawl-worker", kinds=["crawl"])
    assert claimed is not None
    await worker_session.commit()

    await crawl_job.handle_crawl(worker_session, claimed)
    await worker_session.commit()

    postings = list((await worker_session.scalars(select(Posting))).all())
    assert len(postings) == 1
    assert postings[0].description_embedding is not None, "postings must be embedded"

    matches = list((await worker_session.scalars(select(Match))).all())
    assert len(matches) == 1
    assert matches[0].reasons_json is not None


# --------------------------------------------------------------------------
# Lever and Ashby — the two ATSes we could already apply to but not find
# --------------------------------------------------------------------------


def test_lever_board_url_carries_the_slug() -> None:
    assert "acme" in LeverExtractor().board_url("acme")


def test_lever_parses_a_board() -> None:
    body = json.dumps(
        [
            {
                "id": "abc-123",
                "text": "Senior Backend Engineer",
                "hostedUrl": "https://jobs.lever.co/acme/abc-123",
                "categories": {"location": "Remote - US"},
                "description": "<p>Build services.</p>",
                "lists": [{"text": "Requirements", "content": "<li>Python</li>"}],
                "additional": "<p>We offer equity.</p>",
            }
        ]
    )

    postings = LeverExtractor().parse(body, "acme")

    assert len(postings) == 1
    assert postings[0].external_id == "abc-123"
    assert postings[0].title == "Senior Backend Engineer"
    assert postings[0].location == "Remote - US"
    assert postings[0].ats_type == "lever"


def test_lever_keeps_the_requirements_not_just_the_blurb() -> None:
    """`description` is the opening pitch; the requirements live in `lists`.

    Reading only `description` would hand the matcher a posting with none of
    the skills in it, which scores every role the same.
    """
    body = json.dumps(
        [
            {
                "id": "1",
                "text": "Engineer",
                "description": "<p>Join us.</p>",
                "lists": [{"text": "You have", "content": "<li>Kubernetes</li>"}],
                "additional": "<p>Bonus: Rust.</p>",
            }
        ]
    )

    described = LeverExtractor().parse(body, "acme")[0].description_raw or ""

    assert "Kubernetes" in described
    assert "Rust" in described


def test_lever_rejects_a_non_list_payload() -> None:
    """Lever returns a bare array; an object means the API changed."""
    assert LeverExtractor().parse(json.dumps({"jobs": []}), "acme") == []
    assert LeverExtractor().parse("not json", "acme") == []


def test_ashby_parses_a_board() -> None:
    body = json.dumps(
        {
            "jobs": [
                {
                    "id": "9f8e",
                    "title": "Data Engineer",
                    "location": "Berlin",
                    "jobUrl": "https://jobs.ashbyhq.com/acme/9f8e",
                    "descriptionHtml": "<p>Pipelines in Python.</p>",
                }
            ]
        }
    )

    postings = AshbyExtractor().parse(body, "acme")

    assert len(postings) == 1
    assert postings[0].title == "Data Engineer"
    assert postings[0].location == "Berlin"
    assert postings[0].ats_type == "ashby"
    assert "Python" in (postings[0].description_raw or "")


def test_ashby_falls_back_to_plain_description() -> None:
    """A board that sends only plain text is not an empty posting."""
    body = json.dumps(
        {"jobs": [{"id": "1", "title": "Engineer", "descriptionPlain": "Rust and Go."}]}
    )

    posting = AshbyExtractor().parse(body, "acme")[0]

    assert "Rust" in (posting.description_raw or "")


def test_ashby_rejects_a_non_object_payload() -> None:
    assert AshbyExtractor().parse(json.dumps([]), "acme") == []
    assert AshbyExtractor().parse("not json", "acme") == []


def test_every_ats_we_can_apply_to_can_also_be_crawled() -> None:
    """The gap this closed: adapters existed for three, extractors for one.

    A posting we cannot discover is a posting we never get to apply to, so
    the two registries have to stay in step.
    """
    from packages.ats.registry import ADAPTERS
    from packages.crawler.extract import EXTRACTORS

    assert {adapter.name for adapter in ADAPTERS} <= set(EXTRACTORS)


# --------------------------------------------------------------------------
# §2.6 — the shared-ATS-host floor, and what keeps it honest
# --------------------------------------------------------------------------


def test_a_company_host_still_gets_the_full_floor() -> None:
    limiter_ = HostRateLimiter()

    assert limiter_.delay_for("careers.acme.com") == MIN_DELAY_SECONDS
    assert floor_for("careers.acme.com") == MIN_DELAY_SECONDS


def test_a_shared_ats_api_gets_the_shared_floor() -> None:
    """One endpoint serves every Greenhouse board, so keying on host alone
    serializes the whole registry behind one counter."""
    limiter_ = HostRateLimiter()

    for host in ("boards-api.greenhouse.io", "api.lever.co", "api.ashbyhq.com"):
        assert limiter_.delay_for(host) == MIN_SHARED_API_DELAY_SECONDS


def test_an_unknown_host_is_never_promoted_to_shared() -> None:
    """The list is explicit; nothing gets the faster floor by resembling it."""
    limiter_ = HostRateLimiter()

    assert limiter_.delay_for("boards-api.greenhouse.io.evil.test") == MIN_DELAY_SECONDS
    assert limiter_.delay_for("api.lever.co.attacker.test") == MIN_DELAY_SECONDS


def test_a_shared_host_override_below_its_floor_is_refused() -> None:
    """The shared floor is a floor too — refused, never clamped."""
    with pytest.raises(RateLimitTooLow):
        HostRateLimiter(host_delays={"api.lever.co": 0.1})


def test_a_company_host_override_below_the_floor_is_refused() -> None:
    with pytest.raises(RateLimitTooLow):
        HostRateLimiter(host_delays={"careers.acme.com": MIN_DELAY_SECONDS - 1})


async def test_a_429_backs_the_host_off() -> None:
    """The half that makes a faster floor defensible: we listen."""
    now = 1000.0
    limiter_ = HostRateLimiter(clock=lambda: now)

    await limiter_.penalize("api.lever.co", 300.0)

    assert limiter_.time_until_ready("api.lever.co") == 300.0
    assert limiter_.is_ready("boards-api.greenhouse.io")


async def test_a_penalty_only_ever_extends() -> None:
    """A server asking for a shorter pause does not shorten ours."""
    now = 1000.0
    limiter_ = HostRateLimiter(clock=lambda: now)

    await limiter_.penalize("api.lever.co", 300.0)
    await limiter_.penalize("api.lever.co", 5.0)

    assert limiter_.time_until_ready("api.lever.co") == 300.0


async def test_retry_after_is_honoured_from_the_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:")
        return httpx.Response(429, headers={"Retry-After": "120"}, text="slow down")

    limiter_ = HostRateLimiter(host_delays={"api.lever.co": 2.0})
    fetcher = PoliteFetcher(transport=httpx.MockTransport(handler), rate_limiter=limiter_)

    result = await fetcher.fetch("https://api.lever.co/v0/postings/acme?mode=json")

    assert result.status == 429
    assert limiter_.time_until_ready("api.lever.co") >= 119


async def test_one_sites_crawl_delay_does_not_slow_every_other_host() -> None:
    """A crawl-delay is that site's request, not a global setting."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nCrawl-delay: 600\nDisallow:")
        return httpx.Response(200, text="{}")

    limiter_ = HostRateLimiter(clock=lambda: 0.0, sleeper=_never_sleep)
    fetcher = PoliteFetcher(transport=httpx.MockTransport(handler), rate_limiter=limiter_)

    await fetcher.fetch("https://careers.slowsite.test/jobs")

    assert limiter_.delay_for("careers.slowsite.test") == 600.0
    assert limiter_.delay_for("careers.other.test") == MIN_DELAY_SECONDS
    assert limiter_.delay_seconds == MIN_DELAY_SECONDS


async def _never_sleep(seconds: float) -> None:
    raise AssertionError(f"should not have waited {seconds}s on a first request")


# --------------------------------------------------------------------------
# Workable — §8's fourth ATS
# --------------------------------------------------------------------------

#: Trimmed from apply.workable.com/api/v1/widget/accounts/open-252?details=true
_WORKABLE_BOARD = """
{"name": "Open", "description": "<p>An AI platform.</p>", "jobs": [
  {"shortcode": "2F30FC3103", "title": "CSM (Customer Success Manager)",
   "city": "Amsterdam", "state": "North Holland", "country": "Netherlands",
   "url": "https://apply.workable.com/j/2F30FC3103",
   "application_url": "https://apply.workable.com/j/2F30FC3103/apply",
   "published_on": "2026-06-14", "created_at": "2026-06-14",
   "description": "<p>Support enterprise customers.</p><script>t(1)</script>"}
]}
"""


def test_workable_board_parses() -> None:
    from packages.crawler.extract import WorkableExtractor

    postings = WorkableExtractor().parse(_WORKABLE_BOARD, "open-252")

    assert len(postings) == 1
    assert postings[0].external_id == "2F30FC3103"
    assert postings[0].title == "CSM (Customer Success Manager)"


def test_workable_url_is_rebuilt_with_the_company_segment() -> None:
    """The API returns `apply.workable.com/j/<code>` — no company.

    The adapter's pattern requires one, so a posting stored with the bare form
    would not route to an adapter when it came time to apply. That failure is
    silent: the posting looks fine in the feed and fails as `unsupported_site`
    at the moment someone tries to use it.
    """
    from packages.ats.workable import WorkableAdapter
    from packages.crawler.extract import WorkableExtractor

    posting = WorkableExtractor().parse(_WORKABLE_BOARD, "open-252")[0]

    assert "/open-252/j/" in posting.url
    assert WorkableAdapter.matches(posting.url)


def test_workable_location_joins_its_parts() -> None:
    """Location arrives split. Joining is not cosmetic.

    Search filters match on location text, and a posting whose location reads
    only "Amsterdam" fails a filter for the Netherlands.
    """
    from packages.crawler.extract import WorkableExtractor

    posting = WorkableExtractor().parse(_WORKABLE_BOARD, "open-252")[0]

    assert posting.location == "Amsterdam, North Holland, Netherlands"


def test_workable_reads_the_publication_date() -> None:
    from packages.crawler.extract import WorkableExtractor

    posting = WorkableExtractor().parse(_WORKABLE_BOARD, "open-252")[0]

    assert posting.published_at is not None
    assert posting.published_at.year == 2026


def test_workable_description_drops_script_content() -> None:
    from packages.crawler.extract import WorkableExtractor

    posting = WorkableExtractor().parse(_WORKABLE_BOARD, "open-252")[0]

    assert "Support enterprise customers." in (posting.description_raw or "")
    assert "t(1)" not in (posting.description_raw or "")


def test_workable_shares_one_api_host_with_every_other_customer() -> None:
    """§2.6 — a 60s floor here serializes every Workable company."""
    from packages.crawler.ratelimit import MIN_SHARED_API_DELAY_SECONDS, floor_for

    assert floor_for("apply.workable.com") == MIN_SHARED_API_DELAY_SECONDS


def test_escaped_html_is_stripped_to_prose() -> None:
    """Greenhouse sends its `content` field HTML-escaped.

    `convert_charrefs=True` turns `&lt;p&gt;` into a real tag while emitting
    it as *text*, so a single pass converts entities into markup rather than
    into prose. 8,427 Greenhouse postings were stored as `<h2><strong>Who we
    are</strong></h2>...`, and that text reached the embeddings, the
    matched/missing term lists, and the job description handed to the
    tailoring model — where `span`, `style` and `helvetica` read as skills the
    posting wanted.
    """
    escaped = (
        "&lt;h2&gt;&lt;strong&gt;About&lt;/strong&gt;&lt;/h2&gt;&lt;p&gt;We build things.&lt;/p&gt;"
    )

    assert strip_html(escaped) == "About\nWe build things."


def test_ordinary_html_still_takes_one_pass() -> None:
    assert strip_html("<h2>About</h2><p>We build things.</p>") == "About\nWe build things."


def test_prose_containing_an_angle_bracket_survives() -> None:
    """The repeat pass must not eat text that merely looks like markup."""
    assert strip_html("Latency 3 < 5 ms, and a &lt; sign.") == "Latency 3 < 5 ms, and a < sign."


def test_stripping_is_bounded() -> None:
    """A pathological input must not spin."""
    nested = "&amp;lt;p&amp;gt;" * 50 + "text"

    assert strip_html(nested) is not None


def test_lever_keeps_every_location_a_posting_is_open_in() -> None:
    """Lever puts one city in `location` and the full set in `allLocations`.

    Reading only the first hides the rest from the hard filters — and filters
    *exclude*, so the mistake is silent: a role open in Paris and Milan looks
    Paris-only and a Milan search drops it without reporting a reason. Real on
    this registry: six of Qonto's 38 postings carry a second location.
    """
    assert _lever_location({"location": "Paris", "allLocations": ["Paris", "Milan"]}) == (
        "Paris; Milan"
    )


def test_lever_does_not_repeat_the_primary_location() -> None:
    """`allLocations` includes the primary. "Paris; Paris" reads as a data error."""
    assert _lever_location({"location": "Paris", "allLocations": ["paris"]}) == "Paris"


def test_lever_survives_a_posting_with_no_categories() -> None:
    for payload in (None, "not a dict", {}, {"location": "   ", "allLocations": []}):
        assert _lever_location(payload) is None


def test_a_malformed_registry_refuses_rather_than_reading_as_empty(tmp_path) -> None:
    """A typo'd key must not look like "no companies".

    `data.get("companies", [])` gave the same answer for a mistyped top-level
    key and a genuinely empty registry: zero. A crawl then reported "0 boards
    fetched, 0 postings emitted", which is indistinguishable from "nothing new
    since the last poll" — the registry could go dark and the only symptom
    would be a quiet match feed.
    """
    path = tmp_path / "companies.yaml"
    path.write_text("compnies:\n  - name: Acme\n", encoding="utf-8")

    with pytest.raises(SeedFileError) as raised:
        load_seed(str(path))

    # The message names what was actually found, so the typo is the fix.
    assert "compnies" in str(raised.value)


def test_an_explicitly_empty_registry_is_allowed(tmp_path) -> None:
    """Present and empty is a decision; absent is a mistake."""
    path = tmp_path / "companies.yaml"
    path.write_text("companies: []\n", encoding="utf-8")

    assert load_seed(str(path)) == []


def test_a_missing_registry_is_not_an_error(tmp_path) -> None:
    """A fresh checkout has no registry yet. That is what the warning is for."""
    assert load_seed(str(tmp_path / "absent.yaml")) == []


def test_a_registry_written_as_a_bare_list_is_refused(tmp_path) -> None:
    path = tmp_path / "companies.yaml"
    path.write_text("- name: Acme\n", encoding="utf-8")

    with pytest.raises(SeedFileError):
        load_seed(str(path))


# --------------------------------------------------------------------------
# Connection reuse — setup cost, never politeness
# --------------------------------------------------------------------------


async def test_one_client_serves_many_fetches(monkeypatch) -> None:
    """A client per request meant a handshake per request.

    Against a shared ATS API — one host serving thousands of boards at the
    amended §2.6 floor of 2s — that is the same TCP and TLS setup to the same
    machine, once per company, for the whole registry.
    """
    built: list[object] = []
    real = httpx.AsyncClient

    class Counting(real):  # type: ignore[misc, valid-type]
        def __init__(self, *args, **kwargs) -> None:
            built.append(self)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", Counting)

    fetcher = PoliteFetcher(
        transport=_board_transport({"jobs": []}),
        rate_limiter=limiter(),
    )
    for _ in range(3):
        await fetcher.fetch("https://boards-api.greenhouse.io/v1/boards/acme/jobs")

    # One for the pages, one for robots.txt — which keeps its own because it
    # follows redirects and the page client deliberately does not.
    assert len(built) == 2, f"expected one pooled client per role, got {len(built)}"
    await fetcher.aclose()


async def test_pooling_does_not_shorten_the_wait() -> None:
    """The floor is enforced before a connection is reached for.

    This is the assertion that makes reuse safe to keep: §2.6 is about how
    often a host is touched, and pooling changes only what is reused between
    touches.
    """
    clock = FakeClock()
    fetcher = PoliteFetcher(
        transport=_board_transport({"jobs": []}),
        rate_limiter=limiter(clock=clock),
    )
    url = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"

    await fetcher.fetch(url)
    second = await fetcher.fetch(url)

    assert second.waited >= MIN_SHARED_API_DELAY_SECONDS
    await fetcher.aclose()


async def test_a_closed_fetcher_can_be_used_again() -> None:
    """`aclose` releases the pool; it is not a one-way door."""
    fetcher = PoliteFetcher(
        transport=_board_transport({"jobs": []}),
        rate_limiter=limiter(),
    )
    url = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"

    await fetcher.fetch(url)
    await fetcher.aclose()
    again = await fetcher.fetch(url)

    assert again.ok
    await fetcher.aclose()


async def test_fetcher_works_as_a_context_manager() -> None:
    async with PoliteFetcher(
        transport=_board_transport({"jobs": []}), rate_limiter=limiter()
    ) as fetcher:
        result = await fetcher.fetch("https://boards-api.greenhouse.io/v1/boards/acme/jobs")

    assert result.ok
