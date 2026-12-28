"""What the selected job needs, read from its own text by Qwen4 and checked by code."""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import re
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import aclosing
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any
from weakref import WeakValueDictionary

from packages.interview.anyjob.contracts import JobSnapshot, RoleMap, Skill
from packages.interview.anyjob.interviewer import quoted
from packages.llm.prompts import (
    ANY_JOB_LESSON_START,
    ANY_JOB_ROLE_SKILLS,
    ANY_JOB_SKILL_DETAILS,
    Prompt,
)
from packages.llm.provider import LLMError, LLMProvider, stream_text

logger = logging.getLogger(__name__)

MIN_SKILLS, MAX_SKILLS = 3, 8
SKILL_LIST_TOKENS, SKILL_DETAILS_TOKENS = 300, 400
READ_TEMPERATURE = 0.2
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


def _compact(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


async def _read[T](
    provider: LLMProvider,
    slots: asyncio.Semaphore,
    prompt: Prompt,
    data: dict[str, Any],
    max_tokens: int,
    parse: Callable[[dict[str, Any]], T],
) -> T:
    asked = _compact(data)
    for attempt in range(2):
        try:
            async with slots:
                raw = await provider.complete(
                    prompt.text, asked, max_tokens=max_tokens, temperature=READ_TEMPERATURE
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


def _names(items: list[dict[str, Any]]) -> dict[str, str]:
    return {f"s{index}": _text(item, "name", 120) for index, item in enumerate(items, 1)}


async def _objects(pieces: AsyncGenerator[str, None]) -> AsyncGenerator[dict[str, Any], None]:
    """Each JSON object of an answer as soon as its last bracket is written."""
    held = ""
    async with aclosing(pieces):
        async for piece in pieces:
            held += piece
            while (start := held.find("{")) >= 0:
                try:
                    value, end = json.JSONDecoder().raw_decode(held, start)
                except ValueError:
                    break
                held = held[end:]
                yield value


async def _begun(
    provider: LLMProvider,
    slots: asyncio.Semaphore,
    job: dict[str, Any],
    passages: dict[str, str],
    tell: Callable[[SkillsRead], None],
) -> tuple[list[dict[str, Any]], Skill | None]:
    """Every skill's name and the first skill in one call, told before that call ends.

    Listing the skills with their quotes and then describing the first took two calls,
    and the lesson waited for both. What this call leaves out is asked for on its own.
    """
    items: list[dict[str, Any]] = []
    first: Skill | None = None
    missing: dict[str, Any] = {}
    pieces = stream_text(
        provider,
        ANY_JOB_LESSON_START.text,
        _compact({**job, "passages": passages}),
        max_tokens=SKILL_LIST_TOKENS + SKILL_DETAILS_TOKENS,
        temperature=READ_TEMPERATURE,
    )
    try:
        async with slots, aclosing(_objects(pieces)) as found:
            named = [{"name": name} for name in (await anext(found, missing))["names"]]
            items = _distinct(named, 5)
            first = _skill(1, {**await anext(found, missing), **items[0]}, passages)
            tell(SkillsRead(_names(items), (first,), is_whole=False))
            sources: list[Any] = [{}, *(await anext(found, missing))["quotes"]]
            quoted_by_name = {
                item["name"]: source
                for item, source in zip(named, sources, strict=False)
                if isinstance(source, dict)
            }
            items = [{**quoted_by_name.get(item["name"], {}), **item} for item in items]
    except (LLMError, ValueError, KeyError, TypeError) as exc:
        logger.warning("A lesson's start was not whole (%s)", type(exc).__name__)
    return items or await _listed(provider, slots, job, passages), first


async def read_in_order(
    provider: LLMProvider,
    snapshot: JobSnapshot,
    tell: Callable[[SkillsRead], None],
    first_question: Callable[[], Awaitable[None]],
) -> None:
    """The first skill, then the others, telling each time one more can be taught.

    The others wait for `first_question`. Described beside it, three at once, they
    held its first word back by up to 15 s on 2026-12-28.
    """
    slots = _slots()
    job, passages = _job(snapshot)
    listed, begun = await _begun(provider, slots, job, passages, tell)
    items, names = dict(enumerate(listed, 1)), _names(listed)
    read: dict[int, Skill | None] = {} if begun is None else {1: begun}

    async def describe(index: int) -> None:
        nonlocal read
        skill = await _details(provider, slots, job, passages, index, items[index])
        read = {**read, index: skill}
        settled = list(itertools.takewhile(read.__contains__, items))
        ready = tuple(skill for one in settled if (skill := read[one]) is not None)
        tell(SkillsRead(names, ready, is_whole=len(settled) == len(items)))

    if begun is None:
        await describe(1)
    await first_question()
    await asyncio.gather(*(describe(index) for index in items if index != 1))


async def make_map(
    provider: LLMProvider, snapshot: JobSnapshot, *, most: int = MAX_SKILLS
) -> RoleMap:
    """Read the job, then describe each skill while leaving a slot for the interviewer."""
    slots = _slots()
    job, passages = _job(snapshot)
    items = await _listed(provider, slots, job, passages)
    results = await asyncio.gather(
        *(
            _details(provider, slots, job, passages, index, item)
            for index, item in enumerate(items[:most], 1)
        )
    )
    skills = tuple(skill for skill in results if skill is not None)
    if len(skills) < MIN_SKILLS:
        raise LLMError(_MAP_ERROR)
    return RoleMap(snapshot_id=snapshot.id, skills=skills)
