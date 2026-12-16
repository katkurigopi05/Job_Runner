"""Corrective RAG on the assistant's posting search (`CHAT_CRAG`, off as shipped).

Ported from agy-1's prototype (a3f85e0) onto main after #421. What a later
change could quietly undo:

- Off is today's behaviour: no extra model call and the same `Retrieval`.
- It runs from the chat route, for Kaggle only, through the provider object
  `provider_for` returned, never one of its own (CLAUDE.md §14).
- The grade sees the question and public posting fields, nothing of the owner's.
- Every posting Kaggle is shown (fifteen, #421) is kept and graded.
- A failed or malformed reply leaves main's retrieval as it was.
- A decline goes through main's no-match reply and cites nothing.
- §2.2 refusals, counts and other code-routed answers return before it.

No test reaches a network model (§7): the provider is a fake that replies in
order and refuses an extra call.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import pytest
import structlog

from apps.api.chat_facts import render_postings
from apps.api.routers import chat
from packages.core.config import get_settings
from packages.core.schemas import ChatReply, ChatRequest, ChatTurn
from packages.llm.provider import LLMError
from packages.matching import chunk_search, crag, retrieve
from packages.matching.retrieve import DEFAULT_LIMIT, Listed, Passage, Retrieval
from tests.test_chat_title_words import _company, _posting

QUESTION = "Which jobs build LLM orchestration tools?"
SHOWN = chat.KAGGLE_PASSAGES
LISTED = 5
LABELS = [f"P{n}" for n in range(1, SHOWN + 1)]


class QueueProvider:
    """Kaggle's stand-in: replies in order, records each call, refuses one too many."""

    name = "kaggle"
    model = "stub-kaggle"

    def __init__(self, *replies: str | Exception) -> None:
        self.replies = list(replies)
        self.calls: list[dict[str, Any]] = []
        self.last_usage: dict[str, int] = {}

    async def complete(
        self, system: str, user: str, *, max_tokens: int = 1024, temperature: float = 0.2
    ) -> str:
        self.calls.append({"system": system, "user": user, "max_tokens": max_tokens})
        if not self.replies:
            raise AssertionError("an extra model call")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class Session:
    """All Corrective asks of a session itself: a savepoint around a second search."""

    class _Savepoint:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *exc: object) -> bool:
            return False

    def begin_nested(self) -> _Savepoint:
        return self._Savepoint()


def _found(
    shown: int = SHOWN, listed: int = LISTED, title: str = "Engineer", **fields
) -> Retrieval:
    passages = tuple(
        Passage(
            f"P{n}",
            uuid.uuid4(),
            f"{title} {n}",
            "Example Labs",
            "San Francisco, CA",
            f"https://example.test/{title}/{n}",
            f"Build LLM orchestration tools, part {n}.",
            None,
        )
        for n in range(1, shown + 1)
    )
    more = tuple(
        Listed(
            uuid.uuid4(),
            f"{title} {n}",
            "Example Labs",
            "San Francisco, CA",
            f"https://example.test/{title}/{n}",
        )
        for n in range(shown + 1, shown + listed + 1)
    )
    total = shown + listed
    return Retrieval(
        attempted=True,
        searched=75,
        passages=passages,
        more=more,
        job_total=total,
        listing_total=total,
        ranked=total,
        **fields,
    )


def _ids(found: Retrieval) -> list[uuid.UUID]:
    return [p.posting_id for p in found.passages] + [item.posting_id for item in found.more]


def _grade(
    grade: str, relevant: tuple[str, ...] = (), rewrite: str = "", terms: tuple[str, ...] = ()
) -> str:
    return json.dumps(
        {
            "grade": grade,
            "relevant_ids": list(relevant),
            "rewrite": rewrite,
            "bm25_terms": list(terms),
        }
    )


def _verdict(has_match: bool, relevant: tuple[str, ...] = ()) -> str:
    return json.dumps({"has_match": has_match, "relevant_ids": list(relevant)})


