"""The career-ops Map as a discovery source.

What leaves the machine is the point of most of these: title words, a country
and a date, through the crawler's own fetcher, and only once the owner has
named titles. The rest hold what comes back to the rules any aggregator
posting meets.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest

from packages.core.config import Settings
from packages.crawler.aggregators import SOURCES
from packages.crawler.career_ops_map import (
    ARGUMENT_KEYS,
    MAP_ENDPOINT,
    MAX_PAGES_PER_SEARCH,
    MAX_REQUESTS,
    CareerOpsMapSource,
    MapStop,
    card_posting,
    configured_source,
    parse_page,
    request_body,
    title_query,
    titles_from_setting,
)
from packages.crawler.discover import default_sources, ingest
from packages.crawler.fetch import PoliteFetcher
from packages.crawler.ratelimit import HostRateLimiter

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


class FakeClock:
    """Advances only when its sleeper is awaited, so the 5 s floor costs nothing."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


def _card(card_id: str, *, title: str = "Software Engineer", places: list[str] | None = None):
    return {
        "id": card_id,
        "title": title,
        "employer": {"name": f"Employer {card_id}"},
        "locations": ["San Jose, California, United States"] if places is None else places,
        "posted_on": "2026-12-18",
        "url": f"https://jobs.example.com/{card_id}",
        "first_seen_at": "2026-12-20T00:00:00Z",
    }


def _answer(cards: list[dict], cursor: str | None = None) -> dict:
    content = {"results": cards, "next_cursor": cursor, "total": len(cards)}
    return {"jsonrpc": "2.0", "id": 1, "result": {"structuredContent": content}}


class MapServer:
    """The Map, answering from a script: query -> pages. Records every request."""

    def __init__(self, pages: dict[str, list[dict]], status: int = 200) -> None:
        self.pages = pages
        self.status = status
        self.requests: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow:")
        body = json.loads(request.content)
        self.requests.append(body)
        if self.status != 200:
            return httpx.Response(self.status, text="")
        arguments = body["params"]["arguments"]
        pages = self.pages.get(arguments["query"], [_answer([])])
        index = int(arguments.get("cursor", "0"))
        return httpx.Response(200, json=pages[min(index, len(pages) - 1)])

    def fetcher(self) -> PoliteFetcher:
        clock = FakeClock()
        return PoliteFetcher(
            transport=httpx.MockTransport(self),
            rate_limiter=HostRateLimiter(clock=clock, sleeper=clock.sleep),
        )


# --------------------------------------------------------------------------
# What is sent
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "query"),
    [
        ("Software Engineer", "Software* Engineer*"),
        ("AI Engineer", "AI Engineer*"),
        ("ML Engineer", "ML Engineer*"),
        ("Full-Stack Engineer", "Full-Stack* Engineer*"),
        ("C++ Developer", "C++ Developer*"),
        ("director + engineering", "director* engineering*"),
        ("", None),
        (" ".join(["word"] * 11), None),
    ],
)
def test_a_title_becomes_the_query_career_ops_would_send(title: str, query: str | None) -> None:
    """Short words stay whole, as a title filter matches them on word boundaries."""
    assert title_query(title) == query


def test_the_setting_is_read_as_titles_in_order_each_once() -> None:
    assert titles_from_setting(" Software Engineer, ,AI Engineer,software engineer ") == (
        "Software Engineer",
        "AI Engineer",
    )


def test_a_request_carrying_anything_but_a_search_filter_is_refused() -> None:
    with pytest.raises(ValueError, match="not allowed"):
        request_body({"query": "x", "resume": "my whole CV"}, 1)


def test_no_titles_means_no_source_and_nothing_sent() -> None:
    assert configured_source(Settings(career_ops_map_titles="")) is None
    assert default_sources(Settings(career_ops_map_titles="")) == SOURCES


def test_named_titles_add_the_map_to_discovery() -> None:
    settings = Settings(career_ops_map_titles="Data Scientist", career_ops_map_country="US")

    *free, last = default_sources(settings)

    assert tuple(free) == SOURCES
    assert last == CareerOpsMapSource(titles=("Data Scientist",), country="US")


