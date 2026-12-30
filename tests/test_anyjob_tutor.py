"""A lesson: every step it can take, what the learner is told, and that it has no score."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from typing import Any

import httpx
import pytest

from apps.api.main import app
from packages.core.db import get_session
from packages.interview.anyjob import sessions as rules
from packages.interview.anyjob.contracts import JobChoice, JobSnapshot, Skill
from packages.interview.anyjob.role_map import SkillsRead
from packages.interview.anyjob.snapshot import freeze
from packages.interview.anyjob.tutor import MAX_TRIES, LessonSummary, Progress, summarise
from packages.interview.anyjob.tutor_turn import TutorReply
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
NAMES = {skill.id: skill.name for skill in SKILLS}
START = Progress(("s1", "s2"))
ANSWER = "I would count again before I touch the sheet."
WELCOME = (
    "This is a lesson for Clerk. The round is: first interview. "
    "I describe a moment at work, and you say what you would do. "
)
FIRST_WORDS = WELCOME + "The count is off. What do you do?"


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
    summary = summarise(progress, NAMES)

    assert [item.skill for item in summary.without_help] == ["Skill 1"]
    assert [(item.skill, bool(item.note)) for item in summary.with_help] == [("Skill 2", True)]
    assert summary.not_yet == ()
    assert summary.not_reached == ("Skill 3",)
    assert summary.try_first == "Skill 2"
    assert "score" not in LessonSummary.model_fields
    assert summarise(None, NAMES).try_first == "Skill 1"


def test_a_skill_that_arrives_later_is_next_and_the_lesson_never_closes_early():
    progress = Progress(("s1",), is_whole=False).after("yes")
    assert progress.needs_more
    with pytest.raises(ValueError, match="still being read"):
        progress.after("yes")

    longer = progress.knowing(("s1", "s2"), is_whole=False)
    assert not longer.needs_more
    moved = longer.after("yes")
    assert (moved.step, moved.skill_id, moved.is_whole) == ("try", "s2", False)
    assert progress.knowing(("s1",), is_whole=True).after("yes").step == "close"
    assert progress.after("yes", is_time_up=True).step == "close"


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
        self.reads: list[tuple[str, ...]] = []
        self.replies: list[str] = ["The count is off. What do you do?"]

    async def complete(self, *_args: Any, **_kwargs: Any) -> str:
        raise AssertionError("a lesson must never reach the examiner")

    async def read_ahead(self, system: str, user: str, turns: list[str]) -> None:
        self.reads.append((user, *turns))

    async def stream(self, system: str, user: str, *, turns: Any = (), **_kwargs: Any):
        self.systems.append(system)
        self.sent.append((user, *turns))
        said = self.replies[len(self.sent) - 1]
        for start in range(0, len(said), 7):
            yield said[start : start + 7]


@pytest.fixture
def tutor() -> Tutor:
    return Tutor()


class JobReader:
    """Stands in for `read_in_order`. Once held, each skill waits to be let out."""

    def __init__(self) -> None:
        self.failures = 0
        self.arrivals: asyncio.Queue[int | None] | None = None
        self.goes_on = asyncio.Event()

    async def read(
        self, _provider: Any, _snapshot: JobSnapshot, tell: Any, first_question: Any
    ) -> None:
        if self.failures:
            self.failures -= 1
            raise LLMError("not today")
        if self.arrivals is None:
            tell(SkillsRead(NAMES, SKILLS, is_whole=True))
            await first_question()
            self.goes_on.set()
            return
        while (count := await self.arrivals.get()) is not None:
            tell(SkillsRead(NAMES, SKILLS[:count], is_whole=count == len(SKILLS)))
        raise LLMError("the rest could not be read")

    def hold(self) -> asyncio.Queue[int | None]:
        self.arrivals = asyncio.Queue()
        return self.arrivals


@pytest.fixture
def job_reads(monkeypatch) -> JobReader:
    reader = JobReader()
    monkeypatch.setattr(rules, "read_in_order", reader.read)
    return reader


@pytest.fixture
def open_sessions(tutor, job_reads) -> rules.Sessions:
    @asynccontextmanager
    async def opened():
        yield tutor

    return rules.Sessions(opened)


def lesson(mode: str = "learn", facts: tuple[str, ...] = (), **chosen: str) -> JobSnapshot:
    choice = JobChoice(**{"title": "Clerk", "mode": mode, **chosen})
    return freeze(choice, basis="title_only", description="", resume_lines=facts)


async def said(session: rules.Session, seq: int, text: str = "") -> str:
    words = "".join([piece async for piece in session.reply(seq, 0, text)])
    session.commit(seq, 0)
    return words


async def test_the_judgement_is_never_spoken_and_code_sets_the_step(open_sessions, tutor):
    tutor.replies.append(verdict("yes") + "You would count again. Now a van is late. What next?")
    session = await open_sessions.start(lesson(facts=("Ran the night desk for Ana",)))

    assert await said(session, 0) == FIRST_WORDS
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
    job_reads.failures = 1
    session = await open_sessions.start(lesson())
    with pytest.raises(LLMError, match="Reading the job failed"):
        await said(session, 0)

    words = [piece async for piece in session.reply(0, 1, "")]
    assert "".join(words) == FIRST_WORDS


async def test_a_lesson_starts_with_one_skill_and_reaches_later_ones_in_order(
    open_sessions, tutor, job_reads
):
    arrivals = job_reads.hold()
    tutor.replies += [verdict("yes") + "A van is late?", verdict("yes") + "Next skill?"]
    session = await open_sessions.start(lesson())
    assert session.view().detail == "Reading the job to choose your first skill."
    arrivals.put_nowait(1)
    async with asyncio.timeout(2):
        await said(session, 0)
        await asyncio.sleep(0)
        assert len(tutor.reads) == 1
        await said(session, 1, ANSWER)
    assert session.turns[-1].step == "transfer"
    assert [skill.id for skill in session.view().role_map.skills] == ["s1"]
    assert session.view().detail

    waiting = asyncio.create_task(said(session, 2, ANSWER))
    await asyncio.sleep(0.02)
    assert not waiting.done()
    assert len(tutor.sent) == 2
    assert len(tutor.reads) == 1
    arrivals.put_nowait(2)
    async with asyncio.timeout(2):
        assert await waiting == "Next skill?"

    assert (session.turns[-1].step, session.turns[-1].skill_id) == ("try", "s2")
    assert len({sent[0] for sent in tutor.sent}) == 1
    await open_sessions.end(session.id)


async def test_when_the_rest_cannot_be_read_the_lesson_teaches_what_it_has(
    open_sessions, tutor, job_reads
):
    arrivals = job_reads.hold()
    tutor.replies += [verdict("yes") + "A van is late?", verdict("yes") + "That is the lesson."]
    session = await open_sessions.start(lesson())
    arrivals.put_nowait(1)
    async with asyncio.timeout(2):
        await said(session, 0)
        await said(session, 1, ANSWER)
        arrivals.put_nowait(None)
        await said(session, 2, ANSWER)

    assert session.turns[-1].step == "close"
    assert session.view().detail == ""
    summary = open_sessions.finish(session)
    assert summary.not_reached == ("Skill 2", "Skill 3")


async def test_ending_a_lesson_frees_a_reply_that_waits_for_a_skill(open_sessions, job_reads):
    job_reads.hold()
    session = await open_sessions.start(lesson())
    words = session.reply(0, 0, "")
    assert await anext(words) == WELCOME
    waiting = asyncio.create_task(anext(words, "nothing"))
    await asyncio.sleep(0.02)
    await open_sessions.end(session.id)
    async with asyncio.timeout(2):
        assert await waiting == "nothing"


async def test_the_welcome_is_heard_while_the_first_skill_is_still_read(
    open_sessions, tutor, job_reads
):
    arrivals = job_reads.hold()
    session = await open_sessions.start(lesson())
    words = session.reply(0, 0, "")
    async with asyncio.timeout(2):
        assert await anext(words) == WELCOME
        assert tutor.sent == []
        session.commit(0, 0)
        arrivals.put_nowait(1)
        rest = "".join([piece async for piece in words])

    assert rest == "The count is off. What do you do?"
    assert session.turns[0].text == FIRST_WORDS
    assert session.said == ["The count is off. What do you do?"], "Qwen4 never wrote the welcome"
    await open_sessions.end(session.id)


async def test_the_other_skills_wait_until_the_first_question_is_written(open_sessions, job_reads):
    session = await open_sessions.start(lesson())
    words = session.reply(0, 0, "")
    async with asyncio.timeout(2):
        assert [await anext(words), await anext(words)] == [WELCOME, "The cou"]
        await asyncio.sleep(0.02)
        assert not job_reads.goes_on.is_set()
        _ = [piece async for piece in words]
        await job_reads.goes_on.wait()


async def test_the_other_skills_are_read_even_if_nobody_asks_for_a_question(
    open_sessions, job_reads, monkeypatch
):
    monkeypatch.setattr(rules, "FIRST_QUESTION_SECONDS", 0.01)
    await open_sessions.start(lesson())
    async with asyncio.timeout(2):
        await job_reads.goes_on.wait()


async def test_talking_over_the_welcome_leads_to_the_first_question(
    open_sessions, tutor, job_reads
):
    arrivals = job_reads.hold()
    tutor.replies.append(verdict("yes") + "A van is late?")
    session = await open_sessions.start(lesson())
    welcome = session.reply(0, 0, "")
    async with asyncio.timeout(2):
        await anext(welcome)
    session.commit(0, 0)
    await welcome.aclose()

    arrivals.put_nowait(1)
    async with asyncio.timeout(2):
        assert await said(session, 1, "Hello, I am ready.") == "The count is off. What do you do?"
        assert await said(session, 2, ANSWER) == "A van is late?"

    assert [turn.text for turn in session.turns[:2]] == [WELCOME.strip(), "Hello, I am ready."]
    assert [turn.step for turn in session.turns[::2]] == [None, "try", "transfer"]
    assert len(tutor.sent[0]) == 1, "nothing was asked yet, so nothing is judged"
    assert len(tutor.sent[1]) == 3
    await open_sessions.end(session.id)


async def test_a_reload_during_the_welcome_begins_the_lesson_again_once(open_sessions):
    session = await open_sessions.start(lesson())
    opening = session.reply(0, 0, "")
    welcome = await anext(opening)
    session.commit(0, 0)
    await opening.aclose()

    heard = session.resume_view().pending_reply.partial
    assert heard is not None and heard.text == welcome.strip()
    text = "".join([piece async for piece in session.reply(0, 1, "", resume_revision=0)])

    assert text.startswith(welcome)
    assert [turn.text for turn in session.turns] == [text.strip()]


async def test_a_reading_that_fails_after_the_welcome_can_be_tried_again(open_sessions, job_reads):
    job_reads.failures = 1
    session = await open_sessions.start(lesson())
    words = session.reply(0, 0, "")
    await anext(words)
    session.commit(0, 0)
    with pytest.raises(LLMError, match="Reading the job failed"):
        await anext(words)

    assert await said(session, 1, "Hello?") == "The count is off. What do you do?"
    assert session.next_seq == 2


async def test_a_tutor_that_says_nothing_after_the_welcome_is_an_error(open_sessions, tutor):
    tutor.replies = [""]
    session = await open_sessions.start(lesson())
    with pytest.raises(LLMError, match="The tutor said nothing"):
        await said(session, 0)
    assert session.turns == []


async def test_only_an_english_lesson_is_welcomed_and_never_an_interview(open_sessions, tutor):
    tutor.replies *= 2
    for snapshot in (lesson(language="Spanish"), lesson("interview")):
        session = await open_sessions.start(snapshot)
        words = [piece async for piece in session.reply(0, 0, "")]
        assert "".join(words) == "The count is off. What do you do?"
        await open_sessions.end(session.id)


async def test_the_notes_bound_the_moment_and_the_length(open_sessions, tutor):
    tutor.replies.append(verdict("yes") + "A van is late?")
    session = await open_sessions.start(lesson())
    await said(session, 0)
    await said(session, 1, ANSWER)

    decides = (
        "(the moment must be one where Skill 1 decides the outcome, "
        "and it must not be about these other skills: Skill 2; Skill 3)"
    )
    first, notes = tutor.sent[0][0], tutor.sent[1][-1]
    assert f"try for s1 Skill 1, in 60 words at most {decides}" in first
    assert (
        "if yes, transfer for s1 Skill 1, in 60 words at most, in a new moment you make up, "
        f"in another place and with another problem {decides}"
    ) in notes
    assert "if no, example for s1 Skill 1, in 80 words at most." in notes
    assert SKILLS[0].strong in notes


def test_the_next_skills_moment_is_told_only_when_no_new_moment_is_wanted():
    now, later = (
        one.model_copy(update={"situation": f"Moment of {one.id}."}) for one in SKILLS[:2]
    )
    names = {one.id: one.name for one in (now, later)}

    def notes(before: Progress) -> str:
        return TutorReply((now, later), names, before, answer=ANSWER).notes()

    last_try = notes(Progress(tuple(names), tries=MAX_TRIES))
    assert "if yes, transfer for s1" in last_try
    assert SKILLS[0].strong in last_try
    assert "Moment of" not in last_try, "the learner has heard it, or it belongs to the next skill"

    transferred = notes(Progress(tuple(names), step="transfer"))
    assert "Only for a step about s2: " in transferred
    assert "Moment of s2." in transferred and "Moment of s1." not in transferred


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

    monkeypatch.setattr(rules, "report_on", no_judge)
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

    comes_back = finished.pop("next")
    assert comes_back["skill"] == "Skill 2"
    assert date.fromisoformat(comes_back["on"]) == datetime.now().date() + timedelta(days=1)
    assert finished == {
        "state": "taught",
        "without_help": [{"skill": "Skill 1", "note": ""}],
        "with_help": [],
        "not_yet": [{"skill": "Skill 2", "note": ""}],
        "not_reached": ["Skill 3"],
        "try_first": "Skill 2",
    }
    assert again == [{**finished, "next": comes_back}] * 2