@pytest.fixture
def offline(monkeypatch):
    """No database: postings come from what the searches returned."""
    monkeypatch.setattr(retrieve, "_hits_for", AsyncMock(return_value={}))
    monkeypatch.setattr(retrieve, "_application_statuses", AsyncMock(return_value={}))
    monkeypatch.setattr(crag, "_bm25_candidates", AsyncMock(return_value=[]))


async def _correct(found: Retrieval, provider: QueueProvider, search=None) -> crag.Outcome:
    return await crag.correct(
        Session(),  # type: ignore[arg-type]
        QUESTION,
        found,
        provider=provider,
        # pytest.fail is a BaseException, so no `except Exception` can swallow it.
        search=search or AsyncMock(side_effect=lambda query: pytest.fail("a second search")),
        limit=SHOWN,
    )


# --- The three grades ---------------------------------------------------------


async def test_correct_puts_the_confirmed_posting_first_and_keeps_all_fifteen(offline):
    found = _found()
    provider = QueueProvider(_grade("correct", ("P9",)))

    out = await _correct(found, provider)

    assert len(provider.calls) == 1 and out.trace is not None and out.trace.model_calls == 1
    assert out.found.passages[0].posting_id == found.passages[8].posting_id
    assert [p.label for p in out.found.passages] == LABELS
    # A reorder of what was shown: the same postings, the same list under them, the same counts.
    assert {p.posting_id for p in out.found.passages} == {p.posting_id for p in found.passages}
    assert out.found.more == found.more
    assert (out.found.job_total, out.found.listing_total) == (found.job_total, found.listing_total)
    assert out.found.reranked_by == "crag:correct"


async def test_ambiguous_widens_with_the_rewrite_and_keeps_the_confirmed_first(offline):
    found = _found()
    rewritten = _found(title="Platform engineer")
    asked: list[str] = []

    async def search(query: str) -> Retrieval:
        asked.append(query)
        return rewritten

    provider = QueueProvider(
        _grade("ambiguous", ("P3",), rewrite="LLM orchestration platform engineering")
    )

    out = await _correct(found, provider, search)

    assert len(provider.calls) == 1
    # The search gate needs a job word, so one is added to a rewrite without it.
    assert asked == ["LLM orchestration platform engineering roles"]
    assert out.found.passages[0].posting_id == found.passages[2].posting_id
    assert len(out.found.passages) == SHOWN
    assert set(_ids(out.found)) == set(_ids(found)) | set(_ids(rewritten))
    assert out.found.job_total == len(_ids(out.found))
    assert out.found.reranked_by == "crag:ambiguous"


async def test_incorrect_takes_the_corrective_search_once_it_is_verified(offline):
    found = _found()
    rewritten = _found(title="Platform engineer")
    provider = QueueProvider(
        _grade("incorrect", rewrite="LLM orchestration platform jobs"),
        _verdict(True, ("P4",)),
    )

    out = await _correct(found, provider, AsyncMock(return_value=rewritten))

    assert len(provider.calls) == 2 and out.trace is not None and out.trace.model_calls == 2
    assert out.found.passages[0].posting_id == rewritten.passages[3].posting_id
    assert len(out.found.passages) == SHOWN
    # The grade said none of what was shown answers, so none of it is kept.
    assert not set(_ids(out.found)) & set(_ids(found))
    assert "Platform engineer 1" in provider.calls[1]["user"]
    assert out.found.reranked_by == "crag:incorrect-corrected"


async def test_incorrect_and_unverified_declines_with_nothing_left_to_cite(offline):
    provider = QueueProvider(
        _grade("incorrect", rewrite="commercial airline pilot jobs", terms=("airline",)),
        _verdict(False),
    )

    out = await _correct(_found(), provider, AsyncMock(return_value=_found(title="Pilot support")))

    assert len(provider.calls) == 2
    assert out.found.passages == () and out.found.more == ()
    assert out.trace is not None and out.trace.abstained


