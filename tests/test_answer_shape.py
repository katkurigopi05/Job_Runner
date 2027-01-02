"""How to answer, and how many jobs, are not what a job is about."""

from __future__ import annotations

import pytest

from packages.matching.answer_shape import asked_number, asks_for_words, without_answer_shape
from packages.matching.embed import tokenize
from packages.matching.retrieve import _FRAMING_WORDS


@pytest.mark.parametrize(
    ("question", "number"),
    [
        ("Find two machine learning engineer jobs in California", 2),
        ("show me the top 5 data engineer roles", 5),
        ("Give me 3 remote backend openings", 3),
        ("what are the best four jobs for me?", 4),
        ("Which three companies want Kafka?", None),
        ("I want one job that uses Rust", 1),
        ("jobs asking for 5 years of experience", None),
        ("jobs needing two years with Python", None),
        ("find 10+ years architect roles", None),
        ("one of the jobs I saw", None),
        ("Which jobs use Kafka?", None),
        ("say in one sentence each what these jobs need", None),
        ("find 0 jobs", None),
        ("One Man Plant Building Engineer jobs in Los Angeles", None),
        ("Remote Strategic Account Executive 4 jobs", None),
        ("jobs for one person teams", None),
    ],
)
def test_the_number_asked_for(question: str, number: int | None) -> None:
    assert asked_number(question) == number


@pytest.mark.parametrize(
    ("question", "left"),
    [
        (
            "Find two machine learning engineer jobs in California and say in one sentence each "
            "what they need.",
            ["machine", "learning", "engineer", "california"],
        ),
        ("In 20 words or less, which jobs use Kafka?", ["kafka"]),
        ("top 10 Rust jobs with two short bullets per job", ["rust"]),
        ("jobs that use sentence transformers", ["sentence", "transformers"]),
        ("roles with two years of Kafka", ["two", "kafka"]),
        ("Briefly describe each Snowflake job", ["snowflake"]),
        ("Top 5 roles that mention React, one line each", ["react"]),
    ],
)
def test_only_the_subject_is_left(question: str, left: list[str]) -> None:
    words = tokenize(without_answer_shape(question))
    assert [word for word in words if word not in _FRAMING_WORDS] == left


@pytest.mark.parametrize(
    ("question", "wanted"),
    [
        ("What do data analyst jobs in Los Angeles need?", True),
        ("Find two data engineer jobs", True),
        ("Which jobs build robots, and what would I do there?", True),
        ("Compare the solutions engineer jobs", True),
        ("data engineer jobs, one line each", True),
        ("Show me data engineer jobs", False),
        ("How many data engineer jobs are there?", False),
        ("What data engineer jobs are open?", False),
        ("What skills do data engineer jobs list most?", False),
    ],
)
def test_a_question_that_wants_words_about_each_job(question: str, wanted: bool) -> None:
    assert asks_for_words(question) is wanted
