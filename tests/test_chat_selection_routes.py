"""Posting answers validate the entire model output before either route displays facts."""

from __future__ import annotations

import json
import uuid
from unittest.mock import AsyncMock

import pytest

from apps.api.routers import chat, chat_stream
from packages.core.schemas import ChatRequest
from packages.matching.retrieve import Passage, Retrieval


@pytest.fixture
def no_sentences(monkeypatch):
    """The choice alone. The sentence written on each job is `test_kaggle_prose.py`."""
    monkeypatch.setattr(chat.get_settings(), "chat_kaggle_prose", False)


def _ready():
    from apps.api.chat_selection import EvidenceItem

    passage = Passage(
        "P1",
        uuid.uuid4(),
        "Engineer",
        "Example Labs",
        "San Francisco, CA",
        "https://example.test/job",
        "Build LLM orchestration tools.",
        None,
    )
    return chat.Ready(
        selected="kaggle",
        include_mail=False,
        prompt="selection prompt",
        found=Retrieval(attempted=True, searched=75, passages=(passage,)),
        selection_evidence=(EvidenceItem(id="P1", text=passage.excerpt, source_label="P1"),),
    )


@pytest.mark.usefixtures("no_sentences")
@pytest.mark.parametrize("route", ["plain", "stream"])
@pytest.mark.parametrize(
    "raw",
    [
        '{"ids":["P1"]}',
        '{"ids":["P999"]}',
        "75 jobs ground LLM answers on company documents.",
        '{"ids":[]}',
    ],
)
async def test_both_routes_only_display_supplied_evidence(monkeypatch, route, raw):
    ready = _ready()
    prepared = AsyncMock(return_value=ready)
    monkeypatch.setattr(chat, "prepare", prepared)
    monkeypatch.setattr(chat_stream, "_prepared", prepared)
    provider = type("Provider", (), {"model": "test", "complete": AsyncMock(return_value=raw)})()
    monkeypatch.setattr(chat.llm_router, "build_provider", lambda name: provider)
    body = ChatRequest(
        message="Which jobs ground LLM answers on company documents?", provider="kaggle"
    )
    if route == "plain":
        result = await chat.chat(body, None)
    else:
        response = await chat_stream.chat_stream(body)
        frames = [json.loads(part) async for part in response.body_iterator]
        assert [part["type"] for part in frames] == ["done"]
        from packages.core.schemas import ChatReply

        result = ChatReply.model_validate(frames[0]["reply"])
    assert "Build LLM orchestration tools." in result.reply
    assert "75 jobs ground" not in result.reply
    assert "P999" not in result.reply
    assert "Searched 75" in result.reply
    assert "total matching count is unknown" in result.reply
    assert result.unsupported_citations == []
    provider.complete.assert_awaited_once()
    assert provider.complete.call_args.args[0] == chat.SELECTION_SYSTEM


@pytest.mark.parametrize("route", ["/chat", "/chat/stream"])
async def test_real_preparation_uses_selection_and_omits_private_context(
    client, worker_session, monkeypatch, route
):
    from tests.test_chat_title_words import _company, _posting

    company = await _company(worker_session)
    posting = await _posting(worker_session, company, "Engineer", "Build LLM orchestration tools.")
    posting.location = "San Francisco, CA"
    await worker_session.commit()
    provider = type(
        "Provider", (), {"model": "test", "complete": AsyncMock(return_value='{"ids":["P1"]}')}
    )()
    monkeypatch.setattr(chat.llm_router, "build_provider", lambda name: provider)
    response = await client.post(
        route, json={"message": "Which jobs use LLM orchestration?", "provider": "kaggle"}
    )
    assert response.status_code == 200
    reply = (
        json.loads(response.text.splitlines()[-1])["reply"]
        if route.endswith("stream")
        else response.json()
    )
    assert "Build LLM orchestration tools." in reply["reply"]
    prompts = [call.args[1] for call in provider.complete.call_args_list]
    assert [prompt.split("\n", 1)[0] for prompt in prompts] == [
        "EVIDENCE_SELECTION",
        "EVIDENCE_PROSE",
    ]
    for prompt in prompts:
        assert "APPLICATIONS BY STATUS" not in prompt
        assert "WAITING ON YOU" not in prompt
    assert reply["shared_mail"] is False
    assert reply["mail_in_context"] is False


