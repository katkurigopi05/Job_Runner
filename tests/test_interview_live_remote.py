"""Remote AI in the live interview: readiness, consent, and what §2.2 keeps local.

No test reaches a model. Kaggle is a scripted provider that records each
prompt, or one that fails if it is even built. Readiness reads the local
configuration only: a provider built there fails the test.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
import pytest_asyncio
import structlog
from httpx import AsyncClient

from packages.interview.live import engine
from packages.llm.provider import LLMError
from tests.interview_live_support import (
    BASE,
    SECRET_RESUME_LINE,
    Live,
    ScriptedProvider,
    finalize,
    next_turn,
    open_live,
    owner_material,
    started,
)

SHORT = "I enjoy puzzles and quiet focus."
GOOD_REPLY = '{"question": "Which puzzle did you solve most recently?"}'


@pytest_asyncio.fixture
async def live(client: AsyncClient, committing_sessionmaker: Any):
    async with open_live(client, committing_sessionmaker) as opened:
        yield opened


class Recorder:
    """Stands in for `engine.kaggle_provider`, counting how often a provider is built."""

    def __init__(self, provider: Any) -> None:
        self.provider = provider
        self.built = 0

    def __call__(self) -> Any:
        self.built += 1
        return self.provider


def _refuse_kaggle(monkeypatch: pytest.MonkeyPatch) -> None:
    class NoKaggle:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            raise AssertionError("readiness built a Kaggle provider")

    def no_provider() -> Any:
        raise AssertionError("readiness built a Kaggle provider")

    monkeypatch.setattr(engine, "KaggleProvider", NoKaggle)
    monkeypatch.setattr(engine, "kaggle_provider", no_provider)


async def _answer_then_next(
    live: Live, answer: str = SHORT, **config: Any
) -> tuple[str, dict[str, Any]]:
    session_id = await started(live, **config)
    first = await next_turn(live, session_id)
    await finalize(live, session_id, first["seq"], answer)
    return session_id, await next_turn(live, session_id)


async def _notes_of(live: Live, session_id: str, question_index: int) -> list[dict[str, Any]]:
    await live.client.post(f"{BASE}/sessions/{session_id}/finish")
    report = (await live.client.get(f"{BASE}/sessions/{session_id}/report")).json()
    return report["questions"][question_index]["notes"]


# --------------------------------------------------------------------------
# Readiness reads local configuration only (finding 2)
# --------------------------------------------------------------------------


async def test_readiness_with_kaggle_configured_never_builds_a_provider(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    _refuse_kaggle(monkeypatch)
    monkeypatch.setattr(engine, "read_connection", lambda _path: object())

    first = await live.client.get(f"{BASE}/readiness")
    second = await live.client.get(f"{BASE}/readiness")

    assert first.status_code == 200 and second.json() == first.json()
    body = first.json()
    assert body["kaggle_state"] == "unchecked" and body["remote_available"] is True
    assert body["whisper_model"] == "base.en" and body["whisper_loaded"] is False
    assert any("résumé" in line for line in body["disclosure"]["never_sends"])


async def test_readiness_without_kaggle_configured_says_so(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    _refuse_kaggle(monkeypatch)

    def unconfigured(_path: Any) -> Any:
        raise LLMError("no connection file")

    monkeypatch.setattr(engine, "read_connection", unconfigured)

    body = (await live.client.get(f"{BASE}/readiness")).json()

    assert body["kaggle_state"] == "unconfigured" and body["remote_available"] is False


# --------------------------------------------------------------------------
# Consent, and failures that keep the interview local
# --------------------------------------------------------------------------


async def test_without_consent_no_remote_provider_is_reached(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = Recorder(ScriptedProvider(GOOD_REPLY))
    monkeypatch.setattr(engine, "kaggle_provider", recorder)

    _, followup = await _answer_then_next(live, remote_ai=False)

    assert followup["kind"] == "followup" and followup["source"] == "bank"
    assert recorder.built == 0


async def test_with_consent_the_scripted_followup_is_used_and_only_text_is_sent(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await owner_material(live)
    provider = ScriptedProvider(GOOD_REPLY)
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    session_id, followup = await _answer_then_next(
        live, remote_ai=True, resume_id=str(ids["resume"])
    )
    await live.client.post(f"{BASE}/sessions/{session_id}/finish")
    report = (await live.client.get(f"{BASE}/sessions/{session_id}/report")).json()

    assert followup["source"] == "model"
    assert followup["text"].endswith("Which puzzle did you solve most recently?")
    assert len(provider.prompts) == 1
    system, user = provider.prompts[0]
    sent = json.loads(user)
    assert set(sent) == {"interviewer_style", "focus", "question", "answer"}
    assert sent["answer"] == SHORT
    assert SECRET_RESUME_LINE not in system + user
    assert report["used_remote_ai"] is True


async def test_a_pause_during_a_remote_followup_keeps_it_as_the_pending_turn(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    session_id = await started(live, remote_ai=True)
    first = await next_turn(live, session_id)
    await finalize(live, session_id, first["seq"], SHORT)

    class PausingProvider(ScriptedProvider):
        async def complete(self, system: str, user: str, **kwargs: Any) -> str:
            paused = await live.client.post(f"{BASE}/sessions/{session_id}/pause")
            assert paused.json()["state"] == "paused"
            return await super().complete(system, user, **kwargs)

    provider = PausingProvider(GOOD_REPLY)
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    followup = await next_turn(live, session_id)
    await live.client.post(f"{BASE}/sessions/{session_id}/resume")
    again = await next_turn(live, session_id)

    assert followup["source"] == "model"
    assert again == followup
    assert len(provider.prompts) == 1


async def test_a_remote_failure_falls_back_and_the_session_stays_local(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = Recorder(ScriptedProvider(LLMError("down")))
    monkeypatch.setattr(engine, "kaggle_provider", recorder)

    session_id, followup = await _answer_then_next(live, remote_ai=True)
    await finalize(live, session_id, followup["seq"], "Still short.")
    question = await next_turn(live, session_id)
    await finalize(live, session_id, question["seq"], "Short again, sorry.")
    second_followup = await next_turn(live, session_id)
    notes = await _notes_of(live, session_id, 1)

    assert followup["source"] == "bank" and second_followup["source"] == "bank"
    assert second_followup["kind"] == "followup"
    assert recorder.built == 1
    local = [n for n in notes if n["category"] == "remote_followup"]
    assert len(local) == 1 and "LLMError" in local[0]["detail"]


# --------------------------------------------------------------------------
# §2.2: protected topics never reach the provider (finding 1)
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        "I would need visa sponsorship to take this role.",
        "My salary at my last job was fine, I think.",
        "I would want about $145,000 for this.",
        "Somewhere near 160k base, honestly.",
        # The re-review's three, which named no topic word.
        "I have a green card.",
        "I am a U.S. citizen.",
        "I worked at Cedar Labs from 2018 to 2021.",
    ],
)
async def test_a_protected_answer_is_followed_up_locally_and_sent_nowhere(
    live: Live, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    provider = ScriptedProvider(GOOD_REPLY)
    recorder = Recorder(provider)
    monkeypatch.setattr(engine, "kaggle_provider", recorder)

    session_id, followup = await _answer_then_next(live, answer, remote_ai=True)
    notes = await _notes_of(live, session_id, 1)

    assert followup["kind"] == "followup" and followup["source"] == "bank"
    assert recorder.built == 0 and provider.prompts == []
    assert [n["category"] for n in notes] == ["remote_followup"]
    assert "stayed on this machine" in notes[0]["detail"]
    assert answer not in json.dumps(notes)


async def test_an_ordinary_story_about_a_last_company_still_gets_a_remote_followup(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Blocking every mention of a past employer would turn off remote follow-ups."""
    provider = ScriptedProvider(GOOD_REPLY)
    recorder = Recorder(provider)
    monkeypatch.setattr(engine, "kaggle_provider", recorder)

    _, followup = await _answer_then_next(
        live, "At my last company we argued about the release plan.", remote_ai=True
    )

    assert followup["source"] == "model"
    assert recorder.built == 1 and len(provider.prompts) == 1