async def test_incorrect_with_nothing_to_search_again_declines_after_one_call(offline):
    provider = QueueProvider(_grade("incorrect"))

    out = await _correct(_found(), provider)

    assert len(provider.calls) == 1
    assert out.found.passages == () and out.found.more == ()
    assert out.found.job_total == 0


# --- What the model is shown, and what it costs ------------------------------


async def test_the_grade_sees_the_question_and_public_posting_fields_only(offline):
    found = _found()
    found = replace(
        found,
        passages=tuple(replace(p, application_status="interviewing") for p in found.passages),
    )
    provider = QueueProvider(_grade("correct", ("P1",)))

    await _correct(found, provider)

    call = provider.calls[0]
    user = call["user"]
    assert QUESTION in user
    for passage in found.passages:  # every posting Kaggle will be shown is graded
        assert f"[{passage.label}] {passage.title}" in user
        assert passage.excerpt in user
    assert "Example Labs" in user and "San Francisco, CA" in user
    # Nothing of the owner's: not their application status, not an id or a link.
    assert "interviewing" not in user
    assert "https://" not in user
    assert str(found.passages[0].posting_id) not in user
    assert "Engineer 16" not in user  # the list under the answer is not shown, so not graded
    assert call["max_tokens"] == crag.GRADE_TOKENS <= 400


async def test_the_verify_call_is_bounded(offline):
    provider = QueueProvider(_grade("incorrect", rewrite="platform jobs"), _verdict(False))

    await _correct(_found(), provider, AsyncMock(return_value=_found(title="Platform")))

    assert provider.calls[1]["max_tokens"] == crag.VERIFY_TOKENS <= 200


async def test_the_cost_trace_is_written_only_when_asked(offline, tmp_path, monkeypatch):
    path = tmp_path / "trace.jsonl"
    provider = QueueProvider(_grade("correct", ("P2",)), _grade("correct", ("P2",)))
    provider.last_usage = {"prompt_tokens": 900, "completion_tokens": 40}

    monkeypatch.setenv("RAG_TRACE_LOG", str(path))
    await _correct(_found(), provider)
    monkeypatch.delenv("RAG_TRACE_LOG")
    await _correct(_found(), provider)

    (row,) = [json.loads(line) for line in path.read_text().splitlines()]
    assert row["approach"] == "crag" and row["grade"] == "correct"
    assert row["model_calls"] == 1
    assert (row["prompt_tokens"], row["completion_tokens"]) == (900, 40)
    assert "Engineer" not in path.read_text() and "orchestration" not in path.read_text()


# --- A failure keeps main's retrieval -----------------------------------------


@pytest.mark.parametrize(
    "reply",
    [
        "not json at all",
        '["correct"]',
        _grade("maybe", ("P1",)),
        _grade("correct", ("P16",)),  # listed under the answer, never shown
        _grade("ambiguous", ("P99",)),
        LLMError("Kaggle is not answering"),
    ],
)
async def test_a_failed_or_malformed_grade_keeps_mains_retrieval(offline, reply):
    found = _found()
    provider = QueueProvider(reply)

    with structlog.testing.capture_logs() as logged:
        out = await _correct(found, provider)

    assert out.found is found
    assert out.trace is not None and out.trace.fell_back
    (event,) = [e for e in logged if e["event"] == "crag.fell_back"]
    assert event["stage"] == "grade"
    assert "Engineer" not in repr(logged) and "orchestration" not in repr(logged)


@pytest.mark.parametrize(
    "verdict",
    [
        "no",
        json.dumps({"relevant_ids": ["P1"]}),
        _verdict(True),  # a match it cannot name
        _verdict(True, ("P99",)),
        LLMError("Kaggle is not answering"),
    ],
)
async def test_a_failed_or_malformed_verify_keeps_mains_retrieval(offline, verdict):
    found = _found()
    provider = QueueProvider(_grade("incorrect", rewrite="platform jobs"), verdict)

    with structlog.testing.capture_logs() as logged:
        out = await _correct(found, provider, AsyncMock(return_value=_found(title="Platform")))

    assert out.found is found
    assert out.trace is not None and out.trace.fell_back and not out.trace.abstained
    (event,) = [e for e in logged if e["event"] == "crag.fell_back"]
    assert event["stage"] == "verify"