async def test_packed_selection_never_accepts_omitted_evidence(worker_session, monkeypatch):
    from apps.api.chat_budget import PromptBudget
    from tests.test_chat_title_words import _company, _posting

    company = await _company(worker_session)
    post = await _posting(
        worker_session, company, "Engineer", "Zetastack OMITTED_SOURCE_TEXT. " * 200
    )
    post.location = "San Francisco, CA"
    await worker_session.commit()
    body = ChatRequest(message="jobs using Zetastack", provider="kaggle")
    ready = await chat.prepare(body, worker_session)
    assert isinstance(ready, chat.Ready)
    budget = PromptBudget(
        counter=lambda system, user: len(user),
        tokenizer_id="test-chars",
        context_tokens=len(ready.prompt) + chat.ANSWER_TOKENS + 128 - 50,
    )
    packed = await chat.prepare(body, worker_session, context_budget=budget)
    assert isinstance(packed, chat.Ready)
    assert packed.budget.removed_excerpts == ["P1"]
    assert packed.selection_evidence == ()
    assert '"id": "P1"' not in packed.prompt
    assert packed.budget.prompt_tokens == len(packed.prompt)
    assert packed.factual_answer is not None
    assert "OMITTED_SOURCE_TEXT" not in packed.factual_answer


async def test_sponsorship_summary_never_repeats_a_removed_raw_excerpt(worker_session, monkeypatch):
    from dataclasses import replace

    from apps.api.chat_budget import PromptBudget
    from packages.matching.sponsored import SponsorshipCount

    ready = _ready()
    passage = replace(ready.found.passages[0], excerpt="SENTINEL_RAW_SOURCE " * 100)
    found = replace(
        ready.found,
        passages=(passage,),
        sponsorship=SponsorshipCount(1, 0, 0, "retrieved postings"),
    )
    monkeypatch.setattr(chat, "retrieve", AsyncMock(return_value=found))
    body = ChatRequest(message="Which jobs offer visa sponsorship?", provider="kaggle")
    full = await chat.prepare(body, worker_session)
    assert isinstance(full, chat.Ready)
    assert "SENTINEL_RAW_SOURCE" not in full.selection_summary
    small = await chat.prepare(
        body,
        worker_session,
        context_budget=PromptBudget(
            counter=lambda system, user: len(user),
            tokenizer_id="test-chars",
            context_tokens=len(full.prompt) + chat.ANSWER_TOKENS + 128 - 100,
        ),
    )
    assert isinstance(small, chat.Ready)
    assert small.selection_evidence == ()
    assert "SENTINEL_RAW_SOURCE" not in small.factual_answer


@pytest.mark.parametrize(
    ("raw", "cited"),
    [
        ('{"ids":["P1"]}', ["P1"]),
        ('{"ids":[]}', []),
        ('{"ids":["P999"]}', []),
        ("75 jobs ground LLM answers on company documents.", []),
    ],
)
def test_only_a_selected_posting_is_cited(raw, cited):
    """An abstention still shows the closest excerpts, as reference and never as citations.

    The A1 benchmark (2026-12-14) found 7 of main's 12 misses here: the model
    chose no posting, and the fallback excerpts were marked cited, so "none of
    these" read as 8 citations of postings that do not answer.
    """
    reply = chat.selection_reply_for(_ready(), "test", raw)
    assert "Build LLM orchestration tools." in reply.reply
    assert [source.label for source in reply.sources if source.cited] == cited
    # The text agrees with the metadata: a fallback excerpt carries no
    # citation markup a reader, or `cited_labels`, would take for one.
    assert chat.cited_labels(reply.reply) == set(cited)


@pytest.mark.parametrize("raw", ['{"ids":[]}', '{"ids":["P999"]}', "not a selection"])
def test_a_graph_abstention_keeps_showing_its_computed_relationships(raw):
    """Graph evidence is computed from the owner's skill graph, not retrieved.

    Main shows and cites the first relationships when the model chooses none,
    and the abstention fix for posting excerpts leaves that as it was. Clearing
    the citations alone would have left them in the text with their gap
    drill-downs gone (codex-1's check, 2026-12-14).
    """
    from dataclasses import replace

    from apps.api.chat_selection import EvidenceItem
    from packages.matching.graph_rag import GraphEvidence, GraphResult

    ready = _ready()
    graph = GraphResult(
        found=ready.found,
        summary="1 job reviewed.",
        evidence=(GraphEvidence("P1", "Python required by 1 job.", "Python required."),),
        answer_summary="Graph answer.",
    )
    ready = replace(
        ready,
        graph_result=graph,
        selection_evidence=(
            EvidenceItem(id="P1", text="Python required by 1 job.", source_label="P1"),
        ),
    )
    reply = chat.selection_reply_for(ready, "test", raw)
    assert "[P1]" in reply.reply
    assert [source.label for source in reply.sources if source.cited] == ["P1"]


