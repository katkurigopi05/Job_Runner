"""Questions from the job posting: the owner's Kaggle notebook asked once, at start.

Brief 50, use 2. No test reaches a model: Kaggle is a scripted provider that
records each prompt. The unit tests replace the privacy guard with a recorder,
because the real guard reads the owner's contacts from the database; the API
tests run the real guard on the test database.

What has to hold:
- only the posting's title and description are sent, never résumé, plan,
  project or profile text;
- no call without remote AI, without an application, or for salary practice;
- a question about pay, sponsorship or work authorization is refused, even when
  the posting names them;
- a failure falls back to the bank, and the session then stays local.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient

from packages.core.models import Application, Posting
from packages.interview.live import engine, posting
from packages.interview.live.questions import BANK, Question, plan_questions
from packages.llm.provider import LLMError
from tests.interview_live_support import (
    BASE,
    SECRET_RESUME_LINE,
    Live,
    ScriptedProvider,
    create,
    finalize,
    next_turn,
    open_live,
    owner_material,
    strong,
)

TITLE = "Senior Platform Engineer"
DESCRIPTION = (
    "You will own our Kafka ingestion pipeline and its on-call rotation. Visa sponsorship "
    "is available. The salary range is $150,000 to $180,000. Work authorization required."
)
GOOD = [
    "How would you design a Kafka ingestion pipeline that survives a broker outage?",
    "What would you check first when consumer lag keeps growing?",
    "How do you keep an on-call rotation sustainable for a small team?",
    "Which metrics would you alert on for a streaming pipeline?",
]
PROTECTED = [
    "What salary range are you expecting for this role?",
    "Will you need visa sponsorship to take this job?",
    "Are you authorized to work in the United States?",
]


def _reply(questions: list[str]) -> str:
    return json.dumps({"questions": questions})


class Built:
    """Stands in for `engine.kaggle_provider`, counting how often a provider is built."""

    def __init__(self, provider: ScriptedProvider) -> None:
        self.provider = provider
        self.count = 0

    def __call__(self) -> ScriptedProvider:
        self.count += 1
        return self.provider


def _posting_prompts(provider: ScriptedProvider) -> list[tuple[str, str]]:
    return [(s, u) for s, u in provider.prompts if s.startswith(engine._POSTING_SYSTEM)]


# --------------------------------------------------------------------------
# The call itself (no database)
# --------------------------------------------------------------------------


@pytest.fixture
def guarded(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Records what goes through the privacy guard, in place of the database-backed one."""
    wrapped: list[Any] = []

    def guard(provider: Any) -> Any:
        wrapped.append(provider)
        return provider

    monkeypatch.setattr(engine, "protect_provider", guard)
    return wrapped


async def test_only_the_title_and_description_are_sent_through_the_privacy_guard(
    monkeypatch: pytest.MonkeyPatch, guarded: list[Any]
) -> None:
    provider = ScriptedProvider(_reply(GOOD[:1]))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    await engine.posting_questions(TITLE, DESCRIPTION)

    assert guarded == [provider]
    [(system, user)] = provider.prompts
    assert system.startswith(engine._POSTING_SYSTEM)
    assert json.loads(user) == {"title": TITLE, "description": DESCRIPTION}


async def test_the_title_and_description_sent_are_bounded(
    monkeypatch: pytest.MonkeyPatch, guarded: list[Any]
) -> None:
    provider = ScriptedProvider(_reply(GOOD[:1]))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    await engine.posting_questions("T" * 1000, "D" * 20000)

    sent = json.loads(provider.prompts[0][1])
    assert len(sent["title"]) == engine.MAX_POSTING_TITLE_CHARS
    assert len(sent["description"]) == engine.MAX_POSTING_DESCRIPTION_CHARS


async def test_up_to_three_validated_questions_are_kept_without_repeats(
    monkeypatch: pytest.MonkeyPatch, guarded: list[Any]
) -> None:
    reply = [GOOD[0], GOOD[0], "Great answer, what next?", *GOOD[1:]]
    monkeypatch.setattr(engine, "kaggle_provider", lambda: ScriptedProvider(_reply(reply)))

    kept = await engine.posting_questions(TITLE, DESCRIPTION)

    assert kept == tuple(GOOD[:3])


