"""Kaggle web context is switchable and search only sees the current public query."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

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
    settings = SimpleNamespace(interview_brave_api_key=None)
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
    search.assert_awaited_once_with("Python")
    search.side_effect = httpx.ConnectError("unavailable")
    sources, notice = await chat_web.lookup(None, question)
    assert not sources and "unavailable" in notice


async def test_brave_snippets_and_interview_urls(monkeypatch):
    from pydantic import SecretStr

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

    search = AsyncMock(return_value=[SOURCE])
    monkeypatch.setattr(public, "brave_results", search)
    monkeypatch.setattr(public, "public_query", lambda snapshot, intent: "python releases")
    assert await public.search(SimpleNamespace(company="Example"), "official") == [SOURCE.url]
    search.assert_awaited_once_with("python releases")


@pytest.mark.parametrize(
    ("provider", "enabled", "key", "expected"),
    [
        ("kaggle", True, "test", "Yes. Web search is enabled"),
        ("kaggle", False, "test", "Web search is off"),
        ("kaggle", True, None, "still needs INTERVIEW_BRAVE_API_KEY"),
        ("ollama", True, "test", "Select Kaggle GPU"),
    ],
)
async def test_access_question_uses_current_settings(monkeypatch, provider, enabled, key, expected):
    monkeypatch.setattr(
        chat_web, "get_settings", lambda: SimpleNamespace(interview_brave_api_key=key)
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
        chat_web, "get_settings", lambda: SimpleNamespace(interview_brave_api_key="test")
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
    import json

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
