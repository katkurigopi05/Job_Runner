"""Score interview answers against a rubric fixed before the interview."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections.abc import Collection, Mapping, Sequence
from typing import Literal, Self, cast

from pydantic import Field, model_validator

from packages.interview.anyjob.contracts import Frozen, JobSnapshot, RoleMap, Skill
from packages.llm.prompts import ANY_JOB_JUDGE
from packages.llm.provider import LLMProvider
from packages.llm.structured import extract_json

Level = Literal[0, 1, 2, 3, 4, "unobserved"]
Outcome = Literal["pass", "fail", "insufficient_evidence"]

_MIN_COVERAGE = 60
_CRITICAL_LEVEL = 3
_MAX_QUOTE = 200
#: Skills of one exam marked at a time. Leaves one of the notebook's four slots free.
_MARKED_AT_ONCE = 3
_NOT_SHOWN = "You were asked about this, and nothing in your answers showed it."
_SHOW_IT = "Describe one time you did this: what you did, why, and what happened."
#: A word, or one character of a script written without spaces between words.
_WORD = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\u0e00-\u0eff]|[^\W_]+(?:['’-][^\W_]+)*")
_DELIVERY = re.compile(
    r"\b(?:accent\w*|pac(?:e[ds]?|ing)|fillers?|nerv(?:es?|ous\w*)|"
    r"confiden(?:t|tly|ce)|hesitat\w*|stutter\w*|fluenc\w*|fluent\w*|"
    r"pronunciat\w*|eloquen\w*|delivery)\b",
    re.IGNORECASE,
)


class Criterion(Frozen):
    skill_id: str
    name: str
    weight: int = Field(gt=0, le=100)
    levels: tuple[str, str, str, str, str]


class Rubric(Frozen):
    snapshot_id: str
    version: int = Field(default=1, ge=1)
    criteria: tuple[Criterion, ...] = Field(min_length=1)
    pass_mark: int = Field(default=70, ge=0, le=100)
    critical_skills: frozenset[str] = frozenset()

    @model_validator(mode="after")
    def _validate_criteria(self) -> Self:
        ids = {criterion.skill_id for criterion in self.criteria}
        if len(ids) != len(self.criteria):
            raise ValueError("Criterion skill IDs must be unique.")
        if sum(criterion.weight for criterion in self.criteria) != 100:
            raise ValueError("Criterion weights must sum to 100.")
        if self.critical_skills - ids:
            raise ValueError("Critical skills must be in the rubric.")
        return self

    @classmethod
    def from_role_map(
        cls,
        role_map: RoleMap,
        *,
        pass_mark: int = 70,
        critical_skills: Sequence[str] = (),
    ) -> Self:
        weight, remainder = divmod(100, len(role_map.skills))
        return cls(
            snapshot_id=role_map.snapshot_id,
            criteria=tuple(
                _criterion(skill, weight + (index < remainder))
                for index, skill in enumerate(role_map.skills)
            ),
            pass_mark=pass_mark,
            critical_skills=frozenset(critical_skills),
        )

    @property
    def id(self) -> str:
        body = self.model_dump(mode="json")
        body["critical_skills"] = sorted(self.critical_skills)
        canonical = json.dumps(body, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(canonical.encode()).hexdigest()


def _criterion(skill: Skill, weight: int) -> Criterion:
    return Criterion(
        skill_id=skill.id,
        name=skill.name,
        weight=weight,
        levels=(
            f"Demonstrates the mistake: {skill.mistake}",
            f"Shows a relevant fragment without addressing the mistake: {skill.mistake}",
            f"Shows part of the strong behavior: {skill.strong}",
            f"Shows the strong behavior with concrete details: {skill.strong}",
            f"Shows the strong behavior and explains why it avoids the mistake. "
            f"Strong behavior: {skill.strong} Mistake: {skill.mistake}",
        ),
    )


class ReportCriterion(Frozen):
    skill: str
    level: Literal[0, 1, 2, 3, 4]
    quote: str
    why: str
    next_step: str
    answer_id: str | None = None


class Report(Frozen):
    state: Literal["judging", "ready", "not_enough", "failed"]
    detail: str = ""
    score: float | None = None
    passed: bool | None = None
    critical_missed: tuple[str, ...] = ()
    criteria: tuple[ReportCriterion, ...] = ()
    not_covered: tuple[str, ...] = ()


class Exchange(Frozen):
    question: str
    answer: str
    answer_id: str = Field(min_length=1)
    #: The interviewer's label, sometimes wrong. The judge model never sees it.
    skill_id: str | None = Field(default=None, exclude=True)


class SkillVerdict(Frozen):
    skill_id: str
    level: Level = "unobserved"
    answer_id: str = ""
    quote: str = ""
    reason: str = ""
    next_step: str = ""


class Verdict(Frozen):
    rubric_id: str
    skills: tuple[SkillVerdict, ...]
    score: float | None
    coverage: int
    outcome: Outcome


class Spread(Frozen):
    score_spread: float | None
    pass_fail_flip: bool


def is_answer_quote(quote: str, answer: str) -> bool:
    """Check that evidence is a nonblank, verbatim excerpt from an answer."""
    return bool(quote.strip()) and quote in answer


def _wrong_wording(field: str, text: object, job_words: Collection[str]) -> str:
    """A word on how someone spoke is refused, unless it is about the job: a driver's delivery."""
    if not isinstance(text, str) or not text.strip():
        return f"Missing {field}."
    word = next((w for w in _DELIVERY.findall(text.lower()) if w not in job_words), None)
    return f'Disallowed {field}: leave out "{word}" and write about the substance.' if word else ""


