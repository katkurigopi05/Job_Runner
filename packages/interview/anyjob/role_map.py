"""What the selected job needs, read from its own text by Qwen4 and checked by code."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from difflib import SequenceMatcher
from typing import Any
from weakref import WeakValueDictionary

from packages.interview.anyjob.contracts import JobSnapshot, RoleMap, Skill
from packages.interview.anyjob.interviewer import quoted
from packages.llm.prompts import ANY_JOB_ROLE_SKILLS, ANY_JOB_SKILL_DETAILS, Prompt
from packages.llm.provider import LLMError, LLMProvider

MIN_SKILLS, MAX_SKILLS = 3, 8
SKILL_LIST_TOKENS, SKILL_DETAILS_TOKENS = 300, 160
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


async def make_map(provider: LLMProvider, snapshot: JobSnapshot) -> RoleMap:
    """Read the job, then describe each skill while leaving a slot for the interviewer."""
    loop = asyncio.get_running_loop()
    slots = _MAP_SLOTS.setdefault(loop, asyncio.Semaphore(3))
    job = snapshot.model_dump(
        mode="json", include={"title", "level", "employer", "location", "round", "language"}
    )
    passages = {passage.id: passage.text for passage in snapshot.passages}
    items = await _read(
        provider,
        slots,
        ANY_JOB_ROLE_SKILLS,
        {**job, "passages": passages},
        SKILL_LIST_TOKENS,
        lambda answer: _distinct(answer["skills"], 5),
    )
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
