"""The easier version of an exam question keeps every fact, or is not used."""

from __future__ import annotations

import json
from typing import Any

import pytest

from packages.interview.anyjob.exam_wording import TRIES, reword
from packages.llm.prompts import ANY_JOB_EXAM_REWORD
from packages.llm.provider import LLMError

QUESTION = "The shop opens at 7 and one oven is cold. What do you do?"
EASIER = ["The shop opens at 7. One oven is not hot.", "What do you do?"]
SAME: dict[str, Any] = {"differences": []}


class Qwen4:
    """Gives each of `easier` and `compared` in turn."""

    name = "stub"

    def __init__(self, easier: list[Any], compared: list[Any]) -> None:
        self.easier, self.compared = list(easier), list(compared)
        self.asked: list[dict[str, Any]] = []

    async def complete(self, system: str, user: str, **_options: Any) -> str:
        if system == ANY_JOB_EXAM_REWORD.text:
            self.asked.append(json.loads(user))
            answer = self.easier.pop(0)
        else:
            answer = self.compared.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return json.dumps(answer)


async def test_each_sentence_is_said_again_and_kept_when_the_facts_match() -> None:
    qwen4 = Qwen4([{"easier": EASIER}], [SAME])

    assert await reword(qwen4, QUESTION) == " ".join(EASIER)
    assert qwen4.asked == [
        {"sentences": ["The shop opens at 7 and one oven is cold.", "What do you do?"]}
    ]


async def test_a_lost_fact_is_put_right_and_another_wording_is_not_one() -> None:
    lost = {"differences": [{"what": "one oven is broken now", "kind": "fact"}]}
    shade = {"differences": [{"what": "cold, not hot", "kind": "wording"}]}
    first = ["The shop opens at 7. One oven is broken.", "What do you do?"]
    qwen4 = Qwen4([{"easier": first}, {"easier": EASIER}], [lost, shade])

    assert await reword(qwen4, QUESTION) == " ".join(EASIER)
    assert qwen4.asked[1]["wrong_last_time"] == ["one oven is broken now"]


@pytest.mark.parametrize(
    "easier",
    [
        {"easier": ["The shop opens soon and an oven is cold. What do you do?"]},
        {"easier": ["The shop opens soon. One oven is not hot.", "What do you do?"]},
        {"easier": ["The shop opens at 7. One oven is not hot.", "Do something."]},
        {"easier": ["", "What do you do?"]},
        LLMError("offline"),
    ],
    ids=["a sentence is gone", "a number is gone", "asks nothing", "empty", "Qwen4 fails"],
)
async def test_an_easier_version_that_cannot_be_trusted_repeats_the_question(easier: Any) -> None:
    assert await reword(Qwen4([easier] * TRIES, []), QUESTION) == QUESTION


@pytest.mark.parametrize("compared", [{"differences": [{"what": "x", "kind": "?"}]}, {}])
async def test_an_unreadable_comparison_repeats_the_question(compared: dict[str, Any]) -> None:
    qwen4 = Qwen4([{"easier": EASIER}] * TRIES, [compared] * TRIES)

    assert await reword(qwen4, QUESTION) == QUESTION