def _read_grade(
    skill_id: str,
    grade: object,
    answers: Mapping[str, str],
    job_words: Collection[str],
) -> tuple[SkillVerdict | None, str]:
    if not isinstance(grade, dict):
        return None, "Missing or invalid grade."
    level, quote = grade.get("level"), grade.get("quote")
    reason, answer_id = grade.get("reason"), grade.get("answer_id")
    next_step = grade.get("next_step")
    if error := (
        _wrong_wording("reason", reason, job_words)
        or _wrong_wording("next step", next_step, job_words)
    ):
        return None, error
    assert isinstance(reason, str) and isinstance(next_step, str)
    if level == "unobserved" and quote == "" and answer_id == "":
        return SkillVerdict(skill_id=skill_id, reason=reason, next_step=next_step), ""
    if type(level) is not int or not 0 <= level <= 4:
        return None, "Invalid level."
    if not isinstance(answer_id, str) or answer_id not in answers:
        return None, "Unknown answer ID."
    if not isinstance(quote, str) or not quote.strip():
        return None, "Missing quote."
    if not is_answer_quote(quote, answers[answer_id]):
        return None, "Quote does not occur in the named answer."
    if level > 0 and len(_WORD.findall(answers[answer_id])) < 2:
        return None, "A one-word answer is not evidence."
    return SkillVerdict(
        skill_id=skill_id,
        level=cast(Level, level),
        answer_id=answer_id,
        quote=quote,
        reason=reason,
        next_step=next_step,
    ), ""


def _found_nothing(grade: object, answers: Mapping[str, str]) -> bool:
    """Whether the judge found no evidence, even if its wording was refused.

    A misquoted or missing grade is the judge's fault, so it is not nothing.
    """
    if not isinstance(grade, dict):
        return False
    level, quote, answer_id = grade.get("level"), grade.get("quote"), grade.get("answer_id")
    if level == "unobserved":
        return True
    return (
        type(level) is int
        and level == 0
        and isinstance(quote, str)
        and isinstance(answer_id, str)
        and is_answer_quote(quote, answers.get(answer_id, ""))
    )


