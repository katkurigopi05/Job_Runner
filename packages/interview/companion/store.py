"""The two companion tables: written once, by Save, and emptied by Delete."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models_interview_companion import (
    InterviewCompanionQuestion,
    InterviewCompanionSession,
)
from packages.interview.companion.contracts import (
    CompanionContext,
    CompanionQuestion,
    CompanionSummary,
    CompanionView,
)
from packages.interview.companion.registry import UnsavedSession

MAX_LISTED = 50


async def save(db: AsyncSession, session: UnsavedSession) -> None:
    """Write the session and its questions in one transaction."""
    db.add(
        InterviewCompanionSession(
            id=session.id,
            application_id=session.records.context.application_id,
            context=session.records.context.model_dump(mode="json"),
            notes=session.notes,
            created_at=session.created_at,
            stopped_at=session.stopped_at or datetime.now(UTC),
        )
    )
    await db.flush()
    db.add_all(
        InterviewCompanionQuestion(
            session_id=session.id,
            seq=question.seq,
            text=question.text,
            origin=question.origin,
            suggestion=question.suggestion.model_dump(mode="json"),
        )
        for question in session.questions
    )
    await db.commit()


async def find(db: AsyncSession, session_id: uuid.UUID) -> CompanionView | None:
    row = await db.get(InterviewCompanionSession, session_id)
    if row is None:
        return None
    questions = await db.scalars(
        select(InterviewCompanionQuestion)
        .where(InterviewCompanionQuestion.session_id == session_id)
        .order_by(InterviewCompanionQuestion.seq)
    )
    return CompanionView(
        id=row.id,
        state="stopped",
        saved=True,
        context=CompanionContext.model_validate(row.context),
        notes=row.notes,
        questions=tuple(
            CompanionQuestion.model_validate(
                {
                    "seq": asked.seq,
                    "text": asked.text,
                    "origin": asked.origin,
                    "suggestion": asked.suggestion,
                }
            )
            for asked in questions
        ),
        created_at=row.created_at,
        stopped_at=row.stopped_at,
    )


async def newest(db: AsyncSession) -> tuple[CompanionSummary, ...]:
    count = (
        select(func.count())
        .where(InterviewCompanionQuestion.session_id == InterviewCompanionSession.id)
        .scalar_subquery()
    )
    found = await db.execute(
        select(InterviewCompanionSession, count)
        .order_by(InterviewCompanionSession.created_at.desc(), InterviewCompanionSession.id)
        .limit(MAX_LISTED)
    )
    return tuple(
        CompanionSummary(
            id=row.id,
            state="stopped",
            company=row.context.get("company", ""),
            role=row.context.get("role", ""),
            questions=questions,
            created_at=row.created_at,
        )
        for row, questions in found
    )


async def delete(db: AsyncSession, session_id: uuid.UUID) -> None:
    """Remove the session. Its questions go with it (ON DELETE CASCADE)."""
    await db.execute(
        sql_delete(InterviewCompanionSession).where(InterviewCompanionSession.id == session_id)
    )
    await db.commit()