@pytest.mark.parametrize(
    ("question", "title", "expected_cited", "expected_none"),
    [
        (
            "Is Okta hiring a Senior Financial Analyst, AI Transformation?",
            "Senior Financial Analyst",
            [],
            True,
        ),
        (
            "Is Okta hiring a Senior Financial Analyst, AI Transformation?",
            "Sr. Financial Analyst - AI Transformation",
            ["P1"],
            False,
        ),
        ("senior data engineer roles", "Engineer", ["P1"], False),
    ],
)
async def test_asked_title_agrees_in_live_stream_and_captured_replies(
    monkeypatch, question, title, expected_cited, expected_none
):
    from dataclasses import replace

    from packages.core.schemas import ChatReply

    ready = _ready()
    passage = replace(ready.found.passages[0], title=title, company="Okta")
    ready = replace(ready, found=replace(ready.found, passages=(passage,)), question=question)
    raw = '{"ids":["P1"]}'
    prepared = AsyncMock(return_value=ready)
    monkeypatch.setattr(chat, "prepare", prepared)
    monkeypatch.setattr(chat_stream, "_prepared", prepared)
    monkeypatch.setattr(chat.get_settings(), "chat_kaggle_prose", True)
    prose = AsyncMock(return_value="- Selected posting [P1]: fits.")
    monkeypatch.setattr("apps.api.chat_prose.generate_prose", prose)
    provider = type("Provider", (), {"model": "test", "complete": AsyncMock(return_value=raw)})()
    monkeypatch.setattr(chat.llm_router, "build_provider", lambda name: provider)

    body = ChatRequest(message=question, provider="kaggle")
    live = await chat.chat(body, None)
    response = await chat_stream.chat_stream(body)
    frames = [json.loads(part) async for part in response.body_iterator]
    assert [frame["type"] for frame in frames] == ["done"]
    streamed = ChatReply.model_validate(frames[0]["reply"])
    captured = chat.selection_reply_for(ready, "test", raw)
    assert live.reply == streamed.reply
    for result in (live, streamed, captured):
        assert [source.label for source in result.sources if source.cited] == expected_cited
        assert chat.cited_labels(result.reply) == set(expected_cited)
        assert ("No job found in this search has the title" in result.reply) is expected_none
    assert prose.await_count == (0 if expected_none else 2)
    if expected_none:
        assert "Senior Financial Analyst" in live.reply
        assert "Build LLM orchestration tools." in live.reply


@pytest.mark.parametrize(
    ("earlier_title", "expected_cited"),
    [("Senior Financial Analyst", []), ("", ["P1"])],
)
def test_asked_title_checks_earlier_postings_and_keeps_unknown_titles(
    earlier_title, expected_cited
):
    from dataclasses import replace

    ready = _ready()
    earlier = replace(ready.found.passages[0], title=earlier_title)
    ready = replace(
        ready,
        question="Is Okta hiring a Senior Financial Analyst, AI Transformation?",
        earlier=(earlier,),
        found=replace(ready.found, passages=()),
    )
    reply = chat.selection_reply_for(ready, "test", '{"ids":["P1"]}')
    assert [source.label for source in reply.sources if source.cited] == expected_cited


@pytest.mark.parametrize("title", ["Senior Data Engineer, Billing Platform", ""])
def test_a_title_on_the_list_is_never_said_to_be_missing(title: str) -> None:
    """The model choosing nothing is not evidence that no job has the title."""
    from dataclasses import replace

    ready = _ready()
    passage = replace(ready.found.passages[0], title=title)
    ready = replace(
        ready,
        found=replace(ready.found, passages=(passage,)),
        question="Is Okta hiring a Senior Data Engineer, Billing Platform?",
    )

    reply = chat.selection_reply_for(ready, "test", '{"ids": []}')

    assert "has the title" not in reply.reply
    assert not any(source.cited for source in reply.sources)


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("how many jobs are in our data base", True),
        ("How many postings are there?", True),
        ("how many posting on AI Engineer", True),
        ("How many open Senior Data Engineer jobs?", True),
        ("How many AI engineers?", True),
        ("How many postings have 'platform' in the title?", True),
        ("How many jobs at Example Labs?", True),
        ("How many jobs are in Texas?", True),
        ("How many in Texas?", False),
        ("How many are there in Texas?", False),
        ("How many postings require Python?", True),
        ("What percentage of jobs mention Python?", True),
        ("How many of those are remote?", False),
        ("How many of the postings you just listed are remote?", False),
        ("How many of these AI Engineer jobs are there?", False),
        ("How many more?", False),
        ("How many jobs in that list are remote?", False),
        ("And in Texas?", False),
        ("How many at Example Labs?", False),
        ("How many years of experience do I have?", False),
        ("Which jobs require Python?", False),
    ],
)
def test_self_contained_count(question, expected):
    from apps.api.chat_facts import is_self_contained_count

    assert is_self_contained_count(question) is expected


