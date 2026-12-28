"""A lesson: every step it can take, what the learner is told, and that it has no score."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest

from apps.api.main import app
from packages.core.db import get_session
from packages.interview.anyjob import sessions as rules
from packages.interview.anyjob.contracts import JobChoice, JobSnapshot, RoleMap, Skill
from packages.interview.anyjob.snapshot import freeze
from packages.interview.anyjob.tutor import LessonSummary, Progress, summarise
from packages.llm.prompts import ANY_JOB_TUTOR
from packages.llm.provider import LLMError

BASE = "/interview/any-job/sessions"
SKILLS = tuple(
    Skill(
        id=f"s{number}",
        name=f"Skill {number}",
        quote="",
        is_inferred=True,
        situation="The count does not match the sheet.",
        strong="Count again before changing the sheet.",
        mistake="Change the sheet to match the count.",
    )
    for number in range(1, 4)
)
START = Progress(("s1", "s2"))
ANSWER = "I would count again before I touch the sheet."


def walk(*shown: str) -> Progress:
    progress = START
    for one in shown:
        progress = progress.after(one)
    return progress


@pytest.mark.parametrize(
    ("shown", "step", "skill_id"),
    [
        ((), "try", "s1"),
        (("yes",), "transfer", "s1"),
        (("partly",), "hint", "s1"),
        (("no",), "example", "s1"),
        (("partly", "yes"), "transfer", "s1"),
        (("partly", "partly"), "example", "s1"),
        (("partly", "no"), "example", "s1"),
        (("no", "yes"), "transfer", "s1"),
        (("no", "partly"), "hint", "s1"),
        (("no", "no"), "example", "s1"),
        (("partly", "partly", "yes"), "transfer", "s1"),
        (("partly", "partly", "partly"), "try", "s2"),
        (("no", "partly", "partly"), "try", "s2"),
        (("no", "no", "no"), "try", "s2"),
        (("yes", "yes"), "try", "s2"),
        (("yes", "partly"), "try", "s2"),
        (("yes", "no"), "try", "s2"),
        (("yes", "yes", "yes", "yes"), "close", None),
        (("no", "no", "no", "no", "no", "no"), "close", None),
    ],
)
def test_each_answer_leads_to_one_step(shown, step, skill_id):
    progress = walk(*shown)
    assert (progress.step, progress.skill_id) == (step, skill_id)


@pytest.mark.parametrize("shown", ["yes", "partly", "no"])
def test_the_lesson_closes_when_the_time_is_up_and_stays_closed(shown):
    closed = START.after(shown, is_time_up=True)
    assert closed.step == "close"
    assert len(closed.outcomes) == 1
    assert closed.after("yes") is closed


@pytest.mark.parametrize(
    ("shown", "result", "was_not_carried"),
    [
        (("yes",), "without_help", False),
        (("yes", "yes"), "without_help", False),
        (("yes", "no"), "without_help", True),
        (("partly", "yes"), "with_help", False),
        (("partly", "yes", "partly"), "with_help", True),
        (("partly", "yes", "yes"), "without_help", False),
        (("no", "no", "no"), "not_yet", False),
        (("partly",), "not_yet", False),
    ],
)
def test_the_best_a_learner_showed_is_kept(shown, result, was_not_carried):
    (outcome,) = walk(*shown).outcomes
    assert (outcome.result, outcome.was_not_carried) == (result, was_not_carried)


def test_the_summary_starts_next_time_at_the_weakest_skill():
    progress = Progress(("s1", "s2", "s3"))
    for shown in ("yes", "yes", "no", "yes", "no"):
        progress = progress.after(shown)
    summary = summarise(progress, SKILLS)

    assert [item.skill for item in summary.without_help] == ["Skill 1"]
    assert [(item.skill, bool(item.note)) for item in summary.with_help] == [("Skill 2", True)]
    assert summary.not_yet == ()
    assert summary.not_reached == ("Skill 3",)
    assert summary.try_first == "Skill 2"
    assert "score" not in LessonSummary.model_fields
    assert summarise(None, SKILLS).try_first == "Skill 1"


def verdict(shown: str, quote: str = "count again") -> str:
    return "@@ " + json.dumps({"shown": shown, "quote": quote}) + "\n"


class Tutor:
    """Streams canned replies in small pieces and keeps what it was sent."""

    name = "ollama"
    model = "fake"
    base_url = "http://127.0.0.1:1"

    def __init__(self) -> None:
        self.systems: list[str] = []
        self.sent: list[tuple[str, ...]] = []
        self.replies: list[str] = ["The count is off. What do you do?"]

    async def complete(self, *_args: Any, **_kwargs: Any) -> str:
        raise AssertionError("a lesson must never reach the examiner")

    async def stream(self, system: str, user: str, *, turns: Any = (), **_kwargs: Any):
        self.systems.append(system)
        self.sent.append((user, *turns))
        said = self.replies[len(self.sent) - 1]
        for start in range(0, len(said), 7):
            yield said[start : start + 7]


@pytest.fixture
def tutor() -> Tutor:
    return Tutor()


@pytest.fixture
def job_reads(monkeypatch) -> list[str]:
    """What reading the job does each time: fail, or give the skills."""
    outcomes: list[str] = []

    async def read_map(_provider: Any, snapshot: JobSnapshot) -> RoleMap:
        if outcomes and outcomes.pop(0) == "fail":
            raise LLMError("not today")
        return RoleMap(snapshot_id=snapshot.id, skills=SKILLS)

    monkeypatch.setattr(rules, "make_map", read_map)
    return outcomes


@pytest.fixture
def open_sessions(tutor, job_reads) -> rules.Sessions:
    @asynccontextmanager
    async def opened():
        yield tutor

    return rules.Sessions(opened)


def lesson(mode: str = "learn", facts: tuple[str, ...] = ()) -> JobSnapshot:
    choice = JobChoice(title="Clerk", mode=mode)
    return freeze(choice, basis="title_only", description="", resume_lines=facts)


async def said(session: rules.Session, seq: int, text: str = "") -> str:
    words = "".join([piece async for piece in session.reply(seq, 0, text)])
    session.commit(seq, 0)
    return words


async def test_the_judgement_is_never_spoken_and_code_sets_the_step(open_sessions, tutor):
    tutor.replies.append(verdict("yes") + "You would count again. Now a van is late. What next?")
    session = await open_sessions.start(lesson(facts=("Ran the night desk for Ana",)))

    assert await said(session, 0) == "The count is off. What do you do?"
    assert await said(session, 1, ANSWER) == "You would count again. Now a van is late. What next?"

    first, last = session.turns[0], session.turns[-1]
    assert (first.move, first.step, first.skill_id) == ("open", "try", "s1")
    assert (last.step, last.skill_id, last.because) == ("transfer", "s1", "count again")
    assert set(tutor.systems) == {ANY_JOB_TUTOR.text}
    assert "night desk" not in tutor.sent[0][0]
    assert "if yes, transfer for s1 Skill 1" in tutor.sent[1][-1]
    assert "if partly, hint for s1 Skill 1" in tutor.sent[1][-1]
    assert "if no, example for s1 Skill 1" in tutor.sent[1][-1]


@pytest.mark.parametrize(
    "bad",
    [
        "Well done. Here is a new moment.",
        verdict("great") + "Well done.",
        verdict("yes", "words nobody said") + "Well done.",
        '@@ {"shown": "yes", "quo',
        '@@ {"quote": "count again"}\nWell done.',
    ],
)
async def test_a_judgement_that_cannot_be_used_counts_as_partly(open_sessions, tutor, bad):
    tutor.replies += [bad, verdict("yes") + "What would you check first?"]
    session = await open_sessions.start(lesson())
    await said(session, 0)

    assert await said(session, 1, ANSWER) == "What would you check first?"
    assert session.turns[-1].step == "hint"
    assert "counts as partly. Next step: hint for s1" in tutor.sent[2][-1]


async def test_a_dropped_revision_leaves_the_lesson_where_it_was(open_sessions, tutor):
    tutor.replies += [verdict("yes") + "Now a van is late.", verdict("no", "") + "Mia counted."]
    session = await open_sessions.start(lesson())
    await said(session, 0)
    _ = [piece async for piece in session.reply(1, 0, ANSWER)]
    _ = [piece async for piece in session.reply(1, 1, f"{ANSWER} No, I would change the sheet.")]
    session.commit(1, 1)

    assert session.progress is not None
    assert session.progress.step == "example"
    assert [outcome.result for outcome in session.progress.outcomes] == ["not_yet"]


async def test_a_lesson_that_could_not_read_the_job_begins_on_the_second_try(
    open_sessions, job_reads
):
    job_reads.append("fail")
    session = await open_sessions.start(lesson())
    with pytest.raises(LLMError, match="Reading the job failed"):
        await said(session, 0)

    words = [piece async for piece in session.reply(0, 1, "")]
    assert "".join(words) == "The count is off. What do you do?"


async def test_a_mode_switch_starts_fresh(open_sessions, tutor):
    tutor.replies += [verdict("no", "") + "Mia counted. Try again?", "Who are you?"]
    taught = await open_sessions.start(lesson())
    await said(taught, 0)
    await said(taught, 1, ANSWER)
    await open_sessions.end(taught.id)

    interview = await open_sessions.start(lesson("interview"))
    assert interview.snapshot.id != taught.snapshot.id
    assert (interview.progress, interview.turns, interview.said) == (None, [], [])
    await said(interview, 0)
    assert tutor.systems[-1] != ANY_JOB_TUTOR.text
    assert interview.turns[-1].step is None
    with pytest.raises(rules.NoSuchSession):
        open_sessions.get(taught.id)


async def test_a_lesson_cannot_be_scored(open_sessions, tutor, monkeypatch):
    async def no_judge(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("the examiner was called")

    monkeypatch.setattr(rules, "judge", no_judge)
    tutor.replies += [
        verdict("yes") + "A van is late. What now?",
        verdict("yes") + "Next skill. What now?",
        verdict("no", "") + "Mia counted. Your turn?",
    ]
    app.dependency_overrides[rules.get_sessions] = lambda: open_sessions
    app.dependency_overrides[get_session] = lambda: None
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 1))
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            begun = await client.post(BASE, json={"title": "Clerk", "mode": "learn"})
            here = f"{BASE}/{begun.json()['id']}"
            for seq in range(4):
                asked = {"seq": seq, "revision": 0, "text": ANSWER if seq else ""}
                await client.post(f"{here}/replies", json=asked)
                await client.post(f"{here}/replies/{seq}/0/commit")
            finished = (await client.post(f"{here}/finish")).json()
            again = [
                (await client.get(f"{here}/report")).json(),
                (await client.post(f"{here}/report")).json(),
            ]
    finally:
        app.dependency_overrides.clear()

    assert finished == {
        "state": "taught",
        "without_help": [{"skill": "Skill 1", "note": ""}],
        "with_help": [],
        "not_yet": [{"skill": "Skill 2", "note": ""}],
        "not_reached": ["Skill 3"],
        "try_first": "Skill 2",
    }
    assert again == [finished, finished]
