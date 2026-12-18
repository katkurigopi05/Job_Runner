"""Database access for live interview sessions, and the rows as contract models.

The personal question sources are read here too: the prep plan's saved
questions, the chosen résumé's section headings, and project names from the
projects table. Names and headings only: no résumé line and no project
description leaves this module.
"""

from __future__ import annotations

import base64
import binascii
import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, load_only

from packages.core.models import Application, Posting, Project, Resume
from packages.core.models_interview import InterviewPlan, InterviewRound
from packages.core.models_interview_live import InterviewLiveSession, InterviewLiveTurn
from packages.interview.live import engine, insights, vetted
from packages.interview.live.contracts import (
    CandidateTurn,
    Checkpoint,
    DeliveryMetrics,
    EvaluationNote,
    InterviewerTurn,
    SessionCreate,
    SessionSummary,
    SessionView,
)
from packages.interview.live.questions import BANK_BY_KEY, LEVELS, MAX_PROJECTS, Level

INTERVIEWER = "interviewer"
CANDIDATE = "candidate"
ANSWER_KIND = "answer"


class BadCursor(ValueError):
    """A pagination cursor this API did not write."""


# --------------------------------------------------------------------------
# Sessions
# --------------------------------------------------------------------------


def new_session(
    config: SessionCreate,
    level: Level,
    now: datetime,
    *,
    practice: tuple[str, ...] = (),
    personalized: tuple[str, ...] = (),
) -> InterviewLiveSession:
    """A created session. `practice` is the bank question keys a practice session asks."""
    memory = {}
    if practice:
        memory["practice"] = list(practice)
    elif personalized:
        memory[insights.PERSONALIZED_KEY] = list(personalized)
    return InterviewLiveSession(
        id=uuid.uuid4(),
        config=config.model_dump(mode="json"),
        interview_type=config.interview_type,
        state="created",
        current_difficulty=level,
        elapsed_s=0.0,
        checkpoint=Checkpoint().model_dump(mode="json"),
        memory=memory,
        application_id=config.application_id,
        plan_id=config.plan_id,
        created_at=now,
    )


async def open_session(
    db: AsyncSession,
    config: SessionCreate,
    now: datetime,
    *,
    practice: tuple[str, ...] = (),
    personalized: tuple[str, ...] = (),
) -> InterviewLiveSession:
    """Persist a new session. Practice uses the ordinary start edge immediately."""
    row = new_session(
        config,
        engine.initial_level(config.difficulty),
        now,
        practice=practice,
        personalized=personalized,
    )
    if practice:
        apply_clock(row, engine.act(clock_of(row), "start", now))
    db.add(row)
    await db.commit()
    return row