async def test_a_second_search_that_fails_is_left_out(offline):
    found = _found()
    provider = QueueProvider(_grade("ambiguous", ("P2",), rewrite="platform jobs"))

    out = await _correct(found, provider, AsyncMock(side_effect=RuntimeError("search down")))

    assert out.found.passages[0].posting_id == found.passages[1].posting_id
    assert set(_ids(out.found)) == set(_ids(found))


async def test_the_wide_keyword_scan_reads_open_postings_and_ranks_them_by_bm25(db_session):
    acme = await _company(db_session, "Acme")
    best = await _posting(
        db_session, acme, "Orchestration Engineer", "Build LLM orchestration tooling."
    )
    weaker = await _posting(db_session, acme, "Platform Engineer", "Some orchestration work.")
    closed = await _posting(db_session, acme, "Orchestration Lead", "Orchestration.")
    closed.closed_at = datetime.now(UTC)
    await _posting(db_session, await _company(db_session, "Globex"), "Orchestration Engineer")
    await _posting(db_session, acme, "Chef", "Cook for the team.")
    await db_session.flush()

    ids = await crag._bm25_candidates(
        db_session, ("orchestration",), companies=("Acme",), area_waived=True
    )

    # Open postings only, at the company the question named, best match first.
    assert ids == [best.id, weaker.id]
    # A term that is not a plain word is never put in a LIKE pattern.
    assert await crag._bm25_candidates(db_session, ("%",), companies=(), area_waived=True) == []


def test_it_applies_only_to_a_posting_search_with_something_to_grade():
    assert crag.applies(_found())
    assert crag.applies(_found(shown=0, listed=0))  # nothing found: a rewrite may find it
    assert not crag.applies(Retrieval(attempted=False))
    # A named company or place with nothing open is never rewritten away.
    assert not crag.applies(_found(shown=0, listed=0, companies=("Rally.org",)))
    assert not crag.applies(_found(shown=0, listed=0, area_waived=True))


def test_it_never_builds_a_provider_of_its_own():
    assert not hasattr(crag, "build_provider")


# --- The chat route -----------------------------------------------------------


@pytest.fixture
def search(monkeypatch):
    """A search that honours `limit`, and records what it returned."""
    returned: list[Retrieval] = []

    async def fake(session, question, **options):
        returned.append(_found(shown=options.get("limit", DEFAULT_LIMIT)))
        return returned[-1]

    monkeypatch.setattr(chat, "retrieve", fake)
    monkeypatch.setattr(chunk_search, "release_embedder", AsyncMock())
    return returned


def _switch(monkeypatch, on: bool) -> None:
    monkeypatch.setenv("CHAT_CRAG", str(on).lower())
    monkeypatch.setenv("CHAT_KAGGLE_PROSE", "false")
    get_settings.cache_clear()


@pytest.fixture
def crag_on(monkeypatch):
    _switch(monkeypatch, True)
    yield
    get_settings.cache_clear()


@pytest.fixture
def crag_off(monkeypatch):
    _switch(monkeypatch, False)
    yield
    get_settings.cache_clear()


def _forbid(monkeypatch, *names: str) -> None:
    def forbidden(*args, **kwargs):
        raise AssertionError("reached")

    for name in names:
        owner = crag if name == "correct" else chat
        monkeypatch.setattr(owner, name, forbidden)


async def _prepare(provider: str, session, message: str = QUESTION, **fields) -> chat.Ready:
    ready = await chat.prepare(
        ChatRequest(message=message, provider=provider, web_search=False, **fields), session
    )
    assert isinstance(ready, chat.Ready)
    return ready


async def test_off_the_search_is_mains_and_no_model_is_asked(
    crag_off, search, worker_session, monkeypatch
):
    _forbid(monkeypatch, "provider_for", "correct")

    ready = await _prepare("kaggle", worker_session)

    assert ready.found is search[0]
    assert ready.selection_provider is None
    assert [item.id for item in ready.selection_evidence or ()] == LABELS


