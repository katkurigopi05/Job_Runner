"""Companion sessions the owner has not saved, held in this process and nowhere else.

A session lives here from Start until it is saved or discarded. No row, file or
log line holds its text before Save, so a restart of the API ends it. The page
keeps only the id, and says so when the session is gone.

Every method but `released` runs without waiting, so two requests cannot
interleave inside one. Save and delete wait on the database, and take `lock`.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from weakref import WeakValueDictionary

import structlog

from packages.interview.companion.contracts import (
    MAX_QUESTIONS,
    Action,
    CompanionQuestion,
    CompanionView,
    State,
)
from packages.interview.companion.records import Records

log = structlog.get_logger(__name__)

#: Unsaved sessions held at once. One more is refused: dropping the oldest
#: would throw away something the owner had not decided on.
MAX_UNSAVED = 5

Release = Callable[[uuid.UUID], Awaitable[None]]

#: The state each action leads to, and the states it is allowed from.
_EDGES: dict[Action, tuple[State, frozenset[State]]] = {
    "pause": ("paused", frozenset({"active"})),
    "resume": ("active", frozenset({"paused"})),
    "stop": ("stopped", frozenset({"active", "paused"})),
}


class NoSuchSession(Exception):
    """The session was never started here, was discarded, or ended with the API."""


class NotAllowed(Exception):
    """The session's state does not allow this. The message is for the owner."""


@dataclass(frozen=True)
class UnsavedSession:
    id: uuid.UUID
    records: Records
    notes: str
    created_at: datetime
    state: State = "active"
    stopped_at: datetime | None = None
    questions: tuple[CompanionQuestion, ...] = ()

    def view(self, *, saved: bool = False) -> CompanionView:
        return CompanionView(
            id=self.id,
            state=self.state,
            saved=saved,
            context=self.records.context,
            notes=self.notes,
            questions=self.questions,
            created_at=self.created_at,
            stopped_at=self.stopped_at,
        )


class Registry:
    def __init__(self) -> None:
        self._sessions: dict[uuid.UUID, UnsavedSession] = {}
        self._locks: WeakValueDictionary[uuid.UUID, asyncio.Lock] = WeakValueDictionary()
        self._releases: list[Release] = []

    def start(self, records: Records, notes: str) -> UnsavedSession:
        self.require_room()
        session = UnsavedSession(uuid.uuid4(), records, notes, datetime.now(UTC))
        self._sessions[session.id] = session
        return session

    def require_room(self) -> None:
        if len(self._sessions) >= MAX_UNSAVED:
            raise NotAllowed(
                f"{MAX_UNSAVED} sessions are open and not saved. Save or discard one first."
            )

    def get(self, session_id: uuid.UUID) -> UnsavedSession:
        found = self._sessions.get(session_id)
        if found is None:
            raise NoSuchSession
        return found

    def require_active(self, session_id: uuid.UUID) -> UnsavedSession:
        found = self.get(session_id)
        if found.state != "active":
            raise NotAllowed(f"The session is {found.state}.")
        return found

    def newest_first(self) -> list[UnsavedSession]:
        return sorted(self._sessions.values(), key=lambda s: s.created_at, reverse=True)

    def act(self, session_id: uuid.UUID, action: Action) -> UnsavedSession:
        found = self.get(session_id)
        state, allowed_from = _EDGES[action]
        if found.state == state:
            return found
        if found.state not in allowed_from:
            raise NotAllowed(f"The session is {found.state}.")
        stopped_at = datetime.now(UTC) if state == "stopped" else None
        return self._keep(replace(found, state=state, stopped_at=stopped_at))

    def check_number(self, session_id: uuid.UUID, seq: int) -> UnsavedSession:
        """Refuse a number below the newest: that question has been replaced."""
        found = self.require_active(session_id)
        if seq > MAX_QUESTIONS:
            raise NotAllowed(f"A session takes {MAX_QUESTIONS} questions. Start another one.")
        if found.questions and seq < found.questions[-1].seq:
            raise NotAllowed("A newer question has replaced this one.")
        return found

    def answer(self, session_id: uuid.UUID, question: CompanionQuestion) -> None:
        """Keep the newest question, or replace it when the number is the same."""
        found = self.check_number(session_id, question.seq)
        earlier = tuple(asked for asked in found.questions if asked.seq < question.seq)
        self._keep(replace(found, questions=(*earlier, question)))

    def drop(self, session_id: uuid.UUID) -> None:
        self._sessions.pop(session_id, None)

    def lock(self, session_id: uuid.UUID) -> asyncio.Lock:
        """One lock per session while anyone holds it: a save and a delete never overlap."""
        found = self._locks.get(session_id)
        if found is None:
            found = asyncio.Lock()
            self._locks[session_id] = found
        return found

    def on_release(self, release: Release) -> None:
        """Call `release` with the id whenever a session pauses, stops or is deleted."""
        self._releases.append(release)

    async def released(self, session_id: uuid.UUID) -> None:
        """Tell every listener. One that fails is logged, and stops nothing."""
        results = await asyncio.gather(
            *(release(session_id) for release in self._releases), return_exceptions=True
        )
        for result in results:
            if isinstance(result, Exception):
                log.error(
                    "companion_release_failed",
                    session_id=str(session_id),
                    error_type=type(result).__name__,
                )

    def _keep(self, session: UnsavedSession) -> UnsavedSession:
        self._sessions[session.id] = session
        return session


_REGISTRY = Registry()


def get_registry() -> Registry:
    """The process's one registry. A FastAPI dependency, so tests can replace it."""
    return _REGISTRY
