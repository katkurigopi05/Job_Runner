"""The live mock interview's session routes (docs/implementation/LIVE_INTERVIEW_CONTRACT.md).

Everything here runs on this machine except one optional call to the owner's
Kaggle notebook: for a session started from an application with remote AI
ticked, questions from the posting, sending only its title and description,
once (`posting.prepare`). No answer leaves the machine during an interview:
follow-ups are worded by the local templates (owner, 2026-12-15). The review
of a finished session is in `interview_live_review.py`. Logs carry ids,
lengths and timings, never what was said.

`next` and `finalize` for one session are serialized in this process by a
per-session lock, so a retried request waits and then finds what the first
one wrote. Across processes the session's row lock does it: a turn is
inserted, and a session finished or expired, only under `SELECT … FOR
UPDATE`, so a report holds every answer saved before it and none is saved
after it. The unique constraints on (session, seq) and (session, answer_id)
are the last line, and a violation of either returns the stored turn.

A session that stops (paused, finished, expired or deleted) discards the
audio of every answer it still holds once the change is committed
(`interview_live_buffers`), and a database failure on a route that saves an
answer, a checkpoint or a report answers `internal_error` without the bound
values (`interview_live_failures`; retention audit, brief 60).
"""

from __future__ import annotations

import asyncio
import shutil
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from time import perf_counter
from typing import Annotated
from weakref import WeakValueDictionary

import structlog
from fastapi import APIRouter, Depends, Path, Query, Response
from sqlalchemy.exc import IntegrityError

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from apps.api.routers import interview_live_buffers as buffers
from apps.api.routers.interview_live_failures import database_failures
from apps.api.routers.interview_live_guard import (
    NowDep,
    require_finalizable_session,
    require_stored_active_session,
    settle_expired_sessions,
)
from apps.api.routers.interview_live_guard import current_time as current_time
from packages.core.enums import ErrorCode
from packages.core.models_interview_live import InterviewLiveSession, InterviewLiveTurn
from packages.interview.live import engine, insights, notes, posting, store, vetted
from packages.interview.live.contracts import (
    AnswerFinalize,
    CandidateTurn,
    Checkpoint,
    DeliveryMetrics,
    EvaluationNote,
    FinalTranscript,
    InterviewerTurn,
    Readiness,
    SessionAction,
    SessionCreate,
    SessionPage,
    SessionReport,
    SessionView,
    StreamingTranscriber,
    TurnCorrection,
    Word,
    get_transcriber,
)
from packages.interview.live.questions import (
    PERSONAL_SOURCES,
    Question,
    Style,
    plan_questions,
    project_questions,
    resume_questions,
)

router = APIRouter(prefix="/interview/live", tags=["interview-live"])
log = structlog.get_logger(__name__)


TranscriberDep = Annotated[StreamingTranscriber, Depends(get_transcriber)]
#: On every route that saves an answer, a checkpoint or a report, and listed
#: first, so a failure in a session check resolved after it is mapped too.
_SAVES = Depends(database_failures)

_LOCKS: WeakValueDictionary[uuid.UUID, asyncio.Lock] = WeakValueDictionary()


def _session_lock(session_id: uuid.UUID) -> asyncio.Lock:
    lock = _LOCKS.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        _LOCKS[session_id] = lock
    return lock


# --------------------------------------------------------------------------
# Loading, settling and finishing a session
# --------------------------------------------------------------------------


async def _load(
    db: SessionDep, session_id: uuid.UUID, *, lock: bool = False
) -> InterviewLiveSession:
    row = await store.get_session(db, session_id, lock=lock)
    if row is None:
        raise ApiError(ErrorCode.NOT_FOUND, "No such interview session.")
    return row


def _report(row: InterviewLiveSession, turns: list[InterviewLiveTurn]) -> SessionReport:
    asked = [
        (store.interviewer_turn(t), store.notes_of(t.notes))
        for t in turns
        if t.role == store.INTERVIEWER
    ]
    answers = {
        t.question_seq: store.candidate_turn(t)
        for t in turns
        if t.role == store.CANDIDATE and t.question_seq is not None
    }
    return notes.build_report(
        row.id,
        asked,
        answers,
        posting_selected_remotely=posting.selected_remotely(row.memory or {}),
    )


