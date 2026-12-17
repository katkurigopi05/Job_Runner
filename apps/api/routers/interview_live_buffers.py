"""Which answers of a live session hold audio in this process, and closing them all.

codex-2's retention audit (brief 58, finding 2): a session that stopped kept
its answers' PCM in memory until the idle sweeper ran, 15 minutes later, and
an upload that passed the active check before the session was deleted could
start a new buffer afterwards.

The transcriber keys audio by (session, answer), and its contract has no call
that lists a session's answers, so this module remembers every answer id the
audio route admitted, per session. Each route that stops a session (pause,
finish, expiry, delete, and an upload refused because its session is not
active) calls `close`, which hands each id to the transcriber's `discard`:
the audio is dropped and the id closed, so a late chunk for it is refused and
never starts a new buffer. The idle sweeper stays as the backstop for a
session nobody stops.

**The admission race.** An upload reads its session's epoch (`arrival`)
before the active check reads the database; the audio router lists it first
among its dependencies. Once the body has arrived, `admit` refuses the upload
if a close moved the epoch meanwhile. A close commits the stopped state first
and moves the epoch second, so every upload either saw the stopped state, saw
the move, or was registered before the close and is discarded by it.
Admitting and closing take one lock, and neither awaits while holding it.

Process-local, like the audio itself: the API runs as one process.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
from threading import Lock
from uuid import UUID

import structlog

from apps.api.errors import ApiError
from packages.core.enums import ErrorCode
from packages.interview.live.contracts import StreamingTranscriber

log = structlog.get_logger(__name__)

#: Sessions remembered at once. Past it the least recently used is forgotten,
#: and the idle sweeper frees any audio it still holds.
MAX_SESSIONS = 1024


@dataclass
class _Session:
    epoch: int = 0
    answers: set[UUID] = field(default_factory=set)


_SESSIONS: OrderedDict[UUID, _Session] = OrderedDict()
_LOCK = Lock()


def _epoch(session_id: UUID) -> int:
    entry = _SESSIONS.get(session_id)
    return entry.epoch if entry is not None else 0


def _entry(session_id: UUID) -> _Session:
    """The session's record, made if missing. The caller holds the lock."""
    entry = _SESSIONS.get(session_id)
    if entry is None:
        entry = _SESSIONS[session_id] = _Session()
        if len(_SESSIONS) > MAX_SESSIONS:
            _SESSIONS.popitem(last=False)
    else:
        _SESSIONS.move_to_end(session_id)
    return entry


async def arrival(session_id: UUID) -> int:
    """The session's epoch as an upload arrives. A dependency, resolved before the active check."""
    with _LOCK:
        return _epoch(session_id)


def admit(session_id: UUID, answer_id: UUID, epoch: int) -> None:
    """Register an answer about to receive audio, unless its session closed since `epoch`."""
    with _LOCK:
        if _epoch(session_id) != epoch:
            raise ApiError(
                ErrorCode.INVALID_STATE,
                "The interview session stopped while this audio was arriving, so it was not kept.",
            )
        _entry(session_id).answers.add(answer_id)


def forget(session_id: UUID, answer_id: UUID) -> None:
    """Drop an answer the transcriber has already closed (finalized, or discarded on its own)."""
    with _LOCK:
        entry = _SESSIONS.get(session_id)
        if entry is not None:
            entry.answers.discard(answer_id)


async def close(transcriber: StreamingTranscriber, session_id: UUID, *also: UUID | None) -> int:
    """Discard the audio of every admitted answer of a stopped session, and of `also`.

    Call it after the stopped state is committed. Returns how many answers
    were discarded. A discard that fails is logged and the rest still run.
    """
    with _LOCK:
        entry = _entry(session_id)
        entry.epoch += 1
        answers, entry.answers = entry.answers, set()
    answers.update(answer for answer in also if answer is not None)
    for answer_id in answers:
        try:
            await asyncio.to_thread(transcriber.discard, session_id, answer_id)
        except Exception as exc:  # the idle sweeper still frees it
            log.warning(
                "interview_live_audio_discard_failed",
                session_id=str(session_id),
                answer_id=str(answer_id),
                error_type=type(exc).__name__,
            )
    if answers:
        log.info("interview_live_audio_closed", session_id=str(session_id), answers=len(answers))
    return len(answers)