async def test_salary_practice_is_followed_up_locally(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = Recorder(ScriptedProvider(GOOD_REPLY))
    monkeypatch.setattr(engine, "kaggle_provider", recorder)

    _, followup = await _answer_then_next(
        live, "I'd think it over.", interview_type="salary_negotiation", remote_ai=True
    )

    assert followup["kind"] == "followup" and followup["source"] == "bank"
    assert recorder.built == 0


@pytest.mark.parametrize(
    "reply",
    [
        "You are authorized to work here, so which team would you pick?",
        "Would you need visa sponsorship for this role?",
        "Great answer. What did you learn from it?",
        "What did you build? And who used it?",
        "Tell me more about the puzzles you enjoy.",
        "Which puzzle " + "and which tool " * 14 + "did you use?",
        # The re-review's three: a claim, feedback, a protected question.
        "You led the migration, what changed afterward?",
        "Nice work, what would you do next?",
        "Which state issued your green card?",
    ],
)
async def test_a_reply_that_is_not_one_plain_question_is_never_spoken(
    live: Live, monkeypatch: pytest.MonkeyPatch, reply: str
) -> None:
    provider = ScriptedProvider(json.dumps({"question": reply}))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    session_id, followup = await _answer_then_next(live, remote_ai=True)
    notes = await _notes_of(live, session_id, 1)

    assert len(provider.prompts) == 1
    assert followup["source"] == "bank" and reply not in followup["text"]
    assert [n["category"] for n in notes] == ["remote_followup"]
    assert reply not in json.dumps(notes)


async def test_a_project_question_is_not_copied_into_the_prompt(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await owner_material(live)
    provider = ScriptedProvider(GOOD_REPLY)
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    _, followup = await _answer_then_next(
        live,
        "It reads ledgers and flags odd rows.",
        interview_type="project_deep_dive",
        resume_id=str(ids["resume"]),
        remote_ai=True,
    )

    assert followup["source"] == "model"
    sent = json.loads(provider.prompts[0][1])
    assert "question" not in sent
    assert sent["answer"] == "It reads ledgers and flags odd rows."
    assert "ledger-lens" not in provider.prompts[0][0] + provider.prompts[0][1]


# --------------------------------------------------------------------------
# What the remote call goes through, and what it leaves in the logs
# --------------------------------------------------------------------------


def test_kaggle_is_built_for_this_feature_s_audit_trail(monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit trail lists these calls as the live interview's, not as unnamed ones."""
    built: list[dict[str, Any]] = []

    class FakeKaggle:
        def __init__(self, **kwargs: Any) -> None:
            built.append(kwargs)

    monkeypatch.setattr(engine, "KaggleProvider", FakeKaggle)

    engine.kaggle_provider()

    assert built == [{"audit_task": "interview_live"}]


async def test_the_remote_followup_goes_through_the_privacy_guard(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`protect_provider` masks an address in the answer before Kaggle sees it."""
    provider = ScriptedProvider(GOOD_REPLY)
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    _, followup = await _answer_then_next(
        live, "Write to me at jordan.sample@example.com about it.", remote_ai=True
    )

    assert followup["source"] == "model"
    sent = provider.prompts[0][1]
    assert "Write to me at" in sent
    assert "jordan.sample@example.com" not in sent


#: One case per remote path: (the answer, Kaggle's reply, the event it logs).
_LOGGED = {
    "spoken": (SHORT, GOOD_REPLY, "interview_live_remote_followup"),
    "refused": (
        SHORT,
        '{"question": "You are authorized to work here, so when can you start?"}',
        "interview_live_remote_refused",
    ),
    "failed": (
        SHORT,
        LLMError("the notebook echoed: I enjoy puzzles"),
        "interview_live_remote_fallback",
    ),
    "withheld": (
        "My visa needs sponsorship before I can start.",
        GOOD_REPLY,
        "interview_live_remote_withheld",
    ),
}


@pytest.mark.parametrize("case", sorted(_LOGGED))
async def test_every_remote_path_logs_lengths_and_never_text(
    live: Live, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    answer, reply, event = _LOGGED[case]
    monkeypatch.setattr(engine, "kaggle_provider", lambda: ScriptedProvider(reply))

    with structlog.testing.capture_logs() as logged:
        await _answer_then_next(live, answer, remote_ai=True)

    assert event in [entry["event"] for entry in logged]
    written = json.dumps(logged, default=str).lower()
    for fragment in ("puzzle", "sponsorship", "authorized", "echoed", answer.lower()):
        assert fragment not in written, f"{case}: {fragment!r} reached the logs"
