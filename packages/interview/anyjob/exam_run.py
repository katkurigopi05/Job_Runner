"""Server-side preparation, delivery, and sealing of an exam."""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from datetime import UTC, datetime
from time import monotonic
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from packages.core.storage import StorageBackend
from packages.interview.anyjob import exam_records
from packages.interview.anyjob.contracts import ExamView, Frozen, InterviewerTurn, JobSnapshot, Move
from packages.interview.anyjob.exam import (
    CLOSING_S,
    Clock,
    ExamReadiness,
    brief_of,
    can_ask_again,
    next_step,
    readiness,
    words,
)
from packages.interview.anyjob.exam_contracts import EndedBy, ExamSpec, ExamState, Fault, SealedExam
from packages.interview.anyjob.exam_listen import AsksAgain, listener
from packages.interview.anyjob.exam_setter import set_again, set_exam, skill_count
from packages.interview.anyjob.export import Grading
from packages.interview.anyjob.judge import Exchange, Report, Rubric
from packages.interview.anyjob.role_map import make_map
from packages.llm.privacy import protect_provider

if TYPE_CHECKING:
    from packages.interview.anyjob.sessions import Draft, Opened, Session

logger = logging.getLogger(__name__)
Judge = Callable[[JobSnapshot, Rubric, list[Exchange]], Awaitable[tuple[Report, Grading]]]


class NotCurrent(Exception):
    """The request does not match the current practice state."""


