"""Tells a request to hear the question again from an answer, during an exam.

The examiner's words are fixed, so this decides only which of them comes next. It
sees one question and the reply to it, and what it returns is a yes or a no.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager

from packages.llm.privacy import protect_provider
from packages.llm.prompts import ANY_JOB_EXAM_LISTENER
from packages.llm.provider import LLMError, LLMProvider

#: The question, then what was said to it.
AsksAgain = Callable[[str, str], Awaitable[bool]]

#: A longer reply holds an answer, whatever else it asks for.
MAX_REQUEST_WORDS = 40
#: Without spaces between words, as in Japanese, a reply is measured in characters.
MAX_REQUEST_CHARS = 240
MAX_TOKENS = 20
TRIES = 2
KINDS = ("repeat", "answer", "other")


def _read(raw: str) -> bool:
    kind = json.loads(raw[raw.find("{") : raw.rfind("}") + 1])["kind"]
    if kind not in KINDS:
        raise ValueError("The reply has to be one of the three kinds.")
    return bool(kind == "repeat")


def listener(opened: Callable[[], AbstractAsyncContextManager[LLMProvider]]) -> AsksAgain:
    async def asks_again(question: str, said: str) -> bool:
        """Fails when Qwen4 does: a guess would cost the person their question."""
        text = said.strip()
        if not text or len(text) > MAX_REQUEST_CHARS or len(text.split()) > MAX_REQUEST_WORDS:
            return False
        async with opened() as provider:
            safe = protect_provider(provider)
            for attempt in range(TRIES):
                try:
                    raw = await safe.complete(
                        ANY_JOB_EXAM_LISTENER.text,
                        json.dumps({"question": question, "said": text}, ensure_ascii=False),
                        max_tokens=MAX_TOKENS,
                        temperature=0,
                    )
                    return _read(raw)
                except (ValueError, KeyError, TypeError) as exc:
                    if attempt == TRIES - 1:
                        raise LLMError("The examiner could not follow that. Try again.") from exc
        raise AssertionError("unreachable")

    return asks_again
