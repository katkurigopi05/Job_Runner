"""Kaggle web context is switchable and search only sees the current public query."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import httpx
import pytest
from pydantic import SecretStr

from apps.api import chat_web
from apps.api.chat_facts import OwnerFacts
from apps.api.routers import chat
from packages.core.schemas import ChatRequest, WebSource
from packages.llm.privacy import Identifiers
from packages.matching.retrieve import Retrieval

SOURCE = WebSource(url="https://example.org/", title="Example", snippet="Public excerpt.")


@pytest.mark.parametrize(
    ("provider", "options", "searched"),
    [("kaggle", {}, True), ("kaggle", {"web_search": False}, False), ("ollama", {}, False)],
)
async def test_question_switch(monkeypatch, provider, options, searched):
    lookup = AsyncMock(return_value=((SOURCE,), None))
    monkeypatch.setattr(chat_web, "lookup", lookup)
    monkeypatch.setattr(chat, "graph_intent", AsyncMock(return_value=None))
    monkeypatch.setattr(chat, "retrieve", AsyncMock(return_value=Retrieval(attempted=False)))
    monkeypatch.setattr(
        chat, "_read_context", AsyncMock(return_value=OwnerFacts("private profile", (), ()))
    )
    session = object()
    question = "What is the Python release schedule?"
    ready = await chat.prepare(ChatRequest(message=question, provider=provider, **options), session)
    reply = chat.reply_for(ready, None, "Answer")
    assert ("[W1] Example" in ready.prompt) == searched
    assert reply.web_sources == ([SOURCE] if searched else [])
    if searched:
        lookup.assert_awaited_once_with(session, question)
    else:
        lookup.assert_not_awaited()


async def test_public_query_and_failures(monkeypatch):
    settings = SimpleNamespace(
        interview_brave_api_key=None, tavily_api_key=None, tavily_keyless=False
    )
    monkeypatch.setattr(chat_web, "get_settings", lambda: settings)
    search = AsyncMock(return_value=[SOURCE])
    monkeypatch.setattr(chat_web, "brave_results", search)
    identifiers = Identifiers(names=("Private Person",))
    monkeypatch.setattr(chat_web, "read_identifiers", AsyncMock(return_value=identifiers))
    question = "Python Private Person person@example.com https://example.org/private?token=abc"
    sources, notice = await chat_web.lookup(None, question)
    assert not sources and "INTERVIEW_BRAVE_API_KEY" in notice
    search.assert_not_awaited()
    settings.interview_brave_api_key = "test"
    assert await chat_web.lookup(None, question) == ((SOURCE,), None)
    search.assert_awaited_once_with("Python", count=4)
    search.side_effect = httpx.ConnectError("unavailable")
    sources, notice = await chat_web.lookup(None, question)
    assert not sources and "unavailable" in notice


async def test_brave_snippets_and_interview_urls(monkeypatch, search_reservations):
    from packages.interview import public

    async def respond(request):
        assert request.url.params["q"] == "python releases"
        assert request.url.params["count"] == "4"
        assert request.headers["X-Subscription-Token"] == "test"
        return httpx.Response(
            200,
            json={
                "web": {
                    "results": [
                        {"url": SOURCE.url, "title": SOURCE.title, "description": SOURCE.snippet},
                        {"url": SOURCE.url, "title": "Duplicate result"},
                        {"url": "javascript:void(0)"},
                    ]
                }
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(public.httpx, "AsyncClient", lambda **_: client)
    settings = SimpleNamespace(interview_brave_api_key=SecretStr("test"))
    monkeypatch.setattr(public, "get_settings", lambda: settings)
    assert await public.brave_results("python releases") == [SOURCE]
    assert search_reservations == [("brave", 1)]  # counted before the call (§11)

    search = AsyncMock(return_value=[SOURCE])
    monkeypatch.setattr(public, "brave_results", search)
    monkeypatch.setattr(public, "public_query", lambda snapshot, intent: "python releases")
    settings = SimpleNamespace(
        interview_brave_api_key=SecretStr("test"), tavily_api_key=None, tavily_keyless=False
    )
    assert await public.search(SimpleNamespace(company="Example"), "official") == [SOURCE.url]
    search.assert_awaited_once_with("python releases", count=4)


@pytest.mark.parametrize(
    ("provider", "enabled", "key", "expected"),
    [
        ("kaggle", True, "test", "Yes. Web search is enabled"),
        ("kaggle", False, "test", "Web search is off"),
        ("kaggle", True, None, "INTERVIEW_BRAVE_API_KEY, TAVILY_API_KEY"),
        ("ollama", True, "test", "Select Kaggle GPU"),
    ],
)
async def test_access_question_uses_current_settings(monkeypatch, provider, enabled, key, expected):
    monkeypatch.setattr(
        chat_web,
        "get_settings",
        lambda: SimpleNamespace(
            interview_brave_api_key=key, tavily_api_key=None, tavily_keyless=False
        ),
    )
    request = ChatRequest(
        message="do you have web search access", provider=provider, web_search=enabled
    )
    reply = await chat.prepare(request, None)
    assert expected in reply.reply
    assert (
        reply.local
        and reply.provider == "facts"
        and not reply.shared_mail
        and not reply.web_sources
    )
    assert (
        chat_web.access_answer("Can you search the web for Python releases?", provider, enabled)
        is None
    )


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("search any 10 posting related to data scientist from web", True),
        ("find new jobs from the web for Python", True),
        ("search the web for 7 data engineer positions", True),
        ("find online marketing jobs", False),
        ("show web developer jobs", False),
        ("search web developer jobs", False),
        ("find jobs without searching the web", False),
    ],
)
def test_web_posting_intent(message, expected):
    assert chat_web.requests_web_postings(message) is expected


@pytest.mark.parametrize("enabled", [True, False])
async def test_web_posting_request_precedes_posting_retrieval(monkeypatch, enabled):
    question = "search any 10 posting related to data scientist from web"
    monkeypatch.setattr(
        chat_web,
        "get_settings",
        lambda: SimpleNamespace(
            interview_brave_api_key="test", tavily_api_key=None, tavily_keyless=False
        ),
    )
    monkeypatch.setattr(chat_web, "read_identifiers", AsyncMock(return_value=Identifiers()))
    root = "https://job-boards.greenhouse.io/example"
    rows = [
        WebSource(title="Data scientist", snippet="", url=f"{root}/jobs/{i}") for i in range(12)
    ]

    async def listed(fetcher, host, path, source):
        return source

    monkeypatch.setattr(chat_web, "_listed", listed)
    search = AsyncMock(return_value=[SOURCE, rows[0], *rows])
    monkeypatch.setattr(chat_web, "brave_results", search)
    reply = await chat.prepare(
        ChatRequest(message=question, provider="kaggle", web_search=enabled), None
    )
    assert reply.postings_searched == 0
    if enabled:
        assert reply.web_sources == rows[:10]
        assert reply.provider == "brave"
        search.assert_awaited_once_with("site:job-boards.greenhouse.io data scientist", count=20)
    else:
        assert "off" in reply.reply
        search.assert_not_awaited()


@pytest.mark.parametrize(
    ("board_title", "expected"), [("Data Scientist", True), ("Computer Scientist", False)]
)
async def test_live_posting_title_must_still_match(board_title, expected):
    source = WebSource(
        url="https://job-boards.greenhouse.io/example/jobs/7",
        title="Job Application for Data Scientist at Example",
        snippet="",
    )
    result = SimpleNamespace(ok=True, text=json.dumps({"id": 7, "title": board_title}))
    fetcher = SimpleNamespace(fetch=AsyncMock(return_value=result))
    current = await chat_web._listed(fetcher, "job-boards.greenhouse.io", "/example/jobs/7", source)
    assert bool(current) == expected
    result.ok = False
    assert (
        await chat_web._listed(fetcher, "job-boards.greenhouse.io", "/example/jobs/7", source)
        is None
    )


def search_http_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://example.org/search")
    return httpx.HTTPStatusError(
        "search failed", request=request, response=httpx.Response(status, request=request)
    )


@pytest.mark.parametrize("status", [None, 402, 429, 422])
async def test_tavily_fallback_for_general_search(monkeypatch, status):
    key = SecretStr("tavily-test")
    settings = SimpleNamespace(
        interview_brave_api_key="brave-test", tavily_api_key=key, tavily_keyless=False
    )
    monkeypatch.setattr(chat_web, "get_settings", lambda: settings)
    monkeypatch.setattr(chat_web, "read_identifiers", AsyncMock(return_value=Identifiers()))
    brave = AsyncMock(
        return_value=[SOURCE], side_effect=search_http_error(status) if status else None
    )
    tavily = AsyncMock(return_value=[SOURCE])
    monkeypatch.setattr(chat_web, "brave_results", brave)
    monkeypatch.setattr(chat_web, "_tavily_results", tavily)
    query = "Python release dates"
    result, notice = await chat_web.lookup(None, query)
    brave.assert_awaited_once_with(query, count=4)
    if status in {402, 429}:
        tavily.assert_awaited_once_with(key, query, count=4, domain=None)
        assert result == (SOURCE,) and notice == "Searched with Tavily."
    else:
        tavily.assert_not_awaited()
        if status is None:
            assert (result, notice) == ((SOURCE,), None)
        else:
            assert not result and notice


@pytest.mark.parametrize("use_key", [True, False])
async def test_tavily_only_sends_basic_search_to_the_selected_domain(
    monkeypatch, use_key, search_reservations
):
    key = SecretStr("tavily-test") if use_key else None
    settings = SimpleNamespace(
        interview_brave_api_key=None, tavily_api_key=key, tavily_keyless=not use_key
    )
    monkeypatch.setattr(chat_web, "get_settings", lambda: settings)
    assert chat_web.access_answer("do you have web search access", "kaggle", True).startswith(
        "Yes."
    )
    brave = AsyncMock()
    monkeypatch.setattr(chat_web, "brave_results", brave)
    domain = "job-boards.greenhouse.io"

    def respond(request):
        assert request.method == "POST"
        assert str(request.url) == "https://api.tavily.com/search"
        if use_key:
            assert request.headers["Authorization"] == "Bearer tavily-test"
            assert "X-Tavily-Access-Mode" not in request.headers
        else:
            assert request.headers["X-Tavily-Access-Mode"] == "keyless"
            assert "Authorization" not in request.headers
        assert json.loads(request.content) == {
            "query": "data scientist",
            "max_results": 10,
            "search_depth": "basic",
            "auto_parameters": False,
            "include_answer": False,
            "include_raw_content": False,
            "include_domains": [domain],
        }
        return httpx.Response(
            200,
            json={
                "results": [
                    {"url": SOURCE.url, "title": SOURCE.title, "content": SOURCE.snippet},
                    {"url": "javascript:void(0)", "title": "Ignore"},
                ]
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(chat_web.httpx, "AsyncClient", lambda **_: client)
    assert await chat_web._search().results("data scientist", count=10, domain=domain) == [SOURCE]
    brave.assert_not_awaited()
    assert search_reservations == [("tavily", 1)]  # a basic search is 1 credit


async def test_web_postings_keep_using_tavily_after_brave_quota_failure(monkeypatch):
    key = SecretStr("tavily-test")
    settings = SimpleNamespace(
        interview_brave_api_key="brave-test", tavily_api_key=key, tavily_keyless=False
    )
    monkeypatch.setattr(chat_web, "get_settings", lambda: settings)
    monkeypatch.setattr(chat_web, "read_identifiers", AsyncMock(return_value=Identifiers()))
    brave = AsyncMock(side_effect=search_http_error(402))
    result = WebSource(
        title="Data Scientist", url="https://jobs.lever.co/acme/" + "a" * 36, snippet=""
    )
    tavily = AsyncMock(side_effect=[[], [result]])
    listed = AsyncMock(return_value=result)
    monkeypatch.setattr(chat_web, "brave_results", brave)
    monkeypatch.setattr(chat_web, "_tavily_results", tavily)
    monkeypatch.setattr(chat_web, "_listed", listed)

    question = "Find 1 posting related to data scientist from the web"
    reply = await chat.prepare(
        ChatRequest(message=question, provider="kaggle", web_search=True), None
    )
    assert reply.provider == "tavily"
    assert reply.postings_searched == 0 and reply.web_sources == [result]
    brave.assert_awaited_once()
    assert tavily.await_args_list == [
        call(key, "data scientist", count=11, domain="job-boards.greenhouse.io"),
        call(key, "data scientist", count=11, domain="jobs.lever.co"),
    ]
    listed.assert_awaited_once()
