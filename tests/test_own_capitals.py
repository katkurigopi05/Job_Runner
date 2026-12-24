"""A rewrite keeps the résumé's own capitals.

Qwen4 copied a posting's capitals into the middle of a line: "incident Data",
"sensitivity Analysis". The line's own spelling wins.
"""

from __future__ import annotations

import uuid

import pytest

from packages.core.models import Project
from packages.tailor.guard import SourceCorpus
from packages.tailor.own_capitals import keep_own_capitals
from packages.tailor.parse import ParsedResume
from packages.tailor.project_rewrite import rewrite_projects
from packages.tailor.rewrite import tailor_bullet
from packages.tailor.targeted import revise

LINE = "Cleaned incident data in Python and ran a sensitivity analysis for the team."
ANSWER = "Ran a sensitivity Analysis for the team and cleaned incident Data in Python."
FIXED = "Ran a sensitivity analysis for the team and cleaned incident data in Python."


class Scripted:
    """One answer, every time. No network."""

    name = "scripted"

    def __init__(self, answer: str) -> None:
        self.answer = answer

    async def complete(self, system: str, user: str, **_: object) -> str:
        return self.answer


@pytest.mark.parametrize(
    ("original", "answer", "expected"),
    [
        pytest.param(
            "Cleaned incident data.", "Cleaned incident Data.", "Cleaned incident data.", id="data"
        ),
        pytest.param(
            "Ran a sensitivity analysis.",
            "Ran a sensitivity Analysis.",
            "Ran a sensitivity analysis.",
            id="analysis",
        ),
        pytest.param(
            "Trained on machine learning data.",
            "Trained on Machine Learning Data.",
            "Trained on machine learning data.",
            id="a-skill-in-the-posting's-capitals",
        ),
        pytest.param(
            "Ran event-driven jobs.",
            "Ran Event-Driven jobs.",
            "Ran event-driven jobs.",
            id="hyphenated",
        ),
        pytest.param(
            "Kept the rest of the team going.",
            "Kept the Rest of the team going.",
            "Kept the rest of the team going.",
            id="rest-is-not-REST",
        ),
        pytest.param(
            "Moved old GitHub Data and data for the team.",
            "Moved Data For the team.",
            "Moved Data for the team.",
            id="written-both-ways",
        ),
        pytest.param(
            "Built Data Pipelines for Incident Analysis",
            "Built Incident Analysis and Data Pipelines For Teams",
            "Built Incident Analysis and Data Pipelines for Teams",
            id="original-in-title-case",
        ),
        pytest.param(
            "Built data pipelines for incident analysis",
            "Built Data Pipelines For Incident Analysis",
            "Built data pipelines for incident analysis",
            id="answer-in-title-case",
        ),
    ],
)
def test_the_lines_own_lower_case_comes_back(original: str, answer: str, expected: str) -> None:
    assert keep_own_capitals(answer, original) == expected


@pytest.mark.parametrize(
    ("original", "answer"),
    [
        pytest.param("Cleaned the data.", "Data cleaned.", id="first-word"),
        pytest.param("Loaded and cleaned data.", "Loaded it. Data cleaned.", id="after-a-stop"),
        pytest.param("Loaded and cleaned data.", 'Loaded it. "Data" cleaned.', id="after-a-quote"),
        pytest.param("Loaded and cleaned data.", "Loaded it.\nData cleaned.", id="next-line"),
        pytest.param("Loaded and cleaned data.", "Two parts: Data cleaned.", id="after-a-colon"),
        pytest.param("Wrote go services.", "Wrote Go services.", id="Go"),
        pytest.param("Wrote rest endpoints.", "Wrote REST endpoints.", id="REST"),
        pytest.param("Used postgresql and node.js.", "Used PostgreSQL and Node.js.", id="skills"),
        pytest.param("Ran a ci/cd job.", "Ran a CI/CD job.", id="skill-of-two-words"),
        pytest.param("Cleaned data.", "Cleaned Incident data.", id="new-word"),
        pytest.param("See example.com.", "See the Example.", id="part-of-an-address"),
    ],
)
def test_these_stay_as_answered(original: str, answer: str) -> None:
    assert keep_own_capitals(answer, original) == answer


async def test_a_bullet_rewrite_keeps_them() -> None:
    row = await tailor_bullet(Scripted(ANSWER), LINE, "Analyst", SourceCorpus.from_texts(LINE))

    assert (row.tailored, row.changed) == (FIXED, True)


async def test_only_new_capitals_is_no_rewrite() -> None:
    answer = LINE.replace("data", "Data")

    row = await tailor_bullet(Scripted(answer), LINE, "Analyst", SourceCorpus.from_texts(LINE))

    assert (row.tailored, row.changed) == (LINE, False)


async def test_a_targeted_revision_keeps_them() -> None:
    line = "Loaded 1,000 billing records with pytest checks."
    resume = ParsedResume.model_validate(
        {
            "contact": {"name": "Fixture Owner", "email": "fixture@example.com", "links": []},
            "preamble": [],
            "sections": {"experience": [line]},
            "raw_lines": ["Experience", line],
        }
    )
    answer = "Loaded 1,000 billing Records with automated testing via pytest Checks."

    revision = await revise(Scripted(answer), resume, "Requirements:\nAutomated testing.\n")

    assert revision.result.bullets[0].tailored == (
        "Loaded 1,000 billing records with automated testing via pytest checks."
    )


async def test_a_project_description_keeps_them() -> None:
    project = Project(id=uuid.uuid4(), name="Depot", description=LINE, is_fork=False)

    rows, _ = await rewrite_projects(Scripted(ANSWER), [project], "Analyst")

    assert rows[0].tailored == FIXED
