"""What the selected job needs, read from its own text by Qwen4 and checked by code."""

from __future__ import annotations

import json
from typing import Any

from packages.interview.anyjob.contracts import JobSnapshot, RoleMap, Skill
from packages.interview.anyjob.interviewer import quoted
from packages.llm.prompts import ANY_JOB_ROLE_MAP
from packages.llm.provider import LLMError, LLMProvider

MAP_TOKENS = 1_600
MIN_SKILLS, MAX_SKILLS = 3, 8


def _skill(index: int, item: dict[str, Any], passages: dict[str, str]) -> Skill:
    """A quote that is not in its passage does not count: the skill becomes inferred."""
    quote, passage_id = str(item.get("quote") or ""), item.get("passage_id")
    is_quoted = isinstance(passage_id, str) and quoted(quote, passages.get(passage_id, ""))
    return Skill(
        id=f"s{index}",
        name=str(item["name"]).strip()[:120],
        quote=quote if is_quoted else "",
        passage_id=passage_id if is_quoted else None,
        is_inferred=not is_quoted,
        situation=str(item["situation"]).strip()[:400],
        strong=str(item["strong"]).strip()[:400],
        mistake=str(item["mistake"]).strip()[:400],
    )


def read_map(raw: str, snapshot: JobSnapshot) -> RoleMap:
    start, end = raw.find("{"), raw.rfind("}")
    passages = {passage.id: passage.text for passage in snapshot.passages}
    try:
        items = json.loads(raw[start : end + 1])["skills"][:MAX_SKILLS]
        skills = tuple(_skill(index, item, passages) for index, item in enumerate(items, 1))
        return RoleMap(snapshot_id=snapshot.id, skills=skills)
    except (ValueError, KeyError, TypeError) as exc:
        raise LLMError("Qwen4's reading of this job could not be used.") from exc


async def make_map(provider: LLMProvider, snapshot: JobSnapshot) -> RoleMap:
    """One try and one retry. A second bad answer is an error, never a made-up map."""
    job = snapshot.model_dump(
        mode="json", include={"title", "level", "employer", "location", "round", "language"}
    )
    job["passages"] = {passage.id: passage.text for passage in snapshot.passages}
    asked = json.dumps(job, ensure_ascii=False, indent=1)
    for attempt in range(2):
        raw = await provider.complete(
            ANY_JOB_ROLE_MAP.text, asked, max_tokens=MAP_TOKENS, temperature=0.2
        )
        try:
            return read_map(raw, snapshot)
        except LLMError:
            if attempt:
                raise
    raise AssertionError("unreachable")
