"""Brave and Tavily stop at their free monthly allowance (CLAUDE.md §11, owner 2026-12-15).

The count is spent before each call, in one statement that refuses to pass
the allowance, and a refused call sends nothing. These tests count in the
test database (`real_search_allowance`); every other test records credits
through the `search_reservations` stub in `conftest.py`.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import select

import packages.core.db as core_db
from apps.api import chat_web
from apps.api.setup_status import search_allowance_item
from packages.core import search_allowance
from packages.core.config import FREE_SEARCH_MONTHLY, Settings
from packages.core.models_ops import SearchUsage
from packages.interview import public, research
from packages.interview.plan import suggest
from packages.interview.schema import Snapshot
from packages.llm.privacy import Identifiers

pytestmark = pytest.mark.real_search_allowance

#: The class itself: the tests replace `httpx.AsyncClient` in the modules under test.
REAL_CLIENT = httpx.AsyncClient
#: A fixed datetime for tests that pass `now=` explicitly (month-rollover, etc.).
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
BRAVE_USED_UP = "Brave's free monthly allowance (1,000) is used up; it resets on the 1st."
TAVILY_USED_UP = "Tavily's free monthly allowance (1,000) is used up; it resets on the 1st."


@pytest.fixture
def counted(committing_sessionmaker, monkeypatch):
    """`reserve` counts in the test database, at the given allowances."""
    monkeypatch.setattr(core_db, "get_sessionmaker", lambda: committing_sessionmaker)

    def limits(brave: int = FREE_SEARCH_MONTHLY, tavily: int = FREE_SEARCH_MONTHLY) -> None:
        settings = SimpleNamespace(brave_monthly_allowance=brave, tavily_monthly_allowance=tavily)
        monkeypatch.setattr(search_allowance, "get_settings", lambda: settings)

    limits()
    return limits


@pytest.fixture
def frozen_month(monkeypatch) -> str:
    """Pin implicit reservations to one UTC instant for this test."""
    now = search_allowance.datetime.now(UTC)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return now.astimezone().replace(tzinfo=None)
            return now.astimezone(tz)

    monkeypatch.setattr(search_allowance, "datetime", FrozenDateTime)
    return search_allowance.month_of(now)


async def _used(maker, provider: str, month: str) -> int | None:
    async with maker() as session:
        return await session.scalar(
            select(SearchUsage.used).where(
                SearchUsage.provider == provider, SearchUsage.month == month
            )
        )


async def _spend(maker, provider: str, month: str, used: int) -> None:
    async with maker() as session:
        session.add(SearchUsage(provider=provider, month=month, used=used))
        await session.commit()


# --------------------------------------------------------------------------
# The hard stop
# --------------------------------------------------------------------------


async def test_concurrent_calls_never_pass_the_allowance(counted, committing_sessionmaker):
    attempts = await asyncio.gather(
        *(search_allowance.reserve("brave", now=NOW) for _ in range(FREE_SEARCH_MONTHLY + 5)),
        return_exceptions=True,
    )

    allowed = [a for a in attempts if isinstance(a, int)]
    refused = [a for a in attempts if isinstance(a, search_allowance.AllowanceUsedUp)]
    assert len(allowed) == FREE_SEARCH_MONTHLY and len(refused) == 5
    assert sorted(allowed) == list(range(1, FREE_SEARCH_MONTHLY + 1))  # each count once
    assert refused[0].message == BRAVE_USED_UP
    month = search_allowance.month_of(NOW)
    assert await _used(committing_sessionmaker, "brave", month) == FREE_SEARCH_MONTHLY
    assert await _used(committing_sessionmaker, "tavily", month) is None  # counted apart


async def test_the_month_rolls_over_at_midnight_utc_on_the_1st(counted, committing_sessionmaker):
    counted(brave=2)
    last = datetime(2027, 1, 31, 23, 59, 59, tzinfo=UTC)
    # 18:59 in New York is still January in UTC; 19:00 is February.
    new_york = timezone(timedelta(hours=-5))

    assert await search_allowance.reserve("brave", now=last) == 1
    assert (
        await search_allowance.reserve("brave", now=datetime(2027, 1, 31, 18, 59, tzinfo=new_york))
        == 2
    )
    with pytest.raises(search_allowance.AllowanceUsedUp):
        await search_allowance.reserve("brave", now=last)

    assert (
        await search_allowance.reserve("brave", now=datetime(2027, 1, 31, 19, 0, tzinfo=new_york))
        == 1
    )
    assert await _used(committing_sessionmaker, "brave", "2027-01") == 2
    assert await _used(committing_sessionmaker, "brave", "2027-02") == 1


async def test_a_lowered_allowance_stops_a_month_already_past_it(counted, committing_sessionmaker):
    for _ in range(3):
        await search_allowance.reserve("tavily", now=NOW)
    counted(tavily=2)

    with pytest.raises(search_allowance.AllowanceUsedUp, match=r"\(2\)"):
        await search_allowance.reserve("tavily", now=NOW)
    counted(tavily=0)
    with pytest.raises(search_allowance.AllowanceUsedUp, match=r"\(0\)"):
        await search_allowance.reserve("tavily", now=NOW)

    assert await _used(committing_sessionmaker, "tavily", search_allowance.month_of(NOW)) == 3


async def test_an_unreadable_count_sends_nothing(counted, monkeypatch):
    def broken():
        raise OSError("database unreachable")

    monkeypatch.setattr(core_db, "get_sessionmaker", broken)

    with pytest.raises(search_allowance.AllowanceUnchecked) as refused:
        await search_allowance.reserve("brave", now=NOW)
    assert refused.value.message == (
        "Brave's free monthly allowance could not be checked, so nothing was sent."
    )


async def test_a_failed_http_call_keeps_the_credit_counted(
    counted, committing_sessionmaker, monkeypatch, frozen_month
):
    """Finding 1: reserve() commits before the HTTP call, so a failure after it stays counted."""
    settings = SimpleNamespace(interview_brave_api_key=SecretStr("test"))
    monkeypatch.setattr(public, "get_settings", lambda: settings)

    async def failing_transport(request):
        return httpx.Response(500)

    client = httpx.AsyncClient(transport=httpx.MockTransport(failing_transport))
    monkeypatch.setattr(public.httpx, "AsyncClient", lambda **_: client)

    with pytest.raises(httpx.HTTPStatusError):
        await public.brave_results("test query")

    assert await _used(committing_sessionmaker, "brave", frozen_month) == 1


@pytest.mark.parametrize("value", [1_001, 5_000, -1])
def test_an_allowance_above_the_free_tier_is_refused_at_startup(value):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, brave_monthly_allowance=value)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, tavily_monthly_allowance=value)


def test_the_allowance_ships_at_the_free_tier_and_may_be_lowered():
    shipped = Settings(_env_file=None)
    assert shipped.brave_monthly_allowance == shipped.tavily_monthly_allowance == 1_000
    lowered = Settings(_env_file=None, brave_monthly_allowance=250, tavily_monthly_allowance=0)
    assert (lowered.brave_monthly_allowance, lowered.tavily_monthly_allowance) == (250, 0)


# --------------------------------------------------------------------------
# Tavily's depth
# --------------------------------------------------------------------------


def test_tavily_bills_by_depth_and_an_unknown_depth_is_refused():
    assert search_allowance.tavily_credits("basic") == 1
    assert search_allowance.tavily_credits("advanced") == 2
    with pytest.raises(ValueError):
        search_allowance.tavily_credits("ultra")


def test_month_of_refuses_a_naive_datetime():
    """Finding 3: a naive datetime is ambiguous and must be refused."""
    naive = datetime(2026, 12, 17, 12, 0)
    with pytest.raises(ValueError, match="timezone-aware"):
        search_allowance.month_of(naive)


def test_month_of_refuses_a_datetime_with_no_offset():
    """Finding 3: a tzinfo whose utcoffset() returns None is also ambiguous."""

    class OffsetlessTZ(tzinfo):
        def utcoffset(self, dt):
            return None

    offsetless = datetime(2026, 12, 17, 12, 0, tzinfo=OffsetlessTZ())
    with pytest.raises(ValueError, match="timezone-aware"):
        search_allowance.month_of(offsetless)


async def test_an_advanced_tavily_search_spends_two_credits(
    counted, committing_sessionmaker, monkeypatch, frozen_month
):
    monkeypatch.setattr(public, "TAVILY_DEPTH", "advanced")
    sent: list[str] = []

    def respond(request):
        sent.append(request.content.decode())
        return httpx.Response(200, json={"results": []})

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(chat_web.httpx, "AsyncClient", lambda **_: client)

    await chat_web._tavily_results(SecretStr("key"), "data scientist", count=4, domain=None)
    assert json.loads(sent[0])["search_depth"] == "advanced"  # counted as sent
    assert await _used(committing_sessionmaker, "tavily", frozen_month) == 2

    # Increase usage to 999 so the next two-credit request is refused.
    await _spend_more(committing_sessionmaker, "tavily", frozen_month, FREE_SEARCH_MONTHLY - 3)
    with pytest.raises(search_allowance.AllowanceUsedUp):
        await chat_web._tavily_results(SecretStr("key"), "data scientist", count=4, domain=None)
    assert len(sent) == 1  # refused: nothing sent
    assert await _used(committing_sessionmaker, "tavily", frozen_month) == FREE_SEARCH_MONTHLY - 1


async def _spend_more(maker, provider: str, month: str, credits: int) -> None:
    async with maker() as session:
        row = await session.get(SearchUsage, (provider, month))
        assert row is not None
        row.used += credits
        await session.commit()


# --------------------------------------------------------------------------
# The refusal reaches chat and research, and nothing is sent
# --------------------------------------------------------------------------


@pytest.fixture
def no_requests(monkeypatch) -> list[httpx.Request]:
    """Every outgoing search request; the tests assert there were none."""
    sent: list[httpx.Request] = []

    def respond(request):
        sent.append(request)
        return httpx.Response(500)

    for module in (public, chat_web):
        monkeypatch.setattr(
            module.httpx,
            "AsyncClient",
            lambda **_: REAL_CLIENT(transport=httpx.MockTransport(respond)),
        )
    return sent


@pytest.fixture
def both_providers(monkeypatch):
    settings = SimpleNamespace(
        interview_brave_api_key=SecretStr("brave-test"),
        tavily_api_key=SecretStr("tavily-test"),
        tavily_keyless=False,
    )
    monkeypatch.setattr(chat_web, "get_settings", lambda: settings)
    monkeypatch.setattr(public, "get_settings", lambda: settings)
    monkeypatch.setattr(chat_web, "read_identifiers", AsyncMock(return_value=Identifiers()))


async def test_chat_shows_the_refusal_and_answers_without_web_sources(
    counted, committing_sessionmaker, both_providers, no_requests, frozen_month
):
    await _spend(committing_sessionmaker, "brave", frozen_month, FREE_SEARCH_MONTHLY)
    await _spend(committing_sessionmaker, "tavily", frozen_month, FREE_SEARCH_MONTHLY)

    sources, notice = await chat_web.lookup(None, "What changed in Python 3.13?")

    assert sources == ()
    assert notice == f"{BRAVE_USED_UP} {TAVILY_USED_UP} This answer has no web sources."
    assert no_requests == []


async def test_chat_falls_back_to_tavily_when_only_brave_is_used_up(
    counted, committing_sessionmaker, both_providers, monkeypatch, frozen_month
):
    await _spend(committing_sessionmaker, "brave", frozen_month, FREE_SEARCH_MONTHLY)
    hosts: list[str] = []

    def respond(request):
        hosts.append(request.url.host)
        source = {"url": "https://example.org/", "title": "Example", "content": "Excerpt."}
        return httpx.Response(200, json={"results": [source]})

    monkeypatch.setattr(
        chat_web.httpx,
        "AsyncClient",
        lambda **_: REAL_CLIENT(transport=httpx.MockTransport(respond)),
    )

    sources, notice = await chat_web.lookup(None, "What changed in Python 3.13?")

    assert [s.url for s in sources] == ["https://example.org/"]
    assert notice == f"{BRAVE_USED_UP} Searched with Tavily."
    assert hosts == ["api.tavily.com"]
    assert await _used(committing_sessionmaker, "tavily", frozen_month) == 1


async def test_web_postings_show_the_refusal_and_send_nothing(
    counted, committing_sessionmaker, both_providers, no_requests, frozen_month
):
    await _spend(committing_sessionmaker, "brave", frozen_month, FREE_SEARCH_MONTHLY)
    await _spend(committing_sessionmaker, "tavily", frozen_month, FREE_SEARCH_MONTHLY)

    reply = await chat_web.posting_reply(
        None, "search the web for 5 data engineer jobs", "kaggle", True
    )

    assert reply.web_sources == [] and not reply.grounded
    assert reply.reply.endswith(f"{BRAVE_USED_UP} {TAVILY_USED_UP}")
    assert no_requests == []


async def test_research_notes_the_refusal_as_a_caveat_and_sends_nothing(
    counted, committing_sessionmaker, both_providers, no_requests, frozen_month
):
    # Research moves to Tavily when Brave is used up (owner, 2026-12-17), so it
    # is refused only once both allowances are spent.
    await _spend(committing_sessionmaker, "brave", frozen_month, FREE_SEARCH_MONTHLY)
    await _spend(committing_sessionmaker, "tavily", frozen_month, FREE_SEARCH_MONTHLY)
    snapshot = Snapshot(
        company="Example Corp",
        role="Python Engineer",
        details=suggest(""),
        posting_ref="",
        posting_description="",
        posting_hash="",
        resume_ref="",
        prep_minutes=60,
        urls=[],
        research=True,
        share_mail=False,
    )
    progress: dict = {"evidence": [], "plan": {"coverage": []}}

    for intent in ("official", "firsthand"):
        trace: dict = {}
        assert await research.step(snapshot, progress, trace) == ("search_public", "running")
        assert trace["intent"] == intent and trace["outcome"] == "search_refused"
    research.rebuild(snapshot, [], progress)

    # Once each, not per search.
    assert progress["research"]["notices"] == [BRAVE_USED_UP, TAVILY_USED_UP]
    assert BRAVE_USED_UP in progress["plan"]["caveats"]
    assert TAVILY_USED_UP in progress["plan"]["caveats"]
    assert no_requests == []


# --------------------------------------------------------------------------
# Usage is visible
# --------------------------------------------------------------------------


async def test_setup_status_shows_used_and_remaining_per_provider(counted, committing_sessionmaker):
    for _ in range(3):
        await search_allowance.reserve("brave", now=NOW)
    async with committing_sessionmaker() as session:
        item = await search_allowance_item(session, NOW)

    assert item.state == "ok"
    assert item.facts == {
        "month": search_allowance.month_of(NOW),
        "brave_used": 3,
        "brave_remaining": FREE_SEARCH_MONTHLY - 3,
        "brave_allowance": FREE_SEARCH_MONTHLY,
        "tavily_used": 0,
        "tavily_remaining": FREE_SEARCH_MONTHLY,
        "tavily_allowance": FREE_SEARCH_MONTHLY,
    }

    counted(tavily=0)
    async with committing_sessionmaker() as session:
        item = await search_allowance_item(session, NOW)
    assert item.state == "attention" and item.detail.startswith("Tavily used up")


async def test_the_setup_endpoint_lists_the_allowance(counted, client):
    response = await client.get("/setup/status")

    assert response.status_code == 200
    [item] = [i for i in response.json()["items"] if i["key"] == "search_allowance"]
    assert item["facts"]["brave_remaining"] == FREE_SEARCH_MONTHLY


async def test_tavily_empty_query_returns_empty_without_reserving(
    counted, committing_sessionmaker, monkeypatch, frozen_month
):
    """Finding 4: an empty query returns [] before reserving or sending any request."""
    sent: list[httpx.Request] = []

    def should_not_happen(request):
        sent.append(request)
        pytest.fail("A Tavily request was sent for an empty query")

    client = httpx.AsyncClient(transport=httpx.MockTransport(should_not_happen))
    monkeypatch.setattr(public.httpx, "AsyncClient", lambda **_: client)

    assert await public.tavily_results(SecretStr("test-key"), "", count=4) == []
    assert await public.tavily_results(SecretStr("test-key"), "   ", count=4) == []

    assert sent == []
    assert await _used(committing_sessionmaker, "tavily", frozen_month) is None


async def test_setup_status_shows_the_search_allowance_item_when_the_table_is_missing(
    monkeypatch, committing_sessionmaker
):
    """Finding 2: a missing search_usage table shows 'run make migrate' instead of raising."""
    from sqlalchemy.exc import ProgrammingError

    async def broken_usage(session, now=None):
        class FakeOrig:
            pgcode = "42P01"  # undefined_table

        raise ProgrammingError("relation search_usage does not exist", None, FakeOrig())

    monkeypatch.setattr(search_allowance, "usage", broken_usage)

    async with committing_sessionmaker() as session:
        item = await search_allowance_item(session, datetime.now(UTC))

    assert item.state == "unknown"
    assert "make migrate" in item.detail


async def test_setup_status_shows_unknown_without_migration_hint_for_other_db_errors(
    monkeypatch, committing_sessionmaker
):
    """Finding 4: a non-UndefinedTable database error keeps 'unknown' but no migration hint."""
    from sqlalchemy.exc import ProgrammingError

    async def permission_denied(session, now=None):
        class FakeOrig:
            pgcode = "42501"  # insufficient_privilege

        raise ProgrammingError("permission denied", None, FakeOrig())

    monkeypatch.setattr(search_allowance, "usage", permission_denied)

    async with committing_sessionmaker() as session:
        item = await search_allowance_item(session, datetime.now(UTC))

    assert item.state == "unknown"
    assert "make migrate" not in item.detail
