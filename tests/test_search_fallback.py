"""Brave's free allowance used up moves web search to Tavily.

Owner, 2026-12-17: "if we complete 1000 of brave ... you need to change it to
tavily". Each provider stops at its own free allowance (CLAUDE.md §11); search
is refused only when both have stopped. Chat and interview research share the
switch (`public.WebSearch`).
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr

from packages.core.schemas import WebSource
from packages.core.search_allowance import AllowanceUsedUp, SearchRefused
from packages.interview import public, research
from packages.interview.plan import suggest
from packages.interview.schema import Snapshot

SOURCE = WebSource(url="https://example.com/interviews", title="Interviews", snippet="Rounds")
BRAVE_USED_UP = AllowanceUsedUp("brave", 1000)
TAVILY_USED_UP = AllowanceUsedUp("tavily", 1000)


def _settings(*, brave: bool = True, tavily: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        interview_brave_api_key=SecretStr("brave-key") if brave else None,
        tavily_api_key=SecretStr("tavily-key") if tavily else None,
        tavily_keyless=False,
    )


def _snapshot() -> Snapshot:
    return Snapshot(
        company="Public Corp",
        role="Data Engineer",
        location="Austin",
        details=suggest("Topics: pipelines"),
        posting_ref="",
        posting_description="",
        posting_hash="",
        resume_ref="",
        prep_minutes=60,
        urls=[],
        research=True,
        share_mail=False,
    )


async def test_brave_used_up_moves_the_search_to_tavily():
    brave = AsyncMock(side_effect=BRAVE_USED_UP)
    tavily = AsyncMock(return_value=[SOURCE])
    web = public.WebSearch(_settings(), brave=brave, tavily=tavily)  # type: ignore[arg-type]

    assert await web.results("data engineer interview") == [SOURCE]
    assert await web.results("data engineer interview format") == [SOURCE]

    assert brave.await_count == 1  # asked once, then the rest of the request uses Tavily
    assert tavily.await_count == 2
    assert web.providers == {"tavily"}
    assert web.notices == [BRAVE_USED_UP.message]


async def test_search_is_refused_only_when_both_are_used_up():
    brave = AsyncMock(side_effect=BRAVE_USED_UP)
    tavily = AsyncMock(side_effect=TAVILY_USED_UP)
    web = public.WebSearch(_settings(), brave=brave, tavily=tavily)  # type: ignore[arg-type]

    with pytest.raises(SearchRefused) as refused:
        await web.results("data engineer interview")

    assert refused.value.message == TAVILY_USED_UP.message
    assert web.notices == [BRAVE_USED_UP.message]
    assert web.providers == set()


async def test_brave_is_used_while_it_has_allowance_left():
    brave = AsyncMock(return_value=[SOURCE])
    tavily = AsyncMock(return_value=[])
    web = public.WebSearch(_settings(), brave=brave, tavily=tavily)  # type: ignore[arg-type]

    assert await web.results("data engineer interview") == [SOURCE]

    tavily.assert_not_awaited()
    assert web.providers == {"brave"}
    assert web.notices == []


async def test_tavily_alone_can_search():
    brave = AsyncMock(return_value=[])
    tavily = AsyncMock(return_value=[SOURCE])
    web = public.WebSearch(_settings(brave=False), brave=brave, tavily=tavily)  # type: ignore[arg-type]

    assert web.available
    assert await web.results("data engineer interview") == [SOURCE]
    brave.assert_not_awaited()


async def test_no_provider_configured_searches_nothing():
    brave = AsyncMock(return_value=[SOURCE])
    tavily = AsyncMock(return_value=[SOURCE])
    web = public.WebSearch(
        _settings(brave=False, tavily=False),  # type: ignore[arg-type]
        brave=brave,
        tavily=tavily,
    )

    assert not web.available
    assert await web.results("data engineer interview") == []
    brave.assert_not_awaited()
    tavily.assert_not_awaited()


async def test_research_switches_to_tavily_when_brave_is_used_up(monkeypatch):
    monkeypatch.setattr(public, "get_settings", _settings)
    monkeypatch.setattr(public, "brave_results", AsyncMock(side_effect=BRAVE_USED_UP))
    monkeypatch.setattr(public, "tavily_results", AsyncMock(return_value=[SOURCE]))
    pending: list[str] = []
    notices: list[str] = []
    trace: dict[str, object] = {}

    await research._search(_snapshot(), "official", pending, [], [], trace, notices)

    assert pending == [SOURCE.url]
    assert trace["outcome"] == "searched"
    assert notices == [BRAVE_USED_UP.message, "Searched with Tavily."]


async def test_research_says_both_are_used_up(monkeypatch):
    monkeypatch.setattr(public, "get_settings", _settings)
    monkeypatch.setattr(public, "brave_results", AsyncMock(side_effect=BRAVE_USED_UP))
    monkeypatch.setattr(public, "tavily_results", AsyncMock(side_effect=TAVILY_USED_UP))
    pending: list[str] = []
    notices: list[str] = []
    trace: dict[str, object] = {}

    await research._search(_snapshot(), "official", pending, [], [], trace, notices)

    assert pending == []
    assert trace["outcome"] == "search_refused"
    assert notices == [BRAVE_USED_UP.message, TAVILY_USED_UP.message]


async def test_research_can_search_with_only_tavily_set_up(monkeypatch):
    monkeypatch.setattr(public, "get_settings", lambda: _settings(brave=False))
    monkeypatch.setattr(public, "brave_results", AsyncMock(return_value=[]))
    monkeypatch.setattr(public, "tavily_results", AsyncMock(return_value=[SOURCE]))
    pending: list[str] = []
    trace: dict[str, object] = {}

    await research._search(_snapshot(), "official", pending, [], [], trace, [])

    assert pending == [SOURCE.url]
    assert trace["outcome"] == "searched"
    public.brave_results.assert_not_awaited()  # type: ignore[attr-defined]
