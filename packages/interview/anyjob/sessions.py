"""Practice sessions held in memory, and the rule for which reply may be spoken.

A reply is drafted while the candidate might still go on talking. Only the newest
revision of the newest answer can be committed, and only a committed reply is
remembered: whole, or as far as it got when the candidate cut in. Everything ends
with the session, so a reply for the last job has nowhere to go.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine
from contextlib import AbstractAsyncContextManager, aclosing, suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import cache
from itertools import takewhile
from time import monotonic
from typing import Any

from packages.core.storage import StorageBackend, get_storage
from packages.interview.anyjob.contracts import (
    CandidateTurn,
    InterviewerTurn,
    JobSnapshot,
    RoleMap,
    SessionView,
)
from packages.interview.anyjob.daily import DailyPlan, DailyProgress
from packages.interview.anyjob.draft import Draft as Draft
from packages.interview.anyjob.draft import PendingReply
from packages.interview.anyjob.draft import ResumeView as ResumeView
from packages.interview.anyjob.exam_contracts import SealedExam
from packages.interview.anyjob.exam_listen import AsksAgain
from packages.interview.anyjob.exam_run import ExamRun
from packages.interview.anyjob.exam_run import NotCurrent as NotCurrent
from packages.interview.anyjob.export import Grading
from packages.interview.anyjob.interviewer import Reply, ask, opening
from packages.interview.anyjob.judge import Exchange, Report, Rubric, report_on
from packages.interview.anyjob.practice_keeping import keep_practice
from packages.interview.anyjob.role_map import SkillsRead, make_map, read_in_order
from packages.interview.anyjob.tutor import LessonSummary, Progress, summarise
from packages.interview.anyjob.tutor_turn import TutorReply, lesson_opening, teach, welcome
from packages.llm.kaggle import QWEN4_MODEL, KaggleProvider
from packages.llm.privacy import protect_provider
from packages.llm.prompts import ANY_JOB_INTERVIEWER, ANY_JOB_JUDGE, ANY_JOB_TUTOR
from packages.llm.provider import LLMError, LLMProvider, read_ahead

logger = logging.getLogger(__name__)

_JOB_READ_FAILED = "Reading the job failed. Request a retry."
_READING_FIRST_SKILL = "Reading the job to choose your first skill."
_READING_THE_REST = "Reading what else this job needs."
MAX_SESSIONS = 4
IDLE_SECONDS = 2 * 60 * 60
RECHECK_SECONDS = 15.0
#: How long the reading of later skills waits for the first question, at most.
FIRST_QUESTION_SECONDS = 20.0

#: Opens the model for one session, and closes it with the session.
Opened = Callable[[], AbstractAsyncContextManager[LLMProvider]]


class NoSuchSession(Exception):
    """It was ended, never started here, or lost when the API restarted."""


@dataclass
class Session:
    id: uuid.UUID
    snapshot: JobSnapshot
    provider: LLMProvider | None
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
    report: Report | LessonSummary | None = None
    #: Where a lesson is, as far as replies are committed. None in an interview.
    progress: Progress | None = None
    rubric: Rubric | None = None
    role_map_task: asyncio.Task[None] | None = None
    #: A lesson's skills so far, and what is set each time there are more.
    skills_read: SkillsRead | None = None
    skills_changed: asyncio.Event = field(default_factory=asyncio.Event)
    #: Set once the tutor's first question is written, or was broken off.
    has_asked: asyncio.Event = field(default_factory=asyncio.Event)
    #: Reads the job once more, for a lesson that could not begin.
    read_again: Callable[[], Coroutine[Any, Any, None]] | None = None
    closing: asyncio.Task[None] | None = None
    reply_reads: set[asyncio.Future[str]] = field(default_factory=set)
    #: The notes for the next answer, and what they were made from.
    told: tuple[object, str] | None = None
    #: What the model is writing now, or wrote last.
    words: AsyncGenerator[str, None] | None = None
    started_at: float = field(default_factory=monotonic)
    used_at: float = field(default_factory=monotonic)
    checked_at: float = field(default_factory=monotonic)
    tasks: set[asyncio.Task[None]] = field(default_factory=set)
    started_on: datetime = field(default_factory=lambda: datetime.now(UTC))
    finished_on: datetime | None = None
    opening_revision: int = 0
    grading: Grading | None = None
    exam: ExamRun | None = field(default=None, repr=False)
    #: What today's practice is about. None in every other kind.
    daily: DailyPlan | None = None

    @property
    def next_seq(self) -> int:
        """How many replies are committed is the number of the next one."""
        committed = sum(isinstance(turn, InterviewerTurn) for turn in self.turns)
        return committed + bool(self.draft and self.draft.is_committed)

    @property
    def is_finished(self) -> bool:
        return self.is_ended or self.report is not None or bool(self.exam and self.exam.ended_by)

    def require_talking(self) -> None:
        if self.is_finished:
            raise NotCurrent("This practice has finished.")
        if self.exam is not None:
            self.exam.require_running()

    def run(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    @property
    def is_lesson(self) -> bool:
        return self.snapshot.mode in ("learn", "daily")

    @property
    def minutes_left(self) -> float:
        return self.snapshot.minutes - (monotonic() - self.started_at) / 60

    def notes(self) -> str:
        """What the interviewer is told before an answer: the time, the step and the skills.

        The step is chosen here. Shown the next skill at every turn, Qwen4 left an
        answer for it: its question took up what was said in 32 of 72 replies on
        2026-12-28.
        """
        left = self.minutes_left
        if left < 1:
            return "[Round notes, not said by the candidate: The time is up: close the round.]"
        skills = self.role_map.skills if self.role_map else ()
        asked = [turn.skill_id for turn in self.turns if isinstance(turn, InterviewerTurn)]
        on = asked[-1] if asked else None
        times = len(list(takewhile(lambda skill_id: skill_id == on, reversed(asked))))
        here = next((skill for skill in skills if skill.id == on), None)
        rest = [skill for skill in skills if skill.id not in asked]
        told = [f"{left:.0f} minutes left"]
        if here:
            told.append(f"you asked about {here.id} {here.name}")
        if times <= 1 or not rest:
            told.append("stay: your question takes up something in this answer")
        elif times == 2:
            told.append("stay only if something is still missing, or change")
        else:
            told.append("change: go to a new skill")
        if rest:
            told.append(
                "skills not asked about yet: "
                + "; ".join(f"{skill.id} {skill.name}" for skill in rest)
            )
        moment = here if times <= 1 and here else next(iter(rest), None)
        if moment:
            told.append(f"a real moment for {moment.id}: {moment.situation}")
        return f"[Round notes, not said by the candidate: {'. '.join(told)}.]"

    def _turn(self, text: str) -> str:
        """An answer as Qwen4 is sent it. The notes come first, so they can be read before
        the answer is known, and stay as they were then unless there is more to tell."""
        read = self.skills_read
        known = (read if self.is_lesson else self.role_map, self.minutes_left < 1)
        if self.told is None or self.told[0] != known:
            lesson = self._lesson(read, "").notes() if self.is_lesson and read else None
            self.told = (known, lesson or self.notes())
        return f"{self.told[1]}\n\nTheir answer:\n{text}"

    def _first_message(self) -> tuple[str, str]:
        """The instructions and the first message, which stay the same for a whole practice."""
        read = self.skills_read
        if self.is_lesson and read is not None:
            if self.daily is not None:
                return ANY_JOB_TUTOR.text, self.daily.opening(self.snapshot)
            first = lesson_opening(self.snapshot, read.skills[0], read.names)
            return ANY_JOB_TUTOR.text, first
        return ANY_JOB_INTERVIEWER.text, opening(self.snapshot)

    def _read_ahead(self, text: str = "") -> None:
        """Qwen4 reads the next notes, and the answer so far, while the answer is still coming."""
        provider = self.provider
        if provider is None or self.is_finished or len(self.said) % 2 == 0:
            return
        if self.is_lesson and (self.skills_read is None or self._is_short_of_skills()):
            return
        system, first = self._first_message()
        turns = [*self.said, self._turn(text)]

        async def read() -> None:
            try:
                await read_ahead(provider, system, first, turns)
            except LLMError as exc:
                # The reply still comes, only later.
                logger.warning("Reading ahead failed (%s)", type(exc).__name__)

        self.run(read())

    def view(self) -> SessionView:
        return SessionView(
            id=self.id,
            snapshot_id=self.snapshot.id,
            snapshot=self.snapshot,
            role_map=self.role_map,
            detail=self.detail,
            turns=tuple(self.turns),
            is_finished=self.is_finished,
            exam=self.exam.view() if self.exam else None,
        )

    def resume_view(self) -> ResumeView:
        pending = None
        draft = self.draft
        if draft is not None and not self.is_finished:
            text = draft.answer.text if draft.answer else ""
            partial = None
            if draft.is_committed:
                spoken = (
                    draft
                    if draft.turn or draft.reply.spoken or draft.prior is None
                    else draft.prior
                )
                if self.exam is not None:
                    partial = spoken.turn
                elif spoken.is_heard:
                    partial = spoken.heard_so_far(self.snapshot, self.newest[0], text)
            pending = PendingReply(text=text, partial=partial)
        return ResumeView(
            **self.view().model_dump(),
            opening_revision=self.opening_revision,
            revision=self.newest[1],
            pending_reply=pending,
        )

    def _begin(
        self, seq: int, revision: int, text: str, resume_revision: int | None = None
    ) -> Draft:
        self.require_talking()
        old = self.draft
        if (seq, revision) <= self.newest:
            raise NotCurrent("A newer answer replaced this one.")
        if resume_revision is None:
            if seq != self.next_seq:
                raise NotCurrent("A newer answer replaced this one.")
            self._remember(is_cut_short=True)
            if self.exam is not None and self.exam.has_closed(self):
                raise NotCurrent("The examiner has closed this exam.")
        else:
            if old is None or self.newest != (seq, resume_revision):
                raise NotCurrent("A newer answer replaced this one.")
            if text != (old.answer.text if old.answer else ""):
                raise NotCurrent("The answer has changed.")
        self.newest, self.used_at = (seq, revision), monotonic()
        answer = CandidateTurn(seq=seq, revision=revision, text=text) if seq else None
        draft = self.draft = Draft(
            answer, welcome(self.snapshot) if answer is None and self.is_lesson else ""
        )
        if resume_revision is not None and old is not None and old.is_committed:
            draft.is_committed = True
            draft.prior = old if old.turn or old.reply.spoken else old.prior
        return draft

    def _remember(self, *, is_cut_short: bool = False) -> None:
        """Keeps the committed reply once it is finished, or once it was talked over."""
        draft = self.draft
        if draft is None or not draft.is_committed:
            return
        if draft.turn is None and is_cut_short:
            if not draft.reply.spoken and draft.prior is not None:
                draft.turn = draft.prior.turn
                draft.reply, draft.sent = draft.prior.reply, draft.prior.sent
            if draft.is_heard:
                said = draft.answer.text if draft.answer else ""
                draft.turn = draft.heard_so_far(self.snapshot, self.newest[0], said)
        if draft.turn is None:
            return
        if draft.answer is not None:
            # With its notes: from a changed word on, everything would be read again.
            if draft.sent:
                self.said.append(draft.sent)
            self.turns.append(draft.answer)
        else:
            self.opening_revision = self.newest[1]
        if draft.reply.spoken:
            self.said.append(draft.reply.raw)
        self.turns.append(draft.turn)
        if isinstance(draft.reply, TutorReply):
            self.progress = draft.reply.after
        self.draft = self.told = None
        if not is_cut_short:
            self._read_ahead()

    def is_newest(self, seq: int, revision: int) -> bool:
        return (
            not self.is_finished
            and self.newest == (seq, revision)
            and (self.exam is None or self.exam.state == "running")
        )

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

    async def reply(
        self, seq: int, revision: int, text: str, resume_revision: int | None = None
    ) -> AsyncGenerator[str, None]:
        """Drafts the reply, word by word, and stops the model once it is out of date."""
        draft = self._begin(seq, revision, text, resume_revision)
        if draft.welcome:
            yield draft.welcome
        if self.is_lesson and not await self._has_skills(seq, revision):
            return
        # Qwen4 goes on from the place where it last read this talk. While a dropped
        # reply is still being written there, the next one is read elsewhere, from the
        # start, which took 2 to 3 s on 2026-12-27. So the old one stops first.
        await self._stop_older()
        if not self.is_newest(seq, revision):
            return
        try:
            self.words = self._words(draft)
            async with aclosing(self.words) as words:
                while self.is_newest(seq, revision):
                    read = asyncio.ensure_future(anext(words))
                    self.reply_reads.add(read)
                    try:
                        piece = await read
                    except StopAsyncIteration:
                        break
                    except asyncio.CancelledError:
                        if read.cancelled() and not self.is_newest(seq, revision):
                            return
                        raise
                    finally:
                        self.reply_reads.discard(read)
                    if self.is_newest(seq, revision):
                        yield piece
        except (asyncio.CancelledError, GeneratorExit):
            # The candidate went on talking. What was said stays said: read it meanwhile.
            if self.is_newest(seq, revision) and draft.answer and not draft.is_committed:
                self._read_ahead(text)
            raise
        finally:
            self.has_asked.set()
        if self.is_newest(seq, revision):
            if self.exam is None:
                draft.turn = draft.heard(self.snapshot, seq, text)
            self._remember()

    async def _stop_older(self) -> None:
        older, self.words = self.words, None
        reads = tuple(self.reply_reads)
        for read in reads:
            read.cancel()
        await asyncio.gather(*reads, return_exceptions=True)
        if older is not None:
            await older.aclose()

    def _words(self, draft: Draft) -> AsyncGenerator[str, None]:
        if self.exam is not None:
            return self.exam.reply(self, draft)
        assert self.provider is not None
        turns, answered = [], ""
        # Someone who spoke over the welcome was asked nothing yet, so nothing is judged.
        is_asked = not self.is_lesson or bool(self.said)
        if draft.answer is not None and is_asked:
            answered = draft.answer.text
            draft.sent = self._turn(answered)
            turns = [*self.said, draft.sent]
        read, (_, first_message) = self.skills_read, self._first_message()
        if not self.is_lesson or read is None:
            assert isinstance(draft.reply, Reply)
            return ask(self.provider, first_message, turns, draft.reply)
        reply = draft.reply = self._lesson(read, answered)
        return teach(self.provider, first_message, turns, reply)

    def _lesson(self, read: SkillsRead, answer: str) -> TutorReply:
        return TutorReply(
            read.skills,
            read.names,
            self._place(read),
            answer=answer,
            is_time_up=self.minutes_left < 1,
        )

    def _place(self, read: SkillsRead) -> Progress:
        """Where the lesson is, with every skill that can be taught by now."""
        ids = tuple(skill.id for skill in read.skills)
        start = Progress(ids) if self.daily is None else DailyProgress(ids)
        return (self.progress or start).knowing(ids, is_whole=read.is_whole)

    async def _has_skills(self, seq: int, revision: int) -> bool:
        """Waits only for a skill this turn could need: the first, or the one after the last."""
        is_reading = self.role_map_task is not None and not self.role_map_task.done()
        if self.role_map is None and not is_reading and self.read_again is not None:
            self.role_map_task = self.run(self.read_again())
        while self.is_newest(seq, revision) and self._is_short_of_skills():
            await self._more_skills()
        if not self.is_newest(seq, revision):
            return False
        if self.role_map is None:
            raise LLMError(self.detail)
        return True

    def _is_short_of_skills(self) -> bool:
        if self.role_map_task is None or self.role_map_task.done():
            return False
        if self.skills_read is None or not self.skills_read.skills:
            return True
        return self._place(self.skills_read).needs_more and self.minutes_left >= 1

    async def _first_question(self) -> None:
        """Until it is written. A page that never asks for it holds nothing up for long."""
        with suppress(TimeoutError):
            await asyncio.wait_for(self.has_asked.wait(), FIRST_QUESTION_SECONDS)

    async def _more_skills(self) -> None:
        """Until one more is ready, or the reading has stopped for any reason."""
        assert self.role_map_task is not None
        changed = asyncio.ensure_future(self.skills_changed.wait())
        try:
            await asyncio.wait({self.role_map_task, changed}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            changed.cancel()

    def _take_skills(self, read: SkillsRead) -> None:
        self.skills_read = read
        if read.skills:
            self.role_map = RoleMap(snapshot_id=self.snapshot.id, skills=read.skills)
            self.detail = "" if read.is_whole else _READING_THE_REST
        self.skills_changed.set()
        self.skills_changed = asyncio.Event()

    async def read_skills(self, opened: Opened) -> None:
        """A lesson's reading. If it breaks off, the lesson teaches what is there."""
        self.skills_read, self.detail = None, _READING_FIRST_SKILL
        try:
            async with opened() as provider:
                await read_in_order(
                    protect_provider(provider),
                    self.snapshot,
                    self._take_skills,
                    self._first_question,
                )
        except Exception as exc:
            logger.warning("Reading the job's skills failed (%s)", type(exc).__name__)
            read: SkillsRead | None = self.skills_read
            if read is not None:
                self._take_skills(replace(read, is_whole=True))
        if self.role_map is None:
            self.detail = _JOB_READ_FAILED

    def lesson_summary(self) -> LessonSummary:
        reply = self.draft.reply if self.draft is not None else None
        judged = reply.after if isinstance(reply, TutorReply) else None
        return summarise(
            judged or self.progress, self.skills_read.names if self.skills_read else {}
        )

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
                role_map = await make_map(protect_provider(provider), self.snapshot)
            self.rubric = Rubric.from_role_map(role_map)
            self.role_map = role_map
            self.detail = ""
            if self.draft is None:
                self._read_ahead()
        except Exception as exc:
            logger.warning("Reading the job failed (%s)", type(exc).__name__)
            self.detail = _JOB_READ_FAILED

    def recorded_turns(self) -> tuple[InterviewerTurn | CandidateTurn, ...]:
        # The latest answer may be graded even if its reply was never committed.
        turns = tuple(self.turns)
        if self.draft is not None and self.draft.answer is not None:
            return (*turns, self.draft.answer)
        return turns

    def transcript(self) -> list[Exchange]:
        turns = self.recorded_turns()
        questions = {turn.seq + 1: turn for turn in turns if isinstance(turn, InterviewerTurn)}
        return [
            Exchange(
                question=question.text,
                answer=turn.text,
                answer_id=str(turn.seq),
                skill_id=question.skill_id,
            )
            for turn in turns
            if isinstance(turn, CandidateTurn) and (question := questions.get(turn.seq)) is not None
        ]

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
    def __init__(
        self,
        opened: Opened = open_qwen4,
        *,
        storage: StorageBackend | None = None,
        asks_again: AsksAgain | None = None,
    ) -> None:
        self._opened = opened
        self._storage = storage
        self._asks_again = asks_again
        self._sessions: dict[uuid.UUID, Session] = {}
        self._starting = 0
        self._quiet = asyncio.Event()
        self._quiet.set()
        self._judges: set[asyncio.Task[tuple[Report, Grading]]] = set()

    def _update_quiet(self) -> None:
        if self._starting or any(not item.is_finished for item in self._sessions.values()):
            self._quiet.clear()
        else:
            self._quiet.set()

    @property
    def storage(self) -> StorageBackend:
        return self._storage if self._storage is not None else get_storage()

    async def start(
        self,
        snapshot: JobSnapshot,
        *,
        earlier: SealedExam | None = None,
        daily: DailyPlan | None = None,
    ) -> Session:
        await self._drop_idle()
        await self._make_room()
        if snapshot.mode == "exam":
            exam = ExamRun(snapshot.minutes, self.storage, self._opened, self._asks_again)
            session = exam.session(snapshot, earlier)
            self._sessions[session.id] = session
            self._update_quiet()
            return session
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
        if daily is not None:
            # Its skills are remembered, so the job is not read again.
            session.daily = daily
            session._take_skills(daily.skills())
            return session
        if session.is_lesson:
            session.detail = _READING_FIRST_SKILL
            read = session.read_skills
        else:
            read = session.read_job
        session.read_again = lambda: read(self._opened)
        session.role_map_task = session.run(session.read_again())
        return session

    def get(self, session_id: uuid.UUID) -> Session:
        try:
            return self._sessions[session_id]
        except KeyError:
            raise NoSuchSession from None

    def finish(self, session: Session) -> Report | LessonSummary:
        """An interview goes to the examiner. A lesson is summed up here, and never does."""
        if session.exam is not None:
            status = session.exam.finish(session, self._judge)
            self._update_quiet()
            return status
        if session.report is None:
            session.require_talking()
            session.finished_on = datetime.now(UTC)
            session.close_interviewer()
            if session.is_lesson:
                session.used_at = monotonic()
                summary = session.lesson_summary()
                self._keep(session, summary)
                session.report = summary
            else:
                self._queue_report(session)
            self._update_quiet()
        assert session.report is not None
        return session.report

    def _keep(self, session: Session, report: Report | LessonSummary) -> None:
        """Saved before it is shown, so what is on the page is also remembered."""
        try:
            keep_practice(self.storage, session, report)
        except OSError as exc:
            logger.warning("Saving a practice failed (%s)", type(exc).__name__)
            raise NotCurrent("This practice could not be saved. Try again.") from None

    def retry_report(self, session: Session) -> Report | LessonSummary:
        if session.exam is not None:
            return session.exam.retry(session, self._judge)
        if session.report is None:
            raise NotCurrent("Finish the practice before requesting a report.")
        if session.report.state == "failed":
            self._queue_report(session)
        return session.report

    def _queue_report(self, session: Session) -> None:
        session.used_at = monotonic()
        session.grading = None
        session.report = Report(state="judging")
        session.run(self._prepare_report(session))

    async def _prepare_report(self, session: Session) -> None:
        try:
            await asyncio.shield(session.close_interviewer())
            if session.rubric is None and session.role_map_task is not None:
                await asyncio.shield(session.role_map_task)
            if session.rubric is None:
                await session.read_job(self._opened)
            rubric = session.rubric
            if rubric is None:
                session.report = Report(state="failed", detail=_JOB_READ_FAILED)
                return
            exchanges = session.transcript()
            if sum(bool(exchange.answer.strip()) for exchange in exchanges) < 3:
                too_short = Report(
                    state="not_enough",
                    detail="Give at least three answers.",
                    not_covered=tuple(c.name for c in rubric.criteria),
                )
                self._keep(session, too_short)
                session.report = too_short
                return
            while True:
                await self._quiet.wait()
                if not self._quiet.is_set():
                    continue
                task = asyncio.create_task(self._judge(session.snapshot, rubric, exchanges))
                self._judges.add(task)
                try:
                    report, session.grading = await task
                except asyncio.CancelledError:
                    if session.is_ended:
                        raise
                    continue
                finally:
                    self._judges.discard(task)
                self._keep(session, report)
                session.report = report
                return
        except NotCurrent as exc:
            session.report = Report(state="failed", detail=str(exc))
        except Exception as exc:
            logger.warning("Judging failed (%s)", type(exc).__name__)
            session.report = Report(state="failed", detail="Judging failed. Request a retry.")

    async def _judge(
        self,
        snapshot: JobSnapshot,
        rubric: Rubric,
        exchanges: list[Exchange],
    ) -> tuple[Report, Grading]:
        async with self._opened() as provider:
            model = getattr(provider, "model", None)
            grading = Grading(
                model=model if isinstance(model, str) else provider.name,
                prompt=ANY_JOB_JUDGE.name,
                prompt_version=ANY_JOB_JUDGE.version,
            )
            report = await report_on(protect_provider(provider), snapshot, rubric, exchanges)
        return report, grading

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

    async def _make_room(self) -> None:
        """A tab that crashed never ends its practice, and nobody can reach it again.

        So a new practice takes the place of the one unused for longest. One whose
        report is being written goes last.
        """
        while len(self._sessions) + self._starting >= MAX_SESSIONS:
            if not self._sessions:
                raise NotCurrent(f"{MAX_SESSIONS} practices are starting. Try again in a moment.")

            def last_needed(session: Session) -> tuple[bool, float]:
                report = session.report
                grading = session.exam is not None and session.exam.state == "grading"
                return grading or (
                    report is not None and report.state == "judging"
                ), session.used_at

            await self.end(min(self._sessions.values(), key=last_needed).id)

    async def _drop_idle(self) -> None:
        old = monotonic() - IDLE_SECONDS
        for session in [s for s in self._sessions.values() if s.used_at < old]:
            await self.end(session.id)


@cache
def get_sessions() -> Sessions:
    return Sessions()
