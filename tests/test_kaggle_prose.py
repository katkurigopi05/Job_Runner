"""A sentence on each chosen job: written by the model, checked against the job's text."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from apps.api.chat_prose import (
    NOT_CHECKED,
    NOT_SAID,
    NOTE,
    ChosenJob,
    relevant_part,
    why_unsupported,
)
from apps.api.routers import chat
from packages.core.config import Settings, get_settings
from packages.llm.provider import LLMError, StubProvider
from tests.test_chat_selection_routes import _ready

TEXT = """Acme builds delivery robots for 40 hospitals.
Requirements
- 3+ years of Python or Go
- Must know PostgreSQL
Nice to have
- Kafka is a plus
We do not require a degree, and Java is not required."""
JOB = ChosenJob("P1", "Engineer", "Example Labs", "San Francisco, CA", TEXT)


def _says(*lines: tuple[str, str]) -> str:
    return json.dumps({"jobs": [{"id": label, "says": text} for label, text in lines]})


class ProseStub(StubProvider):
    model = "test-27b"

    def __init__(self, prose: str, picked: str = '{"ids":["P1"]}') -> None:
        super().__init__({"selection prompt": picked, "EVIDENCE_PROSE": prose})


def _asked(stub: StubProvider, **changes: object) -> chat.Ready:
    return replace(
        _ready(),
        selection_provider=stub,
        question="What do these jobs need?",
        job_texts={"P1": TEXT},
        **changes,
    )


@pytest.mark.parametrize(
    "sentence",
    [
        "Needs three years of Python or Go and PostgreSQL.",
        "Needs PostgreSQL, and Kafka is a plus.",
        "Builds delivery robots for 40 hospitals.",
        "Does not require a degree.",
        "Example Labs' robots help 40 hospitals in SF.",
        "Wants Acme's PostgreSQL.",
    ],
)
def test_a_sentence_the_text_bears_out_is_kept(sentence: str) -> None:
    assert why_unsupported(sentence, JOB) is None


@pytest.mark.parametrize(
    ("sentence", "why"),
    [
        ("Needs 5 years of Python or Go.", "number"),
        ("Needs Python or Go and Kubernetes.", "tool"),
        ("Builds delivery robots for Stanford hospitals.", "name"),
        ("Builds delivery robots for 40 hospitals with ROS.", "name"),
        ("Requires Kafka and PostgreSQL.", "strength"),
        ("Needs Python and Go.", "strength"),
        ("Needs Java.", "negation"),
        ("Does not need PostgreSQL.", "negation"),
        ("Offers friendly colleagues, flexible holidays and wonderful lunches.", "wording"),
        ("See [P2] for PostgreSQL.", "shape"),
        ("", "shape"),
    ],
)
def test_a_sentence_that_says_more_is_refused(sentence: str, why: str) -> None:
    assert why_unsupported(sentence, JOB) == why


def test_the_lines_that_bear_on_the_question_are_what_is_read() -> None:
    filler = "\n".join(f"We enjoy lunch number {n}." for n in range(100))
    needed = f"Requirements\n- Rust\nPerks\n{filler}"
    long = f"Hello.\n{filler}\n{needed}\n- Our pipelines run on dbt"
    needs = relevant_part(long, "What do they need?", 200)
    assert "- Rust" in needs and "dbt" not in needs
    dbt = relevant_part(long, "Which data engineer jobs want dbt?", 200, "Data Engineer")
    assert "- Our pipelines run on dbt" in dbt
    assert dbt.startswith("Hello.") and len(dbt) <= 200
    assert relevant_part("Short.", "What do they need?", 200) == "Short."
    assert relevant_part("x" * 500, "What do they need?", 200) == "x" * 200


async def test_what_is_only_preferred_or_an_example_is_marked_for_the_model() -> None:
    stub = ProseStub(_says(("P1", "Needs PostgreSQL.")))
    await chat.selected_reply(_asked(stub))
    job = json.loads(stub.calls[1][1].split("\n", 1)[1])["jobs"][0]
    assert job["preferred"] == ["Kafka"]
    assert job["examples"] == ["Python"]


async def test_the_answer_comes_first_and_the_text_is_kept_under_it() -> None:
    stub = ProseStub(_says(("P1", "Needs PostgreSQL, and Kafka is a plus.")))
    reply = await chat.selected_reply(_asked(stub))
    assert reply.reply.startswith(
        "- Engineer at Example Labs [P1]: Needs PostgreSQL, and Kafka is a plus."
    )
    assert "\n\nSearch details:\n```text\nSearched 75" in reply.reply
    assert "Picked from the one job found." in reply.reply
    assert "Source text [P1]:" in reply.reply
    assert reply.sources[0].cited
    assert "What do these jobs need?" in stub.calls[1][1]
    assert "Must know PostgreSQL" in stub.calls[1][1]


@pytest.mark.parametrize("provider", ["kaggle", "ollama", "openrouter"])
@pytest.mark.parametrize("enabled", [False, True])
async def test_only_kaggle_writes_and_only_when_on(monkeypatch, provider, enabled) -> None:
    monkeypatch.setattr(get_settings(), "chat_kaggle_prose", enabled)
    stub = ProseStub(_says(("P1", "Needs PostgreSQL.")))
    reply = await chat.selected_reply(_asked(stub, selected=provider))
    writes = enabled and provider == "kaggle"
    assert len(stub.calls) == (2 if writes else 1)
    assert ("Needs PostgreSQL." in reply.reply) is writes


def test_it_is_on_as_shipped() -> None:
    assert Settings(_env_file=None).chat_kaggle_prose is True


@pytest.mark.parametrize(
    "prose",
    [
        "Needs PostgreSQL. [P1]",
        '{"jobs": "none"}',
        _says(("P999", "Needs PostgreSQL.")),
        _says(("P1", "Needs PostgreSQL."), ("P1", "Needs Go.")),
        _says(("P1", "Needs Kubernetes.")),
        _says(("P1", "")),
        "",
    ],
)
async def test_an_answer_that_cannot_be_used_leaves_the_text(prose: str) -> None:
    stub = ProseStub(prose)
    ready = _asked(stub)
    expected = chat.selection_reply_for(ready, stub.model, '{"ids":["P1"]}')
    result = await chat.selected_reply(ready)
    assert result.reply == expected.reply + "\n\n" + NOTE
    assert "Kubernetes" not in result.reply
    assert result.sources == expected.sources


def _two_jobs(stub: StubProvider, question: str = "What do these jobs need?") -> chat.Ready:
    from apps.api.chat_selection import EvidenceItem

    ready = _asked(stub)
    first = ready.found.passages[0]
    second = replace(first, label="P2", title="Analyst", excerpt="Uses Tableau daily.")
    return replace(
        ready,
        question=question,
        found=replace(ready.found, passages=(first, second)),
        selection_evidence=(
            *ready.selection_evidence,
            EvidenceItem(id="P2", text="Uses Tableau daily.", source_label="P2"),
        ),
    )


async def test_one_bad_sentence_does_not_cost_the_others() -> None:
    stub = ProseStub(
        _says(("P1", "Needs Kubernetes."), ("P2", "Uses Tableau daily.")), '{"ids":["P1","P2"]}'
    )
    reply = (await chat.selected_reply(_two_jobs(stub))).reply
    assert f"\n\n{NOT_CHECKED} Engineer at Example Labs [P1]." in reply
    assert "- Analyst at Example Labs [P2]: Uses Tableau daily." in reply
    assert "Kubernetes" not in reply


@pytest.mark.parametrize("silence", ["", "No specific requirements are listed in its text."])
async def test_a_job_whose_text_does_not_say_is_named_after_the_rest(silence: str) -> None:
    stub = ProseStub(_says(("P1", silence), ("P2", "Uses Tableau daily.")), '{"ids":["P1","P2"]}')
    result = await chat.selected_reply(_two_jobs(stub))
    assert result.reply.startswith("- Analyst at Example Labs [P2]: Uses Tableau daily.")
    assert f"\n\n{NOT_SAID} Engineer at Example Labs [P1]." in result.reply


async def test_the_number_asked_for_is_the_number_given() -> None:
    stub = ProseStub(_says(("P1", "Needs PostgreSQL.")), '{"ids":["P1","P2"]}')
    result = await chat.selected_reply(_two_jobs(stub, "Find one job and say what it needs"))
    assert [source.label for source in result.sources if source.cited] == ["P1"]
    assert "Tableau" not in result.reply and "Tableau" not in stub.calls[1][1]


async def test_fewer_than_asked_is_said() -> None:
    stub = ProseStub(_says(("P1", "Needs PostgreSQL.")))
    result = await chat.selected_reply(_two_jobs(stub, "Find three jobs and say what they need"))
    assert "You asked for 3. Of the 2 closest jobs found, 1 fit." in result.reply


async def test_a_job_that_was_not_chosen_is_not_sent() -> None:
    stub = ProseStub(_says(("P1", "Needs PostgreSQL.")))
    await chat.selected_reply(_two_jobs(stub))
    assert "Tableau" not in stub.calls[1][1]


async def test_a_long_posting_is_not_sent_whole() -> None:
    stub = ProseStub(_says(("P1", "Needs PostgreSQL.")))
    long = TEXT + "\nPerks\n" + "\n".join(f"We enjoy lunch number {n}." for n in range(900))
    await chat.selected_reply(replace(_asked(stub), job_texts={"P1": long}))
    sent = json.loads(stub.calls[1][1].split("\n", 1)[1])["jobs"][0]["text"]
    assert len(sent) <= 2_500 and "Must know PostgreSQL" in sent


async def test_a_failed_second_call_leaves_the_text() -> None:
    class Failing(ProseStub):
        async def complete(self, system, user, **kwargs):
            if "EVIDENCE_PROSE" in user:
                raise LLMError("sentinel private error")
            return await super().complete(system, user, **kwargs)

    result = await chat.selected_reply(_asked(Failing("")))
    assert "sentinel" not in result.reply
    assert result.reply.endswith(NOTE)


async def test_a_graph_answer_stays_in_codes_words() -> None:
    from packages.matching.graph_rag import GraphEvidence, GraphResult

    graph = GraphResult(
        found=_ready().found,
        summary="1 job reviewed.",
        evidence=(GraphEvidence("P1", "PRIVATE_REPO source text.", "Declares Python."),),
        answer_summary="Graph answer.",
    )
    stub = ProseStub(_says(("P1", "Needs PostgreSQL.")))
    reply = await chat.selected_reply(_asked(stub, graph_result=graph))
    assert len(stub.calls) == 1
    assert "Graph answer." in reply.reply


async def test_a_prompt_that_does_not_fit_is_not_cut() -> None:
    from apps.api.chat_budget import PromptBudget

    stub = ProseStub(_says(("P1", "Needs PostgreSQL.")))
    budget = PromptBudget(
        counter=lambda system, user: len(system + user),
        tokenizer_id="test-chars",
        context_tokens=750,
    )
    reply = await chat.selected_reply(_asked(stub, prose_budget=budget))
    assert len(stub.calls) == 1
    assert reply.reply.endswith(NOTE)


async def test_two_calls_keep_privacy_and_audit(monkeypatch, tmp_path) -> None:
    from unittest.mock import AsyncMock

    from packages.llm import audit, privacy
    from packages.llm.privacy import protect_provider

    monkeypatch.setattr(audit, "audit_path", lambda: tmp_path / "audit.jsonl")
    stub = ProseStub(_says(("P1", "Needs PostgreSQL.")))
    stub.name = "kaggle"
    monkeypatch.setattr(privacy, "load_identifiers", AsyncMock(return_value=privacy.Identifiers()))
    text = TEXT + "\nContact private-person@example.test."
    ready = replace(_asked(protect_provider(stub)), job_texts={"P1": text})
    await chat.selected_reply(ready)
    assert "private-person@example.test" not in stub.calls[1][1]
    entries = audit.read_trail()
    assert [e.prompt_name for e in entries] == ["assistant.selection", "assistant.prose"]


@pytest.mark.parametrize("route", ["/chat", "/chat/stream"])
async def test_both_routes_show_only_the_checked_answer(monkeypatch, route) -> None:
    from unittest.mock import AsyncMock

    from apps.api.routers import chat_stream
    from packages.core.schemas import ChatReply, ChatRequest

    prepared = AsyncMock(
        return_value=_asked(ProseStub(_says(("P1", "Needs PostgreSQL, and Kafka is a plus."))))
    )
    monkeypatch.setattr(chat, "prepare", prepared)
    monkeypatch.setattr(chat_stream, "_prepared", prepared)
    request = ChatRequest(message="What do these jobs need?", provider="kaggle")
    if route == "/chat":
        reply = await chat.chat(request, None)
    else:
        response = await chat_stream.chat_stream(request)
        frames = [json.loads(frame) async for frame in response.body_iterator]
        assert [frame["type"] for frame in frames] == ["done"]
        reply = ChatReply.model_validate(frames[0]["reply"])
    assert reply.reply.startswith("- Engineer at Example Labs [P1]: Needs PostgreSQL")
    assert chat.cited_labels(reply.reply) == {"P1"}
