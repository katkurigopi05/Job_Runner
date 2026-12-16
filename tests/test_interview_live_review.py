"""The owner's review of a finished interview with Kaggle, answer by answer.

Owner's decision (2026-12-15, brief 51): the preview shows each answer exactly
as it would be sent, built on this machine; the review sends only the answers
the owner ticked, flagged or not. codex-2's reply checks are kept. Recorded
replies only: no test reaches a model, and an autouse fixture fails any test
that builds a provider it did not script.
"""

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
from packages.interview.live import engine, review, store
from packages.interview.live.contracts import (
    REVIEW_DISCLOSURE,
    ReviewPreview,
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
    ) -> str:
        seq = len(self.turns)
        answer_id = uuid4()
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
                    answer_id=answer_id,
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
        return str(answer_id)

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
        assert db_arg is db
        return row if id_arg == row.id and not db.missing else None

    async def turns_of(db_arg: ReviewDb, id_arg: UUID):
        assert db_arg is db and id_arg == row.id
        return db.turns

    app.dependency_overrides[db_session] = lambda: db
    monkeypatch.setattr(store, "get_session", get_session)
    monkeypatch.setattr(store, "turns_of", turns_of)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, db, f"{BASE}/sessions/{row.id}/review"


def ticked(*answer_ids: str) -> dict[str, Any]:
    return {"consent": True, "answer_ids": list(answer_ids)}


def test_review_routes_and_disclosure_are_registered() -> None:
    from apps.api.main import app

    schema = app.openapi()
    assert "post" in schema["paths"][f"{BASE}/sessions/{{session_id}}/review"]
    assert "get" in schema["paths"][f"{BASE}/sessions/{{session_id}}/review/preview"]
    assert schema["components"]["schemas"]["Readiness"]["properties"]["review_disclosure"][
        "default"
    ] == REVIEW_DISCLOSURE.model_dump(mode="json")


