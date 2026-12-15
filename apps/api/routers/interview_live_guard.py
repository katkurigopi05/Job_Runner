"""The check both live-interview routers make before touching a session.

Owned by the lead (`docs/implementation/LIVE_INTERVIEW_CONTRACT.md`). It reads
the table with plain SQL so that the audio router, written beside the engine,
does not import the engine's model; the table itself is the engine's migration.
"""

from __future__ import annotations

import uuid

from sqlalchemy import text

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from packages.core.enums import ErrorCode

_STATE = text("SELECT state FROM interview_live_sessions WHERE id = :id")


async def require_active_session(session_id: uuid.UUID, session: SessionDep) -> None:
    """Refuse an unknown session (`not_found`) and one that is not active (`invalid_state`)."""
    state = (await session.execute(_STATE, {"id": session_id})).scalar_one_or_none()
    if state is None:
        raise ApiError(ErrorCode.NOT_FOUND, "No such interview session.")
    if state != "active":
        raise ApiError(ErrorCode.INVALID_STATE, "The interview session is not active.")