@pytest.mark.parametrize("history", [False, True])
async def test_standalone_count_matches_both_routes(monkeypatch, history):
    from dataclasses import replace

    passage = replace(_ready().found.passages[0], title="AI Engineer")
    found = Retrieval(
        attempted=True,
        searched=400,
        area="Bay Area",
        outside_area=7,
        match_total=12,
        passages=(passage,),
    )
    from packages.core.schemas import ChatReply

    retrieve = AsyncMock(return_value=found)
    monkeypatch.setattr(chat, "retrieve", retrieve)

    def unexpected_call(*args, **kwargs):
        pytest.fail("A standalone count must only use the current lexical retrieval")

    monkeypatch.setattr(chat.llm_router, "build_provider", unexpected_call)
    monkeypatch.setattr(chat, "graph_intent", unexpected_call)
    monkeypatch.setattr(chat, "_read_context", unexpected_call)
    monkeypatch.setattr(chat.chat_history, "earlier_postings", unexpected_call)

    async def prepared(body):
        return await chat.prepare(body, None)

    monkeypatch.setattr(chat_stream, "_prepared", prepared)
    # A benefit is not a filter the counts have: the search counts it.
    payload = {"message": "how many jobs have a pension", "provider": "kaggle"}
    if history:
        payload["history"] = [
            {
                "question": "How many jobs are in our database?",
                "answer": "400 open postings. [P1]",
                "mail_in_context": False,
                "cited": [str(passage.posting_id)],
            }
        ]
    body = ChatRequest.model_validate(payload)
    plain = await chat.chat(body, None)
    stream = await chat_stream.chat_stream(body)
    frames = [json.loads(line) async for line in stream.body_iterator]
    assert [frame["type"] for frame in frames] == ["done"]
    assert plain == ChatReply.model_validate(frames[0]["reply"])
    assert retrieve.await_count == 2
    assert all(call.kwargs["lexical_only"] for call in retrieve.await_args_list)
    result = plain.model_dump()
    assert result["provider"] == "facts"
    assert not result["shared_mail"]
    assert not result["mail_in_context"]
    assert result["sources"]
    assert not any(source["cited"] for source in result["sources"])
    answer = result["reply"]
    assert "Searched 400" in answer
    assert answer.endswith("7 matching postings outside your search area were left out.")
    assert "Source text" not in answer
    assert "[P1]" not in answer


@pytest.mark.usefixtures("no_sentences")
async def test_referential_count_keeps_selection_with_earlier_postings(monkeypatch):
    from types import SimpleNamespace

    earlier = _ready().found.passages
    monkeypatch.setattr(chat, "graph_intent", AsyncMock(return_value=None))
    monkeypatch.setattr(chat, "_read_context", AsyncMock(return_value=SimpleNamespace(context="")))
    monkeypatch.setattr(chat, "retrieve", AsyncMock(return_value=Retrieval(attempted=True)))
    earlier_postings = AsyncMock(return_value=earlier)
    monkeypatch.setattr(chat.chat_history, "earlier_postings", earlier_postings)
    body = ChatRequest(
        message="How many of those are remote?",
        provider="kaggle",
        history=[
            {
                "question": "Which jobs fit me best?",
                "answer": "See [P1].",
                "mail_in_context": False,
                "cited": [earlier[0].posting_id],
            }
        ],
    )

    ready = await chat.prepare(body, None)

    assert isinstance(ready, chat.Ready)
    assert ready.factual_answer is None
    assert ready.earlier == earlier
    assert ready.selection_evidence == _ready().selection_evidence
    earlier_postings.assert_awaited_once()
