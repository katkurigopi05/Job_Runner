"""Answers racing the clock, Finish and each other, and retries after a session stops.

The fake transcriber's gate holds an answer in transcription while the test
finishes the session, lets its time run out, or sends the same answer again.
An answer either reaches the report or is refused without a turn being saved.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
import pytest_asyncio
import sqlalchemy as sa
from httpx import AsyncClient

from apps.api.errors import ApiError
from apps.api.routers import interview_live
from packages.core.models_interview_live import InterviewLiveSession, InterviewLiveTurn
from packages.interview.live import store
from packages.interview.live.contracts import AnswerFinalize
from tests.interview_live_support import (
    BASE,
    Gate,
    Live,
    count_turns,
    error_code,
    finalize,
    next_turn,
    open_live,
    session_view,
    started,
)

TYPED = "I would start by asking who uses the report and what decision it feeds."


@pytest_asyncio.fixture
async def live(client: AsyncClient, committing_sessionmaker: Any):
    async with open_live(client, committing_sessionmaker) as opened:
        yield opened


async def _report(live: Live, session_id: str) -> dict[str, Any]:
    response = await live.client.get(f"{BASE}/sessions/{session_id}/report")
    assert response.status_code == 200, response.text
    return response.json()


async def _held_answer(live: Live, session_id: str, question_seq: int) -> asyncio.Task[Any]:
    """A finalize request stopped inside transcription."""
    live.transcriber.gate = Gate()
    task = asyncio.create_task(finalize(live, session_id, question_seq, TYPED))
    await live.transcriber.gate.wait_for_all()
    return task


# --------------------------------------------------------------------------
# Finish and expiry against an answer in transcription (finding 3)
# --------------------------------------------------------------------------


async def test_an_answer_still_transcribing_when_finish_lands_is_refused(live: Live) -> None:
    session_id = await started(live)
    question = await next_turn(live, session_id)

    held = await _held_answer(live, session_id, question["seq"])
    finished = await live.client.post(f"{BASE}/sessions/{session_id}/finish")
    assert live.transcriber.gate is not None
    live.transcriber.gate.release.set()
    late = await held

    assert finished.status_code == 200
    assert late.status_code == 409 and error_code(late) == "invalid_state"
    assert await count_turns(live, session_id) == 1
    assert (await _report(live, session_id))["questions"][0]["answer"] is None


async def test_an_answer_still_transcribing_when_time_runs_out_is_refused(live: Live) -> None:
    session_id = await started(live, duration_minutes=5)
    question = await next_turn(live, session_id)

    held = await _held_answer(live, session_id, question["seq"])
    live.clock.advance(301)
    viewed = await session_view(live, session_id)
    assert live.transcriber.gate is not None
    live.transcriber.gate.release.set()
    late = await held

    assert viewed["state"] == "completed"
    assert late.status_code == 409 and error_code(late) == "invalid_state"
    assert await count_turns(live, session_id) == 1
    assert (await _report(live, session_id))["questions"][0]["answer"] is None


async def test_an_answer_still_transcribing_when_the_session_is_paused_is_refused(
    live: Live,
) -> None:
    """Re-review finding 3: the state read before transcription is stale by the
    time the answer is saved, so it is read again under the row lock."""
    session_id = await started(live)
    question = await next_turn(live, session_id)

    held = await _held_answer(live, session_id, question["seq"])
    paused = await live.client.post(f"{BASE}/sessions/{session_id}/pause")
    assert live.transcriber.gate is not None
    live.transcriber.gate.release.set()
    late = await held

    assert paused.status_code == 200 and paused.json()["state"] == "paused"
    assert late.status_code == 409 and error_code(late) == "invalid_state"
    assert await count_turns(live, session_id) == 1
    assert (await session_view(live, session_id))["state"] == "paused"


@pytest.mark.parametrize("ending", ["finish", "expiry"])
async def test_an_ending_waits_for_an_answer_being_saved_and_reports_it(
    live: Live, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """The answer has read the session's state and not yet inserted: the window
    the row lock closes. The ending waits, and its report holds the answer."""
    session_id = await started(live, duration_minutes=5)
    question = await next_turn(live, session_id)
    real_turns_of = store.turns_of
    inside, hold = asyncio.Event(), asyncio.Event()
    calls: list[int] = []

    async def held_turns_of(db: Any, session_id: uuid.UUID) -> Any:
        calls.append(1)
        if len(calls) == 2:  # the answer's second read: after the lock, before the insert
            inside.set()
            await hold.wait()
        return await real_turns_of(db, session_id)

    monkeypatch.setattr(store, "turns_of", held_turns_of)
    answering = asyncio.create_task(finalize(live, session_id, question["seq"], TYPED))
    await asyncio.wait_for(inside.wait(), 5)
    if ending == "finish":
        request = live.client.post(f"{BASE}/sessions/{session_id}/finish")
    else:
        live.clock.advance(301)
        request = live.client.get(f"{BASE}/sessions/{session_id}")
    ending_task = asyncio.create_task(request)
    await asyncio.sleep(0.3)
    waited = not ending_task.done()
    hold.set()
    answered, ended = await asyncio.gather(answering, ending_task)

    assert waited, "the ending did not wait for the row lock"
    assert answered.status_code == 200 and ended.status_code == 200
    assert (await session_view(live, session_id))["state"] == "completed"
    assert (await _report(live, session_id))["questions"][0]["answer"] == TYPED


# --------------------------------------------------------------------------
# An exact retry after the session stopped (finding 4)
# --------------------------------------------------------------------------


async def test_an_exact_retry_of_the_closing_answer_returns_the_stored_turn(live: Live) -> None:
    session_id = await started(live, duration_minutes=5)
    first_question = await next_turn(live, session_id)
    await finalize(live, session_id, first_question["seq"], TYPED)
    live.clock.advance(240)
    closing = await next_turn(live, session_id)
    answer_id = uuid.uuid4()

    first = await finalize(live, session_id, closing["seq"], TYPED, answer_id)
    retry = await finalize(live, session_id, closing["seq"], TYPED, answer_id)
    other_question = await finalize(live, session_id, first_question["seq"], TYPED, answer_id)
    new_answer = await finalize(live, session_id, closing["seq"], TYPED)

    assert closing["kind"] == "closing"
    assert first.status_code == 200
    assert (await session_view(live, session_id))["state"] == "completed"
    assert retry.status_code == 200 and retry.json() == first.json()
    assert other_question.status_code == 409 and error_code(other_question) == "invalid_state"
    assert new_answer.status_code == 409 and error_code(new_answer) == "invalid_state"


async def test_an_exact_retry_after_a_pause_returns_the_stored_turn(live: Live) -> None:
    session_id = await started(live)
    question = await next_turn(live, session_id)
    answer_id = uuid.uuid4()
    first = await finalize(live, session_id, question["seq"], TYPED, answer_id)

    await live.client.post(f"{BASE}/sessions/{session_id}/pause")
    retry = await finalize(live, session_id, question["seq"], TYPED, answer_id)
    new_answer = await finalize(live, session_id, question["seq"], TYPED)

    assert retry.status_code == 200 and retry.json() == first.json()
    assert new_answer.status_code == 409 and error_code(new_answer) == "invalid_state"


# --------------------------------------------------------------------------
# One answer saved twice (finding 5)
# --------------------------------------------------------------------------


async def test_two_finalizes_of_one_answer_without_the_process_lock_store_one_row(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two workers, each with its own lock: only the database can keep one row."""
    monkeypatch.setattr(interview_live, "_session_lock", lambda _session_id: asyncio.Lock())
    session_id = await started(live)
    question = await next_turn(live, session_id)
    answer_id = uuid.uuid4()
    live.transcriber.gate = Gate(waiting=2)

    requests = [
        asyncio.create_task(finalize(live, session_id, question["seq"], TYPED, answer_id))
        for _ in range(2)
    ]
    await live.transcriber.gate.wait_for_all()
    live.transcriber.gate.release.set()
    first, second = await asyncio.gather(*requests)

    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    assert first.json() == second.json()
    assert await count_turns(live, session_id) == 2


