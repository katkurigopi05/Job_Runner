"""Shared by the review tests: a fake database, the recorded replies, the helpers.

The tests run the review router alone over `ReviewDb`, or the real app over the
test database. No test reaches a model: `forbid_providers` fails a test that
builds a provider it did not script.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response

from apps.api.deps import db_session
from apps.api.errors import register_error_handlers
from apps.api.routers import interview_live, interview_live_review
from packages.core.models_interview_live import InterviewLiveSession, InterviewLiveTurn
from packages.interview.live import engine, store
from packages.interview.live.contracts import SessionCreate
from packages.llm import privacy
from tests.interview_live_support import (
    BASE,
    T0,
    ScriptedProvider,
    finalize,
    next_turn,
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


def forbid_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden():
        pytest.fail("review constructed a provider without the test's scripted notebook")

    monkeypatch.setattr(engine, "kaggle_provider", forbidden)


def use_contacts(monkeypatch: pytest.MonkeyPatch) -> None:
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


@asynccontextmanager
async def review_app(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[AsyncClient, ReviewDb, str]]:
    """The review router alone, over a completed session held in `ReviewDb`."""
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


#: A revision no preview ever issues.
STALE = "0" * 64


def ticked(*approved: tuple[str, str]) -> dict[str, Any]:
    """A consent body: each answer id with the revision the owner saw."""
    return {"consent": True, "answers": [{"answer_id": i, "revision": r} for i, r in approved]}


async def approve(client: AsyncClient, path: str, *answer_ids: str) -> Response:
    """Preview, then approve these answers at the revisions the preview showed."""
    shown = (await client.get(f"{path}/preview")).json()["items"]
    revisions = {item["answer_id"]: item["revision"] for item in shown}
    return await client.post(path, json=ticked(*((i, revisions.get(i, STALE)) for i in answer_ids)))


class Builds:
    """Stands in for `engine.kaggle_provider`, counting how often a provider is built."""

    def __init__(self, provider: ScriptedProvider) -> None:
        self.provider = provider
        self.count = 0

    def __call__(self) -> ScriptedProvider:
        self.count += 1
        return self.provider


async def finished(live: Any, *answers: str) -> tuple[str, list[str]]:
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
