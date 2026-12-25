"""Open questions (brief 316): each gives something to use, and none invents a fact.

Two ways a question that names no skill still helps the owner. It may point at a
kind of record (testing, deployment, work with other people, a project), and the
closest lines of that kind are quoted. Or no record can answer it (a weakness, a
reason for applying), and the owner gets a structure to fill in, marked as theirs.
"""

from __future__ import annotations

import uuid

import pytest

from packages.interview.companion.contracts import CompanionContext, Suggestion
from packages.interview.companion.records import Records, backing_line, beside_line
from packages.interview.companion.suggest import suggest

QUEUE = "Built a FastAPI service with a Postgres queue that cut retries by 40%"
TESTED = "Added pytest suites to the billing exporter"
SHIPPED = "Released the billing exporter to 12 stores"
TEAM = "Mentored three students on a grading tool"
KAFKA = "Moved the ingestion jobs from cron to Kafka consumers"
SKILLS = "Tools: Python, Redis, pytest, Docker"

WORK = (
    backing_line("experience", "R, Experience", QUEUE, "/a", "Acme Labs, Intern"),
    backing_line("experience", "R, Experience", TESTED, "/a", "Acme Labs, Intern"),
    backing_line("experience", "R, Experience", SHIPPED, "/a", "Acme Labs, Intern"),
    backing_line("experience", "R, Experience", TEAM, "/a", "State University, TA"),
    backing_line("projects", "R, Projects", KAFKA, "/a", "Crawler"),
)
LIST = backing_line("skills", "R, Skills", SKILLS, "/a", None)

COMMON = (
    "Biggest weakness",
    "What is your biggest weakness?",
    "What are your strengths and weaknesses?",
    "How do you test your code?",
    "How do you deploy your code?",
    "Why this company?",
    "Why do you want to work here?",
    "Tell me about yourself",
    "Tell me about a conflict with a teammate",
    "How do you handle conflict?",
    "Where do you see yourself in five years?",
    "What is your management style?",
)


def _records(*backing: object, **changes: object) -> Records:
    base: dict[str, object] = {
        "context": CompanionContext(
            application_id=uuid.uuid4(),
            company="Quillfeather",
            role="Platform Engineer",
            resume="R",
            items=(),
        ),
        "backing": backing,
        "beside": (),
        "requirements": (),
        "ask": (),
        "protected": (),
    }
    return Records(**{**base, **changes})  # type: ignore[arg-type]


def _quotes(found: Suggestion) -> list[str]:
    return [source.quote for source in found.sources]


def _own_words(found: Suggestion) -> str:
    """What code wrote, without the quoted lines."""
    leads = [point.lead for point in (*found.outline, *found.star)]
    return " ".join([*leads, *found.fill, *found.unknown, *found.followups]).lower()


@pytest.mark.parametrize("question", COMMON)
def test_a_common_question_gives_something_with_no_record_at_all(question: str) -> None:
    found = suggest(question, _records())

    assert found.fill or found.star, "no structure to fill in"
    assert found.unknown, "does not say what the records leave out"
    assert found.sources == ()


@pytest.mark.parametrize("question", COMMON)
def test_every_quote_is_a_record_line_with_its_link(question: str) -> None:
    found = suggest(question, _records(*WORK, LIST))

    held = {line.text for line in (*WORK, LIST)} | {line.entry for line in WORK}
    assert set(_quotes(found)) <= held
    assert all(source.url == "/a" for source in found.sources)
    cited = {point.source_id for point in (*found.outline, *found.star)} - {None}
    assert cited == {source.id for source in found.sources}


@pytest.mark.parametrize(
    ("question", "nearest"),
    [
        ("How do you test your code?", TESTED),
        ("What does quality assurance look like for you?", TESTED),
        ("How do you deploy your code?", SHIPPED),
        ("How do you get a change into production?", SHIPPED),
        ("How do you work with other people?", TEAM),
        ("What are you like with colleagues?", TEAM),
        ("Tell me about a time you were part of a team", TEAM),
    ],
)
def test_a_question_about_a_kind_of_work_quotes_the_nearest_line(
    question: str, nearest: str
) -> None:
    found = suggest(question, _records(*WORK, LIST))

    assert nearest in _quotes(found)
    assert SKILLS not in _quotes(found)


