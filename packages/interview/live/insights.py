"""Wave 2: analytics, the question bank and the learning plan, from stored rows.

Pure functions over the live interview's own rows: every number is counted or
measured by code from the owner's transcripts and the metrics saved with them,
against the Coach's bands (`coach_metrics`). Nothing here reads audio, calls a
model, or imports one (`tests/test_interview_insights.py` holds that).
The router (`apps/api/routers/interview_insights.py`) does the bounded reads.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal, cast, get_args

from packages.core.models_interview_live import InterviewLiveSession, InterviewLiveTurn
from packages.interview import coach_metrics
from packages.interview.live import delivery, notes, protected
from packages.interview.live.contracts import DeliveryMetrics, InterviewType
from packages.interview.live.insight_contracts import (
    MIN_ANSWERS_FOR_WEAKNESS,
    BankPage,
    BankQuestion,
    FocusArea,
    InterviewAnalytics,
    LearningPlan,
    SessionPoint,
    TypeSummary,
    Weakness,
)
from packages.interview.live.questions import BANK, BANK_BY_KEY, Question, Style

#: The trend's sessions, oldest first.
TREND_SESSIONS: Final = 30
#: The recent sessions a weakness is measured over.
WEAKNESS_SESSIONS: Final = 10
#: The share of recent answers that should sit inside the Coach's band.
TARGET_SHARE: Final = 0.7
MAX_WEAKEST: Final = 3
MAX_PRACTICE: Final = 5
MAX_PERSONALIZED: Final = 3
PERSONALIZED_KEY: Final = "personalized_questions"

Category = Literal["pace", "fillers", "star", "length", "answered"]
CATEGORIES: Final[tuple[Category, ...]] = ("pace", "fillers", "star", "length", "answered")

_TARGETS: Final[Mapping[Category, str]] = {
    "pace": "70% of spoken answers at 120 to 175 words per minute",
    "fillers": "70% of spoken answers under 1.5 ums and 8 other fillers per 100 words",
    "star": "70% of stories with a situation, task, action and result",
    "length": "70% of spoken answers 60 to 120 seconds long (140 for a story)",
    "answered": "70% of questions answered rather than skipped or timed out",
}

GUIDANCE: Final[Mapping[Category, str]] = {
    "pace": "Slow down on numbers and outcomes, and let a sentence finish before the next.",
    "fillers": "When you need a moment, pause silently instead of filling the gap.",
    "star": "Tell each story in order: the situation, your task, what you did, what changed.",
    "length": "Aim for one concrete example in one to two minutes, then stop.",
    "answered": "Give a first answer even when unsure; say what you would check next.",
}

#: Which bank questions exercise each category, by the question's style.
_PRACTICE_STYLES: Final[Mapping[Category, frozenset[Style]]] = {
    "pace": frozenset({"intro", "story", "conversation"}),
    "fillers": frozenset({"intro", "story", "conversation"}),
    "star": frozenset({"story"}),
    "length": frozenset({"story", "concept"}),
    "answered": frozenset({"concept", "design"}),
}

TOO_LITTLE_HISTORY = (
    f"Answer at least {MIN_ANSWERS_FOR_WEAKNESS} questions in live interviews "
    "to get a learning plan."
)
ASKED_KINDS: Final = ("question", "followup")
_UNMEASURED: Final = {"duration_s": 0, "words": 0}


@dataclass(frozen=True)
class _Answer:
    text: str
    metrics: DeliveryMetrics
    style: Style | None
    to_main_question: bool

    @property
    def spoken(self) -> bool:
        return self.metrics.duration_s > 0 and self.metrics.words > 0


@dataclass(frozen=True)
class Session:
    """One completed session, read: its answers and how many questions it asked."""

    id: uuid.UUID
    finished_at: datetime
    interview_type: InterviewType
    answers: tuple[_Answer, ...]
    questions: int
    answered: int


def read_session(row: InterviewLiveSession, turns: Sequence[InterviewLiveTurn]) -> Session:
    asked = {t.seq: t for t in turns if t.role == "interviewer" and t.kind in ASKED_KINDS}
    meta = (row.memory or {}).get("turns", {})
    answers = []
    for turn in turns:
        if turn.role != "candidate" or turn.question_seq is None:
            continue
        question = asked.get(turn.question_seq)
        if question is None:
            continue
        style = meta.get(str(turn.question_seq), {}).get("style")
        key = question.question_key
        if style not in get_args(Style) and key is not None and key in BANK_BY_KEY:
            style = BANK_BY_KEY[key][1].style
        answers.append(
            _Answer(
                text=turn.text,
                metrics=DeliveryMetrics.model_validate(turn.metrics or _UNMEASURED),
                style=style if style in get_args(Style) else None,
                to_main_question=question.kind == "question",
            )
        )
    answered = {t.question_seq for t in turns if t.role == "candidate"} & asked.keys()
    return Session(
        id=row.id,
        finished_at=row.finished_at or row.created_at,
        interview_type=cast(InterviewType, row.interview_type),
        answers=tuple(answers),
        questions=len(asked),
        answered=len(answered),
    )


# --------------------------------------------------------------------------
# Per answer: inside the Coach's band or not (None: not measurable)
# --------------------------------------------------------------------------


def _is_story(answer: _Answer) -> bool:
    return answer.to_main_question and answer.style == "story"


def _meets(category: Category, answer: _Answer) -> bool | None:
    m = answer.metrics
    if category == "star":
        return all(notes.star_parts(answer.text).values()) if _is_story(answer) else None
    if not answer.spoken:
        return None
    if category == "pace":
        return delivery.pace(delivery.words_per_minute(m.words, m.duration_s)) == "good"
    if category == "fillers":
        return not delivery.too_many_fillers(m.fillers, m.words)
    return (
        coach_metrics.length_status(
            m.duration_s, "behavioral" if answer.style == "story" else "other"
        )
        == "pass"
    )


def _share(hits: Sequence[bool]) -> float | None:
    return round(sum(hits) / len(hits), 3) if hits else None


def rate(numerator: float, denominator: float, scale: float) -> float | None:
    return round(numerator * scale / denominator, 1) if denominator > 0 else None


def _delivery(answers: Sequence[_Answer]) -> tuple[float | None, float | None]:
    """Words per minute and fillers per 100 words over the spoken answers."""
    spoken = [a.metrics for a in answers if a.spoken]
    words = sum(m.words for m in spoken)
    seconds = sum(m.duration_s for m in spoken)
    fillers = sum(m.filler_count for m in spoken)
    return rate(words, seconds, 60.0), rate(fillers, words, 100.0)


# --------------------------------------------------------------------------
# Analytics
# --------------------------------------------------------------------------


def session_point(session: Session) -> SessionPoint:
    wpm, fillers = _delivery(session.answers)
    stories = [_meets("star", a) for a in session.answers if _is_story(a)]
    return SessionPoint(
        session_id=session.id,
        finished_at=session.finished_at,
        interview_type=session.interview_type,
        answers=len(session.answers),
        words_per_minute=wpm,
        fillers_per_100_words=fillers,
        star_complete_share=_share([bool(s) for s in stories]),
        answered_share=round(session.answered / session.questions, 3) if session.questions else 0.0,
    )


def _weakness_value(category: Category, answers: Sequence[_Answer], share: float) -> float:
    # Ranking uses the share inside the band. Cards show the category's units.
    if category == "pace":
        return _delivery(answers)[0] or 0.0
    if category == "fillers":
        return _delivery(answers)[1] or 0.0
    if category == "length":
        return round(sum(a.metrics.words for a in answers) / len(answers), 1)
    return round(share, 3)


def weakest(sessions: Sequence[Session]) -> tuple[Weakness, ...]:
    """Categories below TARGET_SHARE over the newest WEAKNESS_SESSIONS, worst first.

    `sessions` is oldest first. Empty below MIN_ANSWERS_FOR_WEAKNESS answers.
    """
    recent = sessions[-WEAKNESS_SESSIONS:]
    answers = [a for s in recent for a in s.answers]
    if len(answers) < MIN_ANSWERS_FOR_WEAKNESS:
        return ()
    found: list[tuple[float, Weakness]] = []
    for category in CATEGORIES:
        measured: list[_Answer] = []
        if category == "answered":
            over = sum(s.questions for s in recent)
            passed = sum(s.answered for s in recent)
        else:
            observed = [(a, h) for a in answers if (h := _meets(category, a)) is not None]
            measured = [a for a, _ in observed]
            over = len(observed)
            passed = sum(h for _, h in observed)
        if over and (share := passed / over) < TARGET_SHARE:
            found.append(
                (
                    share,
                    Weakness(
                        category=category,
                        value=_weakness_value(category, measured, share),
                        target=_TARGETS[category],
                        over_answers=over,
                    ),
                )
            )
    found.sort(key=lambda pair: pair[0])
    return tuple(weakness for _, weakness in found[:MAX_WEAKEST])


def analytics(by_type: tuple[TypeSummary, ...], sessions: Sequence[Session]) -> InterviewAnalytics:
    """Totals from all completed sessions, with a bounded, oldest-first trend."""
    return InterviewAnalytics(
        sessions=sum(summary.sessions for summary in by_type),
        answers=sum(summary.answers for summary in by_type),
        trend=tuple(session_point(s) for s in sessions[-TREND_SESSIONS:]),
        by_type=by_type,
        weakest=weakest(sessions),
    )


# --------------------------------------------------------------------------
# The bank and the learning plan
# --------------------------------------------------------------------------

#: question key -> (times answered, last answered at)
Answered = Mapping[str, tuple[int, datetime]]


def _bank_question(interview_type: InterviewType, q: Question, answered: Answered) -> BankQuestion:
    times, last = answered.get(q.key, (0, None))
    return BankQuestion(
        key=q.key,
        text=q.text,
        interview_type=interview_type,
        topic=q.topic,
        difficulty=q.difficulty,
        times_answered=times,
        last_answered_at=last,
    )


def bank_page(
    answered: Answered,
    *,
    interview_type: InterviewType | None = None,
    topic: str | None = None,
    difficulty: str | None = None,
    q: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> BankPage:
    """The fixed bank, filtered, in bank order. Never a plan, résumé or posting question."""
    topic_cf = topic.strip().casefold() if topic and topic.strip() else None
    words = q.strip().casefold() if q and q.strip() else None
    matches = [
        (kind, question)
        for kind, questions in BANK.items()
        if interview_type is None or kind == interview_type
        for question in questions
        if (topic_cf is None or topic_cf in question.topic.casefold())
        and (difficulty is None or question.difficulty == difficulty)
        and (
            words is None or words in question.text.casefold() or words in question.topic.casefold()
        )
    ]
    page = matches[offset : offset + limit]
    return BankPage(
        items=tuple(_bank_question(kind, question, answered) for kind, question in page),
        total=len(matches),
    )


def _practice_for(
    category: Category, answered: Answered, *, interview_type: InterviewType | None = None
) -> tuple[BankQuestion, ...]:
    """Bank questions of the category's styles, never answered first, then oldest answered."""
    styles = _PRACTICE_STYLES[category]
    candidates = [
        (index, kind, question)
        for index, (kind, question) in enumerate(BANK_BY_KEY.values())
        if question.style in styles
        and (
            interview_type is None
            or (kind == interview_type and protected.doubtful_reason(question.text) is None)
        )
    ]

    def least_recent(entry: tuple[int, InterviewType, Question]) -> tuple[int, float, int]:
        index, _, question = entry
        last = answered.get(question.key, (0, None))[1]
        return (0, 0.0, index) if last is None else (1, last.timestamp(), index)

    chosen = sorted(candidates, key=least_recent)
    return tuple(_bank_question(kind, q, answered) for _, kind, q in chosen[:MAX_PRACTICE])


