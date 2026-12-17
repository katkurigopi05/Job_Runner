"""Retention audit (brief 58) regressions: audio leaves memory when a session stops,
and a database failure never carries what was said into a log.

Built on codex-2's probes (`review58/.../test_retention58.py`): the real ASGI
app, the real `LocalStreamingTranscriber` over a stub decoder, synthetic PCM,
and a test-only PostgreSQL trigger for the database failure. Each test here
asserts the fixed behaviour where the probe recorded the defect.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import lru_cache
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
import sqlalchemy as sa
import structlog

from apps.api.main import app
from apps.api.routers import interview_live_buffers as buffers
from apps.api.routers.interview_live_failures import NOT_SAVED
from packages.interview.live import engine, speech
from packages.interview.live.contracts import get_transcriber
from tests.interview_live_review_support import DEPTH, model_reply, ticked, use_contacts
from tests.interview_live_support import BASE, ScriptedProvider, next_turn, open_live, started

SPOKEN = "AubergineWalrus60SpokenCanary"
CORRECTED = "MarzipanOtter60CorrectedCanary"
PCM = bytes.fromhex("9cb742477508a3ddafe9334d0ea85126e64543820bc71bfde2b67f235ace2fa0") * 1000


class StubDecoder:
    """Hears SPOKEN in any audio; raises while `failures` holds a count above zero."""

    failures = 0

    def transcribe(self, samples: Any, **options: Any) -> tuple[Any, None]:
        if StubDecoder.failures:
            StubDecoder.failures -= 1
            raise RuntimeError("decoder failed")
        word = SimpleNamespace(word=SPOKEN, start=0.05, end=0.5, probability=0.99)
        return iter([SimpleNamespace(text=SPOKEN, words=[word])]), None


@pytest_asyncio.fixture
async def recording(client, committing_sessionmaker, monkeypatch):
    instance = speech.LocalStreamingTranscriber()
    StubDecoder.failures = 0
    monkeypatch.setattr(speech, "_whisper_model", lru_cache(maxsize=1)(StubDecoder))

    def forbidden() -> None:
        pytest.fail("Interview constructed a Kaggle provider")

    monkeypatch.setattr(engine, "kaggle_provider", forbidden)
    async with open_live(client, committing_sessionmaker) as live:
        app.dependency_overrides[get_transcriber] = lambda: instance
        try:
            yield live, instance
        finally:
            for key in list(instance._answers):
                instance.discard(*key)


async def open_answer(live, *, checkpoint: bool = True) -> tuple[str, tuple[UUID, UUID], dict]:
    session_id = await started(live)
    question = await next_turn(live, session_id)
    answer_id = uuid4()
    path = f"{BASE}/sessions/{session_id}"
    if checkpoint:
        saved = await live.client.put(
            f"{path}/checkpoint", json={"phase": "LISTENING", "open_answer_id": str(answer_id)}
        )
        assert saved.status_code == 200, saved.text
    return path, (UUID(session_id), answer_id), question


async def append(client, path: str, answer_id: UUID, *, seq: int = 0, pcm: Any = PCM):
    return await client.put(
        f"{path}/answers/{answer_id}/audio?seq={seq}",
        content=pcm,
        headers={"Content-Type": "application/octet-stream"},
    )


def error(response: httpx.Response, code: str, status: int) -> None:
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"error"} and set(body["error"]) == {"code", "message"}
    assert body["error"]["code"] == code


def freed(instance: speech.LocalStreamingTranscriber, key: tuple[UUID, UUID]) -> None:
    """No PCM is held for the answer, and its id is closed."""
    assert instance._buffered_bytes == 0
    assert key not in instance._answers
    assert key in instance._closed_answers


# --------------------------------------------------------------------------
# Finding 2: every way a session stops frees its audio at once
# --------------------------------------------------------------------------


STOPS = (
    "pause",
    "finish",
    "expire_get",
    "expire_next",
    "expire_list",
    "expire_checkpoint",
    "expire_report",
    "expire_upload",
    "delete_with_checkpoint",
    "delete_without_checkpoint",
)


async def _stop(live, path: str, key: tuple[UUID, UUID], how: str) -> None:
    if how in ("pause", "finish"):
        response = await live.client.post(f"{path}/{how}")
        assert response.status_code == 200, response.text
        return
    if how.startswith("delete"):
        assert (await live.client.delete(path)).status_code == 204
        error(await live.client.get(path), "not_found", 404)
        return
    live.clock.advance(7200)
    if how == "expire_get":
        assert (await live.client.get(path)).json()["state"] == "completed"
    elif how == "expire_next":
        error(await live.client.post(f"{path}/next"), "invalid_state", 409)
    elif how == "expire_list":
        assert (await live.client.get(f"{BASE}/sessions")).status_code == 200
    elif how == "expire_checkpoint":
        saved = await live.client.put(f"{path}/checkpoint", json={"phase": "THINKING"})
        assert saved.json()["state"] == "completed"
    elif how == "expire_report":
        assert (await live.client.get(f"{path}/report")).status_code == 200
    elif how == "expire_upload":
        error(await append(live.client, path, key[1], seq=1), "invalid_state", 409)


@pytest.mark.parametrize("how", STOPS)
async def test_a_stopped_session_frees_its_audio_without_the_idle_timer(recording, how):
    live, instance = recording
    path, key, _ = await open_answer(live, checkpoint=how != "delete_without_checkpoint")
    assert (await append(live.client, path, key[1])).status_code == 200
    assert instance._buffered_bytes == len(PCM)

    await _stop(live, path, key, how)

    freed(instance, key)  # at once: the idle sweeper is 15 minutes away
    late = await append(live.client, path, key[1], seq=2)
    assert late.status_code in (404, 409), late.text
    assert instance._buffered_bytes == 0


async def test_every_open_answer_of_the_session_is_freed_and_no_other(recording):
    live, instance = recording
    path, key, _ = await open_answer(live)
    other_path, other, _ = await open_answer(live)
    retake = uuid4()
    for answer_id in (key[1], retake):
        assert (await append(live.client, path, answer_id)).status_code == 200
    assert (await append(live.client, other_path, other[1])).status_code == 200

    assert (await live.client.post(f"{path}/pause")).status_code == 200

    assert (key[0], retake) not in instance._answers and key not in instance._answers
    assert other in instance._answers and instance._buffered_bytes == len(PCM)


async def test_an_answer_saved_after_time_ran_out_frees_the_other_answers(recording):
    live, instance = recording
    path, key, question = await open_answer(live)
    retake = (key[0], uuid4())
    for answer_id in (key[1], retake[1]):
        assert (await append(live.client, path, answer_id)).status_code == 200
    live.clock.advance(7200)  # still active in the table: the answer is kept

    saved = await live.client.post(
        f"{path}/answers/{key[1]}/finalize", json={"question_seq": question["seq"]}
    )

    assert saved.status_code == 200 and saved.json()["text"] == SPOKEN
    assert (await live.client.get(path)).json()["state"] == "completed"
    freed(instance, key)
    freed(instance, retake)


async def test_a_resumed_session_takes_new_answers(recording):
    live, instance = recording
    path, key, _ = await open_answer(live)
    assert (await append(live.client, path, key[1])).status_code == 200
    assert (await live.client.post(f"{path}/pause")).status_code == 200
    assert (await live.client.post(f"{path}/resume")).status_code == 200

    error(await append(live.client, path, key[1], seq=1), "invalid_state", 409)  # revoked
    fresh = uuid4()
    assert (await append(live.client, path, fresh)).status_code == 200
    assert instance._buffered_bytes == len(PCM)


@pytest.mark.parametrize("then", ["retry", "pause"])
async def test_a_failed_final_pass_keeps_audio_only_while_active(recording, then):
    live, instance = recording
    path, key, question = await open_answer(live)
    assert (await append(live.client, path, key[1])).status_code == 200
    StubDecoder.failures = 1
    finalize = f"{path}/answers/{key[1]}/finalize"

    error(
        await live.client.post(finalize, json={"question_seq": question["seq"]}),
        "internal_error",
        500,
    )
    assert instance._buffered_bytes == len(PCM)  # the contract's bounded retry

    if then == "retry":
        saved = await live.client.post(finalize, json={"question_seq": question["seq"]})
        assert saved.status_code == 200 and saved.json()["text"] == SPOKEN
    else:
        assert (await live.client.post(f"{path}/pause")).status_code == 200
    freed(instance, key)


# --------------------------------------------------------------------------
# Finding 2: an upload that began before the close never appends after it
# --------------------------------------------------------------------------


async def _held_upload(live, path: str, answer_id: UUID, stop) -> httpx.Response:
    """Send a chunk whose body is held until `stop` has run; the guard passed before it."""
    began, release = asyncio.Event(), asyncio.Event()

    async def body() -> AsyncIterator[bytes]:
        yield PCM[:32]
        began.set()
        await release.wait()
        yield PCM[32:]

    request = asyncio.create_task(append(live.client, path, answer_id, pcm=body()))
    try:
        await asyncio.wait_for(began.wait(), 4)
        await stop()
    finally:
        release.set()
    return await asyncio.wait_for(request, 4)


async def _post(live, path: str, action: str) -> None:
    assert (await live.client.post(f"{path}/{action}")).status_code == 200


@pytest.mark.parametrize("how", ["delete", "pause", "finish", "pause_resume"])
async def test_an_upload_held_across_the_close_is_refused(recording, how):
    live, instance = recording
    path, key, _ = await open_answer(live, checkpoint=False)

    async def stop() -> None:
        if how == "delete":
            assert (await live.client.delete(path)).status_code == 204
        else:
            await _post(live, path, how.split("_")[0])
        if how == "pause_resume":  # back to active before the body lands
            await _post(live, path, "resume")
        assert instance._buffered_bytes == 0

    response = await _held_upload(live, path, key[1], stop)

    error(response, "invalid_state", 409)
    assert instance._buffered_bytes == 0 and key not in instance._answers


async def test_an_upload_held_with_no_close_is_kept(recording):
    live, instance = recording
    path, key, _ = await open_answer(live, checkpoint=False)

    async def nothing() -> None:
        await asyncio.sleep(0)

    response = await _held_upload(live, path, key[1], nothing)

    assert response.status_code == 200 and response.json()["text"] == SPOKEN
    assert instance._buffered_bytes == len(PCM)


# --------------------------------------------------------------------------
# Finding 1: a database failure keeps the transcript out of every log
# --------------------------------------------------------------------------


async def _uvicorn_boundary(scope, receive, send) -> None:
    """codex-2's harness: the app behind uvicorn's own exception logging."""
    from uvicorn.protocols.http.h11_impl import RequestResponseCycle

    cycle = RequestResponseCycle.__new__(RequestResponseCycle)
    cycle.scope = scope
    cycle.logger = logging.getLogger("uvicorn.error")
    cycle.transport = Mock()
    cycle.response_started = cycle.response_complete = cycle.disconnected = False
    cycle.receive = receive

    async def tracked_send(message) -> None:
        if message["type"] == "http.response.start":
            cycle.response_started = True
        if message["type"] == "http.response.body" and not message.get("more_body"):
            cycle.response_complete = True
        await send(message)

    cycle.send = tracked_send
    await cycle.run_asgi(app)


@asynccontextmanager
async def through_uvicorn() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=_uvicorn_boundary)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        yield client


def sanitized(response, caplog, events, path: str, *markers: str) -> tuple[dict, str]:
    """The envelope says nothing was saved; no marker, driver message or bound value is
    in it or in any log; the one failure event carries only classes and ids."""
    error(response, "internal_error", 500)
    assert response.json()["error"]["message"] == NOT_SAVED
    logged = caplog.text + repr(events)
    for marker in (*markers, "synthetic database write failure", "[parameters:"):
        assert marker not in response.text and marker not in logged
    assert "Exception in ASGI application" not in caplog.text
    failure = next(e for e in events if e["event"] == "interview_live_database_failed")
    assert set(failure) <= {
        "event",
        "log_level",
        "route",
        "error_type",
        "driver_error_type",
        "rollback_error_type",
        "session_id",
        "answer_id",
        "seq",
    }
    assert failure["session_id"] == path.rsplit("/", 1)[1]
    return failure, logged


@asynccontextmanager
async def failing(maker, event: str, table: str, condition: str) -> AsyncIterator[None]:
    """A test-only trigger that refuses matching writes, dropped afterwards."""
    async with maker() as db:
        await db.execute(
            sa.text(f"""
            CREATE FUNCTION retention60_fail() RETURNS trigger LANGUAGE plpgsql
            AS $$ BEGIN IF {condition} THEN
                RAISE EXCEPTION USING MESSAGE = 'synthetic database write failure';
            END IF; RETURN NEW; END; $$
        """)
        )
        await db.execute(
            sa.text(
                f"CREATE TRIGGER retention60_fail BEFORE {event} ON {table} "
                "FOR EACH ROW EXECUTE FUNCTION retention60_fail()"
            )
        )
        await db.commit()
    try:
        yield
    finally:
        async with maker() as db:
            await db.execute(sa.text(f"DROP TRIGGER retention60_fail ON {table}"))
            await db.execute(sa.text("DROP FUNCTION retention60_fail()"))
            await db.commit()


async def _answered(live) -> tuple[str, tuple[UUID, UUID], dict]:
    """A session whose first answer, SPOKEN, is saved: a report would quote it."""
    path, key, question = await open_answer(live)
    assert (await append(live.client, path, key[1])).status_code == 200
    saved = await live.client.post(
        f"{path}/answers/{key[1]}/finalize", json={"question_seq": question["seq"]}
    )
    assert saved.status_code == 200 and saved.json()["text"] == SPOKEN
    return path, key, saved.json()


SESSION_REPORT = ("UPDATE", "interview_live_sessions", "NEW.report IS NOT NULL")
WRITES = {
    "finalize": ("INSERT", "interview_live_turns", "NEW.role = 'candidate'"),
    "correct": ("UPDATE", "interview_live_turns", "NEW.role = 'candidate'"),
    "finish": SESSION_REPORT,
    "expire_checkpoint": SESSION_REPORT,
    "expire_report": SESSION_REPORT,
    "expire_get": SESSION_REPORT,
    "next": (  # brief 64: the question after the saved answer, not the setup's first
        "INSERT",
        "interview_live_turns",
        "NEW.role = 'interviewer' AND EXISTS (SELECT 1 FROM interview_live_turns t "
        "WHERE t.session_id = NEW.session_id AND t.role = 'candidate')",
    ),
}


async def _failing_request(live, write: str, client: httpx.AsyncClient):
    if write == "finalize":
        path, key, question = await open_answer(live)
        assert (await append(live.client, path, key[1])).status_code == 200
        return path, await client.post(
            f"{path}/answers/{key[1]}/finalize", json={"question_seq": question["seq"]}
        )
    path, _, turn = await _answered(live)
    if write == "correct":
        return path, await client.patch(f"{path}/turns/{turn['seq']}", json={"text": CORRECTED})
    if write == "finish":
        return path, await client.post(f"{path}/finish")
    if write == "next":
        return path, await client.post(f"{path}/next")
    live.clock.advance(7200)
    if write == "expire_checkpoint":
        return path, await client.put(f"{path}/checkpoint", json={"phase": "THINKING"})
    return path, await client.get(f"{path}/report" if write == "expire_report" else path)


@pytest.mark.parametrize("write", list(WRITES))
async def test_a_database_failure_logs_no_transcript(recording, caplog, write):
    live, instance = recording
    async with failing(live.maker, *WRITES[write]), through_uvicorn() as client:
        with structlog.testing.capture_logs() as events, caplog.at_level(logging.DEBUG):
            path, response = await _failing_request(live, write, client)

    _, logged = sanitized(response, caplog, events, path, SPOKEN, CORRECTED)
    await _nothing_was_saved(live, path, write)
    if write == "next":  # the question the failed INSERT carried, asked now it can be saved
        asked = await live.client.post(f"{path}/next")
        assert asked.status_code == 200, asked.text
        assert asked.json()["text"] not in logged and asked.json()["text"] not in response.text


async def _nothing_was_saved(live, path: str, write: str) -> None:
    """Read straight from the table: a request would settle the expired session again."""
    session_id = path.rsplit("/", 1)[1]
    async with live.maker() as db:
        state, report = (
            await db.execute(
                sa.text("SELECT state, report FROM interview_live_sessions WHERE id = :id"),
                {"id": session_id},
            )
        ).one()
        answers = (
            await db.scalars(
                sa.text(
                    "SELECT text FROM interview_live_turns "
                    "WHERE session_id = :id AND role = 'candidate'"
                ),
                {"id": session_id},
            )
        ).all()
        asked = await db.scalar(
            sa.text(
                "SELECT count(*) FROM interview_live_turns "
                "WHERE session_id = :id AND role = 'interviewer'"
            ),
            {"id": session_id},
        )
    assert (state, report) == ("active", None)  # not finished, not settled
    assert answers == ([] if write == "finalize" else [SPOKEN])
    assert asked == 1  # a failed `next` asked nothing


# --------------------------------------------------------------------------
# Brief 64: the session checks are wrapped too, and a review save fails clean
# --------------------------------------------------------------------------

BROKEN_LENGTH = "QuinceBadger64LengthCanary"
_AUDIO = "/answers/{answer_id}/audio"
CHECKS = {
    "next": ("/next", lambda c, path, key, q: c.post(f"{path}/next")),
    "finalize": (
        "/answers/{answer_id}/finalize",
        lambda c, path, key, q: c.post(
            f"{path}/answers/{key[1]}/finalize", json={"question_seq": q["seq"]}
        ),
    ),
    "upload": (_AUDIO, lambda c, path, key, q: append(c, path, key[1])),
    "discard": (_AUDIO, lambda c, path, key, q: c.delete(f"{path}/answers/{key[1]}/audio")),
}


async def _break_the_session_check(live, session_id: UUID) -> None:
    """A real failure in the checks' own SELECT: a length Postgres cannot cast."""
    async with live.maker() as db:
        await db.execute(
            sa.text(
                "UPDATE interview_live_sessions SET config = jsonb_set(config, "
                "'{duration_minutes}', to_jsonb(CAST(:value AS text))) WHERE id = :id"
            ),
            {"value": BROKEN_LENGTH, "id": session_id},
        )
        await db.commit()


