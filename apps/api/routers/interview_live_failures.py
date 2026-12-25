"""A database failure on a live-interview write never carries what was said.

codex-2's retention audit (brief 58, finding 1): the answer INSERT binds the
transcript and its word timings. A database error other than the unique
violations the routes recover from escaped to the generic handler, which
sends a safe envelope and re-raises, and the ASGI server then logged the
traceback with SQLAlchemy's `[parameters: ...]`: the spoken answer, in the
terminal.

`database_failures` is a dependency on every route that saves an answer, a
checkpoint or a report, and on the audio routes, whose active check reads the
table. It is listed first, so it also wraps the session checks resolved after
it (brief 64). It turns any `SQLAlchemyError` but `IntegrityError`
into an `internal_error` envelope raised from nothing (`from None`), so the
driver's message and the bound values stay out of every traceback, and it
logs only the exception's class and the request's ids. An `IntegrityError`
that escapes goes to the shared handler, which answers without logging it.
Each of these routes saves in one final commit, so a failure saves nothing.
Deleting a session is the exception: its saved rows outlive a failure, and the
message says so. Discarding an answer's held audio touches no row.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import structlog
from fastapi import Request
from sqlalchemy.exc import DBAPIError, IntegrityError, SQLAlchemyError

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from packages.core.enums import ErrorCode

log = structlog.get_logger(__name__)

NOT_SAVED = "A database error stopped this request, so nothing was saved. Try again."
NOT_DELETED = "A database error stopped the delete, so it may still be saved. Try again."
_ID_PARAMS = ("session_id", "answer_id", "seq")


def _ids(request: Request) -> dict[str, str]:
    """The request's ids: path parameters FastAPI already validated as UUIDs or numbers."""
    return {
        name: str(request.path_params[name]) for name in _ID_PARAMS if name in request.path_params
    }


def _message(request: Request) -> str:
    deletes_a_session = request.method == "DELETE" and "answer_id" not in request.path_params
    return NOT_DELETED if deletes_a_session else NOT_SAVED


def _driver_error(exc: SQLAlchemyError) -> str | None:
    orig = exc.orig if isinstance(exc, DBAPIError) else None
    return type(orig).__name__ if orig is not None else None


async def database_failures(request: Request, db: SessionDep) -> AsyncIterator[None]:
    """Map a database failure to a sanitized `internal_error`. See the module docstring."""
    try:
        yield
    except IntegrityError:
        raise
    except SQLAlchemyError as exc:
        route = getattr(request.scope.get("route"), "path", None)
        rollback_error = None
        try:
            await db.rollback()
        except Exception as failed:  # a broken connection; the session is closed after this
            rollback_error = type(failed).__name__
        log.error(
            "interview_live_database_failed",
            route=route,
            error_type=type(exc).__name__,
            driver_error_type=_driver_error(exc),
            rollback_error_type=rollback_error,
            **_ids(request),
        )
        raise ApiError(ErrorCode.INTERNAL_ERROR, _message(request)) from None