# --------------------------------------------------------------------------
# What comes back
# --------------------------------------------------------------------------


def test_a_card_is_a_lead_with_each_place_its_own_office() -> None:
    item = card_posting(_card("jc_1", places=["Austin, TX, United States", "Remote, US"]))

    assert item is not None
    assert item.company_name == "Employer jc_1"
    assert item.posting.external_id == "career-ops-map:jc_1"
    assert item.posting.ats_type == "unknown", "a lead until resolution finds a form"
    assert item.posting.source_locations == [
        {"raw": "Austin, TX, United States"},
        {"raw": "Remote, US"},
    ]
    assert item.posting.published_at == datetime(2026, 12, 18, tzinfo=UTC)
    assert item.posting.description_raw is None


@pytest.mark.parametrize(
    "card",
    [
        {**_card("a"), "listed": False},
        {**_card("b"), "employer": {}},
        {**_card("c"), "employer": "Acme"},
        {**_card("d"), "url": "javascript:alert(1)"},
        {**_card("e"), "title": "Engineer\u0007"},
        {**_card("f"), "id": ""},
        "not a card",
    ],
)
def test_a_card_that_cannot_be_trusted_is_dropped(card: object) -> None:
    assert card_posting(card) is None


def test_a_place_with_control_characters_is_left_out() -> None:
    item = card_posting(_card("g", places=["Austin, TX", "Remote\u0000"]))

    assert item is not None
    assert item.posting.source_locations == [{"raw": "Austin, TX"}]


def test_the_answer_is_read_from_its_text_block_when_not_structured() -> None:
    content = {"results": [_card("h")], "next_cursor": "1"}
    body = {"result": {"content": [{"type": "text", "text": json.dumps(content)}]}}

    page = parse_page(json.dumps(body))

    assert [p.posting.external_id for p in page.postings] == ["career-ops-map:h"]
    assert page.next_cursor == "1"


@pytest.mark.parametrize(
    ("body", "said"),
    [
        ({"result": {"isError": True, "structuredContent": {"error": "busy\nnow"}}}, "busy now"),
        ({"result": {"structuredContent": {"paused": True, "results": []}}}, "paused"),
        ({"error": {"code": -32602, "message": "bad cursor"}}, "bad cursor"),
    ],
)
def test_a_refusal_or_a_pause_stops_the_run_and_says_why(body: dict, said: str) -> None:
    with pytest.raises(MapStop, match=said):
        parse_page(json.dumps(body))


def test_an_answer_of_an_unknown_shape_is_not_an_empty_one() -> None:
    with pytest.raises(ValueError):
        parse_page(json.dumps({"result": {"structuredContent": {"items": []}}}))


# --------------------------------------------------------------------------
# A run
# --------------------------------------------------------------------------


async def test_each_title_is_one_search_of_filters_only() -> None:
    server = MapServer({"Data* Scientist*": [_answer([_card("1")])]})
    source = CareerOpsMapSource(titles=("Data Scientist", "AI Engineer"), country="US")

    result = await source.fetch(server.fetcher(), now=NOW)

    sent = [r["params"]["arguments"] for r in server.requests]
    assert [r["params"]["name"] for r in server.requests] == ["search_postings"] * 2
    assert [a["query"] for a in sent] == ["Data* Scientist*", "AI Engineer*"]
    assert all(set(a) <= ARGUMENT_KEYS for a in sent)
    assert {a["candidate_country"] for a in sent} == {"US"}
    assert {a["first_seen_since"] for a in sent} == {"2026-12-14T12:00:00Z"}
    assert result.ok
    assert [p.posting.external_id for p in result.postings] == ["career-ops-map:1"]
    assert result.sent is not None
    assert "2 requests over 2 searches" in result.sent
    assert "No résumé, profile or application" in result.sent


