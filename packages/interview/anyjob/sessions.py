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
from packages.interview.anyjob.judge import Exchange, Report, Rubric, judge, practice_report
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
    report: Report | None = None
    rubric: Rubric | None = None
    role_map_task: asyncio.Task[None] | None = None
    closing: asyncio.Task[None] | None = None
    reply_reads: set[asyncio.Future[str]] = field(default_factory=set)
    started_at: float = field(default_factory=monotonic)
    used_at: float = field(default_factory=monotonic)
    checked_at: float = field(default_factory=monotonic)
    tasks: set[asyncio.Task[None]] = field(default_factory=set)

    @property
    def next_seq(self) -> int:
        """How many replies are committed is the number of the next one."""
        waiting = self.draft is not None and self.draft.is_committed
        return sum(isinstance(turn, InterviewerTurn) for turn in self.turns) + waiting

    @property
    def is_finished(self) -> bool:
        return self.is_ended or self.report is not None

    def require_talking(self) -> None:
        if self.is_finished:
            raise NotCurrent("This practice has finished.")

    def run(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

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
            is_finished=self.is_finished,
        )

    def _begin(self, seq: int, revision: int, text: str) -> Draft:
        self.require_talking()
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
        return not self.is_finished and self.newest == (seq, revision)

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
        words = ask(self.provider, opening(self.snapshot, self.role_map), turns, draft.reply)
        async with aclosing(words):
            while self.is_newest(seq, revision):
                read = asyncio.ensure_future(anext(words))
                self.reply_reads.add(read)
                try:
                    piece = await read
                except StopAsyncIteration:
                    break
                except asyncio.CancelledError:
                    if self.is_finished and read.cancelled():
                        return
                    raise
                finally:
                    self.reply_reads.discard(read)
                if self.is_newest(seq, revision):
                    yield piece
        if self.is_newest(seq, revision):
            draft.turn = draft.reply.turn(self.snapshot, seq, text)
            self._remember()

    def commit(self, seq: int, revision: int) -> InterviewerTurn | None:
        """The pause held, so this reply is the one. None while it is still being written."""
        self.require_talking()
        if self.newest != (seq, revision):
            raise NotCurrent("A newer answer replaced this one.")
        if self.draft is not None:
            self.draft.is_committed = True
            self._remember()
        return self.finished(seq, revision)

    def keep_ready(self) -> None:
        """Called while the candidate talks, so the check is never waited for."""
        self.require_talking()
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
            self.rubric = Rubric.from_role_map(self.role_map)
            self.detail = ""
        except LLMError as exc:
            self.detail = f"The skills this job needs could not be read. {exc}"

    def transcript(self) -> tuple[list[Exchange], dict[str, frozenset[str]], int]:
        questions = {turn.seq + 1: turn for turn in self.turns if isinstance(turn, InterviewerTurn)}
        answers = [turn for turn in self.turns if isinstance(turn, CandidateTurn)]
        if self.draft is not None and self.draft.answer is not None:
            answers.append(self.draft.answer)

        exchanges = []
        eligible: dict[str, set[str]] = {}
        for answer in answers:
            question = questions.get(answer.seq)
            if question is None:
                continue
            answer_id = str(answer.seq)
            exchanges.append(
                Exchange(question=question.text, answer=answer.text, answer_id=answer_id)
            )
            if question.skill_id is not None:
                eligible.setdefault(question.skill_id, set()).add(answer_id)
        substantial = sum(len(answer.text.split()) >= 15 for answer in answers)
        return exchanges, {key: frozenset(ids) for key, ids in eligible.items()}, substantial

    def close_interviewer(self) -> asyncio.Task[None]:
        if self.closing is None:
            reads = tuple(self.reply_reads)
            for read in reads:
                read.cancel()

            async def close() -> None:
                await asyncio.gather(*reads, return_exceptions=True)
                await self.close()

            self.closing = asyncio.create_task(close())
        return self.closing


def open_qwen4() -> AbstractAsyncContextManager[LLMProvider]:
    return KaggleProvider(model=QWEN4_MODEL, audit_task="interview").connected()