@pytest.mark.parametrize("check", list(CHECKS))
async def test_a_database_failure_in_a_session_check_is_sanitized(recording, caplog, check):
    live, _ = recording
    path, key, question = await open_answer(live)
    await _break_the_session_check(live, key[0])
    route, request = CHECKS[check]

    async with through_uvicorn() as client:
        with structlog.testing.capture_logs() as events, caplog.at_level(logging.DEBUG):
            response = await request(client, path, key, question)

    failure, _ = sanitized(response, caplog, events, path, BROKEN_LENGTH)
    assert failure["route"] == f"{BASE}/sessions/{{session_id}}{route}"


async def test_uploads_to_unknown_sessions_do_not_push_a_live_one_out(recording, monkeypatch):
    live, instance = recording
    monkeypatch.setattr(buffers, "_SESSIONS", type(buffers._SESSIONS)())
    monkeypatch.setattr(buffers, "MAX_SESSIONS", 2)
    path, key, _ = await open_answer(live, checkpoint=False)  # only the registry knows it
    assert (await append(live.client, path, key[1])).status_code == 200
    unknown = [uuid4() for _ in range(3)]

    for session_id in unknown:
        refused = await append(live.client, f"{BASE}/sessions/{session_id}", uuid4())
        error(refused, "not_found", 404)

    assert key[0] in buffers._SESSIONS and not set(unknown) & set(buffers._SESSIONS)
    assert (await live.client.post(f"{path}/pause")).status_code == 200
    freed(instance, key)  # at once, not after the idle sweeper


