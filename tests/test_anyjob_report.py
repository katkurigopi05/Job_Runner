from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from apps.api.errors import ApiError
from apps.api.routers.interview_anyjob import router
from packages.interview.anyjob.contracts import (
    CandidateTurn,
    InterviewerTurn,
    JobSnapshot,
    RoleMap,
    Skill,
)
from packages.interview.anyjob.sessions import Session, Sessions, get_sessions
from packages.llm.provider import LLMProvider

pytestmark = pytest.mark.asyncio

ANSWER = "I check the incoming totals against the ledger before releasing the report to the team."
REVERSAL = f"{ANSWER} Actually, I would release it without checking."


class Practice:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[dict[str, Any]] = []
        self.connections = 0
        self.fail = False
        self.grade_s2 = True
        self.snapshot = JobSnapshot(
            basis="title_only",
            title="Analyst",
            level="",
            employer="",
            location="",
            language="English",
            round="Practice",
            minutes=15,
            passages=(),
            facts=(),
        )

        async def read_map(provider: LLMProvider, snapshot: JobSnapshot) -> RoleMap:
            return RoleMap(
                snapshot_id=snapshot.id,
                skills=tuple(
                    Skill(
                        id=f"s{number}",
                        name=f"Skill {number}",
                        quote="",
                        is_inferred=True,
                        situation="A report is ready for review.",
                        strong="Reconcile the totals with the ledger.",
                        mistake="Release a report without reviewing it.",
                    )
                    for number in range(1, 5)
                ),
            )

        monkeypatch.setattr("packages.interview.anyjob.sessions.make_map", read_map)
        self.sessions = Sessions(self.opened)
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_sessions] = lambda: self.sessions

        @app.exception_handler(ApiError)
        async def api_error(request: Any, exc: ApiError) -> JSONResponse:
            return JSONResponse({"error": str(exc)}, status_code=409)

        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        )
        self.active: list[Session] = []

    @asynccontextmanager
    async def opened(self) -> AsyncIterator[LLMProvider]:
        self.connections += 1
        connection = self.connections
        provider = MagicMock(spec=LLMProvider, name="report-stub")
        provider.name = "report-stub"

        async def complete(system: str, prompt: str, **kwargs: Any) -> str:
            payload = json.loads(prompt)
            self.calls.append(payload)
            assert connection > 2
            if self.fail:
                raise RuntimeError("private transcript must stay out of the failure")
            assert "final position" in system
            exchanges = {item["answer_id"]: item["answer"] for item in payload["exchanges"]}
            changed = "Actually, I would release it without checking."
            s2_quote = changed if self.grade_s2 and exchanges["2"].endswith(changed) else "invented"
            return json.dumps(
                {
                    "s1": self.grade("1", ANSWER, 4),
                    "s2": self.grade("2", s2_quote, 0),
                    "s3": self.grade("3", "invented", 4),
                    "s4": self.grade("1", ANSWER, 4),
                }
            )

        provider.complete.side_effect = complete
        yield provider

    @staticmethod
    def grade(answer_id: str, quote: str, level: int) -> dict[str, str | int]:
        return {
            "answer_id": answer_id,
            "quote": quote,
            "level": level,
            "reason": "The answer specifies whether the ledger was checked.",
            "next_step": "Name the ledger fields to compare before release.",
        }

    async def start(self, *, answers: int = 3) -> Session:
        session = await self.sessions.start(self.snapshot)
        self.active.append(session)
        assert session.role_map_task is not None
        await session.role_map_task
        for seq in range(answers):
            if seq:
                session.turns.append(CandidateTurn(seq=seq, text=REVERSAL if seq == 2 else ANSWER))
            session.turns.append(
                InterviewerTurn(
                    seq=seq,
                    snapshot_id=session.snapshot.id,
                    move="probe",
                    text=f"Question {seq + 1}?",
                    because="This is the interviewer's private reason.",
                    skill_id=f"s{seq + 1}",
                )
            )
        if answers:
            session._begin(answers, 1, ANSWER)
        return session

    @staticmethod
    def url(session: Session, path: str = "") -> str:
        return f"/interview/any-job/sessions/{session.id}{path}"

    async def finish(self, session: Session) -> httpx.Response:
        return await self.client.post(self.url(session, "/finish"))

    async def result(self, session: Session) -> dict[str, Any]:
        async with asyncio.timeout(2):
            while True:
                response = await self.client.get(self.url(session, "/report"))
                response.raise_for_status()
                result: dict[str, Any] = response.json()
                if result["state"] != "judging":
                    assert response.headers["cache-control"] == "no-store"
                    return result
                await asyncio.sleep(0)