async def get_session(
    db: AsyncSession, session_id: uuid.UUID, *, lock: bool = False
) -> InterviewLiveSession | None:
    """The session; with `lock`, under its row lock and read again from the database.

    Finish, expiry and the insert of a turn all take the lock, so a report is
    built from every turn saved before it, and nothing is saved after it.
    """
    query = select(InterviewLiveSession).where(InterviewLiveSession.id == session_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return (await db.execute(query)).scalar_one_or_none()


async def delete_session(db: AsyncSession, session_id: uuid.UUID) -> None:
    await db.execute(delete(InterviewLiveSession).where(InterviewLiveSession.id == session_id))


async def recent_asked(db: AsyncSession, row: InterviewLiveSession) -> tuple[str, ...]:
    """Question keys asked in the last RECENT_SESSIONS sessions of the same type,
    the most recently asked first."""
    query = (
        select(InterviewLiveSession.memory)
        .where(
            InterviewLiveSession.interview_type == row.interview_type,
            InterviewLiveSession.id != row.id,
            InterviewLiveSession.created_at <= row.created_at,
        )
        .order_by(InterviewLiveSession.created_at.desc(), InterviewLiveSession.id.desc())
        .limit(engine.RECENT_SESSIONS)
    )
    memories = (await db.execute(query)).scalars().all()
    newest_first = (key for memory in memories for key in reversed((memory or {}).get("asked", [])))
    return tuple(dict.fromkeys(newest_first))


async def insight_sessions(db: AsyncSession, limit: int) -> list[insights.Session]:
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
            .where(InterviewLiveSession.state == "completed")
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


async def bank_answers(db: AsyncSession) -> dict[str, tuple[int, datetime]]:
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


def encode_cursor(created_at: datetime, session_id: uuid.UUID) -> str:
    raw = f"{created_at.isoformat()}|{session_id}".encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        stamp, _, raw_id = base64.urlsafe_b64decode(padded).decode().partition("|")
        created_at = datetime.fromisoformat(stamp)
        if created_at.tzinfo is None:
            raise ValueError("naive timestamp")
        return created_at, uuid.UUID(raw_id)
    except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
        raise BadCursor("That cursor is not one this API wrote.") from exc


async def page_sessions(
    db: AsyncSession, limit: int, cursor: tuple[datetime, uuid.UUID] | None
) -> tuple[list[SessionSummary], str | None]:
    """Newest first by (created_at, id), with a cursor to the next page."""
    counts = (
        select(
            InterviewLiveTurn.session_id,
            func.count().filter(InterviewLiveTurn.role == INTERVIEWER).label("questions"),
            func.count().filter(InterviewLiveTurn.role == CANDIDATE).label("answers"),
        )
        .group_by(InterviewLiveTurn.session_id)
        .subquery()
    )
    query = (
        select(InterviewLiveSession, counts.c.questions, counts.c.answers)
        .outerjoin(counts, counts.c.session_id == InterviewLiveSession.id)
        .order_by(InterviewLiveSession.created_at.desc(), InterviewLiveSession.id.desc())
        .limit(limit + 1)
    )
    if cursor is not None:
        created_at, session_id = cursor
        query = query.where(
            or_(
                InterviewLiveSession.created_at < created_at,
                and_(
                    InterviewLiveSession.created_at == created_at,
                    InterviewLiveSession.id < session_id,
                ),
            )
        )
    rows = (await db.execute(query)).all()
    items = [
        SessionSummary(
            id=row.id,
            interview_type=row.config["interview_type"],
            state=row.state,
            questions=questions or 0,
            answers=answers or 0,
            duration_minutes=int(row.config["duration_minutes"]),
            elapsed_s=row.elapsed_s,
            created_at=row.created_at,
            finished_at=row.finished_at,
        )
        for row, questions, answers in rows[:limit]
    ]
    more = len(rows) > limit
    last = rows[limit - 1][0] if more else None
    return items, encode_cursor(last.created_at, last.id) if last is not None else None


# --------------------------------------------------------------------------
# Turns
# --------------------------------------------------------------------------


async def turns_of(db: AsyncSession, session_id: uuid.UUID) -> list[InterviewLiveTurn]:
    query = (
        select(InterviewLiveTurn)
        .where(InterviewLiveTurn.session_id == session_id)
        .order_by(InterviewLiveTurn.seq)
    )
    return list((await db.execute(query)).scalars().all())


async def answer_turn(
    db: AsyncSession, session_id: uuid.UUID, answer_id: uuid.UUID
) -> InterviewLiveTurn | None:
    query = select(InterviewLiveTurn).where(
        InterviewLiveTurn.session_id == session_id, InterviewLiveTurn.answer_id == answer_id
    )
    return (await db.execute(query)).scalar_one_or_none()


def next_seq(turns: Sequence[InterviewLiveTurn]) -> int:
    return turns[-1].seq + 1 if turns else 0


def pending_question(turns: Sequence[InterviewLiveTurn]) -> InterviewLiveTurn | None:
    """The last interviewer turn, if no answer to it has been recorded."""
    interviewer = [t for t in turns if t.role == INTERVIEWER]
    if not interviewer:
        return None
    last = interviewer[-1]
    answered = any(t.role == CANDIDATE and t.question_seq == last.seq for t in turns)
    return None if answered else last


# --------------------------------------------------------------------------
# Rows as contract models
# --------------------------------------------------------------------------


def notes_of(raw: Any) -> tuple[EvaluationNote, ...]:
    """A turn's stored notes as they may be read: every model note reduced to its
    vetted phrase (`vetted.read_back`, review 66), for the transcript, the report
    rebuilt from turns, the planner's history and a review's save alike."""
    return vetted.read_back_all(EvaluationNote.model_validate(n) for n in raw or [])


def interviewer_turn(row: InterviewLiveTurn) -> InterviewerTurn:
    return InterviewerTurn.model_validate(
        {
            "seq": row.seq,
            "kind": row.kind,
            "question_key": row.question_key or "",
            "text": row.text,
            "topic": row.topic or "",
            "difficulty": row.difficulty or "medium",
            "source": row.source or "bank",
            "created_at": row.created_at,
        }
    )


def candidate_turn(row: InterviewLiveTurn) -> CandidateTurn:
    return CandidateTurn.model_validate(
        {
            "seq": row.seq,
            "answer_id": row.answer_id,
            "question_seq": row.question_seq,
            "text": row.text,
            "corrected": row.corrected,
            "words": row.words or [],
            "metrics": DeliveryMetrics.model_validate(row.metrics),
            "notes": notes_of(row.notes),
            "created_at": row.created_at,
        }
    )


def turn_model(row: InterviewLiveTurn) -> InterviewerTurn | CandidateTurn:
    return interviewer_turn(row) if row.role == INTERVIEWER else candidate_turn(row)


def level_of(value: str | None) -> Level:
    """A stored difficulty as a level; adaptive's starting level for anything else."""
    for level in LEVELS:
        if level == value:
            return level
    return engine.ADAPTIVE_START


def clock_of(row: InterviewLiveSession) -> engine.Clock:
    return engine.Clock(
        state=row.state,  # type: ignore[arg-type]
        elapsed_s=row.elapsed_s,
        active_since=row.active_since,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


def apply_clock(row: InterviewLiveSession, clock: engine.Clock) -> None:
    row.state = clock.state
    row.elapsed_s = clock.elapsed_s
    row.active_since = clock.active_since
    row.started_at = clock.started_at
    row.finished_at = clock.finished_at


def config_of(row: InterviewLiveSession) -> SessionCreate:
    return SessionCreate.model_validate(row.config)


def checkpoint_of(row: InterviewLiveSession) -> Checkpoint:
    try:
        return Checkpoint.model_validate(row.checkpoint or {})
    except ValidationError:
        return Checkpoint()


def session_view(
    row: InterviewLiveSession, turns: Sequence[InterviewLiveTurn], now: datetime
) -> SessionView:
    config = config_of(row)
    clock = clock_of(row)
    return SessionView.model_validate(
        {
            "id": row.id,
            "config": config,
            "state": row.state,
            "elapsed_s": round(engine.elapsed(clock, now), 3),
            "remaining_s": round(engine.remaining(clock, config.duration_minutes, now), 3),
            "current_difficulty": row.current_difficulty,
            "turns": tuple(turn_model(t) for t in turns),
            "checkpoint": checkpoint_of(row),
            "created_at": row.created_at,
            "started_at": row.started_at,
            "finished_at": row.finished_at,
        }
    )


# --------------------------------------------------------------------------
# What the owner chose to practise from
# --------------------------------------------------------------------------


async def missing_reference(db: AsyncSession, config: SessionCreate) -> str | None:
    """The first chosen application, plan or résumé that does not exist, by name."""
    checks = (
        ("application", Application, config.application_id),
        ("plan", InterviewPlan, config.plan_id),
        ("résumé", Resume, config.resume_id),
    )
    for name, model, ref in checks:
        if ref is not None and await db.get(model, ref) is None:
            return name
    return None


async def posting_text(db: AsyncSession, application_id: uuid.UUID) -> tuple[str, str] | None:
    """The application's posting title and description, if it has a posting."""
    query = (
        select(Posting.title, Posting.description_raw)
        .join(Application, Application.posting_id == Posting.id)
        .where(Application.id == application_id)
    )
    found = (await db.execute(query)).one_or_none()
    if found is None:
        return None
    return found.title or "", found.description_raw or ""


async def company_postings(db: AsyncSession, application_id: uuid.UUID) -> list[tuple[str, str]]:
    """The newest 50 stored titles and descriptions for the application's company."""
    company_id = (
        select(Posting.company_id)
        .join(Application, Application.posting_id == Posting.id)
        .where(Application.id == application_id)
        .scalar_subquery()
    )
    query = (
        select(Posting.title, Posting.description_raw)
        .where(Posting.company_id == company_id)
        .order_by(Posting.first_seen_at.desc(), Posting.id)
        .limit(50)
    )
    return [(title or "", description or "") for title, description in await db.execute(query)]


async def plan_progress(db: AsyncSession, config: SessionCreate) -> dict[str, Any] | None:
    """The chosen plan's progress, or the application's latest plan's."""
    if config.plan_id is not None:
        plan = await db.get(InterviewPlan, config.plan_id)
        return plan.progress if plan is not None else None
    if config.application_id is None:
        return None
    query = (
        select(InterviewPlan.progress)
        .join(InterviewRound, InterviewRound.id == InterviewPlan.round_id)
        .where(InterviewRound.application_id == config.application_id)
        .order_by(InterviewPlan.created_at.desc())
        .limit(1)
    )
    return (await db.execute(query)).scalar_one_or_none()


async def chosen_resume(db: AsyncSession, config: SessionCreate) -> Resume | None:
    """The résumé chosen, else the one sent with the application, else the default base."""
    if config.resume_id is not None:
        return await db.get(Resume, config.resume_id)
    if config.application_id is not None:
        application = await db.get(Application, config.application_id)
        if application is not None and application.tailored_resume_id is not None:
            return await db.get(Resume, application.tailored_resume_id)
    query = (
        select(Resume)
        .where(Resume.is_default.is_(True), Resume.tailored_for_posting_id.is_(None))
        .order_by(Resume.created_at.desc())
        .limit(1)
    )
    return (await db.execute(query)).scalar_one_or_none()


def section_names(resume: Resume | None) -> list[str]:
    """The résumé's section headings (canonical names). Never a line under one."""
    sections = (resume.parsed_json or {}).get("sections") if resume is not None else None
    return list(sections) if isinstance(sections, dict) else []


async def project_names(db: AsyncSession, candidate_id: uuid.UUID | None) -> list[tuple[str, str]]:
    """(id, name) of projects the owner lets a résumé name: not forks, not excluded."""
    query = (
        select(Project)
        .where(Project.is_fork.is_(False), Project.include.is_not(False))
        .order_by(Project.pinned.desc(), Project.stars.desc(), Project.name)
        .limit(MAX_PROJECTS * 3)
    )
    if candidate_id is not None:
        query = query.where(Project.candidate_id == candidate_id)
    projects = (await db.execute(query)).scalars().all()
    listed = [p for p in projects if p.resume_listed]
    return [(str(p.id), p.name) for p in listed[:MAX_PROJECTS]]