async def test_the_review_route_is_reached_before_the_session_actions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /sessions/{id}/{action} would take /review if it were registered first.

    Through the real app: an unknown session's review is the review route's
    not_found, never the action route's refusal of "review" as an action.
    """
    from apps.api.main import app

    async def no_session(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(store, "get_session", no_session)
    monkeypatch.setitem(app.dependency_overrides, db_session, lambda: object())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
        response = await client.post(f"{BASE}/sessions/{uuid4()}/review", json=ticked(str(uuid4())))
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "not_found"


# --------------------------------------------------------------------------
# The preview: built on this machine
# --------------------------------------------------------------------------


async def test_the_preview_shows_each_answer_exactly_with_its_flag_and_builds_no_provider(
    review_client,
):
    """The autouse fixture fails the test if any provider is built."""
    client, db, path = review_client
    plain = db.add_answer()
    flagged = db.add_answer("I'm on 150 base plus bonus.")
    private = db.add_answer(source="plan", question=f"Explain {PRIVATE_MARKER}.", key="plan:x")
    long_id = db.add_answer("word " * 2000)

    response = await client.get(f"{path}/preview")

    assert response.status_code == 200
    preview = ReviewPreview.model_validate(response.json())
    items = {str(item.answer_id): item for item in preview.items}
    assert list(items) == [plain, flagged, private, long_id]
    assert items[plain].answer == ANSWER and items[plain].question == QUESTION
    assert not items[plain].flagged and items[plain].flag_reason is None
    assert items[flagged].flagged and items[flagged].flag_reason == "pay"
    assert items[private].question is None
    assert len(items[long_id].answer) == review.MAX_ANSWER_CHARS
    assert preview.disclosure == REVIEW_DISCLOSURE
    assert db.commits == 0


@pytest.mark.parametrize("state", ["created", "active", "paused"])
async def test_the_preview_requires_a_completed_session(review_client, state):
    client, db, path = review_client
    db.row.state = state
    db.add_answer()
    response = await client.get(f"{path}/preview")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "invalid_state"


async def test_the_preview_returns_not_found_for_an_unknown_session(review_client):
    client, db, path = review_client
    db.missing = True
    response = await client.get(f"{path}/preview")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


# --------------------------------------------------------------------------
# The review: consent, and only the ticked answers
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"consent": True},
        {"consent": True, "answer_ids": []},
        {"consent": False, "answer_ids": [str(uuid4())]},
        {"consent": 1, "answer_ids": [str(uuid4())]},
        {"consent": 1.0, "answer_ids": [str(uuid4())]},
    ],
)
async def test_review_requires_actual_boolean_true_and_ticked_answers(review_client, body):
    client, db, path = review_client
    response = await client.post(path, json=body)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"
    assert db.commits == 0


@pytest.mark.parametrize("state", ["created", "active", "paused"])
async def test_review_requires_completed_session(review_client, state):
    client, db, path = review_client
    db.row.state = state
    answer_id = db.add_answer()
    response = await client.post(path, json=ticked(answer_id))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "invalid_state"
    assert db.commits == 0


async def test_review_returns_not_found_for_unknown_session(review_client):
    client, db, path = review_client
    db.missing = True
    response = await client.post(path, json=ticked(str(uuid4())))
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert db.commits == 0


async def test_an_unknown_answer_id_is_refused_and_nothing_is_sent(review_client):
    """Refused before any provider is built: the autouse fixture would fail the test."""
    client, db, path = review_client
    answer_id = db.add_answer()
    response = await client.post(path, json=ticked(answer_id, str(uuid4())))
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"
    assert "nothing was sent" in response.json()["error"]["message"]
    assert db.commits == 0


async def test_only_the_ticked_answers_are_sent(review_client, monkeypatch):
    client, db, path = review_client
    db.add_answer(f"I tuned the {PRIVATE_MARKER} cache myself.")
    chosen = db.add_answer()
    provider = ScriptedProvider(model_reply(DEPTH))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    response = await client.post(path, json=ticked(chosen))

    assert response.status_code == 200
    assert [json.loads(user)["answer"] for _, user in provider.prompts] == [ANSWER]
    assert PRIVATE_MARKER not in repr(provider.prompts)
    questions = response.json()["questions"]
    assert all(note["source"] != "model" for note in questions[0]["notes"])
    assert [note["source"] for note in questions[1]["notes"]] == ["rules", "model"]


async def test_a_flagged_answer_the_owner_ticked_is_sent(review_client, monkeypatch):
    """The owner saw the exact text, so the filter does not overrule them."""
    client, db, path = review_client
    flagged = db.add_answer("I hold a Blue Card. I compared two queue designs.")
    provider = ScriptedProvider(model_reply({**DEPTH, "evidence": None}))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    preview = (await client.get(f"{path}/preview")).json()
    response = await client.post(path, json=ticked(flagged))

    assert preview["items"][0]["flag_reason"] == "work_authorization"
    assert response.status_code == 200
    assert json.loads(provider.prompts[0][1])["answer"] == db.turns[1].text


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
    chosen = db.add_answer(source=source, question=f"Explain {PRIVATE_MARKER}.", key=key)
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
    response = await client.post(path, json=ticked(chosen))
    assert response.status_code == 200
    assert len(provider.prompts) == 1
    assert json.loads(provider.prompts[0][1]) == {"answer": ANSWER}
    assert PRIVATE_MARKER not in repr(provider.prompts)
    questions = response.json()["questions"]
    assert [note["category"] for note in questions[0]["notes"]] == ["conciseness", "depth"]
    assert [note["source"] for note in questions[1]["notes"]] == ["rules"]


async def test_an_answer_already_reviewed_is_not_sent_again(review_client, monkeypatch):
    client, db, path = review_client
    first = db.add_answer()
    second = db.add_answer("I measured both designs under load.")
    provider = ScriptedProvider(model_reply({**DEPTH, "evidence": None}))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    await client.post(path, json=ticked(first))
    response = await client.post(path, json=ticked(first, second))

    assert response.status_code == 200
    sent = [json.loads(user)["answer"] for _, user in provider.prompts]
    assert sent == [ANSWER, "I measured both designs under load."]
    for question in response.json()["questions"]:
        assert [n["source"] for n in question["notes"]].count("model") == 1


async def test_a_note_quoting_a_protected_sentence_is_dropped(review_client, monkeypatch):
    """Sending a flagged answer is the owner's choice; echoing §2.2 back into a note is not."""
    client, db, path = review_client
    flagged = db.add_answer("I hold a Blue Card. I compared two queue designs.")
    provider = ScriptedProvider(
        model_reply({**DEPTH, "evidence": "I hold a Blue Card."}, {**DEPTH, "evidence": None})
    )
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    response = await client.post(path, json=ticked(flagged))
    assert response.status_code == 200
    [model_note] = [n for n in response.json()["questions"][0]["notes"] if n["source"] == "model"]
    assert "Blue Card" not in model_note["detail"]