REVIEW_WRITES = {
    "notes": ("UPDATE", "interview_live_turns", "NEW.notes::text <> OLD.notes::text"),
    "report": ("UPDATE", "interview_live_sessions", "NEW.report::text <> OLD.report::text"),
}


async def _stored(live, path: str) -> tuple[str, list[str]]:
    session_id = path.rsplit("/", 1)[1]
    async with live.maker() as db:
        report = await db.scalar(
            sa.text("SELECT report::text FROM interview_live_sessions WHERE id = :id"),
            {"id": session_id},
        )
        notes = await db.scalars(
            sa.text(
                "SELECT notes::text FROM interview_live_turns WHERE session_id = :id ORDER BY seq"
            ),
            {"id": session_id},
        )
        return report, list(notes)


@pytest.mark.parametrize("write", list(REVIEW_WRITES))
async def test_a_failed_review_save_logs_no_transcript(recording, caplog, monkeypatch, write):
    live, _ = recording
    path, key, _turn = await _answered(live)
    assert (await live.client.post(f"{path}/finish")).status_code == 200
    use_contacts(monkeypatch)
    provider = ScriptedProvider(model_reply(DEPTH))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    [shown] = (await live.client.get(f"{path}/review/preview")).json()["items"]
    before = await _stored(live, path)

    async with failing(live.maker, *REVIEW_WRITES[write]), through_uvicorn() as client:
        with structlog.testing.capture_logs() as events, caplog.at_level(logging.DEBUG):
            response = await client.post(
                f"{path}/review", json=ticked((str(key[1]), shown["revision"]))
            )

    failure, _ = sanitized(response, caplog, events, path, SPOKEN)
    assert failure["route"] == f"{BASE}/sessions/{{session_id}}/review"
    assert len(provider.prompts) == 1  # it failed at the save, after the call
    assert await _stored(live, path) == before
