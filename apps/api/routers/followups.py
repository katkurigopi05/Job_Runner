"""Recruiter threads and follow-up drafts for an application (Wave 5, part B).

Drafts only. Nothing here sends mail; the page offers a Copy button.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, status

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from apps.api.provider_errors import PROVIDER_FAILURES
from packages.career.contracts import FollowupOut, FollowupRequest, ThreadOut
from packages.career.followups import (
    PROVIDER_NAMES,
    ApplicationNotFound,
    DraftRefused,
    draft_followup,
    list_followups,
    thread_for,
)
from packages.core.enums import ErrorCode

router = APIRouter(prefix="/applications/{application_id}", tags=["followups"])


def _not_found(exc: ApplicationNotFound) -> ApiError:
    return ApiError(ErrorCode.NOT_FOUND, str(exc))


@router.get("/thread", response_model=ThreadOut)
async def get_thread(application_id: uuid.UUID, session: SessionDep) -> ThreadOut:
    try:
        return await thread_for(session, application_id)
    except ApplicationNotFound as exc:
        raise _not_found(exc) from exc


@router.post("/followups", response_model=FollowupOut, status_code=status.HTTP_201_CREATED)
async def create_followup(
    application_id: uuid.UUID, body: FollowupRequest, session: SessionDep
) -> FollowupOut:
    from apps.api.routers.chat import did_not_answer

    try:
        return await draft_followup(session, application_id, body)
    except ApplicationNotFound as exc:
        raise _not_found(exc) from exc
    except DraftRefused as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, str(exc)) from exc
    except PROVIDER_FAILURES as exc:
        raise did_not_answer(PROVIDER_NAMES[body.provider], exc) from None


@router.get("/followups", response_model=list[FollowupOut])
async def get_followups(application_id: uuid.UUID, session: SessionDep) -> list[FollowupOut]:
    try:
        return await list_followups(session, application_id)
    except ApplicationNotFound as exc:
        raise _not_found(exc) from exc
