"""The finished-session Kaggle review uses recorded replies and local consent only."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
import structlog
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from apps.api.deps import db_session
from apps.api.errors import register_error_handlers
from apps.api.routers import interview_live, interview_live_review
from packages.core.models_interview_live import InterviewLiveSession, InterviewLiveTurn
from packages.interview.live import engine, store
from packages.interview.live.contracts import (
    REVIEW_DISCLOSURE,
    SessionCreate,
    SessionReport,
)
from packages.llm import privacy
from packages.llm.provider import LLMError
from tests.interview_live_support import (
    BASE,
    T0,
    ScriptedProvider,
    finalize,
    next_turn,
    open_live,
    started,
)

QUESTION = "How did you choose an approach for the project?"
ANSWER = "I compared two queue designs. The simpler design recovered after a restart."
PRIVATE_MARKER = "Private Zebrarium text"
DEPTH = {
    "category": "depth",
    "status": "warn",
    "detail": "Explain why the approach fit the constraints.",
    "evidence": "I compared two queue designs.",
}
OUTLINE = {
    "category": "outline",
    "status": "warn",
    "detail": "State the result, with a figure if you have one.",
}


def model_reply(*notes: object) -> str:
    return json.dumps({"notes": notes})


@pytest.fixture(autouse=True)
def forbid_real_notebook(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden():
        pytest.fail("review constructed a provider without the test's scripted notebook")

    monkeypatch.setattr(engine, "kaggle_provider", forbidden)


@pytest.fixture
def local_contacts(monkeypatch: pytest.MonkeyPatch) -> None:
    async def identifiers() -> privacy.Identifiers:
        return privacy.Identifiers(names=("Robin Example",))

    monkeypatch.setattr(privacy, "load_identifiers", identifiers)


@dataclass
class ReviewDb:
    row: InterviewLiveSession
    turns: list[InterviewLiveTurn]
    commits: int = 0
    rollbacks: int = 0
    missing: bool = False

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        self.rollbacks += 1

    def add_answer(
        self,
        answer: str = ANSWER,
        *,
        source: str = "bank",
        question: str = QUESTION,
        key: str = "behavioral:design",
    ) -> None:
        seq = len(self.turns)
        self.turns.extend(
            (
                InterviewLiveTurn(
                    session_id=self.row.id,
                    seq=seq,
                    role=store.INTERVIEWER,
                    kind="question",
                    question_key=key,
                    source=source,
                    text=question,
                    notes=[],
                    created_at=T0,
                ),
                InterviewLiveTurn(
                    session_id=self.row.id,
                    seq=seq + 1,
                    role=store.CANDIDATE,
                    kind=store.ANSWER_KIND,
                    question_seq=seq,
                    answer_id=uuid4(),
                    text=answer,
                    corrected=False,
                    words=[],
                    metrics={"duration_s": 0, "words": 12},
                    notes=[
                        {
                            "source": "rules",
                            "category": "conciseness",
                            "status": "pass",
                            "detail": "Kept the answer brief.",
                        }
                    ],
                    created_at=T0,
                ),
            )
        )

    def save_local_report(self, *, used_remote_ai: bool = False) -> None:
        report = interview_live._report(self.row, self.turns)
        self.row.report = report.model_copy(update={"used_remote_ai": used_remote_ai}).model_dump(
            mode="json"
        )


@pytest_asyncio.fixture
async def review_client(
    monkeypatch: pytest.MonkeyPatch, local_contacts: None
) -> AsyncIterator[tuple[AsyncClient, ReviewDb, str]]:
    row = store.new_session(SessionCreate(interview_type="behavioral"), "medium", T0)
    row.state = "completed"
    db = ReviewDb(row=row, turns=[])
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(interview_live_review.router)

    async def get_session(db_arg: ReviewDb, id_arg: UUID, *, lock: bool = False):
        assert db_arg is db and lock
        return row if id_arg == row.id and not db.missing else None

    async def turns_of(db_arg: ReviewDb, id_arg: UUID):
        assert db_arg is db and id_arg == row.id
        return db.turns

    app.dependency_overrides[db_session] = lambda: db
    monkeypatch.setattr(store, "get_session", get_session)
    monkeypatch.setattr(store, "turns_of", turns_of)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, db, f"{BASE}/sessions/{row.id}/review"


def test_review_route_and_disclosure_are_registered() -> None:
    from apps.api.main import app

    schema = app.openapi()
    assert "post" in schema["paths"][f"{BASE}/sessions/{{session_id}}/review"]
    assert schema["components"]["schemas"]["Readiness"]["properties"]["review_disclosure"][
        "default"
    ] == REVIEW_DISCLOSURE.model_dump(mode="json")


@pytest.mark.parametrize("body", [{}, {"consent": False}, {"consent": 1}, {"consent": 1.0}])
async def test_review_requires_actual_boolean_true(review_client, body):
    client, db, path = review_client
    response = await client.post(path, json=body)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"
    assert db.commits == 0


@pytest.mark.parametrize("state", ["created", "active", "paused"])
async def test_review_requires_completed_session(review_client, state):
    client, db, path = review_client
    db.row.state = state
    db.add_answer()
    response = await client.post(path, json={"consent": True})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "invalid_state"
    assert db.commits == 0


async def test_review_returns_not_found_for_unknown_session(review_client):
    client, db, path = review_client
    db.missing = True
    response = await client.post(path, json={"consent": True})
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert db.commits == 0


async def test_protected_pair_skips_provider_construction(review_client):
    client, db, path = review_client
    db.add_answer("I need visa sponsorship to work here.")
    db.save_local_report()
    response = await client.post(path, json={"consent": True})
    assert response.status_code == 200
    assert response.json() == db.row.report
    assert db.commits == 0


async def test_protected_declarative_answer_is_never_sent(review_client, monkeypatch):
    client, db, path = review_client
    db.add_answer("I hold a Blue Card.")
    db.add_answer()
    provider = ScriptedProvider(model_reply(DEPTH))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    response = await client.post(path, json={"consent": True})
    assert response.status_code == 200
    assert len(provider.prompts) == 1
    assert json.loads(provider.prompts[0][1])["answer"] == ANSWER


@pytest.mark.parametrize(
    ("source", "key"),
    (
        ("plan", "plan:private"),
        ("project", "project:private"),
        ("resume", "resume:experiences"),
        ("posting", "posting:private"),
        ("model", "followup:0"),
        ("bank", "plan:private"),
    ),
)
async def test_only_the_bank_question_can_be_shared(review_client, monkeypatch, source, key):
    client, db, path = review_client
    db.add_answer(source=source, question=f"Explain {PRIVATE_MARKER}.", key=key)
    db.add_answer(question="Would you need sponsorship for this role?")
    provider = ScriptedProvider(
        model_reply(
            DEPTH,
            {
                "category": "relevance",
                "status": "pass",
                "detail": "The answer stays focused on the question.",
            },
        )
    )
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    response = await client.post(path, json={"consent": True})
    assert response.status_code == 200
    assert len(provider.prompts) == 1
    assert json.loads(provider.prompts[0][1]) == {"answer": ANSWER}
    assert PRIVATE_MARKER not in repr(provider.prompts)
    questions = response.json()["questions"]
    assert [note["category"] for note in questions[0]["notes"]] == ["conciseness", "depth"]
    assert [note["source"] for note in questions[1]["notes"]] == ["rules"]


async def test_unreachable_review_leaves_existing_report_unchanged(review_client, monkeypatch):
    client, db, path = review_client
    db.add_answer()
    db.add_answer()
    db.save_local_report()
    original = db.row.report

    class FailsOnSecondPair(ScriptedProvider):
        async def complete(self, system, user, **kwargs):
            if self.prompts:
                self.reply = LLMError(PRIVATE_MARKER)
            return await super().complete(system, user, **kwargs)

    provider = FailsOnSecondPair(model_reply(DEPTH))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    response = await client.post(path, json={"consent": True})
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert "nothing was saved" in response.json()["error"]["message"]
    assert PRIVATE_MARKER not in response.text
    assert len(provider.prompts) == 2
    assert db.row.report is original and db.commits == 0


async def test_review_failure_logs_neither_reply_nor_private_url(
    review_client, monkeypatch, caplog
):
    client, db, path = review_client
    db.add_answer()
    provider = ScriptedProvider(RuntimeError(PRIVATE_MARKER))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    with structlog.testing.capture_logs() as events, caplog.at_level(logging.DEBUG):
        response = await client.post(path, json={"consent": True})
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert PRIVATE_MARKER not in response.text + caplog.text + str(events)
    assert db.row.report is None and db.commits == 0


async def test_review_drops_ungrounded_notes_and_keeps_valid_outline(review_client, monkeypatch):
    client, db, path = review_client
    db.add_answer()
    provider = ScriptedProvider(
        model_reply(
            {**DEPTH, "evidence": "I managed seven engineers."},
            {**DEPTH, "detail": "I have a green card."},
            {**OUTLINE, "detail": "Say you migrated Acme to Kubernetes in 2024 for 60 teams."},
            {**DEPTH, "status": "not_measured"},
            {**DEPTH, "category": "made_up"},
            {**DEPTH, "detail": "x" * 300},
            DEPTH,
            {
                "category": "answered",
                "status": "warn",
                "detail": "What specific result would make the outcome clearer?",
            },
            OUTLINE,
        )
    )
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    response = await client.post(path, json={"consent": True})
    assert response.status_code == 200
    result = SessionReport.model_validate(response.json())
    assert result.used_remote_ai
    notes = result.questions[0].notes
    assert [(note.source, note.category) for note in notes] == [
        ("rules", "conciseness"),
        ("model", "depth"),
        ("model", "answered"),
        ("model", "outline"),
    ]
    assert "I compared two queue designs." in notes[1].detail
    assert notes[3].detail == OUTLINE["detail"]
    assert result.model_dump(mode="json") == db.row.report and db.commits == 1


async def test_outline_requires_a_valid_content_warning(review_client, monkeypatch):
    client, db, path = review_client
    db.add_answer()
    provider = ScriptedProvider(
        model_reply({**DEPTH, "status": "warn", "evidence": "I ran an invented project."}, OUTLINE)
    )
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    response = await client.post(path, json={"consent": True})
    assert response.status_code == 200
    assert response.json()["used_remote_ai"] is False
    assert db.row.report is None and db.commits == 0


async def test_review_coaching_question_uses_shared_reply_validator(review_client, monkeypatch):
    client, db, path = review_client
    db.add_answer()
    db.save_local_report()
    detail = "What specific result would make the outcome clearer?"
    seen = []

    def validate(text: str) -> bool:
        seen.append(text)
        return False

    provider = ScriptedProvider(
        model_reply({"category": "answered", "status": "warn", "detail": detail})
    )
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    monkeypatch.setattr(engine, "allowed_followup", validate)
    response = await client.post(path, json={"consent": True})
    assert response.status_code == 200
    assert seen == [detail]
    assert response.json() == db.row.report and db.commits == 0


async def test_invalid_model_json_leaves_report_unchanged(review_client, monkeypatch):
    client, db, path = review_client
    db.add_answer()
    db.save_local_report()
    provider = ScriptedProvider(PRIVATE_MARKER)
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    response = await client.post(path, json={"consent": True})
    assert response.status_code == 200
    assert response.json() == db.row.report and db.commits == 0


async def test_remote_review_cannot_overwrite_concurrent_correction(review_client, monkeypatch):
    client, db, path = review_client
    db.add_answer()
    db.save_local_report()

    class CorrectedByOtherWorker(ScriptedProvider):
        async def complete(self, system, user, **kwargs):
            assert db.rollbacks == 1
            db.turns[1].text = "I corrected the answer while the review was running."
            db.save_local_report()
            return await super().complete(system, user, **kwargs)

    provider = CorrectedByOtherWorker(model_reply(DEPTH))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    response = await client.post(path, json={"consent": True})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "invalid_state"
    assert db.commits == 0 and db.row.report is not None
    assert db.row.report["questions"][0]["answer"] == db.turns[1].text
    assert all(note["source"] != "model" for note in db.row.report["questions"][0]["notes"])


async def test_retry_returns_stored_notes_without_any_provider_call(review_client, monkeypatch):
    client, db, path = review_client
    db.add_answer("Robin Example compared a queue. My email is review@example.com.")
    # A live model follow-up may already have set this flag. That is not a
    # finished content review and cannot satisfy the retry check.
    db.save_local_report(used_remote_ai=True)
    provider = ScriptedProvider(model_reply({**DEPTH, "evidence": None}))
    built = []

    def factory():
        built.append(1)
        return provider

    monkeypatch.setattr(engine, "kaggle_provider", factory)
    first = await client.post(path, json={"consent": True})
    second = await client.post(path, json={"consent": True})
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json() == db.row.report
    assert len(built) == len(provider.prompts) == db.commits == 1
    sent = json.loads(provider.prompts[0][1])
    assert set(sent) == {"question", "answer"} and sent["question"] == QUESTION
    assert "Robin Example" not in sent["answer"] and "review@example.com" not in sent["answer"]


async def test_postgres_concurrent_reviews_share_the_stored_result(
    client: AsyncClient, committing_sessionmaker: Any, local_contacts: None, monkeypatch
):
    async with open_live(client, committing_sessionmaker) as live:
        session_id = await started(live)
        question = await next_turn(live, session_id)
        assert (await finalize(live, session_id, question["seq"], ANSWER)).status_code == 200
        assert (await client.post(f"{BASE}/sessions/{session_id}/finish")).status_code == 200
        path = f"{BASE}/sessions/{session_id}/review"
        inferences = asyncio.Event()
        release = asyncio.Event()
        started_retry = asyncio.Event()

        class HeldProvider(ScriptedProvider):
            async def complete(self, system, user, **kwargs):
                inferences.set()
                await release.wait()
                return await super().complete(system, user, **kwargs)

        provider = HeldProvider(model_reply(DEPTH, OUTLINE))
        monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
        first = asyncio.create_task(client.post(path, json={"consent": True}))
        await asyncio.wait_for(inferences.wait(), 5)

        async def retry():
            started_retry.set()
            return await client.post(path, json={"consent": True})

        second = asyncio.create_task(retry())
        try:
            await asyncio.wait_for(started_retry.wait(), 5)
            assert not second.done()
        finally:
            release.set()
        initial, replay = await asyncio.gather(first, second)
        saved = await client.get(f"{BASE}/sessions/{session_id}/report")
        assert initial.status_code == replay.status_code == saved.status_code == 200
        assert initial.json() == replay.json() == saved.json()
        assert len(provider.prompts) == 1