@pytest_asyncio.fixture
async def practice(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Practice]:
    instance = Practice(monkeypatch)
    async with instance.client:
        try:
            yield instance
        finally:
            for session in instance.active:
                await instance.sessions.end(session.id)


async def test_report_requires_proof_and_uses_the_final_position(practice: Practice) -> None:
    session = await practice.start()
    assert (await practice.finish(session)).json()["state"] == "judging"
    report = await practice.result(session)

    assert report["state"] == "ready"
    assert report["score"] == 50
    assert report["passed"] is False
    assert report["not_covered"] == ["Skill 3", "Skill 4"]
    first, second = report["criteria"]
    assert (first["skill"], first["quote"]) == ("Skill 1", ANSWER)
    assert (second["level"], second["quote"]) == (
        0,
        "Actually, I would release it without checking.",
    )
    assert second["why"] and second["next_step"]
    assert len(practice.calls) == 2
    payload = practice.calls[0]
    assert payload["job"]["title"] == "Analyst"
    assert payload["exchanges"][1] == {
        "question": "Question 2?",
        "answer": REVERSAL,
        "answer_id": "2",
    }
    assert len(payload["rubric"]) == 4


async def test_finish_blocks_replies_and_audio_and_is_idempotent(practice: Practice) -> None:
    session = await practice.start()
    await practice.finish(session)
    result = await practice.result(session)

    assert (await practice.finish(session)).json() == result
    assert len(practice.calls) == 2
    url = practice.url(session)
    answer_id = uuid.uuid4()
    responses = [
        await practice.client.post(
            f"{url}/replies", json={"seq": 3, "revision": 2, "text": "New answer"}
        ),
        await practice.client.post(f"{url}/replies/3/1/commit"),
        await practice.client.put(f"{url}/audio/{answer_id}?seq=0", content=b"\0\0"),
        await practice.client.get(f"{url}/audio/{answer_id}"),
    ]
    assert all(response.status_code == 409 for response in responses)
    assert (await practice.client.get(url)).json()["is_finished"] is True
    assert (await practice.client.delete(url)).status_code == 204
    assert session.report is None
    assert (await practice.client.get(f"{url}/report")).status_code != 200


async def test_too_few_substantial_answers_skips_scoring(practice: Practice) -> None:
    session = await practice.start(answers=2)
    await practice.finish(session)
    report = await practice.result(session)
    assert report["state"] == "not_enough"
    assert report["score"] is None
    assert report["passed"] is None
    assert not practice.calls


async def test_less_than_half_of_skills_with_evidence_has_no_score(practice: Practice) -> None:
    practice.grade_s2 = False
    session = await practice.start()
    await practice.finish(session)
    report = await practice.result(session)
    assert report["state"] == "not_enough"
    assert report["score"] is None
    assert report["not_covered"] == ["Skill 2", "Skill 3", "Skill 4"]


async def test_judging_waits_for_other_practices_and_failure_can_be_retried(
    practice: Practice,
) -> None:
    session = await practice.start()
    other = await practice.start(answers=0)
    practice.fail = True
    await practice.finish(session)
    assert (await practice.client.get(practice.url(session, "/report"))).json()[
        "state"
    ] == "judging"
    assert not practice.calls

    await practice.sessions.end(other.id)
    failed = await practice.result(session)
    assert failed["state"] == "failed"
    assert "private transcript" not in failed["detail"]
    assert (await practice.finish(session)).json() == failed

    practice.fail = False
    retry = await practice.client.post(practice.url(session, "/report"))
    assert retry.json()["state"] == "judging"
    assert (await practice.result(session))["state"] == "ready"
