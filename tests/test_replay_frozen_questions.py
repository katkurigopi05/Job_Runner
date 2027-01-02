"""Replaying frozen questions: Kaggle only, four at once, resumable, repeatable scoring."""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from apps.api.routers import chat
from packages.core.schemas import ChatRequest
from packages.llm.kaggle import QWEN4_MODEL
from packages.llm.provider import LLMError
from scripts import replay_frozen_questions as replay
from scripts.run_assistant_benchmark import Question, Rule

QUESTION = "Which jobs ground answers on company documents?"


def _job(**changes):
    return {
        "id": str(uuid.uuid4()),
        "title": "Engineer",
        "company": "Example Labs",
        "location": "San Francisco, CA",
        "text": "Ground answers on company documents.",
        **changes,
    }


def _row(number: int, *, question: str = QUESTION, shown=None, kind: str = "easy"):
    shown = [_job(), _job(title="Analyst", text="")] if shown is None else shown
    return {
        "number": number,
        "type": kind,
        "question": question,
        "error": None,
        "shown": shown,
        "right_ids": [shown[0]["id"]] if shown else [],
    }


def _file(tmp_path, rows):
    path = tmp_path / "questions.json"
    path.write_text(json.dumps({"frozen_on": "2026-12-23", "questions": rows}))
    return path


def _rules(*numbers):
    return {n: Question(n, "easy", QUESTION, Rule(title="engineer")) for n in numbers}


class StubProvider:
    def __init__(self, *, name="kaggle", model=QWEN4_MODEL, state="ready", raw='{"ids":["P1"]}'):
        self.name, self.model, self.state, self.raw = name, model, state, raw
        self.calls: list[tuple[str, str, dict]] = []
        self.active = self.most = 0
        self.failure: Exception | None = None

    async def health(self):
        return SimpleNamespace(state=self.state, model=self.model)

    async def complete(self, system, user, **options):
        self.calls.append((system, user, options))
        self.active += 1
        self.most = max(self.most, self.active)
        await asyncio.sleep(0.005)
        self.active -= 1
        if self.failure is not None:
            raise self.failure
        return self.raw


@pytest.fixture
def stub(monkeypatch):
    provider = StubProvider()
    monkeypatch.setattr(chat, "provider_for", lambda name: (provider, provider.model))
    return provider