# --------------------------------------------------------------------------
# The reply checks (codex-2, brief 50), and failures that save nothing
# --------------------------------------------------------------------------


async def test_unreachable_review_leaves_existing_report_unchanged(review_client, monkeypatch):
    client, db, path = review_client
    first = db.add_answer()
    second = db.add_answer()
    db.save_local_report()
    original = db.row.report

    class FailsOnSecondPair(ScriptedProvider):
        async def complete(self, system, user, **kwargs):
            if self.prompts:
                self.reply = LLMError(PRIVATE_MARKER)
            return await super().complete(system, user, **kwargs)

    provider = FailsOnSecondPair(model_reply(DEPTH))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    response = await client.post(path, json=ticked(first, second))
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert "nothing was saved" in response.json()["error"]["message"]
    assert PRIVATE_MARKER not in response.text
    assert len(provider.prompts) == 2
    assert db.row.report is original and db.commits == 0
    assert all(note["source"] != "model" for turn in db.turns for note in turn.notes)


async def test_review_failure_logs_neither_reply_nor_private_url(
    review_client, monkeypatch, caplog
):
    client, db, path = review_client
    answer_id = db.add_answer()
    provider = ScriptedProvider(RuntimeError(PRIVATE_MARKER))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    with structlog.testing.capture_logs() as events, caplog.at_level(logging.DEBUG):
        response = await client.post(path, json=ticked(answer_id))
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert PRIVATE_MARKER not in response.text + caplog.text + str(events)
    assert db.row.report is None and db.commits == 0


async def test_a_review_logs_counts_and_never_text(review_client, monkeypatch):
    client, db, path = review_client
    answer_id = db.add_answer("I hold a Blue Card. I compared two queue designs.")
    monkeypatch.setattr(
        engine,
        "kaggle_provider",
        lambda: ScriptedProvider(model_reply({**DEPTH, "evidence": None})),
    )
    with structlog.testing.capture_logs() as events:
        response = await client.post(path, json=ticked(answer_id))
    assert response.status_code == 200
    review_events = [e for e in events if e["event"] == "interview_live_review"]
    assert review_events and review_events[0]["sent"] == 1 and review_events[0]["flagged_sent"] == 1
    written = json.dumps(events, default=str)
    assert "Blue Card" not in written and "queue designs" not in written


async def test_review_drops_ungrounded_notes_and_keeps_valid_outline(review_client, monkeypatch):
    client, db, path = review_client
    answer_id = db.add_answer()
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

    response = await client.post(path, json=ticked(answer_id))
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
    assert [n["source"] for n in db.turns[1].notes] == ["rules", "model", "model", "model"]
    assert all(step.source != "model" for step in result.next_steps)


async def test_outline_requires_a_valid_content_warning(review_client, monkeypatch):
    client, db, path = review_client
    answer_id = db.add_answer()
    provider = ScriptedProvider(
        model_reply({**DEPTH, "status": "warn", "evidence": "I ran an invented project."}, OUTLINE)
    )
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    response = await client.post(path, json=ticked(answer_id))
    assert response.status_code == 200
    assert response.json()["used_remote_ai"] is False
    assert db.row.report is None and db.commits == 0


async def test_review_coaching_question_uses_shared_reply_validator(review_client, monkeypatch):
    client, db, path = review_client
    answer_id = db.add_answer()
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
    response = await client.post(path, json=ticked(answer_id))
    assert response.status_code == 200
    assert seen == [detail]
    assert response.json() == db.row.report and db.commits == 0


async def test_invalid_model_json_leaves_report_unchanged(review_client, monkeypatch):
    client, db, path = review_client
    answer_id = db.add_answer()
    db.save_local_report()
    provider = ScriptedProvider(PRIVATE_MARKER)
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    response = await client.post(path, json=ticked(answer_id))
    assert response.status_code == 200
    assert response.json() == db.row.report and db.commits == 0


async def test_remote_review_cannot_overwrite_concurrent_correction(review_client, monkeypatch):
    client, db, path = review_client
    answer_id = db.add_answer()
    db.save_local_report()

    class CorrectedByOtherWorker(ScriptedProvider):
        async def complete(self, system, user, **kwargs):
            assert db.rollbacks == 1
            db.turns[1].text = "I corrected the answer while the review was running."
            db.save_local_report()
            return await super().complete(system, user, **kwargs)

    provider = CorrectedByOtherWorker(model_reply(DEPTH))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    response = await client.post(path, json=ticked(answer_id))
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "invalid_state"
    assert db.commits == 0 and db.row.report is not None
    assert db.row.report["questions"][0]["answer"] == db.turns[1].text
    assert all(note["source"] != "model" for note in db.row.report["questions"][0]["notes"])
    assert all(note["source"] != "model" for note in db.turns[1].notes)