def personalized(
    sessions: Sequence[Session], answered: Answered, interview_type: InterviewType
) -> tuple[str, ...]:
    """Bank keys for a new mock session, in weakness and practice priority."""
    if interview_type == "salary_negotiation":
        return ()
    keys = dict.fromkeys(
        question.key
        for weakness in weakest(sessions)
        for question in _practice_for(weakness.category, answered, interview_type=interview_type)
    )
    return tuple(keys)[:MAX_PERSONALIZED]


def personalized_of(memory: Mapping[str, object], interview_type: InterviewType) -> list[Question]:
    keys = memory.get(PERSONALIZED_KEY)
    if interview_type == "salary_negotiation" or not isinstance(keys, list):
        return []
    questions = []
    for key in keys[:MAX_PERSONALIZED]:
        if isinstance(key, str) and key in BANK_BY_KEY:
            kind, question = BANK_BY_KEY[key]
            if kind == interview_type and protected.doubtful_reason(question.text) is None:
                questions.append(question)
    return questions


def learning(sessions: Sequence[Session], answered: Answered) -> LearningPlan:
    """A FocusArea for each weakness, or a fixed note when there is nothing to say yet."""
    answers = sum(len(s.answers) for s in sessions[-WEAKNESS_SESSIONS:])
    if answers < MIN_ANSWERS_FOR_WEAKNESS:
        return LearningPlan(note=TOO_LITTLE_HISTORY)
    focus = tuple(
        FocusArea(
            weakness=weakness,
            guidance=GUIDANCE[weakness.category],
            practice=_practice_for(weakness.category, answered),
        )
        for weakness in weakest(sessions)
    )
    return LearningPlan(focus=focus)


__all__ = [
    "ASKED_KINDS",
    "GUIDANCE",
    "TOO_LITTLE_HISTORY",
    "TREND_SESSIONS",
    "Session",
    "analytics",
    "bank_page",
    "learning",
    "rate",
    "read_session",
    "weakest",
]