async def test_a_duplicate_found_at_flush_returns_the_stored_turn(live: Live) -> None:
    """The unique violation can surface at flush, before commit: both are recovered."""
    session_id = uuid.UUID(await started(live))
    await next_turn(live, str(session_id))
    answer_id = uuid.uuid4()

    def answer(seq: int) -> InterviewLiveTurn:
        return InterviewLiveTurn(
            session_id=session_id,
            seq=seq,
            role="candidate",
            kind="answer",
            question_seq=0,
            answer_id=answer_id,
            text=TYPED,
            words=[],
            metrics={"duration_s": 0, "words": 15},
            notes=[],
        )

    async with live.maker() as other_worker:
        other_worker.add(answer(1))
        await other_worker.commit()

    async with live.maker() as db:
        late = answer(7)
        db.add(late)
        recovered = await interview_live._commit_answer(db, late, AnswerFinalize(question_seq=0))
    async with live.maker() as db:
        reused = answer(8)
        db.add(reused)
        with pytest.raises(ApiError) as refused:
            await interview_live._commit_answer(db, reused, AnswerFinalize(question_seq=3))

    assert recovered.seq == 1 and recovered.answer_id == answer_id
    assert refused.value.code == "invalid_state"
    async with live.maker() as db:
        rows = await db.scalar(
            sa.select(sa.func.count()).where(InterviewLiveTurn.answer_id == answer_id)
        )
    assert rows == 1