async def test_a_search_follows_its_cursor_up_to_the_page_cap() -> None:
    pages = [_answer([_card(f"p{i}")], cursor=str(i + 1)) for i in range(10)]
    server = MapServer({"Software* Engineer*": pages})

    result = await CareerOpsMapSource(titles=("Software Engineer",)).fetch(
        server.fetcher(), now=NOW
    )

    assert len(server.requests) == MAX_PAGES_PER_SEARCH
    assert len(result.postings) == MAX_PAGES_PER_SEARCH


async def test_a_run_sends_no_more_than_its_request_cap() -> None:
    """More titles than the cap: the titles past it are not searched this run."""
    server = MapServer({})
    titles = tuple(f"Title{i} Engineer" for i in range(MAX_REQUESTS + 5))

    await CareerOpsMapSource(titles=titles).fetch(server.fetcher(), now=NOW)

    assert len(server.requests) == MAX_REQUESTS


async def test_the_request_cap_holds_across_searches() -> None:
    pages = [_answer([_card(f"q{i}")], cursor=str(i + 1)) for i in range(10)]
    titles = tuple(f"Title{i} Engineer" for i in range(10))
    server = MapServer({title_query(t) or "": pages for t in titles})

    await CareerOpsMapSource(titles=titles).fetch(server.fetcher(), now=NOW)

    assert len(server.requests) == MAX_REQUESTS


async def test_the_same_posting_from_two_searches_is_one_lead() -> None:
    server = MapServer(
        {"AI Engineer*": [_answer([_card("x")])], "ML Engineer*": [_answer([_card("x")])]}
    )

    result = await CareerOpsMapSource(titles=("AI Engineer", "ML Engineer")).fetch(
        server.fetcher(), now=NOW
    )

    assert [p.posting.external_id for p in result.postings] == ["career-ops-map:x"]


async def test_a_rate_limited_answer_stops_the_run_and_names_the_reason() -> None:
    server = MapServer({}, status=429)

    result = await CareerOpsMapSource(titles=("AI Engineer", "ML Engineer")).fetch(
        server.fetcher(), now=NOW
    )

    assert len(server.requests) == 1, "a 429 is a request to stop, not to try the next title"
    assert result.failure == "rate limited: HTTP 429"


async def test_nothing_found_is_said_rather_than_left_blank() -> None:
    result = await CareerOpsMapSource(titles=("NLP Engineer",)).fetch(
        MapServer({}).fetcher(), now=NOW
    )

    assert result.failure == "parsed cleanly but returned no postings"


async def test_the_requests_go_to_the_fixed_endpoint_only() -> None:
    seen: list[str] = []
    server = MapServer({})

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.scheme}://{request.url.host}{request.url.path}")
        return server(request)

    clock = FakeClock()
    fetcher = PoliteFetcher(
        transport=httpx.MockTransport(handler),
        rate_limiter=HostRateLimiter(clock=clock, sleeper=clock.sleep),
    )
    await CareerOpsMapSource(titles=("AI Engineer",)).fetch(fetcher, now=NOW)

    assert f"POST {MAP_ENDPOINT}" in seen
    assert {s for s in seen if not s.endswith("/robots.txt")} == {f"POST {MAP_ENDPOINT}"}


# --------------------------------------------------------------------------
# Stored through the board writer, so the location rules decide
# --------------------------------------------------------------------------


async def test_map_postings_meet_the_location_rules_any_board_meets(db_session) -> None:
    cards = [
        _card("us", places=["San Jose, California, United States"]),
        _card("abroad", places=["Toronto, Ontario, Canada"]),
        _card("mixed", places=["Toronto, Ontario, Canada", "Austin, TX, United States"]),
        _card("unknown", places=[]),
    ]
    server = MapServer({"Software* Engineer*": [_answer(cards)]})
    source = CareerOpsMapSource(titles=("Software Engineer",))

    report = await ingest(db_session, server.fetcher(), sources=(source,), resolve_ats=False)

    assert report.abroad == 1, "a posting wholly abroad is not stored"
    assert report.new_postings == 3, "a US office, a mixed list and an unknown place are kept"