def _validate_response(
    response: str,
    criteria: Sequence[Criterion],
    exchanges: Sequence[Exchange],
) -> tuple[dict[str, SkillVerdict], dict[str, dict[str, object]], frozenset[str]]:
    try:
        parsed = extract_json(response)
    except ValueError:
        parsed = None
    grades = parsed if isinstance(parsed, dict) else {}
    answers = {exchange.answer_id: exchange.answer for exchange in exchanges}
    # The judge only reads. A word already in what it read is not about how someone spoke.
    said = " ".join(text for exchange in exchanges for text in (exchange.question, exchange.answer))
    verified = {}
    rejected = {}
    for criterion in criteria:
        skill_id = criterion.skill_id
        grade = grades.get(skill_id)
        job_words = _DELIVERY.findall(" ".join((criterion.name, *criterion.levels, said)).lower())
        verdict, error = _read_grade(skill_id, grade, answers, job_words)
        if verdict is not None:
            verified[skill_id] = verdict
        else:
            rejected[skill_id] = {
                "error": error,
                "answer_id": grade.get("answer_id") if isinstance(grade, dict) else None,
                "quote": grade.get("quote") if isinstance(grade, dict) else None,
            }
    nothing = frozenset(
        criterion.skill_id
        for criterion in criteria
        if _found_nothing(grades.get(criterion.skill_id), answers)
    )
    return verified, rejected, nothing


def _opening_words(answer: str) -> str:
    text = answer.strip()
    if len(text) <= _MAX_QUOTE:
        return text
    return text[:_MAX_QUOTE].rsplit(maxsplit=1)[0]


def _count_asked(
    grades: Mapping[str, SkillVerdict],
    nothing: frozenset[str],
    exchanges: Sequence[Exchange],
) -> dict[str, SkillVerdict]:
    """Give level 0 to a skill that was asked about when nothing was shown.

    A label only adds a skill here, never removes evidence. If its answer earned
    a level for another skill, the label may be wrong, so it costs nothing.
    """
    credited = {
        grade.answer_id
        for grade in grades.values()
        if grade.level != "unobserved" and grade.level > 0
    }
    counted = dict(grades)
    for skill_id in nothing:
        grade = grades.get(skill_id, SkillVerdict(skill_id=skill_id))
        asked = [x for x in exchanges if x.skill_id == skill_id and x.answer.strip()]
        if (
            grade.level != "unobserved"
            or not asked
            or any(exchange.answer_id in credited for exchange in asked)
        ):
            continue
        counted[skill_id] = SkillVerdict(
            skill_id=skill_id,
            level=0,
            answer_id=asked[0].answer_id,
            quote=_opening_words(asked[0].answer),
            reason=_NOT_SHOWN,
            next_step=grade.next_step or _SHOW_IT,
        )
    return counted


def _score(rubric: Rubric, grades: dict[str, SkillVerdict]) -> Verdict:
    results = []
    coverage = points = 0
    missing_critical = failed_critical = False
    for criterion in rubric.criteria:
        skill_id = criterion.skill_id
        result = grades.get(skill_id, SkillVerdict(skill_id=skill_id))
        results.append(result)
        critical = skill_id in rubric.critical_skills
        if result.level == "unobserved":
            missing_critical |= critical
        else:
            coverage += criterion.weight
            points += criterion.weight * result.level
            failed_critical |= critical and result.level < _CRITICAL_LEVEL

    score = 25 * points / coverage if coverage else None
    outcome: Outcome
    if coverage < _MIN_COVERAGE or missing_critical:
        outcome = "insufficient_evidence"
    elif failed_critical or 25 * points < rubric.pass_mark * coverage:
        outcome = "fail"
    else:
        outcome = "pass"
    return Verdict(
        rubric_id=rubric.id,
        skills=tuple(results),
        score=score,
        coverage=coverage,
        outcome=outcome,
    )