def test_the_nearest_lines_come_with_what_is_the_owners_to_say() -> None:
    found = suggest("How do you test your code?", _records(*WORK, LIST))

    assert found.kind == "evidence"
    assert _quotes(found) == [TESTED]
    assert "testing" in found.outline[0].lead
    assert found.fill
    assert any("yours to say" in line for line in found.unknown)


def test_a_question_about_testing_is_not_followed_by_the_same_question() -> None:
    assert "How did you test it?" in suggest("How have you used Kafka?", _records(*WORK)).followups
    found = suggest("How do you test your code?", _records(*WORK))
    assert found.followups and "How did you test it?" not in found.followups


def test_a_list_that_names_a_tool_is_not_shown_as_testing_done() -> None:
    found = suggest("How do you test your code?", _records(LIST))

    assert _quotes(found) == [SKILLS]
    assert any("only in a list" in line for line in found.unknown)


def test_a_kind_no_record_shows_is_said_to_be_missing() -> None:
    found = suggest("How do you test your code?", _records(WORK[0]))

    assert found.kind == "unknown"
    assert found.sources == ()
    assert any("testing" in line for line in found.unknown)
    assert found.fill


def test_a_named_skill_still_decides_over_the_kind_of_question() -> None:
    """A line about testing must not answer for a Kubernetes no record names."""
    found = suggest("How do you test Kubernetes services?", _records(*WORK, LIST))

    assert found.kind == "unknown"
    assert found.sources == ()
    assert any("Kubernetes" in line for line in found.unknown)


def test_a_weakness_is_never_picked_from_the_records() -> None:
    wanted = beside_line("posting", "Job description", "Experience with Kubernetes", None)
    found = suggest("What is your biggest weakness?", _records(*WORK, LIST, requirements=(wanted,)))

    assert found.sources == () and found.outline == ()
    assert "kubernetes" not in _own_words(found)
    assert any("no record says" in line.lower() for line in found.unknown)


@pytest.mark.parametrize(
    "question",
    [
        "Tell me about a conflict with a teammate",
        "Tell me about a time you disagreed with your manager",
        "How do you handle conflict?",
        "How do you deal with a difficult coworker?",
    ],
)
def test_a_conflict_is_never_read_into_a_line_about_teamwork(question: str) -> None:
    found = suggest(question, _records(*WORK, LIST))

    assert found.kind == "star"
    assert [part.part for part in found.star] == ["situation", "task", "action", "result"]
    assert all(part.source_id is None for part in found.star)
    assert _quotes(found) == [TEAM]
    assert "not a disagreement" in found.outline[0].lead
    assert any("no record says" in line.lower() for line in found.unknown)


@pytest.mark.parametrize(
    "question",
    ["How do you resolve a merge conflict?", "What are the weaknesses of a Postgres queue?"],
)
def test_a_technical_sense_of_the_word_is_not_a_personal_question(question: str) -> None:
    found = suggest(question, _records(*WORK, LIST))

    assert found.kind != "star"
    assert "weaknesses are" not in _own_words(found)


def test_why_this_company_shows_what_it_says_of_itself_and_asks_the_owner_why() -> None:
    about = "Quillfeather builds ledgers for libraries."
    pay = "Quillfeather offers a salary of $150,000."
    found = suggest(
        "Why this company?",
        _records(
            *WORK,
            beside=(
                beside_line("posting", "Job description", "Work with a small team", None),
                beside_line("posting", "Job description", about, None),
                beside_line("posting", "Job description", pay, None),
            ),
        ),
    )

    assert [line.quote for line in found.beside] == [about]
    assert found.fill
    assert any("yours to say" in line for line in found.unknown)


def test_about_yourself_falls_back_to_the_owners_own_work() -> None:
    """With no job description there is nothing to pair, and there is still a résumé."""
    found = suggest("Tell me about yourself", _records(*WORK, LIST))

    assert _quotes(found) == [QUEUE, TEAM, KAFKA]
    assert [point.lead for point in found.outline] == [
        "Acme Labs, Intern",
        "State University, TA",
        "Crawler",
    ]
    assert found.fill


def test_a_structure_claims_nothing_about_the_owner() -> None:
    """A prompt tells the owner what to say. It never says it for them."""
    for question in COMMON:
        for line in suggest(question, _records(*WORK, LIST)).fill:
            assert not line.lower().startswith(("i ", "i'm", "my ")), line