def _cached_report(row: InterviewLiveSession) -> SessionReport | None:
    """The stored report, or None to rebuild it: when there is none, or when reading its
    notes back changes them (review 66: an older build stored an excerpt of the answer
    after a note's phrase). A report rebuilt from the turns reads their notes back too.
    """
    if row.report is None:
        return None
    cached = SessionReport.model_validate(row.report)
    return cached if vetted.read_back_report(cached) == cached else None


async def _stored_report(db: SessionDep, row: InterviewLiveSession) -> tuple[SessionReport, bool]:
    """A completed session's report, and True when it was rebuilt onto the row: commit it.

    Rebuilt when the stored one is missing (settled by the history list, which
    writes no report) or its notes no longer read back unchanged; under the row
    lock, so the build sees every turn.
    """
    report = _cached_report(row)
    if report is not None:
        return report, False
    await store.get_session(db, row.id, lock=True)
    report = _cached_report(row)
    if report is not None:
        return report, False
    report = _report(row, await store.turns_of(db, row.id))
    row.report = report.model_dump(mode="json")
    return report, True


async def _finish(db: SessionDep, row: InterviewLiveSession, clock: engine.Clock) -> None:
    """Complete the session and store its report."""
    store.apply_clock(row, clock)
    row.report = _report(row, await store.turns_of(db, row.id)).model_dump(mode="json")
    log.info("interview_live_finished", session_id=str(row.id), elapsed_s=round(clock.elapsed_s, 1))


def _expired(row: InterviewLiveSession, now: datetime) -> engine.Clock | None:
    clock = engine.expire(store.clock_of(row), store.config_of(row).duration_minutes, now)
    return None if clock.state == row.state else clock


async def _settle(
    db: SessionDep, row: InterviewLiveSession, now: datetime, *, locked: bool = False
) -> bool:
    """Finish a session whose time has run out, under its row lock. True when it changed.

    `locked` says the caller already holds the lock; otherwise it is taken
    (and the row read again) only when the session looks due.
    """
    if _expired(row, now) is None:
        return False
    if not locked:
        await store.get_session(db, row.id, lock=True)
    clock = _expired(row, now)
    if clock is None:
        return False
    await _finish(db, row, clock)
    return True


def _require_active(row: InterviewLiveSession) -> None:
    if row.state != "active":
        raise ApiError(ErrorCode.INVALID_STATE, f"The interview session is {row.state}.")


async def _stop_audio(transcriber: StreamingTranscriber, row: InterviewLiveSession) -> None:
    """Discard every answer buffer of a session that is no longer active. After the commit."""
    if row.state != "active":
        await buffers.close(transcriber, row.id, store.checkpoint_of(row).open_answer_id)


async def _view(db: SessionDep, row: InterviewLiveSession, now: datetime) -> SessionView:
    return store.session_view(row, await store.turns_of(db, row.id), now)


# --------------------------------------------------------------------------
# Readiness and sessions
# --------------------------------------------------------------------------


@router.get("/readiness", response_model=Readiness)
async def readiness(transcriber: TranscriberDep) -> Readiness:
    """Local checks only. Kaggle is `unconfigured` or `unchecked`: nothing is contacted."""
    name, loaded = transcriber.ready()
    state = engine.kaggle_configuration()
    return Readiness(
        whisper_model=name,
        whisper_loaded=loaded,
        ffmpeg=shutil.which("ffmpeg") is not None,
        kaggle_state=state,
        remote_available=state != "unconfigured",
        disclosure=engine.REMOTE_DISCLOSURE,
    )


@router.post("/sessions", response_model=SessionView, status_code=201)
async def create_session(body: SessionCreate, db: SessionDep, now: NowDep) -> SessionView:
    missing = await store.missing_reference(db, body)
    if missing is not None:
        raise ApiError(ErrorCode.INVALID_REQUEST, f"No such {missing}.")
    personalized: tuple[str, ...] = ()
    if body.mode == "mock" and body.interview_type != "salary_negotiation":
        history = await store.insight_sessions(db, insights.WEAKNESS_SESSIONS)
        if history:
            personalized = insights.personalized(
                history, await store.bank_answers(db), body.interview_type
            )
    row = await store.open_session(db, body, now, personalized=personalized)
    await posting.prepare(db, row.id)  # one Kaggle call, only with remote_ai and an application
    log.info(
        "interview_live_created",
        session_id=str(row.id),
        interview_type=body.interview_type,
        duration_minutes=body.duration_minutes,
        remote_ai=body.remote_ai,
    )
    return store.session_view(row, [], now)


