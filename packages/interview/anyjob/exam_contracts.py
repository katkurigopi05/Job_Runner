"""What an exam fixes before it starts, and what is kept once it is over.

An exam is a practice round that nobody can soften: the skills, weights, pass mark,
time and situations are fixed first, nothing about them is shown early, and the
result is stored before anyone sees it.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from packages.interview.anyjob.contracts import (
    CandidateTurn,
    Frozen,
    InterviewerTurn,
    JobSnapshot,
    Move,
)
from packages.interview.anyjob.judge import Report, Rubric

#: Each skill gets its situation, then one change to it. Everyone is asked the same.
QUESTIONS_PER_SKILL = 2
#: Every move but `hint`.
EXAM_MOVES: tuple[Move, ...] = ("open", "probe", "clarify", "challenge", "change", "close")

ExamState = Literal["preparing", "ready", "running", "paused", "grading", "sealed", "failed"]
Fault = Literal["model", "voice", "listener", "page"]
EndedBy = Literal["finished", "time", "stopped"]


def digest_of(body: object) -> str:
    canonical = json.dumps(body, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


class ExamTask(Frozen):
    """One skill's situation, said word for word. Hidden from the page until it is asked."""

    skill_id: str
    situation: str = Field(min_length=10, max_length=400)
    #: The same question in simpler words, for someone who did not follow it.
    plain: str = Field(min_length=10, max_length=400)
    #: What is different in the second question: "Your colleague has just gone home ill."
    change: str = Field(min_length=10, max_length=300)


class ExamSpec(Frozen):
    """Everything fixed before the first question, the examiner's words included.

    No model speaks during an exam, so nothing said in it can hint, praise or be talked
    round, and everyone is asked the same.
    """

    version: Literal[1] = 1
    job: JobSnapshot
    rubric: Rubric
    welcome: str = Field(min_length=2, max_length=400)
    closing: str = Field(min_length=2, max_length=400)
    #: In the order they are asked, one for each skill in the rubric.
    tasks: tuple[ExamTask, ...] = Field(min_length=1)
    #: The sealed exam this one repeats: the same rubric, new situations.
    repeat_of: uuid.UUID | None = None

    @model_validator(mode="after")
    def _covers_the_rubric(self) -> Self:
        if self.rubric.snapshot_id != self.job.id:
            raise ValueError("The rubric is for another job.")
        asked = sorted(task.skill_id for task in self.tasks)
        if asked != sorted(criterion.skill_id for criterion in self.rubric.criteria):
            raise ValueError("Every skill in the rubric needs exactly one situation.")
        return self

    @property
    def id(self) -> str:
        body = self.model_dump(mode="json")
        body["rubric"]["critical_skills"] = sorted(self.rubric.critical_skills)
        return digest_of(body)


class ExamSkill(Frozen):
    name: str
    weight: int
    is_must_pass: bool


class ExamBrief(Frozen):
    """What the page may show before the result is sealed: no situation, no good answer."""

    spec_id: str
    minutes: int
    pass_mark: int
    skills: tuple[ExamSkill, ...]
    rules: tuple[str, ...]


class Disruption(Frozen):
    """A fault that stopped the clock. It is never the candidate's mistake."""

    kind: Fault
    #: Exam seconds already used when it began, and how long it lasted.
    at_s: float = Field(ge=0)
    lasted_s: float = Field(ge=0)


class SealedExam(Frozen):
    """A finished exam. Written once, before the page can show it, and never changed."""

    format: Literal["jobrunner.exam"] = "jobrunner.exam"
    version: Literal[1] = 1
    id: uuid.UUID
    spec: ExamSpec
    started_at: AwareDatetime
    ended_at: AwareDatetime
    ended_by: EndedBy
    #: Without the time lost to faults.
    used_s: float = Field(ge=0)
    disruptions: tuple[Disruption, ...] = ()
    turns: tuple[InterviewerTurn | CandidateTurn, ...]
    report: Report
    #: Which model and prompt graded it.
    graded_by: str

    @model_validator(mode="after")
    def _is_final(self) -> Self:
        if self.report.state not in ("ready", "not_enough"):
            raise ValueError("Only a finished report can be sealed.")
        return self

    @property
    def digest(self) -> str:
        body = self.model_dump(mode="json")
        body["spec"]["rubric"]["critical_skills"] = sorted(self.spec.rubric.critical_skills)
        return digest_of(body)
