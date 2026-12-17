"""The audio registry and the database-failure mapper, without a database (brief 60)."""

from __future__ import annotations

import logging
from uuid import UUID, uuid4

import httpx
import pytest
import structlog
from fastapi import APIRouter, Depends, FastAPI
from fastapi.routing import APIRoute
from sqlalchemy.exc import DBAPIError, IntegrityError

from apps.api.deps import db_session
from apps.api.errors import ApiError, register_error_handlers
from apps.api.routers import interview_live, interview_live_audio, interview_live_review
from apps.api.routers import interview_live_buffers as buffers
from apps.api.routers.interview_live_failures import NOT_SAVED, database_failures
from apps.api.routers.interview_live_guard import require_active_session

MARKER = "PistachioHeron60BoundCanary"


class Discards:
    """A transcriber that records discards; `broken` ids raise."""

    def __init__(self, *broken: UUID) -> None:
        self.discarded: list[tuple[UUID, UUID]] = []
        self.broken = set(broken)

    def discard(self, session_id: UUID, answer_id: UUID) -> None:
        if answer_id in self.broken:
            raise RuntimeError(MARKER)
        self.discarded.append((session_id, answer_id))


@pytest.fixture(autouse=True)
def empty_registry(monkeypatch):
    monkeypatch.setattr(buffers, "_SESSIONS", type(buffers._SESSIONS)())


async def test_close_discards_every_admitted_answer_and_the_extra_one():
    session, first, second, extra, other = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    other_session = uuid4()
    epoch = await buffers.arrival(session)
    for answer in (first, second):
        buffers.admit(session, answer, epoch)
    buffers.admit(other_session, other, await buffers.arrival(other_session))
    transcriber = Discards()

    closed = await buffers.close(transcriber, session, extra, None)

    assert closed == 3
    assert sorted(transcriber.discarded) == sorted((session, a) for a in (first, second, extra))
    assert await buffers.close(transcriber, session) == 0  # nothing left to discard
    assert (other_session, other) not in transcriber.discarded


async def test_an_upload_that_arrived_before_a_close_is_refused():
    session, answer = uuid4(), uuid4()
    before = await buffers.arrival(session)
    await buffers.close(Discards(), session)

    with pytest.raises(ApiError) as refused:
        buffers.admit(session, answer, before)

    assert refused.value.code.value == "invalid_state"
    buffers.admit(session, answer, await buffers.arrival(session))  # a new arrival is fine


async def test_a_forgotten_answer_is_not_discarded_again():
    session, answer = uuid4(), uuid4()
    buffers.admit(session, answer, await buffers.arrival(session))
    buffers.forget(session, answer)
    buffers.forget(uuid4(), answer)  # an unknown session is a no-op
    transcriber = Discards()

    assert await buffers.close(transcriber, session) == 0
    assert transcriber.discarded == []


async def test_a_failing_discard_is_logged_by_class_and_the_rest_still_run():
    session, broken, fine = uuid4(), uuid4(), uuid4()
    epoch = await buffers.arrival(session)
    buffers.admit(session, broken, epoch)
    buffers.admit(session, fine, epoch)
    transcriber = Discards(broken)

    with structlog.testing.capture_logs() as events:
        await buffers.close(transcriber, session)

    assert transcriber.discarded == [(session, fine)]
    failed = next(e for e in events if e["event"] == "interview_live_audio_discard_failed")
    assert failed["error_type"] == "RuntimeError" and MARKER not in repr(events)


async def test_the_registry_forgets_the_least_recently_used_session(monkeypatch):
    monkeypatch.setattr(buffers, "MAX_SESSIONS", 2)
    oldest, middle, newest = uuid4(), uuid4(), uuid4()
    for session in (oldest, middle):
        buffers.admit(session, uuid4(), 0)
    buffers.admit(oldest, uuid4(), 0)  # used again: now the newest of the two
    buffers.admit(newest, uuid4(), 0)

    assert list(buffers._SESSIONS) == [oldest, newest]


# --------------------------------------------------------------------------
# The database-failure mapper
# --------------------------------------------------------------------------


class FakeSession:
    def __init__(self, *, broken: bool = False) -> None:
        self.rollbacks = 0
        self.broken = broken

    async def rollback(self) -> None:
        self.rollbacks += 1
        if self.broken:
            raise OSError(MARKER)


#: Every ApiError the test app answered, to check what it was raised from.
RAISED: list[ApiError] = []