@router.get("/sessions", response_model=SessionPage, dependencies=[_SAVES])
async def list_sessions(
    db: SessionDep,
    now: NowDep,
    transcriber: TranscriberDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
) -> SessionPage:
    try:
        position = store.decode_cursor(cursor) if cursor else None
    except store.BadCursor as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, str(exc)) from None
    settled = await settle_expired_sessions(db, now)
    if settled:
        await db.commit()
        log.info("interview_live_expired", sessions=len(settled))
        for settled_id in settled:
            await buffers.close(transcriber, settled_id)
    items, next_cursor = await store.page_sessions(db, limit, position)
    return SessionPage(items=tuple(items), next_cursor=next_cursor)


@router.get("/sessions/{session_id}", response_model=SessionView, dependencies=[_SAVES])
async def get_session(
    session_id: uuid.UUID, db: SessionDep, now: NowDep, transcriber: TranscriberDep
) -> SessionView:
    row = await _load(db, session_id)
    if await _settle(db, row, now):
        await db.commit()
        await _stop_audio(transcriber, row)
    return await _view(db, row, now)


@router.delete("/sessions/{session_id}", status_code=204, dependencies=[_SAVES])
async def delete_session(
    session_id: uuid.UUID, db: SessionDep, transcriber: TranscriberDep
) -> Response:
    row = await _load(db, session_id)
    open_answer = store.checkpoint_of(row).open_answer_id
    await store.delete_session(db, row.id)
    await db.commit()
    # Audio still buffered for answers that can no longer be finalized.
    await buffers.close(transcriber, session_id, open_answer)
    log.info("interview_live_deleted", session_id=str(session_id))
    return Response(status_code=204)


@router.put("/sessions/{session_id}/checkpoint", response_model=SessionView, dependencies=[_SAVES])
async def save_checkpoint(
    session_id: uuid.UUID,
    body: Checkpoint,
    db: SessionDep,
    now: NowDep,
    transcriber: TranscriberDep,
) -> SessionView:
    row = await _load(db, session_id, lock=True)
    settled = await _settle(db, row, now, locked=True)
    row.checkpoint = body.model_dump(mode="json")
    await db.commit()
    if settled:
        await _stop_audio(transcriber, row)
    return await _view(db, row, now)


@router.get("/sessions/{session_id}/report", response_model=SessionReport, dependencies=[_SAVES])
async def get_report(
    session_id: uuid.UUID, db: SessionDep, now: NowDep, transcriber: TranscriberDep
) -> SessionReport:
    row = await _load(db, session_id)
    settled = changed = await _settle(db, row, now)
    if row.state != "completed":
        raise ApiError(ErrorCode.INVALID_STATE, "The report is built when the session finishes.")
    report, rebuilt = await _stored_report(db, row)
    if changed or rebuilt:
        await db.commit()
    if settled:
        await _stop_audio(transcriber, row)
    return report


# --------------------------------------------------------------------------
# The next interviewer turn
# --------------------------------------------------------------------------


async def _personal_questions(db: SessionDep, row: InterviewLiveSession) -> list[Question]:
    """Questions from saved material, postings, and recent interview weaknesses."""
    config = store.config_of(row)
    sources = PERSONAL_SOURCES[config.interview_type]
    found: dict[str, list[Question]] = {}
    if "plan" in sources:
        found["plan"] = plan_questions(await store.plan_progress(db, config))
    if "resume" in sources or "project" in sources:
        resume = await store.chosen_resume(db, config)
        found["resume"] = resume_questions(store.section_names(resume))
        if "project" in sources:
            candidate = resume.candidate_id if resume is not None else None
            found["project"] = project_questions(await store.project_names(db, candidate))
    personal = [q for source in sources for q in found.get(source, [])]
    memory = row.memory or {}
    personal.extend(insights.personalized_of(memory, config.interview_type))
    return posting.merged(memory, config.interview_type, personal)