async def test_retry_returns_stored_notes_without_any_provider_call(review_client, monkeypatch):
    client, db, path = review_client
    answer_id = db.add_answer("Robin Example compared a queue. My email is review@example.com.")
    db.save_local_report(used_remote_ai=True)
    provider = ScriptedProvider(model_reply({**DEPTH, "evidence": None}))
    built = []

    def factory():
        built.append(1)
        return provider

    monkeypatch.setattr(engine, "kaggle_provider", factory)
    first = await client.post(path, json=ticked(answer_id))
    second = await client.post(path, json=ticked(answer_id))
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json() == db.row.report
    assert len(built) == len(provider.prompts) == db.commits == 1
    sent = json.loads(provider.prompts[0][1])
    assert set(sent) == {"question", "answer"} and sent["question"] == QUESTION
    assert "Robin Example" not in sent["answer"] and "review@example.com" not in sent["answer"]


# --------------------------------------------------------------------------
# With Postgres
# --------------------------------------------------------------------------


async def _finished(live: Any, *answers: str) -> tuple[str, list[str]]:
    session_id = await started(live)
    answer_ids = []
    for answer in answers:
        question = await next_turn(live, session_id)
        answer_id = uuid4()
        saved = await finalize(live, session_id, question["seq"], answer, answer_id)
        assert saved.status_code == 200
        answer_ids.append(str(answer_id))
    assert (await live.client.post(f"{BASE}/sessions/{session_id}/finish")).status_code == 200
    return session_id, answer_ids


async def test_postgres_concurrent_reviews_share_the_stored_result(
    client: AsyncClient, committing_sessionmaker: Any, local_contacts: None, monkeypatch
):
    async with open_live(client, committing_sessionmaker) as live:
        session_id, (answer_id,) = await _finished(live, ANSWER)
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
        first = asyncio.create_task(client.post(path, json=ticked(answer_id)))
        await asyncio.wait_for(inferences.wait(), 5)

        async def retry():
            started_retry.set()
            return await client.post(path, json=ticked(answer_id))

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


async def test_postgres_an_answer_of_another_session_is_refused(
    client: AsyncClient, committing_sessionmaker: Any, local_contacts: None
):
    """The autouse fixture fails the test if anything builds a provider."""
    async with open_live(client, committing_sessionmaker) as live:
        mine, _ = await _finished(live, ANSWER)
        _, (foreign,) = await _finished(live, "Another session's answer.")
        response = await client.post(f"{BASE}/sessions/{mine}/review", json=ticked(foreign))
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "invalid_request"


async def test_postgres_a_correction_drops_only_that_answer_s_review(
    client: AsyncClient, committing_sessionmaker: Any, local_contacts: None, monkeypatch
):
    async with open_live(client, committing_sessionmaker) as live:
        second_answer = "I measured both designs under load."
        session_id, (first, second) = await _finished(live, ANSWER, second_answer)
        provider = ScriptedProvider(model_reply({**DEPTH, "evidence": None}))
        monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
        reviewed = await client.post(
            f"{BASE}/sessions/{session_id}/review", json=ticked(first, second)
        )
        assert reviewed.status_code == 200

        report = reviewed.json()
        answered = [q for q in report["questions"] if q["answer"]]
        corrected_seq = answered[0]["question_seq"] + 1
        corrected = await client.patch(
            f"{BASE}/sessions/{session_id}/turns/{corrected_seq}",
            json={"text": "I compared three queue designs."},
        )
        assert corrected.status_code == 200
        after = (await client.get(f"{BASE}/sessions/{session_id}/report")).json()
        answered = [q for q in after["questions"] if q["answer"]]
        assert all(n["source"] != "model" for n in answered[0]["notes"])
        assert any(n["source"] == "model" for n in answered[1]["notes"])

        again = await client.post(f"{BASE}/sessions/{session_id}/review", json=ticked(first))
        assert again.status_code == 200
        assert len(provider.prompts) == 3
        assert json.loads(provider.prompts[2][1])["answer"] == "I compared three queue designs."
