"""Remote AI in the live interview: readiness, and no Kaggle during the interview.

Owner's decision (2026-12-15): no answer reaches Kaggle during an interview.
Follow-ups are worded by the local templates. With remote AI ticked and an
application chosen, the posting's questions at start are the one call
(`test_interview_live_posting.py`). Reviewing answers afterwards is the
owner's choice, answer by answer (`test_interview_live_review.py`).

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

from packages.interview.live import engine, posting
from packages.llm import kaggle
from packages.llm.provider import LLMError
from tests.interview_live_support import (
    BASE,
    POSTING_DESCRIPTION,
    POSTING_TITLE,
    Live,
    ScriptedProvider,
    finalize,
    next_turn,
    open_live,
    owner_material_with_posting,
    started,
)

SHORT = "I enjoy puzzles and quiet focus."
GOOD_REPLY = '{"question": "Which puzzle did you solve most recently?"}'
PICK = '[{"skill": 1, "template": 2}]'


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

    monkeypatch.setattr(kaggle, "KaggleProvider", NoKaggle)
    monkeypatch.setattr(engine, "kaggle_provider", no_provider)


# --------------------------------------------------------------------------
# Readiness reads local configuration only (finding 2)
# --------------------------------------------------------------------------


async def test_readiness_with_kaggle_configured_never_builds_a_provider(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    _refuse_kaggle(monkeypatch)
    monkeypatch.setattr(kaggle, "read_connection", lambda _path: object())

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

    monkeypatch.setattr(kaggle, "read_connection", unconfigured)

    body = (await live.client.get(f"{BASE}/readiness")).json()

    assert body["kaggle_state"] == "unconfigured" and body["remote_available"] is False


# --------------------------------------------------------------------------
# No Kaggle during the interview (owner, 2026-12-15)
# --------------------------------------------------------------------------

#: Answers that make the rules ask a follow-up, and answers about §2.2 topics:
#: none of them may reach a provider during the interview.
INTERVIEW_ANSWERS = (
    SHORT,
    "I would need visa sponsorship to take this role.",
    "Somewhere near 160k base, honestly.",
    "I worked at Cedar Labs from 2018 to 2021 and at Birch from 2021 to 2024.",
    "Write to me at jordan.sample@example.com about it.",
)


async def _whole_interview(live: Live, session_id: str) -> list[dict[str, Any]]:
    """Every interviewer turn, answering each with the next of INTERVIEW_ANSWERS."""
    asked = []
    for answer in INTERVIEW_ANSWERS:
        turn = await next_turn(live, session_id)
        asked.append(turn)
        assert (await finalize(live, session_id, turn["seq"], answer)).status_code == 200
    await live.client.post(f"{BASE}/sessions/{session_id}/finish")
    return asked


@pytest.mark.parametrize("remote_ai", [False, True])
async def test_no_provider_is_built_during_an_interview(
    live: Live, monkeypatch: pytest.MonkeyPatch, remote_ai: bool
) -> None:
    """Follow-ups are worded by the local templates, with remote AI or without."""
    recorder = Recorder(ScriptedProvider(GOOD_REPLY))
    monkeypatch.setattr(engine, "kaggle_provider", recorder)

    session_id = await started(live, remote_ai=remote_ai)
    asked = await _whole_interview(live, session_id)

    assert recorder.built == 0
    assert any(turn["kind"] == "followup" for turn in asked)
    assert all(turn["source"] != "model" for turn in asked)


async def test_with_remote_ai_the_posting_call_at_start_is_the_only_one(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await owner_material_with_posting(live)
    provider = ScriptedProvider(PICK)
    recorder = Recorder(provider)
    monkeypatch.setattr(engine, "kaggle_provider", recorder)

    session_id = await started(
        live, remote_ai=True, application_id=str(ids["application"]), resume_id=str(ids["resume"])
    )
    await _whole_interview(live, session_id)

    assert recorder.built == 1 and len(provider.prompts) == 1
    sent = provider.prompts[0][1]
    assert json.loads(sent) == {
        "title": POSTING_TITLE,
        "description": POSTING_DESCRIPTION,
        "skills": [{"number": 1, "name": "Kafka"}],
        "templates": [
            {"number": number, "text": template}
            for number, template in enumerate(posting.TEMPLATES, 1)
        ],
    }
    for answer in INTERVIEW_ANSWERS:
        assert answer not in sent


def test_the_disclosure_lists_only_the_posting_and_never_the_answers() -> None:
    assert engine.REMOTE_DISCLOSURE.sends == (
        "the job posting's title and description, when the interview is started from an "
        "application",
    )
    assert "your answers" in engine.REMOTE_DISCLOSURE.never_sends


# --------------------------------------------------------------------------
# What the remote call goes through, and what it leaves in the logs
# --------------------------------------------------------------------------


def test_kaggle_is_built_for_this_feature_s_audit_trail(monkeypatch: pytest.MonkeyPatch) -> None:
    """The audit trail lists these calls as the live interview's, not as unnamed ones."""
    built: list[dict[str, Any]] = []

    class FakeKaggle:
        def __init__(self, **kwargs: Any) -> None:
            built.append(kwargs)

    monkeypatch.setattr(kaggle, "KaggleProvider", FakeKaggle)

    engine.kaggle_provider()

    assert built == [{"audit_task": "interview_live"}]


#: One case per path of the posting call: (Kaggle's reply, the event it logs).
_LOGGED = {
    "kept": (PICK, "interview_live_posting_questions"),
    "refused": (
        json.dumps({"questions": ["Are you authorized to work here, Kafka expert?"]}),
        "interview_live_posting_refused",
    ),
    "failed": (LLMError("the notebook echoed: Kafka ingestion"), "interview_live_posting_fallback"),
}


@pytest.mark.parametrize("case", sorted(_LOGGED))
async def test_every_posting_path_logs_counts_and_never_text(
    live: Live, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    reply, event = _LOGGED[case]
    ids = await owner_material_with_posting(live)
    monkeypatch.setattr(engine, "kaggle_provider", lambda: ScriptedProvider(reply))

    with structlog.testing.capture_logs() as logged:
        session_id = await started(live, remote_ai=True, application_id=str(ids["application"]))
        await _whole_interview(live, session_id)

    assert event in [entry["event"] for entry in logged]
    written = json.dumps(logged, default=str).lower()
    for fragment in ("kafka", "authorized", "echoed", "sponsorship", "puzzle", "cedar"):
        assert fragment not in written, f"{case}: {fragment!r} reached the logs"
