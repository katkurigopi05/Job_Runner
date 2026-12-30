"""What was shown for each job so far, when it comes back, and what is worth doing today.

Nothing here is stored. It is worked out from the saved practices and the sealed exams
each time, so deleting one also takes back everything it said. No model is asked.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from itertools import pairwise
from typing import Literal
from uuid import UUID

from packages.interview.anyjob.contracts import (
    CandidateTurn,
    Frozen,
    InterviewerTurn,
    JobSnapshot,
    Mode,
    Skill,
)
from packages.interview.anyjob.exam_contracts import SealedExam
from packages.interview.anyjob.judge import Criterion, Report
from packages.interview.anyjob.practice_records import PracticeRecord
from packages.interview.anyjob.tutor import LessonSummary, TaughtSkill

#: `alone` is the only one that counts as known.
Standing = Literal["not_yet", "partly", "helped", "alone"]
Kind = Literal["recall", "weak", "new"]

#: Days until a skill comes back, after each unaided success in a row. The steps are the
#: brief's starting guess, to be judged by what is still known after them.
SPACING_DAYS = (2, 7, 21, 60)
HELPED_DAYS, MISSED_DAYS = 2, 1
#: Five to ten minutes of talk.
QUESTIONS_A_DAY = 3
#: Moments kept for each skill, so the next question is a new one.
MAX_ASKED = 4
MAX_ASKED_CHARS = 300

_WEAKEST_FIRST: tuple[Standing | None, ...] = ("not_yet", "partly", "helped", None, "alone")
_WHY_WEAK: Mapping[Standing | None, str] = {
    "not_yet": "Your last answer did not show it yet.",
    "partly": "Your last answer showed only part of it.",
    "helped": "You needed help with it last time.",
    None: "You have not practised this yet.",
    "alone": "You can do this one. It is the longest since you practised it.",
}
_WORD = re.compile(r"[^\W_]+")
_SMALL_WORDS = frozenset(
    ("a", "an", "and", "at", "for", "in", "of", "on", "or", "the", "to", "with")
)
#: "safe" and "safely" begin alike, and so do "isolation" and "isolating".
_STEM_CHARS = 4
_MIN_SHARED = 0.75


class Attempt(Frozen):
    """What one practice showed of one skill."""

    practice_id: UUID
    on: date
    mode: Mode
    standing: Standing
    #: The person's own words, copied from their answer. Empty when none were quoted.
    quote: str = ""


def due_on(attempts: Sequence[Attempt], *, interview_on: date | None = None) -> date | None:
    """The day a skill comes back: later after each success alone, soon after a miss.

    A success before the skill was due proves nothing new, so the same day's second try
    does not move it.
    """
    step, due = 0, None
    for one in attempts:
        if one.standing == "alone":
            if due is None or one.on >= due:
                step = min(step + 1, len(SPACING_DAYS))
                due = one.on + timedelta(days=SPACING_DAYS[step - 1])
        else:
            step = 0
            days = MISSED_DAYS if one.standing == "not_yet" else HELPED_DAYS
            due = one.on + timedelta(days=days)
    if due is None or interview_on is None:
        return due
    day_before = interview_on - timedelta(days=1)
    return min(due, day_before) if day_before > attempts[-1].on else due


@dataclass(frozen=True)
class RememberedSkill:
    skill: Skill
    #: Oldest first.
    attempts: tuple[Attempt, ...] = ()
    #: The moments already used for it, newest first.
    asked: tuple[str, ...] = ()
    interview_on: date | None = None

    @property
    def standing(self) -> Standing | None:
        return self.attempts[-1].standing if self.attempts else None

    @property
    def last_on(self) -> date | None:
        return self.attempts[-1].on if self.attempts else None

    @property
    def due_on(self) -> date | None:
        return due_on(self.attempts, interview_on=self.interview_on)


@dataclass(frozen=True)
class JobMemory:
    key: str
    #: The job as it was last practised.
    job: JobSnapshot
    last_on: date
    skills: tuple[RememberedSkill, ...]
    interview_on: date | None = None


@dataclass(frozen=True)
class TodayItem:
    skill: RememberedSkill
    kind: Kind
    #: Said to the person, so they can disagree with the choice.
    why: str


@dataclass(frozen=True)
class _Seen:
    """A practice or an exam, read the same way."""

    id: UUID
    at: datetime
    job: JobSnapshot
    skills: tuple[Skill, ...]
    #: By the skill's name in that practice.
    shown: Mapping[str, tuple[Standing, str]] = field(default_factory=dict)
    #: By the skill's ID in that practice, oldest first.
    asked: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


def job_key(job: JobSnapshot) -> str:
    """The same work has the same key, whatever the round, the minutes or the mode."""

    def plain(text: str) -> str:
        return " ".join(text.casefold().split())

    body = [plain(job.title), plain(job.level), plain(job.employer)]
    body += [plain(passage.text) for passage in job.passages]
    return hashlib.sha256(json.dumps(body, ensure_ascii=False).encode()).hexdigest()[:16]


def _stems(text: str) -> frozenset[str]:
    words = (word for word in _WORD.findall(text.casefold()) if word not in _SMALL_WORDS)
    return frozenset(word[:_STEM_CHARS] for word in words)


def _is_mostly(one: frozenset[str], other: frozenset[str]) -> bool:
    return len(one & other) >= max(1, _MIN_SHARED * min(len(one), len(other)))


def _is_same_need(known: Skill, found: Skill) -> bool:
    """A job is read afresh each time, and one need comes back under other words.

    Two skills joined by mistake would share their marks, and one kept twice is only
    asked twice. So a doubt keeps them apart.
    """
    mine, theirs = _stems(known.name), _stems(found.name)
    shared = len(mine & theirs)
    if known.passage_id is not None and known.passage_id == found.passage_id:
        return shared >= 1 and _is_mostly(_stems(known.quote), _stems(found.quote))
    return shared >= 2 and _is_mostly(mine, theirs)


def _match(skills: Sequence[Skill], known: Sequence[RememberedSkill]) -> list[int | None]:
    """For each skill, where it is already known. One known skill is matched at most once."""
    places: list[int | None] = [None] * len(skills)
    free = set(range(len(known)))
    exact = {one.skill.name.casefold(): at for at, one in enumerate(known)}
    for index, skill in enumerate(skills):
        at = exact.get(skill.name.casefold())
        if at in free:
            places[index] = at
            free.discard(at)
    for index, skill in enumerate(skills):
        if places[index] is None:
            at = next((at for at in sorted(free) if _is_same_need(known[at].skill, skill)), None)
            if at is not None:
                places[index] = at
                free.discard(at)
    return places


def _of_lesson(summary: LessonSummary) -> dict[str, tuple[Standing, str]]:
    def having(items: Iterable[TaughtSkill], standing: Standing) -> dict[str, tuple[Standing, str]]:
        # A note says the skill was not carried to a new moment, so it is not known alone.
        return {
            item.skill: ("helped" if item.note and standing == "alone" else standing, "")
            for item in items
        }

    return {
        **having(summary.without_help, "alone"),
        **having(summary.with_help, "helped"),
        **having(summary.not_yet, "not_yet"),
    }


def _of_report(report: Report) -> dict[str, tuple[Standing, str]]:
    levels: tuple[Standing, ...] = ("not_yet", "partly", "partly", "alone", "alone")
    return {one.skill: (levels[one.level], one.quote) for one in report.criteria}


def _shown(report: Report | LessonSummary | None) -> dict[str, tuple[Standing, str]]:
    if isinstance(report, LessonSummary):
        return _of_lesson(report)
    return _of_report(report) if report is not None else {}


def _asked(turns: Iterable[InterviewerTurn | CandidateTurn]) -> dict[str, tuple[str, ...]]:
    """The moments a skill was asked in. A hint or an example is not a new one."""
    asked: dict[str, tuple[str, ...]] = {}
    for turn in turns:
        if not isinstance(turn, InterviewerTurn) or turn.skill_id is None:
            continue
        is_moment = turn.step in ("try", "transfer") or (
            turn.step is None and turn.move in ("open", "change")
        )
        if is_moment:
            before = asked.get(turn.skill_id, ())
            # What is said first is about the last answer. The moment comes after it.
            asked[turn.skill_id] = (*before, turn.text[-MAX_ASKED_CHARS:])
    return asked


def _hinted(turns: Iterable[InterviewerTurn | CandidateTurn]) -> set[str]:
    """Skills an interviewer hinted at. A lesson's own result already counts its help."""
    return {
        turn.skill_id
        for turn in turns
        if isinstance(turn, InterviewerTurn)
        and turn.step is None
        and turn.move == "hint"
        and turn.skill_id is not None
    }


