"""Practice sessions held in memory, and the rule for which reply may be spoken.

A reply is drafted while the candidate might still go on talking. Only the newest
revision of the newest answer can be committed, and only a committed reply is
remembered: whole, or as far as it got when the candidate cut in. Everything ends
with the session, so a reply for the last job has nowhere to go.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from contextlib import AbstractAsyncContextManager, aclosing, suppress
from dataclasses import dataclass, field
from functools import cache
from time import monotonic
from typing import Any

from packages.interview.anyjob.contracts import (
    CandidateTurn,
    InterviewerTurn,
    JobSnapshot,
    RoleMap,
    SessionView,
)
from packages.interview.anyjob.interviewer import Reply, ask, opening
from packages.interview.anyjob.role_map import make_map
from packages.llm.kaggle import QWEN4_MODEL, KaggleProvider
from packages.llm.privacy import protect_provider
from packages.llm.provider import LLMError, LLMProvider

MAX_SESSIONS = 4
IDLE_SECONDS = 2 * 60 * 60
RECHECK_SECONDS = 15.0

#: Opens the model for one session, and closes it with the session.
Opened = Callable[[], AbstractAsyncContextManager[LLMProvider]]


class NoSuchSession(Exception):
    """It was ended, never started here, or lost when the API restarted."""


class NotCurrent(Exception):
    """A later answer or revision replaced this one. The message is for the page."""


@dataclass
class Draft:
    answer: CandidateTurn | None
    #: The answer as Qwen4 was sent it, with the round's notes.
    sent: str = ""
    reply: Reply = field(default_factory=Reply)
    turn: InterviewerTurn | None = None
    is_committed: bool = False


@dataclass
class Session:
    id: uuid.UUID
    snapshot: JobSnapshot
    provider: LLMProvider
    close: Callable[[], Awaitable[object]]
    #: Checks the model again, so the next reply does not wait for that.
    recheck: Callable[[], Awaitable[object]] | None = None
    role_map: RoleMap | None = None
    detail: str = "Reading what this job needs."
    #: Qwen4's reply, the answer to it, the next reply... exactly as written.
    said: list[str] = field(default_factory=list)
    turns: list[InterviewerTurn | CandidateTurn] = field(default_factory=list)
    #: The answer being replied to: its number and revision.
    newest: tuple[int, int] = (0, -1)
    draft: Draft | None = None
    is_ended: bool = False
    started_at: float = field(default_factory=monotonic)
    used_at: float = field(default_factory=monotonic)
    checked_at: float = field(default_factory=monotonic)
    tasks: set[asyncio.Task[None]] = field(default_factory=set)

    @property
    def next_seq(self) -> int:
        """How many replies are committed is the number of the next one."""
        waiting = self.draft is not None and self.draft.is_committed
        return sum(isinstance(turn, InterviewerTurn) for turn in self.turns) + waiting

    def run(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def notes(self) -> str:
        """What the interviewer is told beside an answer: the time, and the skills to come."""
        left = self.snapshot.minutes - (monotonic() - self.started_at) / 60
        heard = {turn.skill_id for turn in self.turns if isinstance(turn, InterviewerTurn)}
        rest = [
            s.name for s in (self.role_map.skills if self.role_map else ()) if s.id not in heard
        ]
        told = [f"{left:.0f} minutes left" if left >= 1 else "The time is up: close the round"]
        if rest:
            told.append("skills not asked about yet: " + "; ".join(rest))
        return f"\n\n[Round notes, not said by the candidate: {'. '.join(told)}.]"

    def view(self) -> SessionView:
        return SessionView(
            id=self.id,
            snapshot_id=self.snapshot.id,
            snapshot=self.snapshot,
            role_map=self.role_map,
            detail=self.detail,
            turns=tuple(self.turns),
            is_finished=self.is_ended,
        )

    def _begin(self, seq: int, revision: int, text: str) -> Draft:
        if self.is_ended:
            raise NotCurrent("This practice has ended.")
        if seq != self.next_seq or (seq, revision) <= self.newest:
            raise NotCurrent("A newer answer replaced this one.")
        self._remember(is_cut_short=True)
        self.newest, self.used_at = (seq, revision), monotonic()
        if seq == 0:
            self.draft = Draft(None)
        else:
            answer = CandidateTurn(seq=seq, revision=revision, text=text)
            self.draft = Draft(answer, sent=text + self.notes())
        return self.draft

    def _remember(self, *, is_cut_short: bool = False) -> None:
        """Keeps the committed reply once it is finished, or once it was talked over."""
        draft = self.draft
        if draft is None or not draft.is_committed:
            return
        if draft.turn is None and is_cut_short and draft.reply.spoken:
            said = draft.answer.text if draft.answer else ""
            draft.turn = draft.reply.turn(self.snapshot, self.newest[0], said)
        if draft.turn is None:
            return
        if draft.answer is not None:
            self.said.append(draft.sent)
            self.turns.append(draft.answer)
        self.said.append(draft.reply.raw)
        self.turns.append(draft.turn)
        self.draft = None

    def is_newest(self, seq: int, revision: int) -> bool:
        return not self.is_ended and self.newest == (seq, revision)

    def finished(self, seq: int, revision: int) -> InterviewerTurn | None:
        """The whole reply to this answer, whether or not it is committed yet."""
        if not self.is_newest(seq, revision):
            return None
        if self.draft is not None:
            return self.draft.turn
        return next(
            (turn for turn in self.turns if isinstance(turn, InterviewerTurn) and turn.seq == seq),
            None,
        )

    async def reply(self, seq: int, revision: int, text: str) -> AsyncGenerator[str, None]:
        """Drafts the reply, word by word, and stops the model once it is out of date."""
        draft = self._begin(seq, revision, text)
        turns = [*self.said, draft.sent] if seq else []
        words = ask(self.provider, opening(self.snapshot, None), turns, draft.reply)
        async with aclosing(words):
            async for piece in words:
                if not self.is_newest(seq, revision):
                    return
                yield piece
        if self.is_newest(seq, revision):
            draft.turn = draft.reply.turn(self.snapshot, seq, text)
            self._remember()

    def commit(self, seq: int, revision: int) -> InterviewerTurn | None:
        """The pause held, so this reply is the one. None while it is still being written."""
        if self.is_ended or self.newest != (seq, revision):
            raise NotCurrent("A newer answer replaced this one.")
        if self.draft is not None:
            self.draft.is_committed = True
            self._remember()
        return self.finished(seq, revision)

    def keep_ready(self) -> None:
        """Called while the candidate talks, so the check is never waited for."""
        if self.recheck is not None and monotonic() - self.checked_at > RECHECK_SECONDS:
            self.checked_at = monotonic()
            self.run(self._recheck(self.recheck))

    @staticmethod
    async def _recheck(recheck: Callable[[], Awaitable[object]]) -> None:
        with suppress(LLMError):
            await recheck()

    async def read_job(self, opened: Opened) -> None:
        """The skills are read beside the talk, on another connection so it is not held up."""
        try:
            async with opened() as provider:
                self.role_map = await make_map(protect_provider(provider), self.snapshot)
            self.detail = ""
        except LLMError as exc:
            self.detail = f"The skills this job needs could not be read. {exc}"


def open_qwen4() -> AbstractAsyncContextManager[LLMProvider]:
    return KaggleProvider(model=QWEN4_MODEL, audit_task="interview").connected()


class Sessions:
    def __init__(self, opened: Opened = open_qwen4) -> None:
        self._opened = opened
        self._sessions: dict[uuid.UUID, Session] = {}

    async def start(self, snapshot: JobSnapshot) -> Session:
        await self._drop_idle()
        if len(self._sessions) >= MAX_SESSIONS:
            raise NotCurrent(f"{MAX_SESSIONS} practices are open. End one first.")
        held = self._opened()
        kept = await held.__aenter__()

        async def close() -> None:
            await held.__aexit__(None, None, None)

        session = Session(
            uuid.uuid4(),
            snapshot,
            protect_provider(kept),
            close,
            recheck=getattr(kept, "recheck", None),
        )
        self._sessions[session.id] = session
        session.run(session.read_job(self._opened))
        return session

    def get(self, session_id: uuid.UUID) -> Session:
        found = self._sessions.get(session_id)
        if found is None:
            raise NoSuchSession
        return found

    async def end(self, session_id: uuid.UUID) -> None:
        session = self._sessions.pop(session_id, None)
        if session is None:
            return
        session.is_ended = True
        for task in tuple(session.tasks):
            task.cancel()
        await asyncio.gather(*session.tasks, return_exceptions=True)
        await session.close()

    async def _drop_idle(self) -> None:
        old = monotonic() - IDLE_SECONDS
        for session in [s for s in self._sessions.values() if s.used_at < old]:
            await self.end(session.id)


@cache
def get_sessions() -> Sessions:
    return Sessions()