class Sessions:
    def __init__(self, opened: Opened = open_qwen4) -> None:
        self._opened = opened
        self._sessions: dict[uuid.UUID, Session] = {}
        self._starting = 0
        self._quiet = asyncio.Event()
        self._quiet.set()
        self._judges: set[asyncio.Task[Report]] = set()

    def _update_quiet(self) -> None:
        if self._starting or any(not item.is_finished for item in self._sessions.values()):
            self._quiet.clear()
        else:
            self._quiet.set()

    async def start(self, snapshot: JobSnapshot) -> Session:
        await self._drop_idle()
        if len(self._sessions) + self._starting >= MAX_SESSIONS:
            raise NotCurrent(f"{MAX_SESSIONS} practices are open. End one first.")
        self._starting += 1
        self._update_quiet()
        for judge_task in self._judges:
            judge_task.cancel()
        try:
            held = self._opened()
            kept = await held.__aenter__()
        finally:
            self._starting -= 1
            self._update_quiet()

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
        self._update_quiet()
        session.role_map_task = session.run(session.read_job(self._opened))
        return session

    def get(self, session_id: uuid.UUID) -> Session:
        found = self._sessions.get(session_id)
        if found is None:
            raise NoSuchSession
        return found

    def finish(self, session: Session) -> Report:
        if session.report is None:
            session.require_talking()
            session.close_interviewer()
            self._queue_report(session)
            self._update_quiet()
        assert session.report is not None
        return session.report

    def retry_report(self, session: Session) -> Report:
        if session.report is None:
            raise NotCurrent("Finish the practice before requesting a report.")
        if session.report.state == "failed":
            self._queue_report(session)
        return session.report

    def _queue_report(self, session: Session) -> None:
        session.used_at = monotonic()
        session.report = Report(state="judging")
        session.run(self._prepare_report(session))

    async def _prepare_report(self, session: Session) -> None:
        try:
            await asyncio.shield(session.close_interviewer())
            exchanges, eligible, substantial = session.transcript()
            if substantial < 3:
                session.report = Report(
                    state="not_enough",
                    detail="Give at least three answers of 15 words or more.",
                    not_covered=tuple(c.name for c in session.rubric.criteria)
                    if session.rubric is not None
                    else (),
                )
                return
            if session.role_map_task is not None and session.rubric is None:
                await asyncio.shield(session.role_map_task)
            rubric = session.rubric
            if rubric is None:
                raise NotCurrent("The practice rubric is unavailable.")
            while True:
                await self._quiet.wait()
                if not self._quiet.is_set():
                    continue
                task = asyncio.create_task(
                    self._judge(session.snapshot, rubric, exchanges, eligible)
                )
                self._judges.add(task)
                try:
                    session.report = await task
                except asyncio.CancelledError:
                    if session.is_ended:
                        raise
                    continue
                finally:
                    self._judges.discard(task)
                return
        except Exception:
            session.report = Report(state="failed", detail="Judging failed. Request a retry.")

    async def _judge(
        self,
        snapshot: JobSnapshot,
        rubric: Rubric,
        exchanges: list[Exchange],
        eligible: dict[str, frozenset[str]],
    ) -> Report:
        async with self._opened() as provider:
            verdict = await judge(
                protect_provider(provider), rubric, exchanges, job=snapshot, eligible=eligible
            )
        return practice_report(rubric, verdict)

    async def end(self, session_id: uuid.UUID) -> None:
        session = self._sessions.pop(session_id, None)
        if session is None:
            return
        session.is_ended = True
        session.report = None
        tasks = tuple(session.tasks)
        for task in tasks:
            task.cancel()
        try:
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.shield(session.close_interviewer())
        finally:
            self._update_quiet()

    async def _drop_idle(self) -> None:
        old = monotonic() - IDLE_SECONDS
        for session in [s for s in self._sessions.values() if s.used_at < old]:
            await self.end(session.id)


@cache
def get_sessions() -> Sessions:
    return Sessions()