@pytest.mark.parametrize("provider", ["ollama", "openrouter"])
async def test_with_another_provider_selected_corrective_never_runs(
    crag_on, search, worker_session, monkeypatch, provider
):
    _forbid(monkeypatch, "provider_for", "correct")

    ready = await _prepare(provider, worker_session)

    assert ready.found is search[0]
    assert len(ready.found.passages) == DEFAULT_LIMIT
    assert ready.selection_provider is None


async def test_kaggle_corrective_uses_the_provider_the_owner_picked(
    crag_on, search, worker_session, monkeypatch
):
    provider = QueueProvider(_grade("correct", ("P12",)), '{"ids": ["P1"]}')
    built: list[str] = []

    def provider_for(selected):
        built.append(selected)
        return provider, provider.model

    monkeypatch.setattr(chat, "provider_for", provider_for)

    ready = await _prepare("kaggle", worker_session)

    assert built == ["kaggle"]
    assert ready.selection_provider is provider
    # #421's fifteen are kept: the confirmed posting first, then the rest.
    assert len(ready.found.passages) == SHOWN
    assert ready.found.passages[0].title == "Engineer 12"
    assert [item.id for item in ready.selection_evidence or ()] == LABELS
    assert '"P15"' in ready.prompt

    reply = await chat.selected_reply(ready)

    assert built == ["kaggle"]  # the answer went to the same object
    assert len(provider.calls) == 2
    assert [s.label for s in reply.sources if s.cited] == ["P1"]
    assert reply.sources[0].title == "Engineer 12"


async def test_a_decline_is_mains_no_match_reply_and_cites_nothing(
    crag_on, search, worker_session, monkeypatch
):
    provider = QueueProvider(_grade("incorrect"))
    monkeypatch.setattr(chat, "provider_for", lambda selected: (provider, provider.model))

    ready = await _prepare("kaggle", worker_session)

    assert ready.found.passages == () and ready.found.more == ()
    assert ready.factual_answer == render_postings(ready.found, include_sources=False)
    assert "web" not in ready.factual_answer.casefold()
    reply = chat.fixed_reply(ready)
    assert reply is not None
    assert reply.sources == [] and reply.more_sources == []
    # Kaggle was sent the question, and the reply says so.
    assert reply.provider == "kaggle" and reply.local is False
    assert len(provider.calls) == 1


async def test_a_failed_grade_answers_from_mains_retrieval(
    crag_on, search, worker_session, monkeypatch
):
    provider = QueueProvider(LLMError("Kaggle is not answering"), '{"ids": ["P2"]}')
    monkeypatch.setattr(chat, "provider_for", lambda selected: (provider, provider.model))

    ready = await _prepare("kaggle", worker_session)

    assert ready.found is search[0]
    reply = await chat.selected_reply(ready)
    assert [s.label for s in reply.sources if s.cited] == ["P2"]


async def test_a_provider_that_cannot_be_built_leaves_the_search_alone(
    crag_on, search, worker_session, monkeypatch
):
    def unavailable(selected):
        raise LLMError("no Kaggle session")

    monkeypatch.setattr(chat, "provider_for", unavailable)

    ready = await _prepare("kaggle", worker_session)

    assert ready.found is search[0]
    assert ready.selection_provider is None


@pytest.mark.parametrize(
    "message",
    ["What salary should I ask for?", "Will this employer sponsor my visa?"],
)
async def test_a_protected_question_never_reaches_corrective(crag_on, monkeypatch, message):
    _forbid(monkeypatch, "retrieve", "provider_for", "correct")

    reply = await chat.prepare(ChatRequest(message=message, provider="kaggle"), None)  # type: ignore[arg-type]

    assert isinstance(reply, ChatReply)
    assert reply.provider == "refused"


