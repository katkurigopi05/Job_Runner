"""What the selected job needs, read from its own text by Qwen4 and checked by code."""

from __future__ import annotations

import asyncio
import itertools
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any
from weakref import WeakValueDictionary

from packages.interview.anyjob.contracts import JobSnapshot, RoleMap, Skill
from packages.interview.anyjob.interviewer import quoted
from packages.llm.prompts import ANY_JOB_ROLE_SKILLS, ANY_JOB_SKILL_DETAILS, Prompt
from packages.llm.provider import LLMError, LLMProvider

MIN_SKILLS, MAX_SKILLS = 3, 8
SKILL_LIST_TOKENS, SKILL_DETAILS_TOKENS = 300, 400
_MAP_ERROR = "Qwen4's reading of this job could not be used."
_WORD = re.compile(r"[^\W_]+")
_MAP_SLOTS: WeakValueDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
    WeakValueDictionary()
)


def _text(item: dict[str, Any], field: str, limit: int) -> str:
    value = item[field]
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text")
    return value.strip()[:limit]


def _source(item: dict[str, Any], passages: dict[str, str]) -> tuple[str, str | None]:
    """A quote that is not in its passage does not count: the skill becomes inferred."""
    quote, passage_id = item.get("quote"), item.get("passage_id")
    if (
        isinstance(quote, str)
        and len(quote) <= 300
        and isinstance(passage_id, str)
        and quoted(quote, passages.get(passage_id, ""))
    ):
        return quote, passage_id
    return "", None


def _skill(index: int, item: dict[str, Any], passages: dict[str, str]) -> Skill:
    quote, passage_id = _source(item, passages)
    return Skill(
        id=f"s{index}",
        name=_text(item, "name", 120),
        quote=quote,
        passage_id=passage_id,
        is_inferred=passage_id is None,
        situation=_text(item, "situation", 400),
        strong=_text(item, "strong", 400),
        mistake=_text(item, "mistake", 400),
    )


def _object(raw: str) -> dict[str, Any]:
    start, end = raw.find("{"), raw.rfind("}")
    value = json.loads(raw[start : end + 1])
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return value


def _distinct(items: list[Any], limit: int) -> list[dict[str, Any]]:
    seen: list[str] = []
    distinct: list[dict[str, Any]] = []
    for item in items[:limit]:
        if not isinstance(item, dict):
            raise ValueError("Expected a skill object")
        name = _text(item, "name", 120)
        normalized = " ".join(sorted(_WORD.findall(name.casefold())))
        if len(name) < 2 or not normalized:
            raise ValueError("Expected a skill name")
        if any(SequenceMatcher(None, normalized, prior).ratio() >= 0.9 for prior in seen):
            continue
        seen.append(normalized)
        distinct.append(item)
    if len(distinct) < MIN_SKILLS:
        raise ValueError("Too few distinct skills")
    return distinct


def read_map(raw: str, snapshot: JobSnapshot) -> RoleMap:
    passages = {passage.id: passage.text for passage in snapshot.passages}
    try:
        items = _distinct(_object(raw)["skills"], MAX_SKILLS)
        skills = tuple(_skill(index, item, passages) for index, item in enumerate(items, 1))
        return RoleMap(snapshot_id=snapshot.id, skills=skills)
    except (ValueError, KeyError, TypeError) as exc:
        raise LLMError(_MAP_ERROR) from exc


async def _read[T](
    provider: LLMProvider,
    slots: asyncio.Semaphore,
    prompt: Prompt,
    data: dict[str, Any],
    max_tokens: int,
    parse: Callable[[dict[str, Any]], T],
) -> T:
    asked = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    for attempt in range(2):
        try:
            async with slots:
                raw = await provider.complete(
                    prompt.text, asked, max_tokens=max_tokens, temperature=0.2
                )
            return parse(_object(raw))
        except (LLMError, ValueError, KeyError, TypeError) as exc:
            if attempt:
                raise LLMError(_MAP_ERROR) from exc
    raise AssertionError("unreachable")


async def _details(
    provider: LLMProvider,
    slots: asyncio.Semaphore,
    job: dict[str, Any],
    passages: dict[str, str],
    index: int,
    item: dict[str, Any],
) -> Skill | None:
    quote, passage_id = _source(item, passages)
    evidence = {"name": _text(item, "name", 120), "quote": quote, "passage_id": passage_id}
    try:
        return await _read(
            provider,
            slots,
            ANY_JOB_SKILL_DETAILS,
            {**job, "skill": evidence},
            SKILL_DETAILS_TOKENS,
            lambda answer: _skill(index, {**answer, **evidence}, passages),
        )
    except LLMError:
        return None


def _slots() -> asyncio.Semaphore:
    return _MAP_SLOTS.setdefault(asyncio.get_running_loop(), asyncio.Semaphore(3))


def _job(snapshot: JobSnapshot) -> tuple[dict[str, Any], dict[str, str]]:
    job = snapshot.model_dump(
        mode="json", include={"title", "level", "employer", "location", "round", "language"}
    )
    return job, {passage.id: passage.text for passage in snapshot.passages}


async def _listed(
    provider: LLMProvider,
    slots: asyncio.Semaphore,
    job: dict[str, Any],
    passages: dict[str, str],
) -> list[dict[str, Any]]:
    return await _read(
        provider,
        slots,
        ANY_JOB_ROLE_SKILLS,
        {**job, "passages": passages},
        SKILL_LIST_TOKENS,
        lambda answer: _distinct(answer["skills"], 5),
    )


@dataclass(frozen=True)
class SkillsRead:
    """How far a lesson's reading of the job has got."""

    #: Every listed skill by its ID, in order, ready or not.
    names: Mapping[str, str]
    #: The ready ones in the same order, up to the first that is still being read.
    skills: tuple[Skill, ...]
    is_whole: bool


async def read_in_order(
    provider: LLMProvider, snapshot: JobSnapshot, tell: Callable[[SkillsRead], None]
) -> None:
    """The first skill, then the others, telling each time one more can be taught."""
    slots = _slots()
    job, passages = _job(snapshot)
    items = dict(enumerate(await _listed(provider, slots, job, passages), 1))
    names = {f"s{index}": _text(item, "name", 120) for index, item in items.items()}
    read: dict[int, Skill | None] = {}

    async def describe(index: int) -> None:
        nonlocal read
        skill = await _details(provider, slots, job, passages, index, items[index])
        read = {**read, index: skill}
        settled = list(itertools.takewhile(read.__contains__, items))
        ready = tuple(skill for one in settled if (skill := read[one]) is not None)
        tell(SkillsRead(names, ready, is_whole=len(settled) == len(items)))

    first, *others = items
    await describe(first)
    await asyncio.gather(*(describe(index) for index in others))


async def make_map(provider: LLMProvider, snapshot: JobSnapshot) -> RoleMap:
    """Read the job, then describe each skill while leaving a slot for the interviewer."""
    slots = _slots()
    job, passages = _job(snapshot)
    items = await _listed(provider, slots, job, passages)
    results = await asyncio.gather(
        *(
            _details(provider, slots, job, passages, index, item)
            for index, item in enumerate(items, 1)
        )
    )
    skills = tuple(skill for skill in results if skill is not None)
    if len(skills) < MIN_SKILLS:
        raise LLMError(_MAP_ERROR)
    return RoleMap(snapshot_id=snapshot.id, skills=skills)