# --------------------------------------------------------------------------
# Expiry seen first by the history list, and by the audio guard (finding 6)
# --------------------------------------------------------------------------


async def test_history_read_first_after_expiry_shows_the_session_completed(live: Live) -> None:
    expired = await started(live, duration_minutes=5)
    question = await next_turn(live, expired)
    await finalize(live, expired, question["seq"], TYPED)
    running = await started(live, duration_minutes=10)

    live.clock.advance(301)
    items = {i["id"]: i for i in (await live.client.get(f"{BASE}/sessions")).json()["items"]}

    assert items[expired]["state"] == "completed"
    assert items[expired]["elapsed_s"] == 300
    assert items[expired]["finished_at"] is not None
    assert items[running]["state"] == "active"
    report = await _report(live, expired)
    assert report["questions"][0]["answer"] == TYPED


async def test_history_leaves_a_session_with_time_left_active(live: Live) -> None:
    session_id = await started(live, duration_minutes=5)

    live.clock.advance(299)
    items = {i["id"]: i for i in (await live.client.get(f"{BASE}/sessions")).json()["items"]}

    assert items[session_id]["state"] == "active"
    assert (await session_view(live, session_id))["remaining_s"] == 1


async def test_audio_for_an_expired_session_is_refused_before_it_is_settled(live: Live) -> None:
    session_id = await started(live, duration_minutes=5)
    await next_turn(live, session_id)

    live.clock.advance(301)
    response = await live.client.put(
        f"{BASE}/sessions/{session_id}/answers/{uuid.uuid4()}/audio",
        params={"seq": 0},
        content=bytes(3200),
        headers={"Content-Type": "application/octet-stream"},
    )

    assert response.status_code == 409 and error_code(response) == "invalid_state"


async def test_next_as_the_first_request_after_expiry_settles_the_session(live: Live) -> None:
    """Re-review finding 4: `next` is refused, and the row it read is finished too."""
    session_id = await started(live, duration_minutes=5)
    await next_turn(live, session_id)

    live.clock.advance(301)
    response = await live.client.post(f"{BASE}/sessions/{session_id}/next")

    assert response.status_code == 409 and error_code(response) == "invalid_state"
    async with live.maker() as db:
        row = await db.get(InterviewLiveSession, uuid.UUID(session_id))
    assert row is not None
    assert row.state == "completed"
    assert row.elapsed_s == 300 and row.finished_at is not None
    assert row.report is not None
