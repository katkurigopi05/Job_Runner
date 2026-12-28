"""The rules, timing, and progression of an exam."""

from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timedelta
from time import monotonic
from typing import Literal

from packages.interview.anyjob.contracts import CandidateTurn, Frozen, InterviewerTurn
from packages.interview.anyjob.exam_contracts import (
    QUESTIONS_PER_SKILL,
    Disruption,
    ExamBrief,
    ExamSkill,
    ExamSpec,
    Fault,
    SealedExam,
)

#: With less than this left, no new question is asked.
CLOSING_S = 60

_RULES = (
    "You will get no hints.",
    "You will get no praise.",
    "The clock stops for faults.",
    "Your result is stored before you see it.",
    "One exam does not prove you are ready.",
)


def brief_of(spec: ExamSpec) -> ExamBrief:
    rubric = spec.rubric
    return ExamBrief(
        spec_id=spec.id,
        minutes=spec.job.minutes,
        pass_mark=rubric.pass_mark,
        skills=tuple(
            ExamSkill(
                name=criterion.name,
                weight=criterion.weight,
                is_must_pass=criterion.skill_id in rubric.critical_skills,
            )
            for criterion in rubric.criteria
        ),
        rules=_RULES,
    )


class Clock:
    def __init__(self, minutes: int, now: Callable[[], float] = monotonic) -> None:
        self.duration_s = minutes * 60
        self._now = now
        self._running_since: float | None = None
        self._used_s = 0.0
        self._paused: tuple[Fault, float] | None = None
        self._disruptions: list[Disruption] = []

    def start(self) -> None:
        if self._running_since is None and self._paused is None:
            self._running_since = self._now()

    def pause(self, kind: Fault) -> None:
        if self._running_since is None:
            return
        now = self._now()
        self._used_s += now - self._running_since
        self._running_since = None
        self._paused = (kind, now)

    def resume(self) -> None:
        if self._paused is None:
            return
        now = self._now()
        self._disruptions.append(self._disruption(now, self._paused))
        self._paused = None
        self._running_since = now

    def stop(self) -> None:
        if self._paused is not None:
            self._disruptions.append(self._disruption(self._now(), self._paused))
            self._paused = None
        self._used_s = self.used_s
        self._running_since = None

    def _disruption(self, now: float, paused: tuple[Fault, float]) -> Disruption:
        kind, since = paused
        return Disruption(kind=kind, at_s=self._used_s, lasted_s=now - since)

    @property
    def used_s(self) -> float:
        if self._running_since is None:
            return self._used_s
        return self._used_s + (self._now() - self._running_since)

    @property
    def left_s(self) -> float:
        return max(0.0, self.duration_s - self.used_s)

    @property
    def disruptions(self) -> tuple[Disruption, ...]:
        completed = tuple(self._disruptions)
        if self._paused is None:
            return completed
        return (*completed, self._disruption(self._now(), self._paused))


class ExamStep(Frozen):
    skill_id: str | None
    stage: Literal["situation", "change", "close"]


def next_step(
    spec: ExamSpec, turns: Sequence[InterviewerTurn | CandidateTurn], left_s: float
) -> ExamStep:
    asked = sum(isinstance(turn, InterviewerTurn) and turn.move != "clarify" for turn in turns)
    task_index, question_index = divmod(asked, QUESTIONS_PER_SKILL)
    if left_s < CLOSING_S or task_index >= len(spec.tasks):
        return ExamStep(skill_id=None, stage="close")
    return ExamStep(
        skill_id=spec.tasks[task_index].skill_id,
        stage="situation" if question_index == 0 else "change",
    )


def can_ask_again(turns: Sequence[InterviewerTurn | CandidateTurn]) -> bool:
    """Each situation can be put in other words once. A change is short and stands alone."""
    asked = [turn for turn in turns if isinstance(turn, InterviewerTurn)]
    is_situation = sum(turn.move != "clarify" for turn in asked) % QUESTIONS_PER_SKILL == 1
    return bool(asked) and is_situation and asked[-1].move != "clarify"


def words(spec: ExamSpec, step: ExamStep) -> str:
    """What the examiner says now, exactly as it was fixed."""
    if step.stage == "close":
        return spec.closing
    task = next(task for task in spec.tasks if task.skill_id == step.skill_id)
    if step.stage == "change":
        return task.change
    is_first = task is spec.tasks[0]
    return f"{spec.welcome} {task.situation}" if is_first else task.situation


class ExamReadiness(Frozen):
    state: Literal["not_enough", "not_ready", "ready", "borderline"]
    why: str
    next_action: str


def readiness(exams: Iterable[SealedExam], job_id: str, now: datetime) -> ExamReadiness:
    cutoff = now - timedelta(days=14)
    recent = sorted(
        (
            exam
            for exam in exams
            if exam.spec.job.id == job_id
            and cutoff <= exam.ended_at <= now
            and exam.report.state == "ready"
        ),
        key=lambda exam: exam.ended_at,
        reverse=True,
    )
    reports = []
    specs = set()
    for exam in recent:
        spec_id = exam.spec.id
        if spec_id in specs:
            continue
        specs.add(spec_id)
        reports.append(exam.report)
        if len(reports) == 3:
            break

    if len(reports) < 3:
        return ExamReadiness(
            state="not_enough",
            why="You need three recent exams with different scenarios and finished reports.",
            next_action="Take another exam with new scenarios.",
        )
    if reports[0].critical_missed:
        return ExamReadiness(
            state="not_ready",
            why="You missed a must-pass skill on your latest exam.",
            next_action="Practice the missed skill and take another exam.",
        )
    if sum(report.passed is False for report in reports) >= 2:
        return ExamReadiness(
            state="not_ready",
            why="You failed at least two of your last three exams.",
            next_action="Practice the skills flagged in your reports and take another exam.",
        )
    if all(report.passed is True for report in reports):
        return ExamReadiness(
            state="ready",
            why="You passed your last three exams.",
            next_action="Review your reports before the interview.",
        )
    return ExamReadiness(
        state="borderline",
        why="Your last three exams show mixed results.",
        next_action="Use your reports to focus your practice and take another exam.",
    )
