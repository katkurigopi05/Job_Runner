"""Sets an exam: which skills, and the exact words of every question, before it starts."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Protocol

from packages.interview.anyjob.contracts import JobSnapshot, RoleMap
from packages.interview.anyjob.exam_contracts import ExamSpec, ExamTask
from packages.interview.anyjob.exam_wording import QUESTION_MARKS, reword, sentences
from packages.interview.anyjob.judge import Rubric
from packages.interview.anyjob.role_map import MAX_SKILLS, MIN_SKILLS
from packages.llm.prompts import ANY_JOB_EXAM_SETTER
from packages.llm.provider import LLMError, LLMProvider

#: Two questions with their answers take about two and a half minutes.
SKILLS_PER_MINUTE = 0.4
TASK_TOKENS, OTHER_TOKENS = 200, 240
REWORDS_AT_ONCE = 2
TEMPERATURE = 0.6
TRIES = 3
#: From here on two situations are the same one told again.
SAME_SITUATION = 0.62
#: The share of a good answer's own words that a question may already hold.
GIVEN_AWAY = 0.5
MAX_SEEN = 24
_LONG_WORD = re.compile(r"[^\W\d_]{5,}")
_ERROR = "Qwen4 could not set this exam. Try again."


class _Skill(Protocol):
    @property
    def id(self) -> str: ...
    @property
    def name(self) -> str: ...
    @property
    def strong(self) -> str: ...
    @property
    def mistake(self) -> str: ...


@dataclass(frozen=True)
class _EarlierSkill:
    id: str
    name: str
    strong: str
    mistake: str


def skill_count(minutes: int) -> int:
    return min(max(round(minutes * SKILLS_PER_MINUTE), MIN_SKILLS), MAX_SKILLS)


def _one_line(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Expected text")
    return " ".join(value.split())


def _asking(text: str, situation: str) -> str:
    """`text` with a question at its end. Without one, nobody knows it is their turn."""
    if text.endswith(QUESTION_MARKS):
        return text
    return f"{text} {sentences(situation)[-1]}"


def _is_same(one: str, other: str) -> bool:
    a, b = (_LONG_WORD.findall(text.casefold()) for text in (one, other))
    return SequenceMatcher(None, a, b, autojunk=False).ratio() >= SAME_SITUATION


def _gives_away(task: ExamTask, skill: _Skill) -> bool:
    good = set(_LONG_WORD.findall(skill.strong.casefold()))
    said = " ".join((task.situation, task.plain, task.change)).casefold()
    return bool(good) and len(good & set(_LONG_WORD.findall(said))) / len(good) > GIVEN_AWAY


def _read(raw: str, skills: Sequence[_Skill], seen: Sequence[str]) -> dict[str, Any]:
    exam = json.loads(raw[raw.find("{") : raw.rfind("}") + 1])
    tasks: list[ExamTask] = []
    for skill, item in zip(skills, exam["tasks"], strict=True):
        if item["skill"] != skill.id:
            raise ValueError("The skills are in another order")
        situation, change = (_one_line(item[name]) for name in ("situation", "change"))
        if not situation.endswith(QUESTION_MARKS):
            raise ValueError("A situation asks nothing")
        task = ExamTask(
            skill_id=skill.id,
            situation=situation,
            plain=situation,
            change=_asking(change, situation),
        )
        if _gives_away(task, skill):
            raise ValueError("A question gives its answer away")
        if any(_is_same(task.situation, old) for old in (*seen, *(t.situation for t in tasks))):
            raise ValueError("A situation was used before")
        tasks.append(task)
    ids = {skill.id for skill in skills}
    must_pass = [name for name in exam.get("must_pass") or [] if name in ids][:2]
    return {
        "welcome": _one_line(exam["welcome"]),
        "closing": _one_line(exam["closing"]),
        "tasks": tuple(tasks),
        "must_pass": must_pass,
    }


async def _with_easier_words(
    provider: LLMProvider, tasks: Sequence[ExamTask], skills: Sequence[_Skill]
) -> tuple[ExamTask, ...]:
    gate = asyncio.Semaphore(REWORDS_AT_ONCE)

    async def one(task: ExamTask, skill: _Skill) -> ExamTask:
        async with gate:
            easier = task.model_copy(update={"plain": await reword(provider, task.situation)})
        return task if _gives_away(easier, skill) else easier

    return tuple(await asyncio.gather(*map(one, tasks, skills)))


async def set_exam(
    provider: LLMProvider, snapshot: JobSnapshot, role_map: RoleMap, *, seen: Sequence[str] = ()
) -> ExamSpec:
    """A new exam for this job. `seen` are the situations of earlier ones."""
    skills = role_map.skills[: skill_count(snapshot.minutes)]
    marking = RoleMap(snapshot_id=snapshot.id, skills=skills)
    return await _set(provider, snapshot, skills, seen, marking=marking, repeat_of=None)


async def set_again(
    provider: LLMProvider,
    earlier: ExamSpec,
    *,
    earlier_id: uuid.UUID,
    seen: Sequence[str] = (),
) -> ExamSpec:
    """The same skills, weights and pass mark as `earlier`, asked in new situations."""
    criteria = {criterion.skill_id: criterion for criterion in earlier.rubric.criteria}
    skills = []
    for task in earlier.tasks:
        criterion = criteria[task.skill_id]
        skills.append(
            _EarlierSkill(
                id=criterion.skill_id,
                name=criterion.name,
                strong=criterion.levels[3].removeprefix(
                    "Shows the strong behavior with concrete details: "
                ),
                mistake=criterion.levels[0].removeprefix("Demonstrates the mistake: "),
            )
        )
    used = tuple(dict.fromkeys((*seen, *(task.situation for task in earlier.tasks))))
    return await _set(
        provider, earlier.job, skills, used, marking=earlier.rubric, repeat_of=earlier_id
    )


async def _set(
    provider: LLMProvider,
    snapshot: JobSnapshot,
    skills: Sequence[_Skill],
    seen: Sequence[str],
    *,
    marking: Rubric | RoleMap,
    repeat_of: uuid.UUID | None,
) -> ExamSpec:
    asked = {
        "job": {
            "title": snapshot.title,
            "level": snapshot.level,
            "round": snapshot.round,
            "language": snapshot.language,
            "text": [passage.text for passage in snapshot.passages],
        },
        "skills": [
            {"id": skill.id, "name": skill.name, "strong": skill.strong, "mistake": skill.mistake}
            for skill in skills
        ],
        "already_used": list(seen)[-MAX_SEEN:],
    }
    for attempt in range(TRIES):
        try:
            raw = await provider.complete(
                ANY_JOB_EXAM_SETTER.text,
                json.dumps(asked, ensure_ascii=False),
                max_tokens=TASK_TOKENS * len(skills) + OTHER_TOKENS,
                temperature=TEMPERATURE,
            )
            exam = _read(raw, skills, seen)
            exam["tasks"] = await _with_easier_words(provider, exam["tasks"], skills)
            must_pass = exam.pop("must_pass")
            rubric = (
                marking
                if isinstance(marking, Rubric)
                else Rubric.from_role_map(marking, critical_skills=must_pass)
            )
            return ExamSpec(job=snapshot, rubric=rubric, repeat_of=repeat_of, **exam)
        except (LLMError, ValueError, KeyError, TypeError) as exc:
            if attempt == TRIES - 1:
                raise LLMError(_ERROR) from exc
    raise AssertionError("unreachable")