@pytest.mark.parametrize("question", PROTECTED)
async def test_a_question_about_pay_sponsorship_or_authorization_is_refused(
    monkeypatch: pytest.MonkeyPatch, guarded: list[Any], question: str
) -> None:
    """Refused even though the posting itself names salary, sponsorship and authorization."""
    reply = _reply([question, GOOD[0]])
    monkeypatch.setattr(engine, "kaggle_provider", lambda: ScriptedProvider(reply))

    assert await engine.posting_questions(TITLE, DESCRIPTION) == (GOOD[0],)


async def test_a_reply_with_only_protected_questions_is_unusable(
    monkeypatch: pytest.MonkeyPatch, guarded: list[Any]
) -> None:
    monkeypatch.setattr(engine, "kaggle_provider", lambda: ScriptedProvider(_reply(PROTECTED)))

    with pytest.raises(engine.UnusableReply):
        await engine.posting_questions(TITLE, DESCRIPTION)


async def test_a_malformed_reply_is_unusable(
    monkeypatch: pytest.MonkeyPatch, guarded: list[Any]
) -> None:
    monkeypatch.setattr(engine, "kaggle_provider", lambda: ScriptedProvider("not json"))

    with pytest.raises(engine.UnusableReply):
        await engine.posting_questions(TITLE, DESCRIPTION)


async def test_an_unreachable_notebook_raises_a_remote_failure(
    monkeypatch: pytest.MonkeyPatch, guarded: list[Any]
) -> None:
    monkeypatch.setattr(engine, "kaggle_provider", lambda: ScriptedProvider(LLMError("down")))

    with pytest.raises(engine.REMOTE_FAILURES):
        await engine.posting_questions(TITLE, DESCRIPTION)


def test_posting_questions_join_the_rest_first_and_without_repeats() -> None:
    plan = plan_questions({"plan": {"questions": [GOOD[1]]}})
    bank_text = BANK["behavioral"][0].text
    memory = {"posting_questions": [GOOD[0], GOOD[1], bank_text]}

    joined = posting.merged(memory, "behavioral", plan)

    assert [q.text for q in joined] == [GOOD[0], GOOD[1]]
    assert [q.source for q in joined] == ["posting", "plan"]


def test_in_a_project_deep_dive_the_owner_s_projects_lead() -> None:
    project = Question(
        key="project:1:a",
        text="Walk me through ledger-lens?",
        topic="project",
        difficulty="medium",
        style="story",
        source="project",
    )
    joined = posting.merged({"posting_questions": [GOOD[0]]}, "project_deep_dive", [project])

    assert [q.source for q in joined] == ["project", "posting"]


def test_a_posting_question_is_never_sent_with_a_followup() -> None:
    """Neither disclosure lists it among what a follow-up or a review sends."""
    [question] = posting.questions_of({"posting_questions": [GOOD[0]]})

    assert not engine.shareable_question(question.key)


def test_the_disclosure_lists_the_posting() -> None:
    assert any("posting's title and description" in line for line in engine.REMOTE_DISCLOSURE.sends)


# --------------------------------------------------------------------------
# Through the API (the test database, the real privacy guard)
# --------------------------------------------------------------------------


@pytest_asyncio.fixture
async def live(client: AsyncClient, committing_sessionmaker: Any):
    async with open_live(client, committing_sessionmaker) as opened:
        yield opened


async def _with_posting(live: Live, description: str | None = DESCRIPTION) -> dict[str, uuid.UUID]:
    """The owner's material, its application now pointing at a posting."""
    ids = await owner_material(live)
    async with live.maker() as session:
        row = Posting(url="https://example.com/job", title=TITLE, description_raw=description)
        session.add(row)
        await session.flush()
        application = await session.get(Application, ids["application"])
        assert application is not None
        application.posting_id = row.id
        await session.commit()
    return ids


async def _start(live: Live, ids: dict[str, uuid.UUID], **config: Any) -> str:
    body = {"application_id": str(ids["application"]), "resume_id": str(ids["resume"]), **config}
    session_id = (await create(live, **body))["id"]
    response = await live.client.post(f"{BASE}/sessions/{session_id}/start")
    assert response.status_code == 200, response.text
    return session_id


