"""The owner's review of a finished live interview with Kaggle, answer by answer.

Owner's decision (2026-12-15): the owner approves each answer.
- `GET …/review/preview` builds every answer exactly as it would be sent, on
  this machine, and never builds a provider.
- `POST …/review` sends only the answers named in `answer_ids`, each with its
  question when that is the bank's wording. A flagged answer the owner ticked
  is sent: they have seen its text. An id that is not an answer of this
  session is refused before anything is sent. An answer that already holds
  model notes is not sent again.

A review's notes are stored on the answer's own turn, so the report rebuilt
from the turns keeps them, and a correction drops only that answer's notes.
No transaction stays open across the call. The notes are saved under the row
lock, and only if no ticked answer was corrected meanwhile. Logs carry counts
and timings, never text.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

import structlog
from fastapi import APIRouter, Body
from pydantic import BeforeValidator

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from apps.api.routers.interview_live import _report, _session_lock
from packages.core.enums import ErrorCode
from packages.core.models_interview_live import InterviewLiveSession, InterviewLiveTurn
from packages.interview.live import review, store
from packages.interview.live.contracts import (
    EvaluationNote,
    ReviewPreview,
    ReviewRequest,
    SessionReport,
)

router = APIRouter(prefix="/interview/live", tags=["interview-live"])
log = structlog.get_logger(__name__)


def _check_consent(value: object) -> object:
    # Literal[True] alone also accepts JSON numbers equal to True.
    if not isinstance(value, dict) or value.get("consent") is not True:
        raise ValueError("Consent must be the boolean true.")
    return value


ReviewBody = Annotated[ReviewRequest, Body(), BeforeValidator(_check_consent)]


async def _completed_session(
    db: SessionDep, session_id: UUID, *, lock: bool = True
) -> InterviewLiveSession:
    row = await store.get_session(db, session_id, lock=lock)
    if row is None:
        raise ApiError(ErrorCode.NOT_FOUND, "No such interview session.")
    if row.state != "completed":
        raise ApiError(ErrorCode.INVALID_STATE, "Finish the interview before asking for a review.")
    return row


def _answer_turns(turns: list[InterviewLiveTurn]) -> dict[UUID, InterviewLiveTurn]:
    return {
        t.answer_id: t
        for t in turns
        if t.role == store.CANDIDATE and t.answer_id is not None and t.question_seq is not None
    }


def _candidates(
    row: InterviewLiveSession, turns: list[InterviewLiveTurn]
) -> tuple[review.Candidate, ...]:
    asked = {t.seq: store.interviewer_turn(t) for t in turns if t.role == store.INTERVIEWER}
    answers = [store.candidate_turn(t) for t in _answer_turns(turns).values()]
    return review.candidates(store.config_of(row).interview_type, asked, answers)


def _current_report(row: InterviewLiveSession, turns: list[InterviewLiveTurn]) -> SessionReport:
    if row.report is not None:
        return SessionReport.model_validate(row.report)
    return _report(row, turns)


@router.get("/sessions/{session_id}/review/preview", response_model=ReviewPreview)
async def review_preview(session_id: UUID, db: SessionDep) -> ReviewPreview:
    """Every answer as it would be sent, with the filter's reason to start it unticked."""
    row = await _completed_session(db, session_id, lock=False)
    return review.preview(_candidates(row, await store.turns_of(db, session_id)))


def _ticked(
    found: tuple[review.Candidate, ...], answer_ids: tuple[UUID, ...]
) -> list[review.Candidate]:
    """The named answers not reviewed yet; any id that is not an answer here is refused."""
    by_id = {c.answer_id: c for c in found}
    if any(answer_id not in by_id for answer_id in answer_ids):
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            "Some ticked answers are not answers of this session, so nothing was sent.",
        )
    return [by_id[i] for i in dict.fromkeys(answer_ids) if not by_id[i].reviewed]


async def _save(
    db: SessionDep,
    session_id: UUID,
    sent: list[review.Candidate],
    added: dict[UUID, tuple[EvaluationNote, ...]],
) -> SessionReport:
    """Store the notes on each answer's turn, unless a ticked answer changed meanwhile."""
    row = await _completed_session(db, session_id)
    turns = await store.turns_of(db, session_id)
    answers = _answer_turns(turns)
    changed = [
        c for c in sent if c.answer_id not in answers or answers[c.answer_id].text != c.transcript
    ]
    if changed:
        await db.rollback()
        raise ApiError(ErrorCode.INVALID_STATE, "An answer changed while it was being reviewed.")
    for answer_id, notes in added.items():
        turn = answers[answer_id]
        held = store.notes_of(turn.notes)
        if any(note.source == "model" for note in held):
            continue  # another review saved first
        turn.notes = [n.model_dump(mode="json") for n in (*held, *notes)]
    report = _report(row, turns)
    row.report = report.model_dump(mode="json")
    await db.commit()
    return report


async def _unchanged_report(db: SessionDep, session_id: UUID) -> SessionReport:
    row = await _completed_session(db, session_id, lock=False)
    report = _current_report(row, await store.turns_of(db, session_id))
    await db.rollback()
    return report


@router.post("/sessions/{session_id}/review", response_model=SessionReport)
async def review_session(session_id: UUID, body: ReviewBody, db: SessionDep) -> SessionReport:
    async with _session_lock(session_id):
        row = await _completed_session(db, session_id)
        sent = _ticked(_candidates(row, await store.turns_of(db, session_id)), body.answer_ids)
        # The privacy wrapper reads contact identifiers in its own DB session.
        # Release this transaction and its row lock before the call.
        await db.rollback()
        if not sent:
            return await _unchanged_report(db, session_id)
        try:
            added = await review.content_review(sent)
        except review.ReviewUnavailable:
            raise ApiError(
                ErrorCode.INTERNAL_ERROR,
                "Kaggle could not complete this review, so nothing was saved.",
            ) from None
        if not added:
            return await _unchanged_report(db, session_id)
        report = await _save(db, session_id, sent, added)
        log.info("interview_live_reviewed", session_id=str(session_id), answers=len(added))
        return report