class ExamRun:
    def __init__(
        self, minutes: int, storage: StorageBackend, opened: Opened, asks_again: AsksAgain | None
    ) -> None:
        self.state: ExamState = "preparing"
        self.clock = Clock(minutes, now=monotonic)
        self.storage = storage
        self.opened = opened
        self.asks_again = asks_again or listener(opened)
        self.spec: ExamSpec | None = None
        self.ended_by: EndedBy | None = None
        self.sealed_id: UUID | None = None
        self.pauses = 0

    def session(self, snapshot: JobSnapshot, earlier: SealedExam | None) -> Session:
        from packages.interview.anyjob.sessions import Session

        async def close() -> None:
            pass

        session = Session(uuid4(), snapshot, None, close, exam=self)
        session.role_map_task = session.run(self.prepare(session, earlier))
        return session

    def view(self) -> ExamView:
        return ExamView(
            state=self.state,
            brief=brief_of(self.spec) if self.spec else None,
            seconds_left=self.clock.left_s,
            disruptions=self.clock.disruptions,
            sealed_id=self.sealed_id,
        )

    async def prepare(self, session: Session, earlier: SealedExam | None) -> None:
        try:
            snapshot = session.snapshot
            exams, _ = exam_records.newest_first(self.storage)
            seen = tuple(
                task.situation
                for exam in reversed(exams)
                if exam.spec.job.title.casefold() == snapshot.title.casefold()
                for task in exam.spec.tasks
            )
            async with self.opened() as opened_provider:
                provider = protect_provider(opened_provider)
                if earlier is None:
                    role_map = await make_map(
                        provider, snapshot, most=skill_count(snapshot.minutes)
                    )
                    spec = await set_exam(provider, snapshot, role_map, seen=seen)
                else:
                    spec = await set_again(provider, earlier.spec, earlier_id=earlier.id, seen=seen)
            self.spec = spec
            self.state = "ready"
            session.detail = ""
        except Exception as exc:
            logger.warning("Preparing exam failed (%s)", type(exc).__name__)
            self.state = "failed"
            session.detail = "Preparing the exam failed. Start a new practice."

    def start(self, session: Session) -> None:
        if self.state != "ready":
            raise NotCurrent("The exam must be ready before it can start.")
        session.started_on = datetime.now(UTC)
        self.clock.start()
        self.state = "running"

    def pause(self, kind: Fault) -> None:
        self.require_running()
        self.clock.pause(kind)
        self.pauses += 1
        self.state = "paused"

    def resume(self) -> None:
        if self.state != "paused":
            raise NotCurrent("The exam must be paused before it can resume.")
        self.clock.resume()
        self.state = "running"

    def require_running(self) -> None:
        if self.state != "running":
            raise NotCurrent("Start or resume the exam before replying.")

    @staticmethod
    def has_closed(session: Session) -> bool:
        return any(
            isinstance(turn, InterviewerTurn) and turn.move == "close" for turn in session.turns
        )

    @staticmethod
    def _last_asked(session: Session) -> InterviewerTurn:
        return next(turn for turn in reversed(session.turns) if isinstance(turn, InterviewerTurn))

    async def reply(self, session: Session, draft: Draft) -> AsyncGenerator[str, None]:
        assert self.spec is not None
        pauses = self.pauses
        seq, revision = session.newest
        step = next_step(self.spec, session.turns, self.clock.left_s)
        again = False
        if draft.answer is not None and step.stage != "close" and can_ask_again(session.turns):
            again = await self.asks_again(self._last_asked(session).text, draft.answer.text)
            step = next_step(self.spec, session.turns, self.clock.left_s)
        if pauses != self.pauses or not session.is_newest(seq, revision):
            return
        move: Move
        skill_id: str | None
        if again and step.stage != "close":
            skill = self._last_asked(session).skill_id
            task = next(task for task in self.spec.tasks if task.skill_id == skill)
            move, skill_id, text = "clarify", task.skill_id, task.situation
        else:
            moves: dict[str, Move] = {
                "situation": "change" if seq else "open",
                "change": "challenge",
                "close": "close",
            }
            move, skill_id, text = moves[step.stage], step.skill_id, words(self.spec, step)
        draft.turn = InterviewerTurn(
            snapshot_id=self.spec.job.id, seq=seq, move=move, skill_id=skill_id, text=text
        )
        yield text

    def _how_it_ended(self, session: Session) -> EndedBy:
        """The closing words follow the last answer, or come early when time is short."""
        assert self.spec is not None
        if self.has_closed(session):
            is_all_asked = (
                next_step(self.spec, session.turns, self.clock.duration_s).stage == "close"
            )
            return "finished" if is_all_asked else "time"
        return "time" if self.clock.left_s < CLOSING_S else "stopped"

    def finish(self, session: Session, judge: Judge) -> Report:
        if self.ended_by is None:
            if self.state not in ("running", "paused"):
                raise NotCurrent("Start the exam before finishing it.")
            self.ended_by = self._how_it_ended(session)
            self.clock.stop()
            session.finished_on = datetime.now(UTC)
            self._queue_grade(session, judge)
        return self.report_view(session)

    def report_view(self, session: Session) -> Report:
        if session.report is not None:
            assert isinstance(session.report, Report)
            return session.report
        if self.ended_by is None:
            raise NotCurrent("Finish the exam before requesting a report.")
        if self.state == "failed":
            return Report(
                state="failed", detail="The exam result could not be completed. Request a retry."
            )
        return Report(state="judging")

    def retry(self, session: Session, judge: Judge) -> Report:
        status = self.report_view(session)
        if status.state == "failed":
            self._queue_grade(session, judge)
        return self.report_view(session)

    def _queue_grade(self, session: Session, judge: Judge) -> None:
        self.state = "grading"
        session.used_at = monotonic()
        session.run(self._grade(session, judge))

    @staticmethod
    def _answers(session: Session) -> list[Exchange]:
        """What is marked. Asking to hear a question again is no answer to it."""
        asked_again = {
            str(turn.seq)
            for turn in session.recorded_turns()
            if isinstance(turn, InterviewerTurn) and turn.move == "clarify"
        }
        return [said for said in session.transcript() if said.answer_id not in asked_again]

    async def _grade(self, session: Session, judge: Judge) -> None:
        assert (
            self.spec is not None and self.ended_by is not None and session.finished_on is not None
        )
        try:
            # A retry can follow a storage error after the write has already landed.
            try:
                saved = exam_records.read(self.storage, session.id)
            except FileNotFoundError:
                exchanges = self._answers(session)
                grading = None
                if len(exchanges) < 3:
                    report = Report(
                        state="not_enough",
                        detail="Give at least three answers.",
                        not_covered=tuple(c.name for c in self.spec.rubric.criteria),
                    )
                else:
                    report, grading = await judge(session.snapshot, self.spec.rubric, exchanges)
                saved = SealedExam(
                    id=session.id,
                    spec=self.spec,
                    started_at=session.started_on,
                    ended_at=session.finished_on,
                    ended_by=self.ended_by,
                    used_s=self.clock.used_s,
                    disruptions=self.clock.disruptions,
                    turns=session.recorded_turns(),
                    report=report,
                    graded_by=f"{grading.model}/{grading.prompt}@{grading.prompt_version}"
                    if grading
                    else "",
                )
                exam_records.seal(self.storage, saved)
                session.grading = grading
            session.rubric = saved.spec.rubric
            session.report = saved.report
            self.sealed_id = saved.id
            self.state = "sealed"
        except Exception as exc:
            logger.warning("Sealing exam failed (%s)", type(exc).__name__)
            self.state = "failed"


class ExamListItem(Frozen):
    id: UUID
    title: str
    ended_at: datetime
    score: float | None
    passed: bool | None
    state: str
    repeat_of: UUID | None


class ExamList(Frozen):
    exams: list[ExamListItem]
    readiness: ExamReadiness | None
    broken: list[str]


def list_exams(storage: StorageBackend) -> ExamList:
    exams, broken = exam_records.newest_first(storage)
    return ExamList(
        exams=[
            ExamListItem(
                id=exam.id,
                title=exam.spec.job.title,
                ended_at=exam.ended_at,
                score=exam.report.score,
                passed=exam.report.passed,
                state=exam.report.state,
                repeat_of=exam.spec.repeat_of,
            )
            for exam in exams
        ],
        readiness=readiness(exams, exams[0].spec.job.id, datetime.now(UTC)) if exams else None,
        broken=broken,
    )