async def judge(
    provider: LLMProvider,
    rubric: Rubric,
    exchanges: Sequence[Exchange],
    *,
    job: JobSnapshot | None = None,
) -> Verdict:
    answers = {exchange.answer_id: exchange.answer for exchange in exchanges}
    if len(answers) != len(exchanges):
        raise ValueError("Answer IDs must be unique.")
    if not answers:
        return _score(rubric, {})

    payload: dict[str, object] = {
        "rubric": [criterion.model_dump(mode="json") for criterion in rubric.criteria],
        "exchanges": [exchange.model_dump(mode="json") for exchange in exchanges],
    }
    if job is not None:
        payload["job"] = job.model_dump(mode="json", exclude={"mode"})
    response = await provider.complete(
        ANY_JOB_JUDGE.text,
        json.dumps(payload, ensure_ascii=False),
        temperature=0,
        max_tokens=4096,
    )
    verified, rejected, nothing = _validate_response(response, rubric.criteria, exchanges)
    if rejected:
        retry = {**payload, "rejected_grades": rejected}
        response = await provider.complete(
            ANY_JOB_JUDGE.text,
            json.dumps(retry, ensure_ascii=False),
            temperature=0,
            max_tokens=4096,
        )
        again = [criterion for criterion in rubric.criteria if criterion.skill_id in rejected]
        corrections, _, still_nothing = _validate_response(response, again, exchanges)
        verified.update(corrections)
        nothing = (nothing - rejected.keys()) | still_nothing
    return _score(rubric, _count_asked(verified, nothing, exchanges))


async def judge_exam(
    provider: LLMProvider,
    rubric: Rubric,
    exchanges: Sequence[Exchange],
    *,
    job: JobSnapshot | None = None,
) -> Verdict:
    """Mark each skill by itself, on the answers to its own questions.

    An exam fixes which skill every question is for, so its labels are certain, unlike
    an interviewer's. Shown all the answers at once, the examiner marked 6 skills in 5 of
    12 exams on the answer to another skill's question.
    """
    slots = asyncio.Semaphore(_MARKED_AT_ONCE)

    async def mark(criterion: Criterion) -> SkillVerdict:
        alone = Rubric(
            snapshot_id=rubric.snapshot_id,
            criteria=(criterion.model_copy(update={"weight": 100}),),
        )
        own = [exchange for exchange in exchanges if exchange.skill_id == criterion.skill_id]
        async with slots:
            return (await judge(provider, alone, own, job=job)).skills[0]

    marks = await asyncio.gather(*(mark(criterion) for criterion in rubric.criteria))
    return _score(rubric, {grade.skill_id: grade for grade in marks})


def practice_report(rubric: Rubric, verdict: Verdict) -> Report:
    assessed = []
    missed = []
    not_covered = []
    is_must_pass_unseen = False
    for criterion, grade in zip(rubric.criteria, verdict.skills, strict=True):
        if grade.level == "unobserved":
            not_covered.append(criterion.name)
            is_must_pass_unseen |= criterion.skill_id in rubric.critical_skills
            continue
        assessed.append(
            ReportCriterion(
                skill=criterion.name,
                level=grade.level,
                quote=grade.quote,
                answer_id=grade.answer_id,
                why=grade.reason,
                next_step=grade.next_step,
            )
        )
        if criterion.skill_id in rubric.critical_skills and grade.level < _CRITICAL_LEVEL:
            missed.append(criterion.name)
    if len(assessed) * 2 < len(rubric.criteria):
        return Report(
            state="not_enough",
            detail="Fewer than half of the skills had evidence in the answers.",
            criteria=tuple(assessed),
            not_covered=tuple(not_covered),
        )
    assert verdict.score is not None
    passed: bool | None = verdict.score >= rubric.pass_mark and not missed
    if passed and is_must_pass_unseen:
        passed = None
    return Report(
        state="ready",
        score=verdict.score,
        passed=passed,
        critical_missed=tuple(missed),
        criteria=tuple(assessed),
        not_covered=tuple(not_covered),
    )


async def report_on(
    provider: LLMProvider, job: JobSnapshot, rubric: Rubric, exchanges: Sequence[Exchange]
) -> Report:
    mark = judge_exam if job.mode == "exam" else judge
    return practice_report(rubric, await mark(provider, rubric, exchanges, job=job))


def spread(verdicts: Sequence[Verdict]) -> Spread:
    scores = [verdict.score for verdict in verdicts if verdict.score is not None]
    outcomes = {verdict.outcome for verdict in verdicts}
    return Spread(
        score_spread=max(scores) - min(scores) if scores else None,
        pass_fail_flip={"pass", "fail"} <= outcomes,
    )