async def test_a_session_from_an_application_asks_once_and_sends_only_the_posting(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await _with_posting(live)
    provider = ScriptedProvider(_reply(GOOD[:3]))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    session_id = await _start(live, ids, remote_ai=True)
    first = await next_turn(live, session_id)
    await finalize(live, session_id, first["seq"], strong(first["text"]))
    second = await next_turn(live, session_id)

    [(system, user)] = _posting_prompts(provider)
    assert json.loads(user) == {"title": TITLE, "description": DESCRIPTION}
    for private in (
        SECRET_RESUME_LINE,
        "Why did you choose Postgres for the queue?",
        "ledger-lens",
        "hidden-repo",
        "Quillfeather",
        "Test Owner",
        "@example.com",
    ):
        assert private not in system + user
    assert second["source"] == "posting"
    assert second["text"].endswith(GOOD[0])


async def test_without_remote_ai_no_provider_is_built(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await _with_posting(live)
    built = Built(ScriptedProvider(_reply(GOOD)))
    monkeypatch.setattr(engine, "kaggle_provider", built)

    await _start(live, ids, remote_ai=False)

    assert built.count == 0


async def test_without_an_application_no_provider_is_built(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = Built(ScriptedProvider(_reply(GOOD)))
    monkeypatch.setattr(engine, "kaggle_provider", built)

    session_id = (await create(live, remote_ai=True))["id"]
    await live.client.post(f"{BASE}/sessions/{session_id}/start")

    assert built.count == 0


async def test_salary_practice_never_asks_the_notebook(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await _with_posting(live)
    built = Built(ScriptedProvider(_reply(GOOD)))
    monkeypatch.setattr(engine, "kaggle_provider", built)

    await _start(live, ids, remote_ai=True, interview_type="salary_negotiation")

    assert built.count == 0


async def test_a_posting_without_a_description_is_not_sent(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await _with_posting(live, description="   ")
    built = Built(ScriptedProvider(_reply(GOOD)))
    monkeypatch.setattr(engine, "kaggle_provider", built)

    await _start(live, ids, remote_ai=True)

    assert built.count == 0


async def test_an_unreachable_notebook_falls_back_to_the_bank_and_stays_local(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await _with_posting(live)
    built = Built(ScriptedProvider(LLMError("notebook stopped")))
    monkeypatch.setattr(engine, "kaggle_provider", built)

    session_id = await _start(live, ids, remote_ai=True)
    first = await next_turn(live, session_id)
    await finalize(live, session_id, first["seq"], "Short.")
    after = await next_turn(live, session_id)

    assert first["source"] != "posting" and after["source"] != "posting"
    assert after["source"] != "model"
    assert built.count == 1  # the short answer's follow-up stayed local


async def test_a_reply_with_only_protected_questions_falls_back_to_the_bank(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await _with_posting(live)
    provider = ScriptedProvider(_reply(PROTECTED))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    session_id = await _start(live, ids, remote_ai=True)
    first = await next_turn(live, session_id)
    await finalize(live, session_id, first["seq"], strong(first["text"]))
    second = await next_turn(live, session_id)

    assert len(_posting_prompts(provider)) == 1
    assert second["source"] != "posting"
    assert not any(q in second["text"] for q in PROTECTED)


async def test_the_posting_is_asked_about_once_per_session(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await _with_posting(live)
    built = Built(ScriptedProvider(_reply(GOOD[:2])))
    monkeypatch.setattr(engine, "kaggle_provider", built)

    session_id = await _start(live, ids, remote_ai=True)
    async with live.maker() as session:
        await posting.prepare(session, uuid.UUID(session_id))

    assert built.count == 1


async def test_a_report_with_a_posting_question_says_remote_ai_was_used(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await _with_posting(live)
    monkeypatch.setattr(engine, "kaggle_provider", lambda: ScriptedProvider(_reply(GOOD[:3])))

    session_id = await _start(live, ids, remote_ai=True)
    first = await next_turn(live, session_id)
    await finalize(live, session_id, first["seq"], strong(first["text"]))
    second = await next_turn(live, session_id)
    await finalize(live, session_id, second["seq"], strong(second["text"]))
    await live.client.post(f"{BASE}/sessions/{session_id}/finish")
    report = (await live.client.get(f"{BASE}/sessions/{session_id}/report")).json()

    assert second["source"] == "posting"
    assert report["used_remote_ai"] is True