def _history(turns: list[InterviewLiveTurn]) -> list[engine.AskedTurn]:
    answers = {t.question_seq: t.text for t in turns if t.role == store.CANDIDATE}
    return [
        engine.AskedTurn(
            seq=t.seq,
            kind=t.kind,  # type: ignore[arg-type]
            question_key=t.question_key or "",
            topic=t.topic or "",
            difficulty=store.level_of(t.difficulty),
            answer=answers.get(t.seq),
        )
        for t in turns
        if t.role == store.INTERVIEWER
    ]


_REPEAT = EvaluationNote(
    source="rules",
    category="repeat",
    status="warn",
    detail=(
        f"Asked in one of your last {engine.RECENT_SESSIONS} sessions of this type: "
        "it had no fresh questions left."
    ),
)


def _interviewer_row(
    row: InterviewLiveSession, seq: int, planned: engine.Planned, now: datetime
) -> InterviewLiveTurn:
    interviewer = store.config_of(row).interviewer
    every_note = (_REPEAT,) if planned.repeat else ()
    return InterviewLiveTurn(
        session_id=row.id,
        seq=seq,
        role=store.INTERVIEWER,
        kind=planned.kind,
        question_key=planned.question_key,
        text=engine.spoken(planned, interviewer),
        corrected=False,
        words=[],
        metrics={},
        notes=[n.model_dump(mode="json") for n in every_note],
        topic=planned.topic,
        difficulty=planned.difficulty,
        source=planned.source,
        created_at=now,
    )


def _remember(row: InterviewLiveSession, seq: int, planned: engine.Planned, plain: str) -> None:
    if planned.question is not None:
        row.memory = engine.remember_question(
            row.memory or {}, seq, planned.question, planned.style
        )
    else:
        row.memory = engine.remember_turn(row.memory or {}, seq, planned.style, plain)


async def _plan(
    db: SessionDep, row: InterviewLiveSession, turns: list[InterviewLiveTurn], now: datetime
) -> engine.Planned:
    config = store.config_of(row)
    practice = engine.practice_of(row.memory or {})
    planned = engine.plan_next(
        interview_type=config.interview_type,
        interviewer=config.interviewer,
        history=_history(turns),
        memory=row.memory or {},
        remaining_s=engine.remaining(store.clock_of(row), config.duration_minutes, now),
        level=store.level_of(row.current_difficulty),
        personal=() if practice else await _personal_questions(db, row),
        recent=() if practice else await store.recent_asked(db, row),
        practice=practice,
    )
    if planned is None:
        raise ApiError(ErrorCode.INVALID_STATE, "The closing question has been answered.")
    return planned


async def _locked_open(
    db: SessionDep, session_id: uuid.UUID, now: datetime, transcriber: StreamingTranscriber
) -> InterviewLiveSession:
    """The session under its row lock, settled; refused when it has finished."""
    row = await _load(db, session_id, lock=True)
    await _settle(db, row, now, locked=True)
    if row.state == "completed":
        await db.commit()  # keep the settling; release the lock
        await _stop_audio(transcriber, row)
        raise ApiError(ErrorCode.INVALID_STATE, "The interview session is completed.")
    return row


