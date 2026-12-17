"""The checks both live-interview routers make before touching a session.

Owned by the lead (`docs/implementation/LIVE_INTERVIEW_CONTRACT.md`); the
expiry predicate and the finalize variant were added by the engine with the
lead's authorization (brief 32). It reads the table with plain SQL so that the
audio router, written beside the engine, does not import the engine's model;
the table itself is the engine's migration.

**One expiry predicate.** A session is over when its active time has reached
its length, whether or not a request has written that down yet. The guard
refuses such a session as not active, and the history list settles every due
session with one UPDATE, both from `EXPIRED` below. `engine.expire` is the
same rule in Python; the tests hold the two to the same second.

Finalize and `next` look at the stored state instead. The answer being given
when time runs out is kept, and the session finishes in that same request
(contract question 3, confirmed by the lead). `next` settles a due session
under its row lock and then refuses it, so the row is written down as
completed, not left active (re-review finding 4, brief 43). A new chunk of
audio is refused, and refusing it discards every answer buffer the session
still holds (`interview_live_buffers`; retention audit, brief 60).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from apps.api.routers import interview_live_buffers as buffers
from packages.core.enums import ErrorCode
from packages.interview.live.contracts import StreamingTranscriber, get_transcriber


def current_time() -> datetime:
    """The clock every live-interview check reads: a dependency, so tests can move it."""
    return datetime.now(UTC)


NowDep = Annotated[datetime, Depends(current_time)]

#: Active time used has reached the session's length. `:now` is the request's clock.
EXPIRED = (
    "state = 'active' AND active_since IS NOT NULL "
    "AND elapsed_s + EXTRACT(EPOCH FROM (CAST(:now AS timestamptz) - active_since)) "
    ">= CAST(config->>'duration_minutes' AS double precision) * 60"
)

_STATE = text(f"SELECT state, ({EXPIRED}) AS expired FROM interview_live_sessions WHERE id = :id")
_ANSWERED = text(
    "SELECT 1 FROM interview_live_turns WHERE session_id = :id AND answer_id = :answer_id"
)
#: What `engine.expire` writes: completed, elapsed capped at the length, finished now.
#: The report is left empty and built the first time it is read.
_SETTLE = text(
    "UPDATE interview_live_sessions SET state = 'completed', "
    "elapsed_s = CAST(config->>'duration_minutes' AS double precision) * 60, "
    f"active_since = NULL, finished_at = CAST(:now AS timestamptz) WHERE {EXPIRED} "
    "RETURNING id"
)


async def _state(session: AsyncSession, session_id: uuid.UUID, now: datetime) -> tuple[str, bool]:
    """The stored state, and whether its time has run out. not_found for an unknown session."""
    found = (await session.execute(_STATE, {"id": session_id, "now": now})).one_or_none()
    if found is None:
        raise ApiError(ErrorCode.NOT_FOUND, "No such interview session.")
    return str(found.state), bool(found.expired)


async def require_active_session(
    session_id: uuid.UUID,
    session: SessionDep,
    now: NowDep,
    transcriber: Annotated[StreamingTranscriber, Depends(get_transcriber)],
) -> None:
    """Refuse an unknown session (`not_found`) and one that is not active (`invalid_state`).

    A session whose time has run out is not active, even before a request has
    marked it completed. Refusing one that is not active first discards the
    audio of every answer the session still holds: it keeps none. An unknown
    session is refused without that: closing it would record it in the
    registry, and uploads to made-up ids would push live sessions out (brief
    64). A deleted session's audio was discarded by the delete.
    """
    state, expired = await _state(session, session_id, now)
    if state != "active" or expired:
        await buffers.close(transcriber, session_id)
        raise ApiError(ErrorCode.INVALID_STATE, "The interview session is not active.")


async def require_stored_active_session(
    session_id: uuid.UUID, session: SessionDep, now: NowDep
) -> None:
    """`next`'s check: refuse an unknown session, and one not stored as active.

    A due session passes, so that the route settles it under its row lock
    before refusing it: refused here, it would stay active with no report.
    """
    state, _expired = await _state(session, session_id, now)
    if state != "active":
        raise ApiError(ErrorCode.INVALID_STATE, "The interview session is not active.")


async def require_finalizable_session(
    session_id: uuid.UUID, answer_id: uuid.UUID, session: SessionDep, now: NowDep
) -> None:
    """Refuse an unknown session, and a new answer to a session not stored active.

    An answer id already saved is a retry, answered from the stored turn
    whatever the session's state (the route still refuses it if it was saved
    for another question). Time running out does not refuse it: see above.
    """
    state, _expired = await _state(session, session_id, now)
    if state == "active":
        return
    answered = await session.execute(_ANSWERED, {"id": session_id, "answer_id": answer_id})
    if answered.first() is None:
        raise ApiError(ErrorCode.INVALID_STATE, "The interview session is not active.")


async def settle_expired_sessions(session: AsyncSession, now: datetime) -> tuple[uuid.UUID, ...]:
    """Mark every session whose time has run out completed, in one statement. Not committed.

    Returns their ids, so the caller can discard their audio once it commits.
    """
    result = await session.execute(_SETTLE, {"now": now})
    return tuple(result.scalars())
