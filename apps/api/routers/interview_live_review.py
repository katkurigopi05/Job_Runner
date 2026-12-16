"""The separately consented content review for a finished live interview."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body
from pydantic import BeforeValidator

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from apps.api.routers.interview_live import _report, _session_lock
from packages.core.enums import ErrorCode
from packages.core.models_interview_live import InterviewLiveSession
from packages.interview.live import review, store
from packages.interview.live.contracts import ReviewRequest, SessionReport

router = APIRouter(prefix="/interview/live", tags=["interview-live"])


def _check_consent(value: object) -> object:
    # Literal[True] alone also accepts JSON numbers equal to True.
    if not isinstance(value, dict) or value.get("consent") is not True:
        raise ValueError("Consent must be the boolean true.")
    return value


ReviewBody = Annotated[ReviewRequest, Body(), BeforeValidator(_check_consent)]


async def _completed_session(db: SessionDep, session_id: UUID) -> InterviewLiveSession:
    row = await store.get_session(db, session_id, lock=True)
    if row is None:
        raise ApiError(ErrorCode.NOT_FOUND, "No such interview session.")
    if row.state != "completed":
        raise ApiError(ErrorCode.INVALID_STATE, "Finish the interview before asking for a review.")
    return row


def _stored_report(row: InterviewLiveSession) -> SessionReport | None:
    return SessionReport.model_validate(row.report) if row.report is not None else None


async def _review_completed(db: SessionDep, session_id: UUID) -> SessionReport:
    row = await _completed_session(db, session_id)
    original = _stored_report(row)
    if original is not None and review.is_reviewed(original):
        return original

    turns = await store.turns_of(db, session_id)
    original = original if original is not None else _report(row, turns)
    asked = {
        turn.seq: store.interviewer_turn(turn) for turn in turns if turn.role == store.INTERVIEWER
    }
    interview_type = store.config_of(row).interview_type
    # The privacy wrapper reads contact identifiers in its own DB session.
    # Release this read-only transaction and its row lock before the call.
    await db.rollback()
    try:
        reviewed = await review.content_review(interview_type, original, asked)
    except review.ReviewUnavailable:
        raise ApiError(
            ErrorCode.INTERNAL_ERROR, "Kaggle could not complete this review, so nothing was saved."
        ) from None

    if reviewed is original:
        return original

    row = await _completed_session(db, session_id)
    current = _stored_report(row)
    if current is not None and review.is_reviewed(current):
        return current
    if current is None:
        current = _report(row, await store.turns_of(db, session_id))
    if current != original:
        raise ApiError(ErrorCode.INVALID_STATE, "The report changed while it was being reviewed.")
    row.report = reviewed.model_dump(mode="json")
    await db.commit()
    return reviewed


@router.post("/sessions/{session_id}/review", response_model=SessionReport)
async def review_session(session_id: UUID, body: ReviewBody, db: SessionDep) -> SessionReport:
    async with _session_lock(session_id):
        return await _review_completed(db, session_id)
