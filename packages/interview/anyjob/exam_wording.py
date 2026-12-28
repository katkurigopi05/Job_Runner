"""Says an exam's question again in easier words, with every fact still in it.

Asked for "simpler words" along with the rest of an exam, Qwen4 wrote summaries: "her
stepdad got angry" became "someone at home hurt her". So each sentence is said again on
its own, and a second reading compares the facts. Where they differ, the question is
repeated as it was: that helps less, and is never unfair.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from packages.llm.prompts import ANY_JOB_EXAM_COMPARE, ANY_JOB_EXAM_REWORD
from packages.llm.provider import LLMError, LLMProvider

logger = logging.getLogger(__name__)

TRIES = 2
REWORD_TOKENS, COMPARE_TOKENS = 600, 500
REWORD_TEMPERATURE = 0.3
#: `ExamTask.plain` holds no more.
MAX_PLAIN_CHARS = 700
QUESTION_MARKS = ("?", "？", "؟")
SENTENCE = re.compile(r"(?<=[.!?…])\s+|(?<=[。！？])")
_NUMBER = re.compile(r"\d+")


def sentences(text: str) -> list[str]:
    return [part for part in SENTENCE.split(text) if part.strip()]


def _object(raw: str) -> dict[str, Any]:
    found = json.loads(raw[raw.find("{") : raw.rfind("}") + 1])
    if not isinstance(found, dict):
        raise ValueError("Expected an object")
    return found


def _joined(raw: str, asked: list[str]) -> str:
    """The easier sentences as one text, when none is missing and no number is."""
    said = _object(raw)["easier"]
    if len(said) != len(asked) or not all(isinstance(item, str) and item.strip() for item in said):
        raise ValueError("Each sentence has to be said again")
    text = " ".join(" ".join(said).split())
    if not text.endswith(QUESTION_MARKS) or len(text) > MAX_PLAIN_CHARS:
        raise ValueError("The easier question asks nothing, or is too long")
    if not set(_NUMBER.findall(" ".join(asked))) <= set(_NUMBER.findall(text)):
        raise ValueError("A number is missing")
    return text


async def _changed_facts(provider: LLMProvider, first: str, second: str) -> list[str]:
    raw = await provider.complete(
        ANY_JOB_EXAM_COMPARE.text,
        json.dumps({"a": first, "b": second}, ensure_ascii=False),
        max_tokens=COMPARE_TOKENS,
        temperature=0,
    )
    found = _object(raw)["differences"]
    if any(item["kind"] not in ("fact", "wording") for item in found):
        raise ValueError("A difference is a fact or wording")
    return [str(item["what"]) for item in found if item["kind"] == "fact"]


async def reword(provider: LLMProvider, question: str) -> str:
    asked = sentences(question)
    wrong: list[str] = []
    for _ in range(TRIES):
        body = {"sentences": asked, **({"wrong_last_time": wrong} if wrong else {})}
        try:
            raw = await provider.complete(
                ANY_JOB_EXAM_REWORD.text,
                json.dumps(body, ensure_ascii=False),
                max_tokens=REWORD_TOKENS,
                temperature=REWORD_TEMPERATURE,
            )
            easier = _joined(raw, asked)
            wrong = await _changed_facts(provider, question, easier)
        except (LLMError, ValueError, KeyError, TypeError) as exc:
            logger.info("An easier question could not be used (%s)", type(exc).__name__)
            continue
        if not wrong:
            return easier
    return question
