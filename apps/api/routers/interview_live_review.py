"""The owner's review of a finished live interview with Kaggle, answer by answer.

Owner's decision (2026-12-15): the owner approves each answer.
- `GET …/review/preview` builds every answer exactly as it would be sent, on
  this machine, and never builds a provider: the user prompt the privacy
  wrapper's check mode leaves unchanged (`review.outbound`: the answer and
  question masked with readable labels, cut at a word's end), and a
  `revision` fingerprinting it.
- `POST …/review` reads the contacts once, under the session lock, and uses
  that snapshot for every revision check and every string sent; the wrapper
  checks against the same snapshot (review 66, the lead's decision). It sends
  only the answers named in `answers`, each with its question when that is the
  bank's wording. A flagged answer the owner ticked is sent: they have seen
  its text. Refused before anything is sent: an id that is not an answer of
  this session, and a revision that no longer matches what would be sent (the
  answer was edited since the preview, review 53, or a contact added since
  masks it now, review 59). A contact added while the calls run does not
  change them; the next preview masks it. An answer that already holds model
  notes is not sent again.
- It returns `ReviewResult`: an answer is `reviewed` only when a note of its
  was stored; otherwise it is `skipped`, already reviewed or with no note
  that passed the checks.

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
from fastapi import APIRouter, Body, Depends
from pydantic import BeforeValidator

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from apps.api.routers.interview_live import (
    _cached_report,
    _report,
    _session_lock,
    _stored_report,
)
from apps.api.routers.interview_live_failures import database_failures
from packages.core.enums import ErrorCode
from packages.core.models_interview_live import InterviewLiveSession, InterviewLiveTurn
from packages.interview.live import review, store
from packages.interview.live.contracts import (
    ApprovedAnswer,
    EvaluationNote,
    ReviewPreview,
    ReviewRequest,
    ReviewResult,
    ReviewSkipped,
    SessionReport,
)
from packages.llm import privacy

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


async def _contacts() -> privacy.Identifiers:
    """The owner's contacts, read once, to mask what is shown and sent; refuse rather than
    show them. The POST's one read is the snapshot its checks and its calls use."""
    try:
        return await privacy.load_identifiers()
    except Exception as exc:
        log.warning("interview_live_review_contacts_unreadable", error_type=type(exc).__name__)
        raise ApiError(
            ErrorCode.INTERNAL_ERROR,
            "Contact details could not be read to mask them, so nothing was shown or sent.",
        ) from None


async def _candidates(
    row: InterviewLiveSession, turns: list[InterviewLiveTurn], contacts: privacy.Identifiers
) -> tuple[review.Candidate, ...]:
    asked = {t.seq: store.interviewer_turn(t) for t in turns if t.role == store.INTERVIEWER}
    answers = [store.candidate_turn(t) for t in _answer_turns(turns).values()]
    interview_type = store.config_of(row).interview_type
    try:
        return review.candidates(interview_type, asked, answers, contacts)
    except review.UnstablePayload:
        log.warning("interview_live_review_unstable_mask", session_id=str(row.id))
        raise ApiError(
            ErrorCode.INTERNAL_ERROR,
            "An answer could not be masked to one fixed text, so nothing was shown or sent.",
        ) from None


def _current_report(row: InterviewLiveSession, turns: list[InterviewLiveTurn]) -> SessionReport:
    """The stored report, or one rebuilt when its notes do not read back unchanged."""
    return _cached_report(row) or _report(row, turns)


@router.get("/sessions/{session_id}/review/preview", response_model=ReviewPreview)
async def review_preview(session_id: UUID, db: SessionDep) -> ReviewPreview:
    """Every answer as it would be sent, masked, with its revision and the filter's reason."""
    row = await _completed_session(db, session_id, lock=False)
    turns = await store.turns_of(db, session_id)
    return review.preview(await _candidates(row, turns, await _contacts()))


def _approved(
    found: tuple[review.Candidate, ...], answers: tuple[ApprovedAnswer, ...]
) -> tuple[list[review.Candidate], list[ReviewSkipped]]:
    """The approved answers to send, and those already reviewed.

    Refuses, before any provider exists: an id that is not an answer here
    (`invalid_request`), and a revision that is not the text it would send now
    (`invalid_state`), so an answer edited since the preview is never sent.
    """
    by_id = {c.answer_id: c for c in found}
    if any(a.answer_id not in by_id for a in answers):
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            "Some ticked answers are not answers of this session, so nothing was sent.",
        )
    if any(by_id[a.answer_id].revision != a.revision for a in answers):
        raise ApiError(
            ErrorCode.INVALID_STATE,
            "An answer, or a contact detail that masks it, changed since the preview, so "
            "nothing was sent. Reload the preview.",
        )
    ticked = [by_id[a.answer_id] for a in answers]
    already = [
        ReviewSkipped(answer_id=c.answer_id, reason="already_reviewed")
        for c in ticked
        if c.reviewed
    ]
    return [c for c in ticked if not c.reviewed], already