async def test_a_count_is_answered_in_code_before_corrective(
    crag_on, search, worker_session, monkeypatch
):
    _forbid(monkeypatch, "provider_for", "correct")

    ready = await _prepare(
        "kaggle", worker_session, message="How many jobs build LLM orchestration tools?"
    )

    assert ready.found is search[0]
    assert ready.factual_answer is not None


async def test_a_message_that_is_not_a_search_never_reaches_corrective(
    crag_on, worker_session, monkeypatch
):
    monkeypatch.setattr(chat, "retrieve", AsyncMock(return_value=Retrieval(attempted=False)))
    monkeypatch.setattr(chunk_search, "release_embedder", AsyncMock())
    _forbid(monkeypatch, "provider_for", "correct")

    ready = await _prepare("kaggle", worker_session, message="Good morning!")

    assert ready.found.attempted is False


async def test_a_follow_up_question_is_left_to_main(crag_on, search, worker_session, monkeypatch):
    """Graded alone, "which of those?" means nothing: Corrective waits for a first question."""
    _forbid(monkeypatch, "provider_for", "correct")

    ready = await _prepare(
        "kaggle",
        worker_session,
        message="Which of those build LLM orchestration tools?",
        history=[ChatTurn(question="Any platform jobs?", answer="Two.", mail_in_context=False)],
    )

    assert ready.found is search[0]


# --- Review fixes (2026-12-15) ------------------------------------------------


def test_a_decline_states_no_count_from_the_abandoned_search():
    """A: "27 postings mention orchestration" over "Returned list: 0 jobs" was the old reply."""
    abandoned = _found(
        match_total=27,
        matched_term="orchestration",
        company_total=9,
        outside_area=4,
        role_total=12,
        roles=("platform engineer",),
        area="California and US remote",
    )

    declined = crag._declined(abandoned)
    said = render_postings(declined, include_sources=False)

    assert "27" not in said and "mention" not in said and "12 open postings" not in said
    assert "left out" not in said
    assert "Returned list: 0 jobs (0 listings)." in said
    # Kept: what was read and where, which the decline is still about.
    assert (declined.searched, declined.area) == (abandoned.searched, abandoned.area)
    assert "Search area: California and US remote." in said


async def test_a_rebuilt_list_is_not_described_by_the_old_querys_counts(offline):
    found = _found(match_total=27, matched_term="orchestration", role_total=12, work_mode="remote")
    provider = QueueProvider(_grade("ambiguous", ("P3",), rewrite="platform jobs"))

    out = await _correct(found, provider, AsyncMock(return_value=_found(title="Platform")))

    said = render_postings(out.found, include_sources=False)
    assert (out.found.match_total, out.found.matched_term, out.found.role_total) == (None,) * 3
    assert out.found.work_mode is None
    assert "27" not in said and "12 open postings" not in said
    assert f"Returned list: {len(_ids(out.found))} jobs" in said


async def test_the_wide_keyword_scan_fills_its_pool_in_area_newest_first(db_session, monkeypatch):
    """B: an ordered pool, with rows outside the area never taking a slot."""
    monkeypatch.setattr(crag, "BM25_POOL", 2)
    monkeypatch.setattr(retrieve, "_outside_area", lambda hit: "Abroad" in (hit.title or ""))
    acme = await _company(db_session, "Acme")
    # Inserted oldest first, so an unordered scan reads the oldest rows first.
    oldest = await _posting(db_session, acme, "Orchestration Engineer", "orchestration", days_ago=9)
    middle = await _posting(db_session, acme, "Orchestration Engineer", "orchestration", days_ago=5)
    newest = await _posting(db_session, acme, "Orchestration Engineer", "orchestration", days_ago=3)
    for days in (0, 1, 2):
        await _posting(db_session, acme, "Abroad Orchestration", "orchestration", days_ago=days)

    ids = await crag._bm25_candidates(
        db_session, ("orchestration",), companies=(), area_waived=False
    )

    assert set(ids) == {newest.id, middle.id}
    assert oldest.id not in ids