@router.post(
    "/sessions/{session_id}/next",
    response_model=InterviewerTurn,
    dependencies=[_SAVES, Depends(require_stored_active_session)],
)
async def next_turn(
    session_id: uuid.UUID, db: SessionDep, now: NowDep, transcriber: TranscriberDep
) -> InterviewerTurn:
    async with _session_lock(session_id):
        row = await _load(db, session_id)
        if await _settle(db, row, now):
            await db.commit()
            await _stop_audio(transcriber, row)
        _require_active(row)
        turns = await store.turns_of(db, row.id)
        pending = store.pending_question(turns)
        if pending is not None:
            return store.interviewer_turn(pending)
        # For practice, choose from the latest asked turns under the row lock.
        planned = None if (row.memory or {}).get("practice") else await _plan(db, row, turns, now)
        await db.commit()
        # A turn is inserted only under the row lock. Paused meanwhile is fine:
        # the turn waits as the pending question.
        row = await _locked_open(db, session_id, now, transcriber)
        turns = await store.turns_of(db, row.id)
        pending = store.pending_question(turns)
        if pending is not None:  # another worker asked first
            await db.commit()
            return store.interviewer_turn(pending)
        if planned is None:
            planned = await _plan(db, row, turns, now)
        seq = store.next_seq(turns)
        turn = _interviewer_row(row, seq, planned, now)
        db.add(turn)
        _remember(row, seq, planned, planned.plain)
        try:
            await db.flush()
            await db.commit()
        except IntegrityError:
            await db.rollback()
            pending = store.pending_question(await store.turns_of(db, session_id))
            if pending is None:
                raise ApiError(
                    ErrorCode.INVALID_STATE, "The session changed meanwhile. Ask again."
                ) from None
            return store.interviewer_turn(pending)
        log.info(
            "interview_live_next",
            session_id=str(row.id),
            seq=seq,
            kind=planned.kind,
            source=turn.source,
            difficulty=planned.difficulty,
        )
        return store.interviewer_turn(turn)


@router.post("/sessions/{session_id}/{action}", response_model=SessionView, dependencies=[_SAVES])
async def act(
    session_id: uuid.UUID,
    action: SessionAction,
    db: SessionDep,
    now: NowDep,
    transcriber: TranscriberDep,
) -> SessionView:
    row = await _load(db, session_id, lock=True)
    await _settle(db, row, now, locked=True)
    clock = store.clock_of(row)
    try:
        after = engine.act(clock, action, now)
    except engine.InvalidEdge as exc:
        await db.commit()
        await _stop_audio(transcriber, row)  # settled as expired, or already stopped
        raise ApiError(ErrorCode.INVALID_STATE, str(exc)) from None
    if after is not clock:
        if after.state == "completed":
            await _finish(db, row, after)
        else:
            store.apply_clock(row, after)
        log.info("interview_live_action", session_id=str(row.id), action=action, state=after.state)
    await db.commit()
    await _stop_audio(transcriber, row)
    return await _view(db, row, now)


# --------------------------------------------------------------------------
# Answers
# --------------------------------------------------------------------------


def _same_answer(stored: InterviewLiveTurn, body: AnswerFinalize) -> CandidateTurn:
    if stored.question_seq != body.question_seq:
        raise ApiError(
            ErrorCode.INVALID_STATE,
            f"This answer id already answered question {stored.question_seq}.",
        )
    return store.candidate_turn(stored)


def _answerable(turns: list[InterviewLiveTurn], question_seq: int) -> InterviewLiveTurn:
    question = next(
        (t for t in turns if t.seq == question_seq and t.role == store.INTERVIEWER), None
    )
    if question is None:
        raise ApiError(ErrorCode.INVALID_REQUEST, f"No question {question_seq} in this session.")
    if any(t.role == store.CANDIDATE and t.question_seq == question_seq for t in turns):
        raise ApiError(ErrorCode.INVALID_STATE, f"Question {question_seq} already has an answer.")
    return question


async def _transcribe(
    transcriber: StreamingTranscriber, session_id: uuid.UUID, answer_id: uuid.UUID
) -> FinalTranscript | None:
    """The transcriber's final pass. A failure keeps the audio for a retry and saves no turn."""
    try:
        return await asyncio.to_thread(transcriber.finalize, session_id, answer_id)
    except Exception as exc:  # the contract: any finalize failure is internal_error
        log.error(
            "interview_live_transcribe_failed",
            session_id=str(session_id),
            answer_id=str(answer_id),
            error_type=type(exc).__name__,
        )
        raise ApiError(
            ErrorCode.INTERNAL_ERROR,
            "Transcribing this answer failed. Its audio is kept: try finalizing it again.",
        ) from None


