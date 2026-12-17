"""Wave 2: interview analytics, the question bank, the learning plan, and practice.

Read-only routes over the live interview's own rows, plus one that starts a
practice session through the live router's own opener. Every query is
bounded, nothing reads audio, and nothing calls or builds a model: the numbers
are `packages/interview/live/insights.py`'s, measured by code against the
Coach's bands. The app's loopback guard (`LocalhostOnlyMiddleware`) covers
these routes like every other, and errors use the shared envelope.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import datetime
from typing import Annotated, Literal, get_args

import structlog
from fastapi import APIRouter, Depends, Query
from sqlalchemy import and_, func, select
from sqlalchemy.orm import aliased, load_only

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from apps.api.routers.interview_live_failures import database_failures
from apps.api.routers.interview_live_guard import NowDep
from packages.core.enums import ErrorCode
from packages.core.models_interview_live import InterviewLiveSession, InterviewLiveTurn
from packages.interview.live import insights, store
from packages.interview.live.contracts import InterviewType, SessionCreate, SessionView
from packages.interview.live.insight_contracts import (
    BankPage,
    InterviewAnalytics,
    LearningPlan,
    PracticeCreate,
    TypeSummary,
)
from packages.interview.live.questions import BANK_BY_KEY

log = structlog.get_logger(__name__)

router = APIRouter(
    prefix="/interview", tags=["interview-insights"], dependencies=[Depends(database_failures)]
)

_COMPLETED = InterviewLiveSession.state == "completed"


async def _sessions(db: SessionDep, limit: int) -> list[insights.Session]:
    """The newest `limit` completed sessions with their turns, oldest first."""
    rows = (
        await db.scalars(
            select(InterviewLiveSession)
            .options(
                load_only(
                    InterviewLiveSession.id,
                    InterviewLiveSession.finished_at,
                    InterviewLiveSession.created_at,
                    InterviewLiveSession.interview_type,
                    InterviewLiveSession.memory,
                    raiseload=True,
                )
            )
            .where(_COMPLETED)
            .order_by(
                func.coalesce(
                    InterviewLiveSession.finished_at, InterviewLiveSession.created_at
                ).desc(),
                InterviewLiveSession.created_at.desc(),
                InterviewLiveSession.id.desc(),
            )
            .limit(limit)
        )
    ).all()
    if not rows:
        return []
    turns = (
        await db.scalars(
            select(InterviewLiveTurn)
            .options(
                load_only(
                    InterviewLiveTurn.session_id,
                    InterviewLiveTurn.seq,
                    InterviewLiveTurn.role,
                    InterviewLiveTurn.kind,
                    InterviewLiveTurn.question_key,
                    InterviewLiveTurn.question_seq,
                    InterviewLiveTurn.text,
                    InterviewLiveTurn.metrics,
                    raiseload=True,
                )
            )
            .where(InterviewLiveTurn.session_id.in_([r.id for r in rows]))
            .order_by(InterviewLiveTurn.session_id, InterviewLiveTurn.seq)
        )
    ).all()
    by_session: dict[uuid.UUID, list[InterviewLiveTurn]] = defaultdict(list)
    for turn in turns:
        by_session[turn.session_id].append(turn)
    return [insights.read_session(row, by_session[row.id]) for row in reversed(rows)]


async def _answered(db: SessionDep) -> dict[str, tuple[int, datetime]]:
    """Per bank key: how often it was answered in live sessions, and when last.

    An answer carries its question's seq; the key is on that interviewer turn.
    """
    question = aliased(InterviewLiveTurn)
    answer = aliased(InterviewLiveTurn)
    rows = await db.execute(
        select(question.question_key, func.count(), func.max(answer.created_at))
        .join(
            answer,
            (answer.session_id == question.session_id) & (answer.question_seq == question.seq),
        )
        .where(
            question.kind == "question",
            question.role == "interviewer",
            question.source == "bank",
            answer.role == "candidate",
            question.question_key.in_(list(BANK_BY_KEY)),
        )
        .group_by(question.question_key)
    )
    return {key: (int(count), last) for key, count, last in rows.all()}


async def _summaries(db: SessionDep) -> tuple[TypeSummary, ...]:
    """Aggregate all completed sessions in the database, one row per type."""
    question = aliased(InterviewLiveTurn)
    answer = aliased(InterviewLiveTurn)
    words = answer.metrics["words"].as_integer()
    seconds = answer.metrics["duration_s"].as_float()
    measured = and_(words > 0, seconds > 0)
    rows = await db.execute(
        select(
            InterviewLiveSession.interview_type.label("kind"),
            func.count(InterviewLiveSession.id.distinct()).label("sessions"),
            func.count(question.id).label("questions"),
            func.count(answer.id).label("answers"),
            func.sum(words).filter(measured).label("words"),
            func.sum(seconds).filter(measured).label("seconds"),
            func.sum(answer.metrics["filler_count"].as_integer()).filter(measured).label("fillers"),
        )
        .outerjoin(
            question,
            and_(
                question.session_id == InterviewLiveSession.id,
                question.role == "interviewer",
                question.kind.in_(insights.ASKED_KINDS),
            ),
        )
        .outerjoin(
            answer,
            and_(
                answer.session_id == question.session_id,
                answer.question_seq == question.seq,
                answer.role == "candidate",
            ),
        )
        .where(_COMPLETED)
        .group_by(InterviewLiveSession.interview_type)
    )
    by_type = {row.kind: row for row in rows}
    return tuple(
        TypeSummary(
            interview_type=kind,
            sessions=row.sessions,
            answers=row.answers,
            words_per_minute=insights.rate(row.words or 0, row.seconds or 0, 60),
            fillers_per_100_words=insights.rate(row.fillers or 0, row.words or 0, 100),
            answered_share=round(row.answers / row.questions, 3) if row.questions else None,
        )
        for kind in get_args(InterviewType)
        if (row := by_type.get(kind)) is not None
    )


@router.get("/analytics", response_model=InterviewAnalytics)
async def get_analytics(db: SessionDep) -> InterviewAnalytics:
    return insights.analytics(await _summaries(db), await _sessions(db, insights.TREND_SESSIONS))


@router.get("/questions", response_model=BankPage)
async def list_questions(
    db: SessionDep,
    interview_type: Annotated[InterviewType | None, Query(alias="type")] = None,
    topic: Annotated[str | None, Query(max_length=80)] = None,
    difficulty: Literal["easy", "medium", "hard"] | None = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=10_000)] = 0,
) -> BankPage:
    return insights.bank_page(
        await _answered(db),
        interview_type=interview_type,
        topic=topic,
        difficulty=difficulty,
        q=q,
        limit=limit,
        offset=offset,
    )


@router.get("/learning", response_model=LearningPlan)
async def get_learning(db: SessionDep) -> LearningPlan:
    sessions = await _sessions(db, insights.WEAKNESS_SESSIONS)
    return insights.learning(sessions, await _answered(db))


@router.post(
    "/live/practice",
    response_model=SessionView,
    status_code=201,
)
async def start_practice(body: PracticeCreate, db: SessionDep, now: NowDep) -> SessionView:
    """A live session on exactly these bank questions, in this order, with no remote AI."""
    unknown = sum(1 for key in body.question_keys if key not in BANK_BY_KEY)
    if unknown:
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            f"{unknown} of the chosen questions {'is' if unknown == 1 else 'are'} "
            "not in the question bank.",
        )
    interview_type, _ = BANK_BY_KEY[body.question_keys[0]]
    config = SessionCreate(
        interview_type=interview_type,
        difficulty=body.difficulty,
        duration_minutes=body.duration_minutes,
        remote_ai=False,  # practice never sends anything: follow-ups are worded locally
    )
    row = await store.open_session(db, config, now, practice=body.question_keys)
    log.info("interview_live_practice", session_id=str(row.id), questions=len(body.question_keys))
    return store.session_view(row, [], now)


__all__ = ["router"]
