"""Kaggle's selection is shown fifteen postings; every other provider keeps five.

"Five is what fits in a prompt" (`.claude/rules/assistant-search.md`, §22) is
the local model's window: Ollama runs at OLLAMA_NUM_CTX=4096. Kaggle's model
has 131,072 tokens, and on the assistant benchmark three of its misses (#252,
#253, #257) were postings the search ranked just past the five. The wider list
must keep labels, citations and the list under the answer exact.
"""

from __future__ import annotations

import uuid
from unittest.mock import AsyncMock

import pytest

from apps.api.routers import chat
from packages.core.schemas import ChatRequest
from packages.matching import chunk_search
from packages.matching.retrieve import DEFAULT_LIMIT, Listed, Passage, Retrieval

CANDIDATES = 20
QUESTION = "Which jobs build LLM orchestration tools?"


def _found(limit: int) -> Retrieval:
    """What the search returns when asked for `limit`: that many shown, the rest listed."""
    ids = [uuid.uuid4() for _ in range(CANDIDATES)]
    shown = tuple(
        Passage(
            f"P{n}",
            ids[n - 1],
            f"Engineer {n}",
            "Example Labs",
            "San Francisco, CA",
            f"https://example.test/{n}",
            f"Build LLM orchestration tools, part {n}.",
            None,
        )
        for n in range(1, limit + 1)
    )
    listed = tuple(
        Listed(
            ids[n - 1],
            f"Engineer {n}",
            "Example Labs",
            "San Francisco, CA",
            f"https://example.test/{n}",
        )
        for n in range(limit + 1, CANDIDATES + 1)
    )
    return Retrieval(attempted=True, searched=75, passages=shown, more=listed)


@pytest.fixture
def search(monkeypatch):
    """A search that honours the `limit` it is asked for, and records what it was asked."""
    asked: list[dict] = []

    async def fake(session, question, **options):
        asked.append(options)
        return _found(options.get("limit", DEFAULT_LIMIT))

    monkeypatch.setattr(chat, "retrieve", fake)
    monkeypatch.setattr(chunk_search, "release_embedder", AsyncMock())
    return asked


async def _prepare(provider: str, session) -> chat.Ready:
    ready = await chat.prepare(
        ChatRequest(message=QUESTION, provider=provider, web_search=False), session
    )
    assert isinstance(ready, chat.Ready)
    return ready


@pytest.mark.parametrize(("provider", "shown"), [("kaggle", 15), ("ollama", DEFAULT_LIMIT)])
async def test_kaggle_is_searched_for_fifteen_and_the_local_model_for_five(
    search, worker_session, provider, shown
):
    ready = await _prepare(provider, worker_session)
    assert [options.get("limit", DEFAULT_LIMIT) for options in search] == [shown]
    if provider != "kaggle":
        assert "limit" not in search[0]  # today's call, unchanged
    assert len(ready.found.passages) == shown
    assert [item.id for item in ready.selection_evidence] == [f"P{n}" for n in range(1, shown + 1)]
    # Every posting the search ranked is still listed, under the shown ones.
    assert len(ready.found.passages) + len(ready.found.more) == CANDIDATES


def test_fifteen_is_kaggles_and_five_is_everyone_elses():
    assert chat.KAGGLE_PASSAGES == 15
    assert chat.passages_for("kaggle") == 15
    for provider in ("ollama", "openrouter", "gemini", "ollama_cloud"):
        assert chat.passages_for(provider) == DEFAULT_LIMIT == 5


async def test_the_local_prompt_does_not_grow(search, worker_session):
    ready = await _prepare("ollama", worker_session)
    assert "[P5]" in ready.prompt
    assert "[P6]" not in ready.prompt and '"P6"' not in ready.prompt


async def test_a_posting_past_the_fifth_can_be_selected_and_is_cited(search, worker_session):
    ready = await _prepare("kaggle", worker_session)
    assert '"P15"' in ready.prompt

    reply = chat.selection_reply_for(ready, "test", '{"ids": ["P12"]}')

    assert [s.label for s in reply.sources] == [f"P{n}" for n in range(1, 16)]
    assert [s.label for s in reply.sources if s.cited] == ["P12"]
    assert reply.unsupported_citations == []
    # The list under the answer is the rest, never shown, so never labelled or cited.
    assert len(reply.more_sources) == CANDIDATES - 15
    assert all(s.label == "" and not s.cited for s in reply.more_sources)
    assert reply.postings_supplied == 15


async def test_an_id_past_what_kaggle_was_shown_is_refused(search, worker_session):
    """P16 was never supplied: the selection is invalid and falls back, citing no P16."""
    ready = await _prepare("kaggle", worker_session)
    reply = chat.selection_reply_for(ready, "test", '{"ids": ["P16"]}')
    assert "P16" not in {s.label for s in reply.sources}
    assert reply.unsupported_citations == []
    assert "No answer to the requested task was established" in reply.reply
