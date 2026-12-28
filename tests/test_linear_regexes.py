"""Linear-time regression tests for CodeQL py/polynomial-redos alerts.

Covers alerts #32, #40, #41, #42, #48, #49, #50, #53, #56, #64, #65, #66, #68, #69:
repetitive inputs must finish well under a second while preserving behavior on
ordinary strings.
"""

from __future__ import annotations

import time
from decimal import Decimal

import pytest

from packages.interview.live import protected
from packages.matching import locality, question_words, roles, stat_question
from packages.tailor import figures, guard, placeholders


@pytest.mark.parametrize(
    "run",
    [
        # #69: stat_question._usual
        lambda: stat_question._usual("is most " + "is most a" * 10_000),
        # #68: locality._declares_remote
        lambda: locality._declares_remote("location" + " " * 20_000 + "x remote"),
        # #66: question_words._employer_advertised
        lambda: question_words._employer_advertised("what " + "what {{" * 10_000),
        lambda: question_words._employer_advertised("what has " + "what has {{" * 10_000),
        # #65, #64: question_words.plain
        lambda: question_words.plain("a" + "|" * 20_000 + "a"),
        lambda: question_words.plain("a" * 20_000),
        # #56: protected._pay_in_context
        lambda: protected._pay_in_context("0" * 20_000 + "x"),
        lambda: protected._pay_in_context("0" + ",0" * 20_000 + "x"),
        lambda: protected._pay_in_context("0," * 20_000 + "x"),
        # #53: stat_question compare split
        lambda: stat_question.halves(
            "compare " + "compare a" * 10_000,
            r"compare ",
            r" (?:and|to|with|vs\.?|versus|against) ",
        ),
        # #49: question_words._employer_hiring
        lambda: question_words._employer_hiring("is " + "is {{" * 10_000),
        # #48: question_words.period
        lambda: question_words.period("0" * 20_000 + " hours"),
        # #42: placeholders.unfilled
        lambda: placeholders.unfilled("[A" + "A" * 20_000),
        lambda: placeholders.unfilled("{{A" + "A" * 20_000),
        # #41: guard.slash_members
        lambda: guard.slash_members("A" * 20_000),
        # #40: figures.read range join
        lambda: figures.read("5" + " " * 20_000 + "10%"),
        # #32: roles._surface
        lambda: roles._surface("(" * 20_000),
        lambda: roles._surface("," * 20_000 + "\nx"),
    ],
)
def test_polynomial_redos_witnesses_finish_in_linear_time(run) -> None:
    started = time.perf_counter()
    run()
    assert time.perf_counter() - started < 0.5


def test_replaced_matchers_preserve_normal_behavior() -> None:
    # #69, #53: stat_question
    assert stat_question._usual("are most of the engineer jobs remote") == (
        "engineer jobs",
        "remote",
    )
    assert stat_question._usual("is most engineering in california") == (
        "engineering",
        "in california",
    )
    assert stat_question._usual("are most jobs in person") == ("jobs", "in person")

    # #68: locality
    assert locality._declares_remote("Work location type: Remote")
    assert locality._declares_remote("Location: 100% Remote")

    # #64, #65, #48, #49, #66, #50: question_words
    assert question_words.plain("||| hwo mny jobs? |||") == "how many jobs"
    assert question_words.period("last 7 days") == "7 days"
    assert question_words.period("past 2 weeks") == "14 days"
    assert question_words._employer_hiring("is stripe hiring for backend engineers") == (
        "stripe",
        "backend engineers",
    )
    assert question_words._employer_hiring("is there hiring for engineers") is None
    assert question_words._employer_advertised("what stripe is hiring") == (
        "stripe",
        " hiring",
        False,
    )
    assert question_words._employer_advertised("count what does stripe have") == (
        "stripe",
        "",
        True,
    )
    assert question_words.read("does stripe have any open jobs").company == "stripe"

    # #56: protected
    assert protected._pay_in_context("my salary is 180k")
    assert protected._pay_in_context("I make $150,000 base")
    assert not protected._pay_in_context("I made 3x faster builds in 180ms")

    # #42: placeholders
    assert placeholders.unfilled("Dear [Hiring Manager] at {{company_name}}") == [
        "[Hiring Manager]",
        "{{company_name}}",
    ]
    assert placeholders.unfilled("Cited in [1] and [12].") == []

    # #41: guard
    assert guard.slash_members("Rust/Tauri/WebGPU") == ["Rust", "Tauri", "WebGPU"]
    assert guard.slash_members("C++/C#") == ["C++", "C#"]
    assert guard.slash_members("24/7") == []

    # #40: figures
    assert [(f.value, f.percent) for f in figures.read("5-10%")] == [
        (Decimal("5"), True),
        (Decimal("10"), True),
    ]
    assert [(f.value, f.percent) for f in figures.read("10 to 15 million")] == [
        (Decimal("1E+7"), False),
        (Decimal("1.5E+7"), False),
    ]

    # #32: roles
    assert roles.normalize("Senior Software Engineer II (Remote) - Platform") == "software engineer"
    assert roles._surface("AI/ML Engineer (Remote) | Core") == "ai ml engineer"