def _quoted(turns: Sequence[InterviewerTurn | CandidateTurn]) -> dict[str, str]:
    """A lesson keeps no quote in its summary. The reply after an answer holds it."""
    replies = [turn for turn in turns if isinstance(turn, InterviewerTurn)]
    return {
        question.skill_id: reply.because
        for question, reply in pairwise(replies)
        if question.skill_id is not None and reply.because
    }


def _from_practice(record: PracticeRecord) -> _Seen:
    practice = record.practice
    quotes = _quoted(practice.turns)
    by_name = {skill.name: quotes.get(skill.id, "") for skill in record.skills}
    hinted = _hinted(practice.turns)
    helped = {skill.name for skill in record.skills if skill.id in hinted}
    return _Seen(
        id=record.id,
        at=practice.ended_at or practice.started_at,
        job=practice.job,
        skills=record.skills,
        shown={
            name: (
                "helped" if standing == "alone" and name in helped else standing,
                quote or by_name.get(name, ""),
            )
            for name, (standing, quote) in _shown(practice.report).items()
        },
        asked=_asked(practice.turns),
    )


def _examined(criterion: Criterion, situation: str) -> Skill:
    """An exam keeps no skill list. Its rubric was written from one, word for word."""

    def after_label(level: int) -> str:
        return criterion.levels[level].partition(": ")[2]

    return Skill(
        id=criterion.skill_id,
        name=criterion.name,
        quote="",
        is_inferred=True,
        situation=situation,
        strong=after_label(3),
        mistake=after_label(0),
    )


