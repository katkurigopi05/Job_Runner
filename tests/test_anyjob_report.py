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
from packages.interview.anyjob import practice_records
from packages.interview.anyjob.contracts import (
    CandidateTurn,
    InterviewerTurn,
    JobSnapshot,
    RoleMap,
    Skill,
)
from packages.interview.anyjob.memory_view import remembered
from packages.interview.anyjob.sessions import Session, Sessions, get_sessions
from packages.llm.provider import LLMProvider

pytestmark = pytest.mark.asyncio

ANSWER = "I check the incoming totals against the ledger before releasing the report to the team."
CLAIM = "I am excellent at this."
REVERSAL = f"{ANSWER} Actually, I would release it without checking."


class Practice:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[dict[str, Any]] = []
        self.connections = 0
        self.fail = False
        self.job_reads = 0
        self.failed_job_reads = 0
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
            self.job_reads += 1
            if self.job_reads <= self.failed_job_reads:
                raise RuntimeError("private job data")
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
            unobserved = {
                "level": "unobserved",
                "answer_id": "",
                "quote": "",
                "reason": "No question or answer concerned the skill.",
                "next_step": "Describe an example of using this skill.",
            }
            if all(answer == CLAIM for answer in exchanges.values()):
                assert "claims, slogans, or self-praise" in system
                return json.dumps(
                    {
                        **{f"s{key}": self.grade(key, CLAIM, 0) for key in exchanges},
                        "s4": unobserved,
                    }
                )
            changed = "Actually, I would release it without checking."
            s2_quote = changed if self.grade_s2 and exchanges["2"].endswith(changed) else "invented"
            return json.dumps(
                {
                    "s1": self.grade("1", ANSWER, 4),
                    "s2": self.grade("2", s2_quote, 0),
                    "s3": self.grade("3", "invented", 4),
                    "s4": unobserved,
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

    async def start(
        self, *, answers: int = 3, claims_only: bool = False, first_skill: str = "s1"
    ) -> Session:
        session = await self.sessions.start(self.snapshot)
        self.active.append(session)
        assert session.role_map_task is not None
        await session.role_map_task
        for seq in range(answers):
            if seq:
                answer = CLAIM if claims_only else REVERSAL if seq == 2 else ANSWER
                session.turns.append(CandidateTurn(seq=seq, text=answer))
            session.turns.append(
                InterviewerTurn(
                    seq=seq,
                    snapshot_id=session.snapshot.id,
                    move="probe",
                    text=f"Question {seq + 1}?",
                    because="This is the interviewer's private reason.",
                    skill_id=first_skill if seq == 0 else f"s{seq + 1}",
                )
            )
        if answers:
            session._begin(answers, 1, CLAIM if claims_only else ANSWER)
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
    assert [exchange.skill_id for exchange in session.transcript()] == ["s1", "s2", "s3"]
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


async def test_a_finished_interview_is_remembered_with_its_marks(practice: Practice) -> None:
    session = await practice.start()
    await practice.finish(session)
    await practice.result(session)

    (memory,) = remembered(practice.sessions.storage)
    assert [one.standing for one in memory.skills] == ["alone", "not_yet", None, None]
    assert memory.skills[0].attempts[0].quote == ANSWER


async def test_a_result_that_could_not_be_saved_says_so_and_can_be_asked_for_again(
    practice: Practice, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_args: Any) -> None:
        raise OSError("no space left")

    session = await practice.start()
    with monkeypatch.context() as patched:
        patched.setattr(practice_records, "keep", full)
        await practice.finish(session)
        failed = await practice.result(session)
    assert (failed["state"], failed["score"]) == ("failed", None)
    assert failed["detail"] == "This practice could not be saved. Try again."

    await practice.client.post(practice.url(session, "/report"))
    assert (await practice.result(session))["state"] == "ready"
    assert len(remembered(practice.sessions.storage)) == 1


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


async def test_too_few_answers_skips_scoring(practice: Practice) -> None:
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
    practice: Practice, caplog: pytest.LogCaptureFixture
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
    assert failed["detail"] == "Judging failed. Request a retry."
    assert "Judging failed (RuntimeError)" in caplog.messages
    assert "private transcript" not in caplog.text
    assert (await practice.finish(session)).json() == failed

    practice.fail = False
    retry = await practice.client.post(practice.url(session, "/report"))
    assert retry.json()["state"] == "judging"
    assert (await practice.result(session))["state"] == "ready"


async def test_wrong_interviewer_label_does_not_limit_judging(practice: Practice) -> None:
    session = await practice.start(first_skill="s4")
    await practice.finish(session)
    report = await practice.result(session)

    assert report["criteria"][0]["skill"] == "Skill 1"
    assert report["criteria"][0]["quote"] == ANSWER
    assert "Skill 4" in report["not_covered"]
    assert set(practice.calls[0]) == {"job", "rubric", "exchanges"}


async def test_finish_reads_missing_rubric_once(practice: Practice) -> None:
    practice.failed_job_reads = 1
    session = await practice.start()
    assert session.rubric is None

    await practice.finish(session)
    await practice.finish(session)
    assert (await practice.result(session))["state"] == "ready"
    assert session.rubric is not None
    assert practice.job_reads == 2


async def test_job_read_failure_is_reported_and_retried(
    practice: Practice, caplog: pytest.LogCaptureFixture
) -> None:
    practice.failed_job_reads = 2
    session = await practice.start()
    await practice.finish(session)
    failed = await practice.result(session)

    assert failed["state"] == "failed"
    assert failed["detail"] == "Reading the job failed. Request a retry."
    assert caplog.messages.count("Reading the job failed (RuntimeError)") == 2
    assert "private job data" not in caplog.text
    assert practice.job_reads == 2
    assert not practice.calls

    retry = await practice.client.post(practice.url(session, "/report"))
    assert retry.json()["state"] == "judging"
    assert (await practice.result(session))["state"] == "ready"
    assert practice.job_reads == 3


async def test_short_claims_receive_a_low_score(practice: Practice) -> None:
    session = await practice.start(claims_only=True)
    await practice.finish(session)
    report = await practice.result(session)

    assert report["state"] == "ready"
    assert report["score"] == 0
    assert report["passed"] is False
    assert [(criterion["level"], criterion["quote"]) for criterion in report["criteria"]] == [
        (0, CLAIM),
        (0, CLAIM),
        (0, CLAIM),
    ]