def _app(error: Exception, db: FakeSession) -> FastAPI:
    router = APIRouter(dependencies=[Depends(database_failures)])

    @router.post("/sessions/{session_id}/answers/{answer_id}/finalize")
    async def fail(session_id: UUID, answer_id: UUID) -> None:
        raise error

    app = FastAPI()
    register_error_handlers(app)
    shared = app.exception_handlers[ApiError]

    async def recorded(request, exc):
        RAISED.append(exc)
        return await shared(request, exc)

    app.exception_handlers[ApiError] = recorded
    app.include_router(router)
    app.dependency_overrides[db_session] = lambda: db
    return app


async def _post(app: FastAPI, path: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=True)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        return await client.post(path)


@pytest.mark.parametrize("broken_rollback", [False, True])
async def test_a_database_error_becomes_a_sanitized_internal_error(caplog, broken_rollback):
    session, answer = uuid4(), uuid4()
    db = FakeSession(broken=broken_rollback)
    raised = DBAPIError("INSERT INTO interview_live_turns", {"text": MARKER}, Exception(MARKER))
    path = f"/sessions/{session}/answers/{answer}/finalize"

    RAISED.clear()
    with structlog.testing.capture_logs() as events, caplog.at_level(logging.DEBUG):
        response = await _post(_app(raised, db), path)

    (mapped,) = RAISED  # raised from nothing: no traceback can print the driver's error
    assert mapped.__cause__ is None and mapped.__suppress_context__
    assert response.status_code == 500
    assert response.json() == {"error": {"code": "internal_error", "message": NOT_SAVED}}
    assert db.rollbacks == 1
    assert MARKER not in response.text + caplog.text + repr(events)
    (failure,) = (e for e in events if e["event"] == "interview_live_database_failed")
    assert failure["session_id"] == str(session) and failure["answer_id"] == str(answer)
    assert failure["error_type"] == "DBAPIError" and failure["driver_error_type"] == "Exception"
    assert failure["rollback_error_type"] == ("OSError" if broken_rollback else None)


async def test_an_escaped_unique_violation_keeps_the_shared_handler():
    raised = IntegrityError("INSERT", {"text": MARKER}, Exception("duplicate"))
    path = f"/sessions/{uuid4()}/answers/{uuid4()}/finalize"

    response = await _post(_app(raised, FakeSession()), path)

    assert response.status_code == 400 and MARKER not in response.text


SAVES = {
    ("GET", "/interview/live/sessions"),
    ("GET", "/interview/live/sessions/{session_id}"),
    ("DELETE", "/interview/live/sessions/{session_id}"),
    ("PUT", "/interview/live/sessions/{session_id}/checkpoint"),
    ("GET", "/interview/live/sessions/{session_id}/report"),
    ("POST", "/interview/live/sessions/{session_id}/next"),
    ("POST", "/interview/live/sessions/{session_id}/{action}"),
    ("POST", "/interview/live/sessions/{session_id}/answers/{answer_id}/finalize"),
    ("PATCH", "/interview/live/sessions/{session_id}/turns/{seq}"),
    ("POST", "/interview/live/sessions/{session_id}/review"),
    # No write, but their active check reads the database (brief 64).
    ("PUT", "/interview/live/sessions/{session_id}/answers/{answer_id}/audio"),
    ("DELETE", "/interview/live/sessions/{session_id}/answers/{answer_id}/audio"),
}


def _live_routes() -> list[APIRoute]:
    routers = (interview_live.router, interview_live_review.router, interview_live_audio.router)
    return [
        route
        for router in routers
        for route in router.routes
        if isinstance(route, APIRoute) and route.path.startswith("/interview/live/sessions")
    ]


def test_every_route_that_saves_an_answer_checkpoint_or_report_maps_database_errors():
    mapped = {
        (method, route.path)
        for route in _live_routes()
        for method in route.methods
        if any(d.call is database_failures for d in route.dependant.dependencies)
    }
    assert mapped == SAVES


def test_the_mapper_wraps_every_check_resolved_after_it():
    """Listed first, so a database error in a session check is mapped too (brief 64)."""
    for route in _live_routes():
        calls = [d.call for d in route.dependant.dependencies]
        if database_failures in calls:
            assert calls[0] is database_failures, route.path


def test_an_upload_reads_its_epoch_before_the_active_check():
    audio = [route for route in _live_routes() if route.path.endswith("/audio")]
    assert {method for route in audio for method in route.methods} == {"PUT", "DELETE"}
    for route in audio:
        calls = [d.call for d in route.dependant.dependencies]
        assert calls.index(buffers.arrival) < calls.index(require_active_session)
