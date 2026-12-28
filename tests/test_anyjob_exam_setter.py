"""Setting an exam: invented jobs, and a stand-in for Qwen4."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest

from packages.interview.anyjob.contracts import JobChoice, JobSnapshot, RoleMap, Skill
from packages.interview.anyjob.exam_setter import TRIES, set_again, set_exam, skill_count
from packages.interview.anyjob.snapshot import freeze
from packages.llm.prompts import ANY_JOB_EXAM_COMPARE, ANY_JOB_EXAM_REWORD
from packages.llm.provider import LLMError

SITUATIONS = {
    "s1": "Two residents ring at once and one has slipped beside her bed. What do you do?",
    "s2": "A tablet in the tray has another colour than yesterday. What do you do?",
    "s3": "Someone wakes up frightened and asks for his late wife. What do you say?",
}


class Setter:
    """Answers with each of `exams` in turn, and keeps what it was asked."""

    name = "stub"

    def __init__(self, *exams: dict[str, Any]) -> None:
        self.exams = list(exams)
        self.asked: list[dict[str, Any]] = []
        self.easier: list[str] | None = None

    async def complete(self, system: str, user: str, **_options: Any) -> str:
        if system == ANY_JOB_EXAM_REWORD.text:
            easier = [f"Again: {part}" for part in json.loads(user)["sentences"]]
            return json.dumps({"easier": self.easier or easier})
        if system == ANY_JOB_EXAM_COMPARE.text:
            return json.dumps({"differences": []})
        self.asked.append(json.loads(user))
        return "Here it is: " + json.dumps(self.exams.pop(0))


def _snapshot(minutes: int = 5) -> JobSnapshot:
    text = "Look after residents at night. Give medicines from the chart."
    choice = JobChoice(title="Night care assistant", description=text, minutes=minutes)
    return freeze(choice, basis="pasted", description=text)


def _map(snapshot: JobSnapshot) -> RoleMap:
    return RoleMap(
        snapshot_id=snapshot.id,
        skills=tuple(
            Skill(
                id=f"s{number}",
                name=f"Night skill {number}",
                quote="",
                is_inferred=True,
                situation="A quiet night with one difficult moment.",
                strong="Compares the printed chart, wristband and label before giving anything.",
                mistake="Trusts memory and carries on.",
            )
            for number in range(1, 5)
        ),
    )


def _exam(**changed: Any) -> dict[str, Any]:
    tasks = [
        {"skill": skill, "situation": text, "change": "The lights go out. And now?"}
        for skill, text in SITUATIONS.items()
    ]
    return {
        "welcome": "Hello.",
        "tasks": tasks,
        "closing": "That is all.",
        "must_pass": ["s2", "s9"],
        **changed,
    }


def _with_task(number: int, **changed: str) -> dict[str, Any]:
    exam = _exam()
    tasks = [
        {**task, **changed} if index == number else task for index, task in enumerate(exam["tasks"])
    ]
    return {**exam, "tasks": tasks}


@pytest.mark.parametrize(("minutes", "count"), [(5, 3), (10, 4), (15, 6), (120, 8)])
def test_the_time_decides_how_many_skills_are_tested(minutes: int, count: int) -> None:
    assert skill_count(minutes) == count


async def test_an_exam_is_fixed_with_its_must_pass_skills() -> None:
    snapshot = _snapshot()

    spec = await set_exam(Setter(_exam()), snapshot, _map(snapshot))

    assert [task.situation for task in spec.tasks] == list(SITUATIONS.values())
    assert spec.rubric.critical_skills == {"s2"}
    assert sum(criterion.weight for criterion in spec.rubric.criteria) == 100
    assert spec.repeat_of is None


async def test_every_question_also_gets_easier_words() -> None:
    snapshot = _snapshot()

    spec = await set_exam(Setter(_exam()), snapshot, _map(snapshot))

    assert [task.plain.count("Again: ") for task in spec.tasks] == [2, 2, 2]


async def test_easier_words_that_give_the_answer_away_are_not_used() -> None:
    snapshot = _snapshot()
    setter = Setter(_exam())
    setter.easier = ["Compare the printed chart, wristband and label before giving it.", "And now?"]

    spec = await set_exam(setter, snapshot, _map(snapshot))

    assert [task.plain for task in spec.tasks] == [task.situation for task in spec.tasks]


async def test_a_change_with_no_question_gets_the_one_it_belongs_to() -> None:
    snapshot = _snapshot()
    exam = _with_task(0, change="Your colleague is on a break.")

    spec = await set_exam(Setter(exam), snapshot, _map(snapshot))

    assert spec.tasks[0].change == "Your colleague is on a break. What do you do?"


@pytest.mark.parametrize(
    "bad",
    [
        _with_task(1, situation=SITUATIONS["s1"]),
        _with_task(1, change="Do you read the printed chart, wristband and label before giving?"),
        _with_task(1, situation="The tablet looks different."),
        _with_task(1, skill="s3"),
        {"tasks": []},
    ],
    ids=["same twice", "gives the answer away", "asks nothing", "wrong order", "empty"],
)
async def test_a_bad_exam_is_set_again_and_never_used(bad: dict[str, Any]) -> None:
    snapshot = _snapshot()
    setter = Setter(bad, _exam())

    spec = await set_exam(setter, snapshot, _map(snapshot))

    assert len(setter.asked) == 2
    assert [task.situation for task in spec.tasks] == list(SITUATIONS.values())


async def test_it_gives_up_and_says_so_after_the_last_try() -> None:
    snapshot = _snapshot()

    with pytest.raises(LLMError, match="could not set this exam"):
        await set_exam(Setter(*[{"tasks": []}] * TRIES), snapshot, _map(snapshot))


async def test_taking_it_again_keeps_the_marking_and_changes_every_situation() -> None:
    snapshot = _snapshot()
    role_map = _map(snapshot)
    first = await set_exam(Setter(_exam()), snapshot, role_map)
    fresh = {
        "s1": "A tap is running and the corridor floor is wet near the stairs. What do you do?",
        "s2": "The cupboard key is missing when the evening round begins. What do you do?",
        "s3": "A daughter telephones, crying, long after midnight. What do you say?",
    }
    new = _exam(
        must_pass=["s1"],
        tasks=[
            {"skill": skill, "situation": text, "change": "It rains. And now?"}
            for skill, text in fresh.items()
        ],
    )
    setter, earlier_id = Setter(_exam(), new), uuid.uuid4()

    again = await set_again(setter, first, earlier_id=earlier_id)

    assert len(setter.asked) == 2, "the first answer repeated the old situations"
    assert setter.asked[0]["already_used"] == list(SITUATIONS.values())
    assert again.rubric == first.rubric
    assert again.repeat_of == earlier_id
    assert again.id != first.id