def _answers(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.mark.parametrize(
    "changes",
    [{"name": "gemini"}, {"model": "another-model"}, {"state": "disconnected"}],
)
async def test_anything_but_a_ready_kaggle_qwen4_is_refused(tmp_path, monkeypatch, changes):
    provider = StubProvider(**changes)
    monkeypatch.setattr(chat, "provider_for", lambda name: (provider, provider.model))
    out = tmp_path / "run.jsonl"
    with pytest.raises(replay.ReplayError):
        await replay.ask(_file(tmp_path, [_row(2)]), out)
    assert provider.calls == []
    assert not out.exists()


async def test_never_more_than_four_calls_at_once(tmp_path, stub):
    out = tmp_path / "run.jsonl"
    assert await replay.ask(_file(tmp_path, [_row(n) for n in range(1, 13)]), out) == 0
    assert len(stub.calls) == 12
    assert stub.most == 4


async def test_a_resumed_run_asks_only_what_is_left(tmp_path, stub):
    questions = _file(tmp_path, [_row(n) for n in range(1, 7)])
    out = tmp_path / "run.jsonl"
    await replay.ask(questions, out, limit=2)
    assert len(stub.calls) == 2
    await replay.ask(questions, out)
    assert len(stub.calls) == 6
    assert sorted(a["number"] for a in _answers(out)) == [1, 2, 3, 4, 5, 6]


async def test_a_run_is_not_resumed_over_changed_questions(tmp_path, stub):
    out = tmp_path / "run.jsonl"
    await replay.ask(_file(tmp_path, [_row(2)]), out)
    with pytest.raises(replay.ReplayError):
        await replay.ask(_file(tmp_path, [_row(2), _row(4)]), out)
    assert len(stub.calls) == 1


async def test_a_question_with_a_missing_job_is_skipped_and_counted(tmp_path, stub, capsys):
    gone = {"id": str(uuid.uuid4()), "missing": True}
    rows = [_row(2, shown=[_job(), gone]), _row(4, shown=[]), _row(6)]
    out = tmp_path / "run.jsonl"
    await replay.ask(_file(tmp_path, rows), out)
    assert [a["number"] for a in _answers(out)] == [6]
    assert "1 with a missing job, 1 shown no jobs" in capsys.readouterr().out


@pytest.mark.parametrize(("half", "asked"), [("even", {2, 4}), ("odd", {1, 3})])
async def test_half_chooses_by_question_number(tmp_path, stub, half, asked):
    out = tmp_path / "run.jsonl"
    await replay.ask(_file(tmp_path, [_row(n) for n in range(1, 5)]), out, half=half)
    assert {a["number"] for a in _answers(out)} == asked


async def test_the_saved_answer_carries_what_was_sent(tmp_path, stub):
    out = tmp_path / "run.jsonl"
    await replay.ask(_file(tmp_path, [_row(2)]), out)
    system, prompt, _ = stub.calls[0]
    [answer] = _answers(out)
    assert answer["raw"] == '{"ids":["P1"]}'
    assert answer["model"] == QWEN4_MODEL
    assert answer["prompt_sha256"] == replay.prompt_digest(system, prompt)
    assert answer["seconds"] >= 0


async def test_failures_stop_the_run_unsaved_and_hide_their_message(tmp_path, stub, capsys):
    stub.failure = LLMError("wss://secret.example")
    out = tmp_path / "run.jsonl"
    code = await replay.ask(_file(tmp_path, [_row(n) for n in range(1, 41)]), out)
    assert code != 0
    assert len(stub.calls) < 12
    assert out.read_text() == ""
    printed = capsys.readouterr()
    assert "LLMError" in printed.out
    assert "secret" not in printed.out + printed.err


async def test_the_model_is_asked_exactly_as_the_live_answer_asks(tmp_path, stub):
    questions = _file(tmp_path, [_row(2)])
    await replay.ask(questions, tmp_path / "run.jsonl")
    [row] = replay.load_questions(questions)
    ready, _ = await replay.ready_to_ask(row)
    await chat.selected_reply(ready)
    # A live answer then asks for a sentence on each job, which a replay does not score.
    replayed, live, *_ = stub.calls
    assert replayed == live


async def test_the_prompt_is_the_live_one_for_the_same_postings(
    tmp_path, worker_session, monkeypatch
):
    [row] = replay.load_questions(_file(tmp_path, [_row(2)]))
    ready, _ = await replay.ready_to_ask(row)
    monkeypatch.setattr(chat, "retrieve", AsyncMock(return_value=ready.found))
    live = await chat.prepare(ChatRequest(message=QUESTION, provider="kaggle"), worker_session)
    assert isinstance(live, chat.Ready)
    assert live.prompt == ready.prompt
    assert live.selection_evidence == ready.selection_evidence
    assert live.selection_summary == ready.selection_summary


async def test_a_named_skill_is_explained_as_the_live_prompt_does(
    tmp_path, worker_session, monkeypatch
):
    from packages.core import db
    from tests.test_chat_title_words import _company, _posting

    text = "Requirements: 3+ years of Kafka."
    company = await _company(worker_session)
    posting = await _posting(worker_session, company, "Engineer", text)
    await worker_session.commit()
    question = "Which jobs use Kafka?"
    shown = [_job(id=str(posting.id), text=text), _job(text="Uses Kafka.")]
    [row] = replay.load_questions(_file(tmp_path, [_row(2, question=question, shown=shown)]))

    class Session:
        async def __aenter__(self):
            return worker_session

        async def __aexit__(self, *_):
            return None

    monkeypatch.setattr(db, "get_sessionmaker", lambda: Session)
    ready, unread = await replay.ready_to_ask(row)
    monkeypatch.setattr(chat, "retrieve", AsyncMock(return_value=ready.found))
    live = await chat.prepare(ChatRequest(message=question, provider="kaggle"), worker_session)
    assert isinstance(live, chat.Ready)
    assert live.prompt == ready.prompt
    assert ready.prompt.count("requirements have not been read yet") == 1
    assert unread == 1


async def test_the_same_file_scores_the_same_twice_without_model_or_database(
    tmp_path, stub, monkeypatch
):
    from packages.core import db

    questions = _file(tmp_path, [_row(n) for n in range(1, 5)])
    out = tmp_path / "run.jsonl"
    await replay.ask(questions, out)
    monkeypatch.setattr(db, "get_sessionmaker", lambda: pytest.fail("opened a database"))
    monkeypatch.setattr(chat, "provider_for", lambda name: pytest.fail("built a provider"))
    first = replay.score_file(out, questions, _rules(1, 2, 3, 4))
    assert replay.score_file(out, questions, _rules(1, 2, 3, 4)) == first
    assert "| easy | 2 | 2 | 2 | 2 |" in first


async def test_odd_questions_are_totalled_and_never_listed(tmp_path, stub):
    stub.raw = '{"ids":["P2"]}'
    questions = _file(tmp_path, [_row(n) for n in (7771, 7773, 8882)])
    out = tmp_path / "run.jsonl"
    await replay.ask(questions, out)
    report = replay.score_file(out, questions, _rules(7771, 7773, 8882))
    assert "| easy | 1 | 0 | 2 | 0 |" in report
    assert "shown, not cited (1): 8882" in report
    assert "777" not in report


async def test_answers_to_other_questions_are_not_scored(tmp_path, stub):
    out = tmp_path / "run.jsonl"
    await replay.ask(_file(tmp_path, [_row(3)]), out)
    with pytest.raises(replay.ReplayError):
        replay.score_file(out, _file(tmp_path, [_row(3)]), _rules(3))