def _answer_parts(
    heard: FinalTranscript | None, typed: str | None
) -> tuple[str, tuple[Word, ...], DeliveryMetrics, bool]:
    """The answer's text, word timings, metrics and whether typed text replaced what was heard."""
    text = typed.strip() if typed and typed.strip() else None
    if heard is None:
        if text is None:
            raise ApiError(
                ErrorCode.INVALID_REQUEST, "No audio arrived for this answer and no text was typed."
            )
        return text, (), DeliveryMetrics(duration_s=0, words=notes.word_count(text)), False
    if text is not None:
        return text, heard.words, heard.metrics, True
    if not heard.text.strip():
        raise ApiError(
            ErrorCode.INVALID_REQUEST, "Nothing was heard in this answer. Type it, or answer again."
        )
    return heard.text.strip(), heard.words, heard.metrics, False


def _question_meta(
    row: InterviewLiveSession, turns: list[InterviewLiveTurn], question_seq: int
) -> tuple[Style, str]:
    meta = engine.turn_meta(row.memory or {}, question_seq)
    if meta is not None and meta[1]:
        return meta
    spoken = next((t.text for t in turns if t.seq == question_seq), "")
    return (meta[0] if meta else "concept"), spoken


def _step_difficulty(row: InterviewLiveSession, style: Style, question: str, answer: str) -> None:
    """Adaptive sessions step on two strong or two weak answers in a row."""
    if store.config_of(row).difficulty != "adaptive":
        return
    level, streak = engine.step_level(
        store.level_of(row.current_difficulty),
        engine.streak_of(row.memory or {}),
        notes.verdict(style, question, answer),
    )
    row.current_difficulty = level
    row.memory = engine.remember_streak(row.memory or {}, streak)


#: What a final transcription gives a turn: text, word timings, metrics, whether typed over audio.
_Parts = tuple[str, tuple[Word, ...], DeliveryMetrics, bool]


async def _commit_answer(
    db: SessionDep,
    turn: InterviewLiveTurn,
    body: AnswerFinalize,
    then: Callable[[], Awaitable[object]] | None = None,
) -> CandidateTurn:
    """Flush the answer, run `then` (finishing or settling the session), commit.

    One recovery boundary: a unique violation raised at flush, in `then`'s
    queries or at commit is rolled back, and the turn already stored for this
    answer id is returned if it answers the same question.
    """
    session_id, answer_id = turn.session_id, turn.answer_id
    try:
        await db.flush()
        if then is not None:
            await then()
        await db.commit()
    except IntegrityError:
        await db.rollback()
        stored = await store.answer_turn(db, session_id, answer_id) if answer_id else None
        if stored is None:
            raise ApiError(
                ErrorCode.INVALID_STATE, "The session changed while this answer was saved."
            ) from None
        return _same_answer(stored, body)
    return store.candidate_turn(turn)


async def _save_answer(
    db: SessionDep,
    session_id: uuid.UUID,
    answer_id: uuid.UUID,
    body: AnswerFinalize,
    parts: _Parts,
    now: datetime,
) -> tuple[CandidateTurn, bool, bool]:
    """Insert the answer under the session's row lock: the turn, whether it is new,
    and whether saving it stopped the session (the closing answer, or time ran out).

    Finish, pause and expiry take the same lock, so either they wait and the
    report holds this answer, or they came first and the answer is refused
    unsaved.
    A session still active in the database keeps an answer whose time ran out
    while it was transcribed, then finishes in the same transaction.
    """
    row = await _load(db, session_id, lock=True)
    stored = await store.answer_turn(db, row.id, answer_id)
    if stored is not None:
        await db.commit()
        return _same_answer(stored, body), False, False
    if row.state != "active":  # paused or finished while it was transcribed
        await db.commit()
        raise ApiError(
            ErrorCode.INVALID_STATE, f"The session was {row.state} before this answer was saved."
        )
    turns = await store.turns_of(db, row.id)
    question = _answerable(turns, body.question_seq)
    text, words, metrics, corrected = parts
    style, plain = _question_meta(row, turns, question.seq)
    own_notes = (*notes.rule_notes(style, plain, text), *notes.measured_notes(metrics, style))
    turn = InterviewLiveTurn(
        session_id=row.id,
        seq=store.next_seq(turns),
        role=store.CANDIDATE,
        kind=store.ANSWER_KIND,
        question_seq=question.seq,
        answer_id=answer_id,
        text=text,
        corrected=corrected,
        words=[w.model_dump(mode="json") for w in words],
        metrics=metrics.model_dump(mode="json"),
        notes=[n.model_dump(mode="json") for n in own_notes],
        created_at=now,
    )
    db.add(turn)
    if question.kind == "closing":
        clock = engine.act(store.clock_of(row), "finish", now)
        return await _commit_answer(db, turn, body, lambda: _finish(db, row, clock)), True, True
    _step_difficulty(row, style, plain, text)
    expires = _expired(row, now) is not None  # read before the commit: a recovery expires `row`
    saved = await _commit_answer(db, turn, body, lambda: _settle(db, row, now, locked=True))
    return saved, True, expires


