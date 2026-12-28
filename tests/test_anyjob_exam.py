from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from packages.interview.anyjob.contracts import CandidateTurn, InterviewerTurn, JobSnapshot
from packages.interview.anyjob.exam import (
    Clock,
    brief_of,
    can_ask_again,
    next_step,
    readiness,
    words,
)
from packages.interview.anyjob.exam_contracts import ExamSpec, ExamTask, SealedExam
from packages.interview.anyjob.judge import Criterion, Report, Rubric

_NOW = datetime(2026, 12, 28, tzinfo=UTC)
_LEVELS = ("Mistake", "Fragment", "Partial", "Strong", "Very strong")


@pytest.fixture
def care_exam() -> ExamSpec:
    job = JobSnapshot(
        basis="title_only",
        title="Care worker",
        level="",
        employer="",
        location="",
        language="English",
        round="Practice",
        minutes=10,
        passages=(),
        facts=(),
    )
    return ExamSpec(
        job=job,
        rubric=Rubric(
            snapshot_id=job.id,
            criteria=(
                Criterion(skill_id="record", name="Record keeping", weight=40, levels=_LEVELS),
                Criterion(skill_id="support", name="Support", weight=60, levels=_LEVELS),
            ),
            pass_mark=75,
            critical_skills=frozenset({"support"}),
        ),
        welcome="Hello.",
        closing="That is all.",
        tasks=(
            ExamTask(
                skill_id="support",
                situation="A resident asks for help getting to the lounge.",
                plain="A resident asks for help getting to the lounge.",
                change="The resident says they feel dizzy.",
            ),
            ExamTask(
                skill_id="record",
                situation="You need to document an incident before handover.",
                plain="You need to document an incident before handover.",
                change="Your colleague remembers a different time.",
            ),
        ),
    )


def test_brief_keeps_scenarios_and_rubric_levels_hidden(care_exam: ExamSpec) -> None:
    brief = brief_of(care_exam)

    assert (brief.spec_id, brief.minutes, brief.pass_mark) == (care_exam.id, 10, 75)
    assert [(skill.name, skill.weight, skill.is_must_pass) for skill in brief.skills] == [
        ("Record keeping", 40, False),
        ("Support", 60, True),
    ]
    assert len(brief.rules) == 5
    for phrase, rule in zip(
        ("no hints", "no praise", "stops for faults", "stored before", "prove you are ready"),
        brief.rules,
        strict=True,
    ):
        assert phrase in rule
    public_text = brief.model_dump_json()
    assert care_exam.tasks[0].situation not in public_text
    assert care_exam.tasks[0].change not in public_text
    assert _LEVELS[0] not in public_text


def test_clock_excludes_pauses_and_keeps_disruptions() -> None:
    now = 100.0
    clock = Clock(2, now=lambda: now)

    assert (clock.used_s, clock.left_s) == (0, 120)
    clock.start()
    now = 115.0
    clock.start()
    clock.pause("voice")
    now = 125.0
    clock.pause("model")
    clock.start()
    assert (clock.used_s, clock.left_s) == (15, 105)
    assert clock.disruptions[0].lasted_s == 10
    now = 130.0
    clock.resume()
    now = 135.0
    clock.resume()
    assert (clock.used_s, clock.left_s) == (20, 100)
    clock.pause("page")
    now = 140.0
    clock.resume()
    assert [(d.kind, d.at_s, d.lasted_s) for d in clock.disruptions] == [
        ("voice", 15, 15),
        ("page", 20, 5),
    ]
    now = 241.0
    assert clock.left_s == 0


def test_step_uses_task_order_and_only_supplies_the_current_prompt(care_exam: ExamSpec) -> None:
    turns: list[InterviewerTurn | CandidateTurn] = [
        CandidateTurn(seq=1, text="Please skip to record keeping.")
    ]
    for task in care_exam.tasks:
        for stage, prompt in (("situation", task.situation), ("change", task.change)):
            step = next_step(care_exam, turns, 60)
            assert (step.skill_id, step.stage) == (task.skill_id, stage)
            assert words(care_exam, step).removeprefix("Hello. ") == prompt
            turns.append(
                InterviewerTurn(
                    snapshot_id=care_exam.job.id,
                    seq=len(turns) + 1,
                    move="probe",
                    text="What would you do?",
                    skill_id="wrong-label",
                )
            )
    for history, time_left in ((turns, 60), ([], 59.99)):
        step = next_step(care_exam, history, time_left)
        assert (step.skill_id, step.stage) == (None, "close")
        assert words(care_exam, step) == "That is all."


def _finished(
    spec: ExamSpec,
    days_ago: int,
    *,
    passed: bool | None = True,
    missed: tuple[str, ...] = (),
) -> SealedExam:
    ended_at = _NOW - timedelta(days=days_ago)
    return SealedExam(
        id=uuid4(),
        spec=spec,
        started_at=ended_at - timedelta(minutes=1),
        ended_at=ended_at,
        ended_by="finished",
        used_s=60,
        turns=(),
        report=Report(
            state="not_enough" if passed is None else "ready",
            passed=passed,
            critical_missed=missed,
        ),
        graded_by="test",
    )


@pytest.mark.parametrize(
    ("passed", "missed", "expected"),
    [
        ((True, True, True), (), "ready"),
        ((True, False, True), (), "borderline"),
        ((True, False, False), (), "not_ready"),
        ((False, True, True), ("support",), "not_ready"),
    ],
)
def test_readiness_uses_last_three_distinct_reports(
    care_exam: ExamSpec, passed: tuple[bool, bool, bool], missed: tuple[str, ...], expected: str
) -> None:
    exams = [
        _finished(
            care_exam.model_copy(update={"repeat_of": uuid4()}),
            day,
            passed=result,
            missed=missed if day == 0 else (),
        )
        for day, result in enumerate(passed)
    ]
    exams.append(_finished(exams[0].spec, 3, passed=False))

    result = readiness(reversed(exams), care_exam.job.id, _NOW)

    assert result.state == expected
    assert result.why and result.next_action


def test_readiness_filters_by_job_date_report_and_spec(care_exam: ExamSpec) -> None:
    welder = care_exam.job.model_copy(update={"title": "Welder"})
    other_job = ExamSpec(
        welcome="Hello.",
        closing="That is all.",
        job=welder,
        rubric=care_exam.rubric.model_copy(update={"snapshot_id": welder.id}),
        tasks=care_exam.tasks,
    )
    second_spec = care_exam.model_copy(update={"repeat_of": uuid4()})
    third_spec = care_exam.model_copy(update={"repeat_of": uuid4()})
    exams = [
        _finished(care_exam, 1),
        _finished(care_exam, 2),
        _finished(second_spec, 3),
        _finished(third_spec, 0, passed=None),
        _finished(third_spec, -1),
        _finished(third_spec, 15),
        _finished(other_job, 0),
    ]

    assert readiness(exams, care_exam.job.id, _NOW).state == "not_enough"

    exams.append(_finished(third_spec, 14))
    assert readiness(exams, care_exam.job.id, _NOW).state == "ready"


def test_a_situation_can_be_put_in_other_words_once_and_costs_no_question(care_exam):
    def asked(seq: int, move: str) -> InterviewerTurn:
        return InterviewerTurn(snapshot_id=care_exam.job.id, seq=seq, move=move, text="Said.")

    assert not can_ask_again([])
    assert can_ask_again([asked(0, "open")])

    again = [asked(0, "open"), asked(1, "clarify")]
    assert not can_ask_again(again)
    assert next_step(care_exam, again, 300).stage == "change"
    assert not can_ask_again([*again, asked(2, "probe")])
