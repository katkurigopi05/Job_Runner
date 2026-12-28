"""Hearing a request for the question again, with a stand-in for Qwen4."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest

from packages.interview.anyjob.exam_listen import MAX_REQUEST_CHARS, MAX_REQUEST_WORDS, listener
from packages.llm.provider import LLMError

QUESTION = "A caller gives an address you cannot find on the map. What do you do?"


class Ear:
    name = "stub"

    def __init__(self, *answers: str | Exception) -> None:
        self.answers = list(answers)
        self.asked: list[dict[str, Any]] = []

    async def complete(self, _system: str, user: str, **_options: Any) -> str:
        self.asked.append(json.loads(user))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    @asynccontextmanager
    async def opened(self) -> AsyncIterator[Any]:
        yield self


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('{"kind":"repeat"}', True),
        ('{"kind":"answer"}', False),
        ('{"kind":"other"}', False),
    ],
)
async def test_only_a_request_to_repeat_counts(raw: str, expected: bool) -> None:
    ear = Ear(raw)

    assert await listener(ear.opened)(QUESTION, "Sorry, what was the question?") is expected
    assert ear.asked == [{"question": QUESTION, "said": "Sorry, what was the question?"}]


@pytest.mark.parametrize(
    "said", ["", "  ", "word " * (MAX_REQUEST_WORDS + 1), "語" * (MAX_REQUEST_CHARS + 1)]
)
async def test_silence_and_long_replies_are_answers_without_asking_qwen4(said: str) -> None:
    ear = Ear()

    assert await listener(ear.opened)(QUESTION, said) is False
    assert ear.asked == []


async def test_an_unreadable_answer_is_asked_for_once_more() -> None:
    ear = Ear("Yes, they do.", '{"kind":"repeat"}')

    assert await listener(ear.opened)(QUESTION, "Pardon?") is True


@pytest.mark.parametrize(
    "answers", [('{"kind":"maybe"}', '{"again":true}'), (LLMError("offline"),)]
)
async def test_no_clear_answer_is_a_fault_and_never_a_guess(answers: tuple[Any, ...]) -> None:
    with pytest.raises(LLMError):
        await listener(Ear(*answers).opened)(QUESTION, "Pardon?")