def _from_exam(exam: SealedExam) -> _Seen:
    tasks = {task.skill_id: task for task in exam.spec.tasks}
    return _Seen(
        id=exam.id,
        at=exam.ended_at,
        job=exam.spec.job,
        skills=tuple(
            _examined(one, tasks[one.skill_id].situation) for one in exam.spec.rubric.criteria
        ),
        shown=_shown(exam.report),
        asked={
            skill_id: (f"{task.situation} {task.change}"[:MAX_ASKED_CHARS],)
            for skill_id, task in tasks.items()
        },
    )


def _add(memory: JobMemory, seen: _Seen, on: date) -> JobMemory:
    skills = list(memory.skills)
    for skill, at in zip(seen.skills, _match(seen.skills, memory.skills), strict=True):
        before = RememberedSkill(skill) if at is None else skills[at]
        found = seen.shown.get(skill.name)
        attempts = before.attempts
        if found is not None:
            standing, quote = found
            attempts = (
                *attempts,
                Attempt(
                    practice_id=seen.id, on=on, mode=seen.job.mode, standing=standing, quote=quote
                ),
            )
        asked = (*reversed(seen.asked.get(skill.id, ())), *before.asked)[:MAX_ASKED]
        after = replace(before, attempts=attempts, asked=asked)
        if at is None:
            skills.append(after)
        else:
            skills[at] = after
    return replace(memory, job=seen.job, last_on=on, skills=tuple(skills))


def remember(
    records: Iterable[PracticeRecord],
    exams: Iterable[SealedExam] = (),
    *,
    interview_dates: Mapping[str, date] | None = None,
) -> list[JobMemory]:
    """One memory for each job, the last practised first. Jobs never share a skill."""
    dates = interview_dates or {}
    seen = [*map(_from_practice, records), *map(_from_exam, exams)]
    memories: dict[str, JobMemory] = {}
    for one in sorted(seen, key=lambda one: one.at):
        key, on = job_key(one.job), one.at.astimezone().date()
        memories[key] = _add(memories.pop(key, JobMemory(key, one.job, on, ())), one, on)
    return [
        replace(
            memory,
            interview_on=dates.get(memory.key),
            skills=tuple(
                replace(skill, interview_on=dates.get(memory.key)) for skill in memory.skills
            ),
        )
        for memory in reversed(memories.values())
    ]


def _day(day: date) -> str:
    return f"{day.day} {day:%B}"


def _recall(skills: Sequence[RememberedSkill], today: date) -> TodayItem | None:
    """What was managed once and has been due for longest, or will be due first.

    A skill that was missed has nothing to recall. It is a weak one.
    """
    managed = [
        (one.due_on, one.last_on, one)
        for one in skills
        if one.due_on and one.last_on and one.standing in ("alone", "helped")
    ]
    if not managed:
        return None
    due, last, skill = min(managed, key=lambda one: one[0])
    if due > today:
        why = f"Nothing is due today. This comes back first, on {_day(due)}."
        return TodayItem(skill, "recall", why)
    begins = "Due today." if due == today else f"Due since {_day(due)}."
    return TodayItem(skill, "recall", f"{begins} You last practised it on {_day(last)}.")


def _longest_ago(skill: RememberedSkill) -> date:
    return skill.last_on or date.min


def weakness(skill: RememberedSkill) -> tuple[int, date]:
    """The weakest skill sorts first, and among equals the one practised longest ago."""
    return _WEAKEST_FIRST.index(skill.standing), _longest_ago(skill)


def _weak(skills: Sequence[RememberedSkill]) -> TodayItem:
    skill = min(skills, key=weakness)
    return TodayItem(skill, "weak", _WHY_WEAK[skill.standing])


def _new(skills: Sequence[RememberedSkill]) -> TodayItem | None:
    known = [one for one in skills if one.standing == "alone"]
    if not known:
        return None
    why = "You can do this. Today it comes in a new situation."
    return TodayItem(min(known, key=_longest_ago), "new", why)


def plan_today(memory: JobMemory, today: date) -> tuple[TodayItem, ...]:
    """Up to three different skills: one due, one weak, and one known in a new situation.

    Where one of these does not exist yet, the next weakest skill takes its place.
    """
    items: tuple[TodayItem, ...] = ()
    for pick in (lambda left: _recall(left, today), _weak, _new, _weak, _weak):
        taken = [item.skill for item in items]
        left = [one for one in memory.skills if one not in taken]
        item = pick(left) if left and len(items) < QUESTIONS_A_DAY else None
        items = (*items, item) if item is not None else items
    return items