async def test_the_wide_keyword_scan_stops_at_its_row_cap(db_session, monkeypatch):
    """B's cap: rows outside the area past `BM25_ROW_POOLS` pools are never read."""
    monkeypatch.setattr(crag, "BM25_POOL", 2)  # so the cap is 3 pools: 6 rows
    monkeypatch.setattr(retrieve, "_outside_area", lambda hit: "Abroad" in (hit.title or ""))
    real_hits_for = retrieve._hits_for
    read: list[uuid.UUID] = []

    async def hits_for(session, ids):
        read.extend(ids)
        return await real_hits_for(session, ids)

    monkeypatch.setattr(retrieve, "_hits_for", hits_for)
    acme = await _company(db_session, "Acme")
    in_area = await _posting(
        db_session, acme, "Orchestration Engineer", "orchestration", days_ago=9
    )
    abroad = [
        await _posting(db_session, acme, "Abroad Orchestration", "orchestration", days_ago=days)
        for days in range(7)  # one more than the cap, all newer than the in-area posting
    ]

    ids = await crag._bm25_candidates(
        db_session, ("orchestration",), companies=(), area_waived=False
    )

    assert ids == []  # the one in-area match is past the cap
    assert len(read) == crag.BM25_ROW_POOLS * 2 == 6
    assert set(read) == {posting.id for posting in abroad[:6]}  # the six newest
    assert in_area.id not in read and abroad[6].id not in read


async def test_a_listed_posting_shown_after_a_rebuild_keeps_what_the_list_knew(monkeypatch):
    """C: kind, listing count, locations and tier survive a promotion from the list."""
    listed = Listed(
        uuid.uuid4(),
        "AI Engineer",
        "Example Labs",
        "San Francisco, CA",
        "https://example.test/ai",
        kind="AI engineer",
        listing_count=3,
        locations=("San Francisco, CA", "Remote"),
        tier=1,
    )
    hit = retrieve._Hit(
        listed.posting_id, "AI Engineer", "San Francisco, CA", listed.url, "Build agents.", "Ex"
    )
    monkeypatch.setattr(retrieve, "_hits_for", AsyncMock(return_value={listed.posting_id: hit}))
    monkeypatch.setattr(retrieve, "_application_statuses", AsyncMock(return_value={}))

    out = await crag._rebuild(
        Session(),  # type: ignore[arg-type]
        _found(shown=0, listed=0),
        [listed.posting_id],
        QUESTION,
        limit=SHOWN,
        reranked_by="crag:ambiguous",
        known={listed.posting_id: listed},
    )

    (shown,) = out.passages
    assert shown.excerpt == "Build agents."  # read from the row
    assert (shown.kind, shown.listing_count, shown.locations, shown.tier) == (
        "AI engineer",
        3,
        ("San Francisco, CA", "Remote"),
        1,
    )
    assert out.listing_total == 3


@pytest.mark.parametrize(
    ("replies", "search_returns"),
    [
        ((_grade("ambiguous", ("P2",), rewrite="platform jobs"),), "Platform"),
        ((_grade("incorrect", rewrite="platform jobs"),), "Platform"),
    ],
    ids=["ambiguous", "incorrect"],
)
async def test_a_database_error_while_rebuilding_keeps_mains_retrieval(
    offline, monkeypatch, replies, search_returns
):
    """D: the rebuild reads the database; its failure is a fallback, not a 500."""
    monkeypatch.setattr(
        retrieve,
        "_application_statuses",
        AsyncMock(side_effect=RuntimeError("connection lost to Platform 1")),
    )
    found = _found()

    with structlog.testing.capture_logs() as logged:
        out = await _correct(
            found, QueueProvider(*replies), AsyncMock(return_value=_found(title=search_returns))
        )

    assert out.found is found
    assert out.trace is not None and out.trace.fell_back
    (event,) = [e for e in logged if e["event"] == "crag.fell_back"]
    assert event["stage"] == "rebuild" and event["reason"] == "RuntimeError"
    assert "Platform" not in repr(logged)
