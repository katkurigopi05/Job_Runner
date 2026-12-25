"""The Interview Companion's API shapes (`docs/implementation/COMPANION_CONTRACT.md`).

Mirrored by hand in `apps/web/src/lib/companion.ts`. No model here has a field
for audio, video or a rating of the owner.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

State = Literal["active", "paused", "stopped"]
Action = Literal["pause", "resume", "stop"]
Origin = Literal["typed", "audio"]
SuggestionKind = Literal["evidence", "star", "fit", "ask", "protected", "unknown"]
Part = Literal["situation", "task", "action", "result"]
ReadinessKey = Literal[
    "resume", "job_description", "company", "prep_plan", "projects", "profile_answers"
]
#: Text shown beside an answer that is not the owner's record of anything.
BesideKind = Literal["posting", "research", "notes"]

MAX_NOTES_CHARS = 6000
MAX_QUESTION_CHARS = 2000
#: The highest question number a session takes.
MAX_QUESTIONS = 300


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CompanionCreate(_Model):
    application_id: uuid.UUID
    plan_id: uuid.UUID | None = None
    resume_id: uuid.UUID | None = None
    notes: str = Field(default="", max_length=MAX_NOTES_CHARS)
    #: The owner's word that notes and transcription are allowed in this call.
    #: No session starts without it.
    consent: Literal[True]


class QuestionAsk(_Model):
    text: str = Field(max_length=MAX_QUESTION_CHARS)
    origin: Origin = "typed"

    @field_validator("text")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        cleaned = " ".join(value.split())
        if not cleaned:
            raise ValueError("Type a question first.")
        return cleaned


class ReadinessItem(_Model):
    key: ReadinessKey
    label: str
    ready: bool
    detail: str


class ResumeChoice(_Model):
    id: uuid.UUID
    version: int
    created_at: datetime


class PlanChoice(_Model):
    id: uuid.UUID
    created_at: datetime


class CompanionContext(_Model):
    """What a session was started from. Saved with it."""

    application_id: uuid.UUID
    company: str
    role: str
    resume: str
    items: tuple[ReadinessItem, ...]


class CompanionReadiness(CompanionContext):
    #: Empty when the application records which résumé was submitted.
    resumes: tuple[ResumeChoice, ...]
    plans: tuple[PlanChoice, ...]


class Source(_Model):
    """One quoted line of the owner's records, and where it is."""

    id: str
    reference: str
    quote: str
    url: str | None


class OutlinePoint(_Model):
    #: Written by code: what the quoted line is, or what to say it for.
    lead: str
    #: The record's own words, or None when no record states this.
    source_id: str | None = None


class StarPart(OutlinePoint):
    part: Part


class ProtectedFact(_Model):
    """A §2.2 value, word for word as the owner saved it."""

    label: str
    value: str
    url: str


class Beside(_Model):
    kind: BesideKind
    reference: str
    quote: str
    url: str | None = None


class Suggestion(_Model):
    kind: SuggestionKind
    outline: tuple[OutlinePoint, ...] = ()
    star: tuple[StarPart, ...] = ()
    protected: tuple[ProtectedFact, ...] = ()
    sources: tuple[Source, ...] = ()
    beside: tuple[Beside, ...] = ()
    #: Prompts for what only the owner can say. Never a statement about them.
    fill: tuple[str, ...] = ()
    #: What the records do not say.
    unknown: tuple[str, ...] = ()
    #: What the interviewer may ask next.
    followups: tuple[str, ...] = ()
    #: One question the owner can ask back.
    ask_back: str | None = None


class CompanionQuestion(_Model):
    seq: int = Field(ge=1)
    text: str
    origin: Origin
    suggestion: Suggestion


class CompanionView(_Model):
    id: uuid.UUID
    state: State
    saved: bool
    context: CompanionContext
    notes: str
    questions: tuple[CompanionQuestion, ...]
    created_at: datetime
    stopped_at: datetime | None


class CompanionSummary(_Model):
    id: uuid.UUID
    state: State
    company: str
    role: str
    questions: int
    created_at: datetime


class CompanionList(_Model):
    #: Held in memory only: they end with the API process.
    unsaved: tuple[CompanionSummary, ...]
    saved: tuple[CompanionSummary, ...]


class SpeechStatus(_Model):
    """The speech model this page listens with, and whether this Mac has its files."""

    model: str
    installed: bool


class HeardWords(_Model):
    """What one utterance says so far, up to the chunk numbered `seq`."""

    seq: int
    text: str
