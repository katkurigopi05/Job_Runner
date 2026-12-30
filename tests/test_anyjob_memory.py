"""What is remembered between practices, when a skill comes back, and today's choice."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from packages.core.storage import LocalStorage
from packages.interview.anyjob import practice_records
from packages.interview.anyjob.contracts import (
    JobChoice,
    JobSnapshot,
    Skill,
)
from packages.interview.anyjob.exam_contracts import ExamSpec, ExamTask, SealedExam
from packages.interview.anyjob.export import (
    CandidateExportTurn,
    InterviewerExportTurn,
    PracticeExport,
)
from packages.interview.anyjob.judge import Report, ReportCriterion, Rubric
from packages.interview.anyjob.memory import (
    Attempt,
    due_on,
    job_key,
    plan_today,
    remember,
)
from packages.interview.anyjob.practice_records import PracticeRecord
from packages.interview.anyjob.role_map import RoleMap
from packages.interview.anyjob.snapshot import freeze
from packages.interview.anyjob.tutor import LessonSummary, TaughtSkill

TODAY = date(2026, 12, 29)
ADVERT = "You isolate circuits before any work.\nYou keep the customer told about delays."


def skill(number: int, name: str, **changed) -> Skill:
    return Skill(
        **{
            "id": f"s{number}",
            "name": name,
            "quote": "",
            "is_inferred": True,
            "situation": f"A moment that turns on {name}.",
            "strong": f"They do {name} in the right order.",
            "mistake": f"They skip {name} to save time.",
            **changed,
        }
    )


ISOLATE = skill(1, "Safe isolation")
TELLING = skill(2, "Keeping customers told")
FINDING = skill(3, "Finding a fault")
SKILLS = (ISOLATE, TELLING, FINDING)


def job(title: str = "Electrician", **chosen) -> JobSnapshot:
    choice = JobChoice(**{"title": title, "description": ADVERT, **chosen})
    return freeze(choice, basis="pasted", description=choice.description)


def attempt(days_ago: int, standing: str) -> Attempt:
    return Attempt(
        practice_id=uuid4(), on=TODAY - timedelta(days=days_ago), mode="daily", standing=standing
    )


def lesson(
    days_ago: int,
    *,
    alone: tuple[str, ...] = (),
    helped: tuple[str, ...] = (),
    missed: tuple[str, ...] = (),
    skills: tuple[Skill, ...] = SKILLS,
    snapshot: JobSnapshot | None = None,
    turns: tuple = (),
) -> PracticeRecord:
    at = datetime(2026, 12, 29, 20, tzinfo=UTC) - timedelta(days=days_ago)
    snapshot = snapshot or job(mode="learn")
    summary = LessonSummary(
        without_help=tuple(TaughtSkill(skill=name) for name in alone),
        with_help=tuple(TaughtSkill(skill=name) for name in helped),
        not_yet=tuple(TaughtSkill(skill=name) for name in missed),
    )
    return PracticeRecord(
        id=uuid4(),
        skills=skills,
        practice=PracticeExport(
            started_at=at,
            ended_at=at,
            job=snapshot,
            turns=turns,
            rubric=None,
            report=summary,
            grading=None,
            quote_positions=(),
            contains={},
        ),
    )


def only(records, exams=()):
    (memory,) = remember(records, exams)
    return memory


def standing_of(memory, name: str) -> str | None:
    return next(one for one in memory.skills if one.skill.name == name).standing


@pytest.mark.parametrize(
    ("attempts", "days_after_today"),
    [
        ((), None),
        ((attempt(0, "alone"),), 2),
        ((attempt(0, "helped"),), 2),
        ((attempt(0, "partly"),), 2),
        ((attempt(0, "not_yet"),), 1),
        # Each success on or after its day waits longer: 2, 7, 21, then 60 days.
        ((attempt(2, "alone"), attempt(0, "alone")), 7),
        ((attempt(9, "alone"), attempt(7, "alone"), attempt(0, "alone")), 21),
        (
            (attempt(30, "alone"), attempt(28, "alone"), attempt(21, "alone"), attempt(0, "alone")),
            60,
        ),
        # A second success on the same day proves nothing new.
        ((attempt(0, "alone"), attempt(0, "alone")), 2),
        ((attempt(0, "not_yet"), attempt(0, "alone")), 1),
        # A miss starts the skill again.
        ((attempt(9, "alone"), attempt(7, "alone"), attempt(0, "not_yet")), 1),
        ((attempt(2, "not_yet"), attempt(0, "alone")), 2),
    ],
)
def test_a_skill_comes_back_later_after_each_unaided_success(attempts, days_after_today):
    expected = None if days_after_today is None else TODAY + timedelta(days=days_after_today)
    assert due_on(attempts) == expected


def test_a_review_is_moved_before_the_interview():
    attempts = (attempt(9, "alone"), attempt(7, "alone"), attempt(0, "alone"))
    assert due_on(attempts, interview_on=TODAY + timedelta(days=5)) == TODAY + timedelta(days=4)
    # An interview tomorrow, or one that is over, changes nothing.
    assert due_on(attempts, interview_on=TODAY + timedelta(days=1)) == TODAY + timedelta(days=21)
    assert due_on(attempts, interview_on=TODAY - timedelta(days=5)) == TODAY + timedelta(days=21)


def test_a_job_is_the_same_job_whatever_the_round_and_another_advert_is_another():
    assert job_key(job()) == job_key(job(title=" electrician ", round="final round", minutes=30))
    assert job_key(job()) == job_key(job(mode="learn"))
    assert job_key(job()) != job_key(job(level="senior"))
    assert job_key(job()) != job_key(job(employer="Other Ltd"))
    assert job_key(job()) != job_key(job(description="You wire ships in a dockyard."))


def test_what_was_shown_for_one_job_says_nothing_about_another():
    cook = lesson(1, missed=("Safe isolation",), snapshot=job("Cook"))
    electrician = lesson(3, alone=("Safe isolation",))
    memories = remember([cook, electrician])

    assert [one.job.title for one in memories] == ["Cook", "Electrician"]
    assert [standing_of(one, "Safe isolation") for one in memories] == ["not_yet", "alone"]


def test_the_same_need_in_other_words_is_one_skill():
    quoted = {"quote": "isolate circuits", "passage_id": "d1", "is_inferred": False}
    first = lesson(5, missed=("Safe isolation",), skills=(skill(1, "Safe isolation", **quoted),))
    again = lesson(
        1,
        alone=("Isolating circuits safely",),
        skills=(skill(1, "Isolating circuits safely", **quoted), FINDING),
    )
    memory = only([again, first])

    assert [one.skill.name for one in memory.skills] == ["Safe isolation", "Finding a fault"]
    assert [one.standing for one in memory.skills[0].attempts] == ["not_yet", "alone"]


def test_two_needs_from_one_line_stay_two_skills():
    quoted = {"quote": "isolate circuits", "passage_id": "d1", "is_inferred": False}
    skills = (skill(1, "Safe isolation", **quoted), skill(2, "Planning the day", **quoted))
    assert len(only([lesson(1, skills=skills), lesson(0, skills=skills)]).skills) == 2


@pytest.mark.parametrize(
    ("first", "again", "is_same"),
    [
        (("Finding a fault", ""), ("Fault finding", ""), True),
        (("Safe isolation of circuits", ""), ("Isolating circuits safely", ""), True),
        (("Keeping customers told", ""), ("Keeping customers safe", ""), False),
        (("Stock checks", ""), ("Stock counts", ""), False),
        # One paragraph can ask for several things, so the words copied from it decide.
        (("Keeping customers told", "tell customers"), ("Keeping records", "write records"), False),
        (
            ("Safe isolation", "isolate all circuits"),
            ("Isolating first", "isolate all circuits"),
            True,
        ),
    ],
)
def test_only_the_same_need_is_joined(first, again, is_same):
    def one(name: str, quote: str) -> Skill:
        sourced = {"quote": quote, "passage_id": "d1", "is_inferred": False} if quote else {}
        return skill(1, name, **sourced)

    memory = only([lesson(1, skills=(one(*again),)), lesson(5, skills=(one(*first),))])
    assert len(memory.skills) == (1 if is_same else 2)


def test_a_skill_never_asked_about_is_known_but_has_no_standing():
    memory = only([lesson(1, alone=("Safe isolation",))])
    assert standing_of(memory, "Finding a fault") is None
    assert memory.skills[2].due_on is None


def test_a_skill_shown_once_but_not_in_a_new_moment_is_not_counted_as_known():
    record = lesson(1)
    shown = LessonSummary(without_help=(TaughtSkill(skill="Safe isolation", note="Not yet new."),))
    record = record.model_copy(
        update={"practice": record.practice.model_copy(update={"report": shown})}
    )
    assert standing_of(only([record]), "Safe isolation") == "helped"


def interview_report() -> Report:
    def mark(name: str, level: int) -> ReportCriterion:
        return ReportCriterion(
            skill=name, level=level, quote=f"words about {name}", why="Because.", next_step="Try."
        )

    return Report(
        state="ready",
        score=50,
        passed=False,
        criteria=(mark("Safe isolation", 3), mark("Finding a fault", 1)),
    )


def test_an_interviews_marks_and_the_persons_own_words_are_remembered():
    record = lesson(1, snapshot=job())
    practice = record.practice.model_copy(update={"report": interview_report()})
    memory = only([record.model_copy(update={"practice": practice})])

    assert [one.standing for one in memory.skills] == ["alone", None, "partly"]
    assert memory.skills[0].attempts[0].quote == "words about Safe isolation"


def test_a_practice_with_too_few_answers_marks_nothing():
    record = lesson(1)
    practice = record.practice.model_copy(update={"report": Report(state="not_enough")})
    memory = only([record.model_copy(update={"practice": practice})])
    assert [one.standing for one in memory.skills] == [None, None, None]


def sealed(days_ago: int) -> SealedExam:
    snapshot = job(mode="exam")
    role_map = RoleMap(snapshot_id=snapshot.id, skills=SKILLS)
    at = datetime(2026, 12, 29, 12, tzinfo=UTC) - timedelta(days=days_ago)
    return SealedExam(
        id=uuid4(),
        spec=ExamSpec(
            job=snapshot,
            rubric=Rubric.from_role_map(role_map),
            welcome="Hello.",
            closing="Done.",
            tasks=tuple(
                ExamTask(skill_id=one.id, situation=f"Exam: {one.name}", change="It rains now.")
                for one in SKILLS
            ),
        ),
        started_at=at,
        ended_at=at,
        ended_by="finished",
        used_s=60,
        turns=(),
        report=interview_report(),
        graded_by="test",
    )


def test_an_exam_counts_for_its_job_and_its_situations_are_used_up():
    memory = only([], [sealed(1)])
    assert [one.standing for one in memory.skills] == ["alone", None, "partly"]
    assert memory.skills[0].skill.strong == ISOLATE.strong
    assert memory.skills[0].skill.mistake == ISOLATE.mistake
    assert "Exam: Safe isolation" in memory.skills[0].asked[0]


def test_an_answer_given_after_a_hint_was_not_unaided():
    hint = InterviewerExportTurn(
        snapshot_id="x", revision=0, seq=0, move="hint", skill_id="s1", text="And then?"
    )
    record = lesson(1, snapshot=job(), turns=(hint,))
    practice = record.practice.model_copy(update={"report": interview_report()})
    memory = only([record.model_copy(update={"practice": practice})])
    assert standing_of(memory, "Safe isolation") == "helped"


def test_each_job_has_its_own_interview_date():
    records = [
        lesson(0, alone=("Safe isolation",)),
        lesson(0, alone=("Safe isolation",), snapshot=job("Cook")),
    ]
    dates = {job_key(job("Cook")): TODAY + timedelta(days=2)}
    due = {one.job.title: one.skills[0].due_on for one in remember(records, interview_dates=dates)}
    assert due == {"Cook": TODAY + timedelta(days=1), "Electrician": TODAY + timedelta(days=2)}


def test_the_moments_already_used_are_kept_newest_first():
    def turns(text: str):
        said = {"snapshot_id": "x", "revision": 0, "move": "open", "skill_id": "s1"}
        return (
            InterviewerExportTurn(seq=0, text=text, step="try", **said),
            CandidateExportTurn(seq=1, text="I lock it off first."),
            InterviewerExportTurn(
                **{**said, "move": "hint"},
                seq=1,
                text="What else?",
                step="hint",
                because="lock it off",
            ),
        )

    memory = only(
        [
            lesson(5, helped=("Safe isolation",), turns=turns("The old boiler room.")),
            lesson(1, helped=("Safe isolation",), turns=turns("The shop on the corner.")),
        ]
    )
    assert memory.skills[0].asked == ("The shop on the corner.", "The old boiler room.")
    assert memory.skills[0].attempts[-1].quote == "lock it off"


def test_a_long_question_is_remembered_by_its_end_where_the_situation_is():
    said = InterviewerExportTurn(
        snapshot_id="x",
        revision=0,
        seq=0,
        move="open",
        skill_id="s1",
        step="try",
        text=f"{'You named the breaker. ' * 30}The shop on the corner lost its lights.",
    )
    asked = only([lesson(1, turns=(said,))]).skills[0].asked[0]
    assert asked.endswith("The shop on the corner lost its lights.")
    assert len(asked) <= 300


def test_today_takes_one_due_one_weak_and_one_in_a_new_situation():
    memory = only(
        [
            lesson(8, alone=("Safe isolation", "Keeping customers told")),
            lesson(1, missed=("Finding a fault",)),
        ]
    )
    plan = plan_today(memory, TODAY)

    assert [(item.kind, item.skill.skill.name) for item in plan] == [
        ("recall", "Safe isolation"),
        ("weak", "Finding a fault"),
        ("new", "Keeping customers told"),
    ]
    assert plan[0].why == "Due since 23 December. You last practised it on 21 December."
    assert plan[1].why == "Your last answer did not show it yet."
    assert plan[2].why == "You can do this. Today it comes in a new situation."


def test_a_day_with_nothing_due_says_so():
    plan = plan_today(only([lesson(0, alone=("Safe isolation",))]), TODAY)
    assert plan[0].why == "Nothing is due today. This comes back first, on 31 December."
    assert [item.kind for item in plan] == ["recall", "weak", "weak"]
    assert plan[1].why == "You have not practised this yet."


def test_a_missed_skill_is_weak_and_never_a_recall():
    memory = only([lesson(8, alone=("Safe isolation",), missed=("Finding a fault",))])
    plan = plan_today(memory, TODAY)
    assert [(item.kind, item.skill.skill.name) for item in plan] == [
        ("recall", "Safe isolation"),
        ("weak", "Finding a fault"),
        ("weak", "Keeping customers told"),
    ]
    missed_all = only([lesson(1, missed=tuple(one.name for one in SKILLS))])
    assert [item.kind for item in plan_today(missed_all, TODAY)] == ["weak"] * 3


def test_a_job_with_one_skill_has_one_question_and_no_practice_has_none():
    single = lesson(3, alone=("Safe isolation",), skills=(ISOLATE,))
    assert [item.kind for item in plan_today(only([single]), TODAY)] == ["recall"]
    assert remember([]) == []


@pytest.fixture
def storage(tmp_path) -> LocalStorage:
    return LocalStorage(tmp_path)


def test_a_saved_practice_reads_back_the_same_and_only_once(storage):
    record = lesson(1, alone=("Safe isolation",))
    practice_records.keep(storage, record)

    assert practice_records.read(storage, record.id) == record
    with pytest.raises(FileExistsError):
        practice_records.keep(storage, record)
    practice_records.delete(storage, record.id)
    assert practice_records.newest_first(storage) == ([], [])


def test_a_changed_file_is_named_and_never_believed(storage):
    good, bad = lesson(1), lesson(2)
    for record in (good, bad):
        practice_records.keep(storage, record)
    path = storage.path_for(f"interview-practices/{bad.id}.json")
    path.write_text(path.read_text().replace("Safe isolation", "Something else"))

    records, broken = practice_records.newest_first(storage)
    assert [record.id for record in records] == [good.id]
    assert broken == [str(bad.id)]


def test_the_saved_file_is_open_json_with_a_version(storage):
    record = lesson(1)
    practice_records.keep(storage, record)
    saved = json.loads(storage.path_for(f"interview-practices/{record.id}.json").read_text())
    assert saved["record"]["format"] == "jobrunner.practice-record"
    assert saved["record"]["version"] == 1
    assert UUID(saved["record"]["id"]) == record.id
