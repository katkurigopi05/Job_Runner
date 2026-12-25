"""The Interview Companion's routes (`docs/implementation/COMPANION_CONTRACT.md`).

Kept apart from the mock interview (`/interview/live`): its own prefix, tables
and state. No route calls a model or reaches the network. Until Save, what was
asked is held in `companion.registry` and in no row, log line or file.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Annotated

from fastapi import APIRouter, Depends, Path, status

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from apps.api.routers.interview_live_failures import database_failures
from packages.core.enums import ErrorCode
from packages.core.models import Application
from packages.interview.companion import store
from packages.interview.companion.contracts import (
    Action,
    CompanionCreate,
    CompanionList,
    CompanionQuestion,
    CompanionReadiness,
    CompanionSummary,
    CompanionView,
    QuestionAsk,
)
from packages.interview.companion.load import (
    Loaded,
    ResumeAlreadyRecorded,
    SourceNotFound,
    load,
    note_lines,
)
from packages.interview.companion.registry import (
    NoSuchSession,
    NotAllowed,
    Registry,
    UnsavedSession,
    get_registry,
)
from packages.interview.companion.suggest import suggest

#: `database_failures` keeps a failed save's bound text out of every traceback.
router = APIRouter(
    prefix="/interview/companion",
    tags=["interview-companion"],
    dependencies=[Depends(database_failures)],
)

RegistryDep = Annotated[Registry, Depends(get_registry)]

_GONE = "No such session. An unsaved session ends when it is discarded or the API restarts."


def _not_found() -> ApiError:
    return ApiError(ErrorCode.NOT_FOUND, _GONE)


def _refused(reason: NotAllowed) -> ApiError:
    return ApiError(ErrorCode.INVALID_STATE, str(reason))


async def _load(
    db: SessionDep,
    application_id: uuid.UUID,
    plan_id: uuid.UUID | None,
    resume_id: uuid.UUID | None,
) -> Loaded:
    app = await db.get(Application, application_id)
    if app is None:
        raise ApiError(ErrorCode.NOT_FOUND, "Application not found.")
    try:
        return await load(db, app, plan_id=plan_id, resume_id=resume_id)
    except SourceNotFound as missing:
        raise ApiError(ErrorCode.NOT_FOUND, str(missing)) from None
    except ResumeAlreadyRecorded:
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            "The application already records which résumé was submitted.",
        ) from None


async def require_active(session_id: uuid.UUID, registry: RegistryDep) -> UnsavedSession:
    """Refuse a session that is unknown, paused or stopped. Audio routes depend on this."""
    try:
        return registry.require_active(session_id)
    except NoSuchSession:
        raise _not_found() from None
    except NotAllowed as reason:
        raise _refused(reason) from None


@router.get("/readiness", response_model=CompanionReadiness)
async def readiness(
    application_id: uuid.UUID,
    db: SessionDep,
    plan_id: uuid.UUID | None = None,
    resume_id: uuid.UUID | None = None,
) -> CompanionReadiness:
    """What a session for this application would have, and what is missing. Starts nothing."""
    return (await _load(db, application_id, plan_id, resume_id)).readiness


@router.post("/sessions", response_model=CompanionView, status_code=status.HTTP_201_CREATED)
async def create_session(
    body: CompanionCreate, db: SessionDep, registry: RegistryDep
) -> CompanionView:
    """Read the application's records once and start a session, in memory only."""
    try:
        registry.require_room()
        loaded = await _load(db, body.application_id, body.plan_id, body.resume_id)
        records = replace(loaded.records, beside=(*loaded.records.beside, *note_lines(body.notes)))
        return registry.start(records, body.notes).view()
    except NotAllowed as reason:
        raise _refused(reason) from None


@router.get("/sessions", response_model=CompanionList)
async def list_sessions(db: SessionDep, registry: RegistryDep) -> CompanionList:
    return CompanionList(
        unsaved=tuple(
            CompanionSummary(
                id=held.id,
                state=held.state,
                company=held.records.context.company,
                role=held.records.context.role,
                questions=len(held.questions),
                created_at=held.created_at,
            )
            for held in registry.newest_first()
        ),
        saved=await store.newest(db),
    )


@router.get("/sessions/{session_id}", response_model=CompanionView)
async def get_session(
    session_id: uuid.UUID, db: SessionDep, registry: RegistryDep
) -> CompanionView:
    """What a refreshed page reads: the session in memory, or the one that was saved."""
    try:
        return registry.get(session_id).view()
    except NoSuchSession:
        saved = await store.find(db, session_id)
    if saved is None:
        raise _not_found()
    return saved


@router.put("/sessions/{session_id}/questions/{seq}", response_model=CompanionQuestion)
async def ask(
    session_id: uuid.UUID,
    seq: Annotated[int, Path(ge=1)],
    body: QuestionAsk,
    registry: RegistryDep,
) -> CompanionQuestion:
    """Suggest an outline for one question, from the records read at the start.

    A number below the newest is refused: a newer question has replaced it. No
    step waits (a suggestion takes a few milliseconds), so nothing can come in
    between the check and the answer.
    """
    try:
        records = registry.check_number(session_id, seq).records
        suggestion = suggest(body.text, records)
        question = CompanionQuestion(
            seq=seq, text=body.text, origin=body.origin, suggestion=suggestion
        )
        registry.answer(session_id, question)
    except NoSuchSession:
        raise _not_found() from None
    except NotAllowed as reason:
        raise _refused(reason) from None
    return question


@router.post("/sessions/{session_id}/save", response_model=CompanionView)
async def save_session(
    session_id: uuid.UUID, db: SessionDep, registry: RegistryDep
) -> CompanionView:
    """Write a stopped session to the database. The only route that stores text."""
    async with registry.lock(session_id):
        saved = await store.find(db, session_id)
        if saved is not None:
            registry.drop(session_id)
            return saved
        try:
            held = registry.get(session_id)
        except NoSuchSession:
            raise _not_found() from None
        if held.state != "stopped":
            raise ApiError(ErrorCode.INVALID_STATE, "Stop the session before saving it.")
        await store.save(db, held)
        registry.drop(session_id)
        return held.view(saved=True)


@router.post("/sessions/{session_id}/{action}", response_model=CompanionView)
async def act(
    session_id: uuid.UUID, action: Action, db: SessionDep, registry: RegistryDep
) -> CompanionView:
    """Pause, resume or stop. A saved session is over, and refuses all three."""
    try:
        held = registry.act(session_id, action)
    except NotAllowed as reason:
        raise _refused(reason) from None
    except NoSuchSession:
        if await store.find(db, session_id) is None:
            raise _not_found() from None
        raise ApiError(ErrorCode.INVALID_STATE, "The session is saved and closed.") from None
    if held.state != "active":
        await registry.released(session_id)
    return held.view()


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_session(session_id: uuid.UUID, db: SessionDep, registry: RegistryDep) -> None:
    """Discard an unsaved session, or delete a saved one, in any state.

    Memory goes first, so the text is gone even if the database is not
    reachable. Repeating it is fine: what was asked for is that nothing is left.
    """
    registry.drop(session_id)
    await registry.released(session_id)
    async with registry.lock(session_id):
        registry.drop(session_id)
        await store.delete(db, session_id)
