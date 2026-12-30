"""What the parts of the any-job interview hand each other.

The chain is: the owner's `JobChoice` -> one frozen `JobSnapshot` -> the `RoleMap`
read from it -> turns. Everything after the snapshot carries `snapshot_id`, so a
reply made for another job can be refused instead of spoken.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA_VERSION = 1
MAX_DESCRIPTION_CHARS = 20_000
MAX_ANSWER_CHARS = 8_000
MAX_FACTS = 60

#: Where the job's text came from. `title_only` is general practice and says so.
Basis = Literal["application", "posting", "pasted", "title_only"]
Move = Literal["open", "probe", "clarify", "challenge", "change", "hint", "close"]
#: `learn` is a lesson: one skill at a time, and never a score.
ChosenMode = Literal["interview", "learn", "exam"]
#: `daily` is a short lesson over what is already remembered. It starts from the memory
#: (`daily.py`), never from the form.
Mode = Literal[ChosenMode, "daily"]
Step = Literal["try", "hint", "example", "transfer", "close"]


class Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class JobChoice(Frozen):
    """What the owner selected. Exactly one source; the rest is never guessed."""

    application_id: uuid.UUID | None = None
    posting_id: uuid.UUID | None = None
    description: str = Field(default="", max_length=MAX_DESCRIPTION_CHARS)
    title: str = Field(default="", max_length=200)
    level: str = Field(default="", max_length=80)
    employer: str = Field(default="", max_length=200)
    location: str = Field(default="", max_length=200)
    language: str = Field(default="English", max_length=40)
    #: Free text, as the invitation says it: "phone screen", "trial shift", "panel".
    round: str = Field(default="first interview", max_length=200)
    minutes: int = Field(default=15, ge=5, le=120)
    resume_id: uuid.UUID | None = None
    mode: ChosenMode = "interview"
    repeat_of: uuid.UUID | None = None

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if self.repeat_of is not None:
            if self.mode != "exam":
                raise ValueError("Only an exam can repeat a sealed exam.")
            if (
                self.application_id
                or self.posting_id
                or self.title.strip()
                or self.description.strip()
            ):
                raise ValueError("Choose a sealed exam or a new job.")
            return self
        if self.application_id is not None and self.posting_id is not None:
            raise ValueError("Choose an application or a posting, not both.")
        is_saved = self.application_id is not None or self.posting_id is not None
        if is_saved and self.description.strip():
            raise ValueError("Choose a saved job or paste a description, not both.")
        if not is_saved and not self.title.strip():
            raise ValueError("Say the job title.")
        return self


class Passage(Frozen):
    """One line of the job's own text. Untrusted: read, never obeyed."""

    id: str = Field(pattern=r"^d\d+$")
    text: str = Field(min_length=1, max_length=600)


class Fact(Frozen):
    """One line of the owner's résumé, word for word."""

    id: str = Field(pattern=r"^r\d+$")
    text: str = Field(min_length=1, max_length=600)


class JobSnapshot(Frozen):
    """The selected job as it was when the session started. Never changed after."""

    version: Literal[1] = 1
    basis: Basis
    title: str
    level: str
    employer: str
    location: str
    language: str
    round: str
    minutes: int
    passages: tuple[Passage, ...]
    facts: tuple[Fact, ...] = Field(max_length=MAX_FACTS)
    #: What the job's text does not say, in words the page can show.
    unknowns: tuple[str, ...] = ()
    #: Part of the id, so a reply from an interview cannot land in a lesson.
    mode: Mode = "interview"

    @property
    def id(self) -> str:
        """The same selection has the same id, and any difference has another."""
        body = json.dumps(self.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(body.encode()).hexdigest()[:24]


class Skill(Frozen):
    """One thing this job needs, and how a person would show it."""

    id: str = Field(pattern=r"^s\d+$")
    name: str = Field(min_length=2, max_length=120)
    #: Words copied from one passage, or empty when `is_inferred`.
    quote: str = Field(max_length=300)
    passage_id: str | None = None
    is_inferred: bool
    #: A real moment in this work where the skill decides the outcome.
    situation: str = Field(min_length=10, max_length=400)
    strong: str = Field(min_length=10, max_length=400)
    mistake: str = Field(min_length=10, max_length=400)

    @model_validator(mode="after")
    def _sourced(self) -> Self:
        if self.is_inferred == (self.passage_id is not None):
            raise ValueError("A skill is either quoted from a passage or marked inferred.")
        return self


class RoleMap(Frozen):
    """An interview's map has three skills or more (`role_map.MIN_SKILLS`). A lesson's grows."""

    snapshot_id: str
    skills: tuple[Skill, ...] = Field(min_length=1, max_length=8)


class InterviewerTurn(Frozen):
    """What the interviewer said, and the candidate's words it answers."""

    snapshot_id: str
    seq: int = Field(ge=0)
    move: Move
    text: str = Field(min_length=1, max_length=1_200)
    #: Copied from the candidate's last answer; empty when there was none to react to.
    because: str = Field(default="", max_length=400)
    skill_id: str | None = None
    #: The lesson's step, chosen by code. None in an interview.
    step: Step | None = None


class CandidateTurn(Frozen):
    """A finished answer. `revision` rises when speech continued after a pause."""

    seq: int = Field(ge=1)
    revision: int = Field(default=0, ge=0)
    text: str = Field(min_length=1, max_length=MAX_ANSWER_CHARS)


ExamState = Literal["preparing", "ready", "running", "paused", "grading", "sealed", "failed"]
Fault = Literal["model", "voice", "listener", "page"]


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


class ExamView(Frozen):
    state: ExamState
    brief: ExamBrief | None
    seconds_left: float
    disruptions: tuple[Disruption, ...]
    sealed_id: uuid.UUID | None


class SessionView(Frozen):
    id: uuid.UUID
    snapshot_id: str
    snapshot: JobSnapshot
    role_map: RoleMap | None
    #: Why there is no role map yet, or what went wrong making it.
    detail: str
    turns: tuple[InterviewerTurn | CandidateTurn, ...]
    is_finished: bool
    exam: ExamView | None = None
