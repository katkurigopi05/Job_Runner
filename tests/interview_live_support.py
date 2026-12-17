"""Fakes and helpers shared by the live interview's tests.

The transcriber and the clock are route dependencies, replaced by `open_live`:
a transcriber that returns a fixed `FinalTranscript` (or None, for a typed
answer) and a clock the test moves instead of sleeping. `ScriptedProvider`
stands in for Kaggle, so no test reaches a model.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa
from httpx import AsyncClient, Response

from apps.api.main import app
from apps.api.routers import interview_live
from packages.core.models import Application, Candidate, Posting, Profile, Project, Resume, User
from packages.core.models_interview import InterviewPlan, InterviewRound
from packages.core.models_interview_live import InterviewLiveTurn
from packages.interview.live.contracts import FinalTranscript, get_transcriber

BASE = "/interview/live"
T0 = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
#: A résumé line no question, prompt or log may ever contain.
SECRET_RESUME_LINE = "Led the Zebracorn ledger migration for Quillfeather Bank"


@dataclass
class FakeClock:
    now: datetime = T0

    def advance(self, seconds: float) -> None:
        self.now = self.now + timedelta(seconds=seconds)


class Gate:
    """Holds the transcriber's final pass until the test releases it.

    `finalize` runs in a worker thread (`asyncio.to_thread`), so the gate is a
    pair of thread events: `all_in` once `waiting` calls have arrived, and
    `release`, which lets them all go on.
    """

    def __init__(self, waiting: int = 1) -> None:
        self.waiting = waiting
        self.arrived = 0
        self._count = threading.Lock()
        self.all_in = threading.Event()
        self.release = threading.Event()

    def pass_through(self) -> None:
        with self._count:
            self.arrived += 1
            if self.arrived >= self.waiting:
                self.all_in.set()
        if not self.release.wait(10):
            raise TimeoutError("the test never released the transcriber")

    async def wait_for_all(self) -> None:
        assert await asyncio.to_thread(self.all_in.wait, 10), "finalize never reached the gate"


@dataclass
class FakeTranscriber:
    finals: dict[uuid.UUID, FinalTranscript] = field(default_factory=dict)
    finalized: list[tuple[uuid.UUID, uuid.UUID]] = field(default_factory=list)
    discarded: list[tuple[uuid.UUID, uuid.UUID]] = field(default_factory=list)
    #: Finalize raises this many times first, keeping the audio, as a decoder error would.
    failures: int = 0
    #: When set, finalize waits here, so a test can act while an answer is transcribed.
    gate: Gate | None = None

    def append(self, session_id: uuid.UUID, answer_id: uuid.UUID, seq: int, pcm: bytes) -> Any:
        raise AssertionError("the engine never appends audio")

    def finalize(self, session_id: uuid.UUID, answer_id: uuid.UUID) -> FinalTranscript | None:
        self.finalized.append((session_id, answer_id))
        if self.gate is not None:
            self.gate.pass_through()
        if self.failures:
            self.failures -= 1
            raise RuntimeError("decoder failed on zebracornflakes")
        return self.finals.pop(answer_id, None)

    def discard(self, session_id: uuid.UUID, answer_id: uuid.UUID) -> None:
        self.discarded.append((session_id, answer_id))

    def ready(self) -> tuple[str, bool]:
        return "base.en", False


@dataclass
class Live:
    client: AsyncClient
    clock: FakeClock
    transcriber: FakeTranscriber
    maker: Any


@asynccontextmanager
async def open_live(client: AsyncClient, maker: Any) -> AsyncIterator[Live]:
    """The app with the fake transcriber and clock; the live tables emptied afterwards."""
    clock, transcriber = FakeClock(), FakeTranscriber()
    app.dependency_overrides[get_transcriber] = lambda: transcriber
    app.dependency_overrides[interview_live.current_time] = lambda: clock.now
    try:
        yield Live(client, clock, transcriber, maker)
    finally:
        app.dependency_overrides.pop(get_transcriber, None)
        app.dependency_overrides.pop(interview_live.current_time, None)
        async with maker() as session:
            await session.execute(sa.text("DELETE FROM interview_live_sessions"))
            await session.commit()


class ScriptedProvider:
    """A provider that answers with a fixed reply (or raises it) and records each prompt."""

    name = "scripted"
    model = None

    def __init__(self, reply: str | Exception) -> None:
        self.reply = reply
        self.prompts: list[tuple[str, str]] = []

    async def complete(
        self, system: str, user: str, *, max_tokens: int = 1024, temperature: float = 0.2
    ) -> str:
        self.prompts.append((system, user))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply

    async def complete_json(self, system: str, user: str, schema: Any) -> Any:
        raise AssertionError("not used")


# --------------------------------------------------------------------------
# Requests
# --------------------------------------------------------------------------


async def create(live: Live, **config: Any) -> dict[str, Any]:
    response = await live.client.post(
        f"{BASE}/sessions", json={"interview_type": "behavioral", **config}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def started(live: Live, **config: Any) -> str:
    session_id = (await create(live, **config))["id"]
    response = await live.client.post(f"{BASE}/sessions/{session_id}/start")
    assert response.status_code == 200, response.text
    return session_id


async def next_turn(live: Live, session_id: str) -> dict[str, Any]:
    response = await live.client.post(f"{BASE}/sessions/{session_id}/next")
    assert response.status_code == 200, response.text
    return response.json()


async def finalize(
    live: Live,
    session_id: str,
    question_seq: int,
    text: str | None = None,
    answer_id: uuid.UUID | None = None,
) -> Response:
    return await live.client.post(
        f"{BASE}/sessions/{session_id}/answers/{answer_id or uuid.uuid4()}/finalize",
        json={"question_seq": question_seq, "text": text},
    )


async def session_view(live: Live, session_id: str) -> dict[str, Any]:
    response = await live.client.get(f"{BASE}/sessions/{session_id}")
    assert response.status_code == 200, response.text
    return response.json()


def strong(question: str) -> str:
    """An answer the rules read as strong: long, on topic, every STAR part present."""
    return (
        f"{question} When I was at my last job our team faced exactly this. My goal was to "
        "fix it properly. I traced the problem, I wrote a plan, I built the tooling and I "
        "tested every step with the team. As a result, failures dropped by 80% within two "
        "months and we shipped every week."
    )


def error_code(response: Response) -> str:
    return response.json()["error"]["code"]


async def count_turns(live: Live, session_id: str) -> int:
    async with live.maker() as session:
        query = sa.select(sa.func.count()).where(
            InterviewLiveTurn.session_id == uuid.UUID(session_id)
        )
        return int(await session.scalar(query))


# --------------------------------------------------------------------------
# The owner's material
# --------------------------------------------------------------------------


async def owner_material(live: Live) -> dict[str, uuid.UUID]:
    """A résumé with a line no question may quote, two projects and a saved plan."""
    async with live.maker() as session:
        user = User(email=f"owner-{uuid.uuid4().hex[:6]}@example.com")
        session.add(user)
        await session.flush()
        candidate = Candidate(user_id=user.id, name="Test Owner", email=user.email)
        session.add(candidate)
        await session.flush()
        profile = Profile(candidate_id=candidate.id, label="default")
        resume = Resume(
            candidate_id=candidate.id,
            storage_ref="resumes/test.txt",
            parsed_json={"sections": {"experience": [SECRET_RESUME_LINE], "skills": ["Python"]}},
        )
        public = Project(
            candidate_id=candidate.id,
            external_id="1",
            name="ledger-lens",
            url="https://example.com/1",
            description="Quillfeather internals",
        )
        private = Project(
            candidate_id=candidate.id,
            external_id="2",
            name="hidden-repo",
            url="https://example.com/2",
            is_private=True,
        )
        session.add_all([profile, resume, public, private])
        await session.flush()
        application = Application(
            candidate_id=candidate.id,
            profile_id=profile.id,
            url="https://example.com/job",
            ats="greenhouse",
            status="queued",
        )
        session.add(application)
        await session.flush()
        round_ = InterviewRound(application_id=application.id)
        session.add(round_)
        await session.flush()
        plan = InterviewPlan(
            round_id=round_.id,
            request_id=uuid.uuid4(),
            inputs={},
            status="ready",
            progress={"plan": {"questions": ["Why did you choose Postgres for the queue?"]}},
        )
        session.add(plan)
        await session.commit()
        return {"resume": resume.id, "plan": plan.id, "application": application.id}


POSTING_TITLE = "Senior Platform Engineer"
POSTING_DESCRIPTION = (
    "You will own our Kafka ingestion pipeline and its on-call rotation. Visa sponsorship "
    "is available. The salary range is $150,000 to $180,000. Work authorization required."
)


async def owner_material_with_posting(
    live: Live, description: str | None = POSTING_DESCRIPTION, *, title: str = POSTING_TITLE
) -> dict[str, uuid.UUID]:
    """The owner's material, its application now pointing at a posting."""
    ids = await owner_material(live)
    async with live.maker() as session:
        row = Posting(url="https://example.com/job", title=title, description_raw=description)
        session.add(row)
        await session.flush()
        application = await session.get(Application, ids["application"])
        assert application is not None
        application.posting_id = row.id
        await session.commit()
    return ids