async def _save(
    db: SessionDep,
    session_id: UUID,
    sent: list[review.Candidate],
    added: dict[UUID, tuple[EvaluationNote, ...]],
) -> tuple[SessionReport, list[UUID]]:
    """Store the notes on each answer's turn, unless a ticked answer changed meanwhile.

    Returns the report and the answers whose notes were stored; an answer
    another review stored first keeps that review's notes.
    """
    row = await _completed_session(db, session_id)
    turns = await store.turns_of(db, session_id)
    answers = _answer_turns(turns)
    changed = [
        c for c in sent if c.answer_id not in answers or answers[c.answer_id].text != c.transcript
    ]
    if changed:
        await db.rollback()
        raise ApiError(ErrorCode.INVALID_STATE, "An answer changed while it was being reviewed.")
    stored = []
    for answer_id, notes in added.items():
        turn = answers[answer_id]
        held = store.notes_of(turn.notes)
        if any(note.source == "model" for note in held):
            continue  # another review saved first
        turn.notes = [n.model_dump(mode="json") for n in (*held, *notes)]
        stored.append(answer_id)
    report = _report(row, turns)
    row.report = report.model_dump(mode="json")
    await db.commit()
    return report, stored


async def _unchanged_report(db: SessionDep, session_id: UUID) -> SessionReport:
    """The report when nothing was reviewed; a stale one rebuilt is stored (review 72)."""
    row = await _completed_session(db, session_id, lock=False)
    report, rebuilt = await _stored_report(db, row)
    if rebuilt:
        await db.commit()
    else:
        await db.rollback()
    return report


def _result(
    report: SessionReport,
    ticked: tuple[ApprovedAnswer, ...],
    stored: list[UUID],
    skipped: list[ReviewSkipped],
) -> ReviewResult:
    """Per answer, in the order ticked: reviewed only with a stored note."""
    reasons = {s.answer_id: s.reason for s in skipped}
    done = set(stored)
    return ReviewResult(
        report=report,
        reviewed=tuple(a.answer_id for a in ticked if a.answer_id in done),
        skipped=tuple(
            ReviewSkipped(
                answer_id=a.answer_id, reason=reasons.get(a.answer_id, "no_admissible_notes")
            )
            for a in ticked
            if a.answer_id not in done
        ),
    )


@router.post(
    "/sessions/{session_id}/review",
    response_model=ReviewResult,
    dependencies=[Depends(database_failures)],  # it stores notes and the report
)
async def review_session(session_id: UUID, body: ReviewBody, db: SessionDep) -> ReviewResult:
    async with _session_lock(session_id):
        row = await _completed_session(db, session_id)
        # The request's one contact read: it masks and checks every answer
        # here, and the wrapper checks the calls against it, reading none.
        contacts = await _contacts()
        found = await _candidates(row, await store.turns_of(db, session_id), contacts)
        sent, skipped = _approved(found, body.answers)
        # The calls are slow: release this transaction and its row lock first.
        await db.rollback()
        if not sent:
            report = await _unchanged_report(db, session_id)
            return _result(report, body.answers, [], skipped)
        try:
            added = await review.content_review(sent, contacts)
        except review.PayloadChanged:
            raise ApiError(
                ErrorCode.INVALID_STATE,
                "The text to send did not pass its privacy check, so nothing was sent. "
                "Reload the preview.",
            ) from None
        except review.ReviewUnavailable:
            raise ApiError(
                ErrorCode.INTERNAL_ERROR,
                "Kaggle could not complete this review, so nothing was saved.",
            ) from None
        if not added:
            report = await _unchanged_report(db, session_id)
            return _result(report, body.answers, [], skipped)
        report, stored = await _save(db, session_id, sent, added)
        concurrent = [
            ReviewSkipped(answer_id=i, reason="already_reviewed") for i in added if i not in stored
        ]
        log.info("interview_live_reviewed", session_id=str(session_id), answers=len(stored))
        return _result(report, body.answers, stored, [*skipped, *concurrent])