@router.post(
    "/sessions/{session_id}/answers/{answer_id}/finalize",
    response_model=CandidateTurn,
    dependencies=[_SAVES, Depends(require_finalizable_session)],
)
async def finalize_answer(
    session_id: uuid.UUID,
    answer_id: uuid.UUID,
    body: AnswerFinalize,
    db: SessionDep,
    now: NowDep,
    transcriber: TranscriberDep,
) -> CandidateTurn:
    """Save an answer. An exact retry gets the stored turn, even once the session stopped."""
    async with _session_lock(session_id):
        row = await _load(db, session_id)
        stored = await store.answer_turn(db, row.id, answer_id)
        if stored is not None:
            return _same_answer(stored, body)
        _require_active(row)
        _answerable(await store.turns_of(db, row.id), body.question_seq)
        await db.commit()  # no transaction or lock is held while whisper runs
        started = perf_counter()
        heard = await _transcribe(transcriber, session_id, answer_id)
        buffers.forget(session_id, answer_id)  # the transcriber closed it
        transcribe_ms = round((perf_counter() - started) * 1000)
        parts = _answer_parts(heard, body.text)
        saved, is_new, stopped = await _save_answer(db, session_id, answer_id, body, parts, now)
        if stopped:
            await buffers.close(transcriber, session_id)
        if is_new:
            log.info(
                "interview_live_answer",
                session_id=str(session_id),
                seq=saved.seq,
                question_seq=saved.question_seq,
                chars=len(saved.text),
                words=saved.metrics.words,
                audio_s=saved.metrics.duration_s,
                typed=heard is None,
                corrected=saved.corrected,
                transcribe_ms=transcribe_ms,
            )
        return saved


@router.patch(
    "/sessions/{session_id}/turns/{seq}", response_model=CandidateTurn, dependencies=[_SAVES]
)
async def correct_turn(
    session_id: uuid.UUID,
    seq: Annotated[int, Path(ge=0)],
    body: TurnCorrection,
    db: SessionDep,
    now: NowDep,
    transcriber: TranscriberDep,
) -> CandidateTurn:
    """Replace an answer's transcript. Measured notes stay; rule notes are read again.

    A review's model notes go: they judged the old text, and the answer may be
    reviewed again."""
    async with _session_lock(session_id):
        row = await _load(db, session_id, lock=True)
        settled = await _settle(db, row, now, locked=True)
        turns = await store.turns_of(db, row.id)
        target = next((t for t in turns if t.seq == seq), None)
        if target is None:
            raise ApiError(ErrorCode.NOT_FOUND, f"No turn {seq} in this session.")
        if target.role != store.CANDIDATE or target.question_seq is None:
            raise ApiError(ErrorCode.INVALID_REQUEST, "Only an answer can be corrected.")
        text = body.text.strip()
        if not text:
            raise ApiError(ErrorCode.INVALID_REQUEST, "The corrected text is empty.")
        style, plain = _question_meta(row, turns, target.question_seq)
        kept = [n for n in store.notes_of(target.notes) if n.source == "measured"]
        target.text = text
        target.corrected = True
        target.notes = [
            n.model_dump(mode="json") for n in (*notes.rule_notes(style, plain, text), *kept)
        ]
        if row.state == "completed":
            row.report = _report(row, turns).model_dump(mode="json")
        await db.commit()
        if settled:
            await _stop_audio(transcriber, row)
        log.info("interview_live_corrected", session_id=str(row.id), seq=seq, chars=len(text))
        return store.candidate_turn(target)
