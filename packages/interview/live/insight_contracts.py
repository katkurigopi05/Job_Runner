"""Wave 2 contract: live coaching, analytics, the question bank and learning.

Lead-owned, like `contracts.py`. Every number here is measured from text the
owner's own interviews produced, or counted by code. No model writes or scores
any of it, and nothing in it leaves the machine. History is text only (owner,
2026-12-15): no audio or video is read or kept to build these.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from packages.interview.live.contracts import Difficulty, InterviewType, LiveDelivery, Pace

__all__ = ["LiveDelivery", "Pace"]  # re-exported: Wave 2 code imports them from here too


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SessionPoint(_Model):
    """One completed session, for the trend lines."""

    session_id: uuid.UUID
    finished_at: datetime
    interview_type: InterviewType
    answers: int = Field(ge=0)
    words_per_minute: float | None = None
    fillers_per_100_words: float | None = None
    #: Share of behavioural answers whose rules-read STAR coverage is complete.
    star_complete_share: float | None = Field(None, ge=0, le=1)
    #: Share of questions that got an answer rather than a skip or a timeout.
    answered_share: float = Field(ge=0, le=1)


class TypeSummary(_Model):
    interview_type: InterviewType
    sessions: int = Field(ge=0)
    answers: int = Field(ge=0)
    words_per_minute: float | None = None
    fillers_per_100_words: float | None = None
    answered_share: float | None = Field(None, ge=0, le=1)


class Weakness(_Model):
    """A measured category where recent answers fall short of the Coach's band."""

    category: Literal["pace", "fillers", "star", "length", "answered"]
    value: float
    target: str
    #: How many of the recent answers it is measured over.
    over_answers: int = Field(ge=1)


class InterviewAnalytics(_Model):
    sessions: int = Field(ge=0)
    answers: int = Field(ge=0)
    trend: tuple[SessionPoint, ...] = ()
    by_type: tuple[TypeSummary, ...] = ()
    #: Worst first, at most 3. Empty until at least MIN_ANSWERS_FOR_WEAKNESS answers.
    weakest: tuple[Weakness, ...] = ()


MIN_ANSWERS_FOR_WEAKNESS = 5


class BankQuestion(_Model):
    """A question from the fixed bank (`questions.BANK`).

    Never a plan, résumé or posting question: those stay inside their session.
    """

    key: str
    text: str
    interview_type: InterviewType
    topic: str
    difficulty: Literal["easy", "medium", "hard"]
    #: How often the owner has answered it in live sessions, and when last.
    times_answered: int = Field(0, ge=0)
    last_answered_at: datetime | None = None


class BankPage(_Model):
    items: tuple[BankQuestion, ...]
    total: int = Field(ge=0)


class FocusArea(_Model):
    weakness: Weakness
    #: Fixed guidance text for the category, from a table in code.
    guidance: str
    #: Bank questions that exercise it, least recently answered first, at most 5.
    practice: tuple[BankQuestion, ...] = ()


class LearningPlan(_Model):
    focus: tuple[FocusArea, ...] = ()
    #: Shown when there is too little history to say anything yet.
    note: str | None = None


class PracticeCreate(_Model):
    """Start a live session on questions the owner picked from the bank."""

    question_keys: tuple[str, ...] = Field(min_length=1, max_length=10)
    difficulty: Difficulty = "adaptive"
    duration_minutes: int = Field(15, ge=5, le=120)
