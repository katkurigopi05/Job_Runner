"""More cases for `packages/tailor/project_order.py`: every answer shape, every order.

Written by Qwen4 on Kaggle for the coding harness, and checked by the lead.
"""

from __future__ import annotations

from itertools import permutations

import pytest

from packages.tailor.parse import parse_text
from packages.tailor.project_order import blocks, read_order, reordered

RESUME_TEXT = """\
John Smith
john@example.com

SUMMARY
Data engineer with experience in pipelines.

SKILLS
Python, SQL, Docker

PROJECTS
Alpha Tool — Log Reader [GitHub]
Python, Docker, Redis
Built a log aggregation tool that processes 10GB daily.

Beta Service — API Gateway [GitHub]
Go, gRPC, Kubernetes
Built an API gateway serving 50k requests per minute.

Gamma Pipeline — ETL [GitHub]
Python, Airflow, PostgreSQL
Built an ETL pipeline for customer data.
"""


@pytest.mark.parametrize(
    "answer, expected",
    [
        # Used, giving [1, 0, 2]
        pytest.param("[2, 1, 3]", [1, 0, 2], id="valid-json-array"),
        pytest.param("```json\n[2, 1, 3]\n```", [1, 0, 2], id="json-fence"),
        pytest.param("The order is [2, 1, 3]", [1, 0, 2], id="prose-before"),
        # Not used, giving None
        pytest.param("", None, id="empty"),
        pytest.param("Best first is Alpha.", None, id="prose-only"),
        pytest.param("[1, 2]", None, id="too-short"),
        pytest.param("[1, 2, 3, 4]", None, id="too-long"),
        pytest.param("[1, 1, 2]", None, id="duplicate"),
        pytest.param("[0, 1, 2]", None, id="zero-index"),
        pytest.param('["1", "2", "3"]', None, id="string-numbers"),
        pytest.param("[1.0, 2.0, 3.0]", None, id="floats"),
        pytest.param("[true, 2, 3]", None, id="booleans"),
        pytest.param('{"order": [1, 2, 3]}', None, id="object-not-array"),
        pytest.param("[2, 1, 3", None, id="unclosed-bracket"),
        pytest.param("[2 1 3]", None, id="no-commas"),
        pytest.param("[1, 2, 3] at first, then [2, 1, 3]", [1, 0, 2], id="last-list"),
        pytest.param("[2, 1, 3], or shorter: [2, 1]", None, id="last-list-too-short"),
    ],
)
def test_read_order(answer: str, expected: list[int] | None) -> None:
    assert read_order(answer, 3) == expected


def test_reordered_preserves_every_line() -> None:
    """For all 6 orders of 3 projects, check sections are reordered correctly."""
    original = parse_text(RESUME_TEXT)
    projects_section = original.section("projects")

    # Extract project lines (each project is 3 lines)
    # Lines: lead (empty), then 3 projects × 3 lines each
    project_lines = []
    for i in range(0, len(projects_section), 3):
        if i + 2 < len(projects_section):
            project_lines.append(projects_section[i : i + 3])

    assert len(project_lines) == 3, "Expected 3 projects in test data"

    for order in permutations(range(3)):
        result = reordered(original, order, original)

        # Check projects section has same lines (sorted)
        original_project_lines = sorted([line for proj in project_lines for line in proj])
        result_project_lines = sorted(result.section("projects"))
        assert result_project_lines == original_project_lines

        # Check each project's lines stay together and in their own order
        for idx, orig_idx in enumerate(order):
            result_proj = result.section("projects")[idx * 3 : (idx + 1) * 3]
            assert result_proj == project_lines[orig_idx]

        # Check other sections are equal
        for section_name in ["summary", "skills"]:
            assert result.section(section_name) == original.section(section_name)

    # Check source is not changed
    assert original.section("projects") == projects_section


def test_reordered_with_wrong_count_returns_original() -> None:
    """An order for 2 or 4 projects returns the résumé as it was."""
    original_text = RESUME_TEXT
    original = parse_text(original_text)

    order_2 = [1, 0]
    order_4 = [2, 0, 1, 3]

    result_2 = reordered(original, order_2, original)
    result_4 = reordered(original, order_4, original)

    assert result_2.sections == original.sections
    assert result_4.sections == original.sections


def test_blocks_with_lead_and_projects() -> None:
    """A line above the first title is in lead. A section with no title has no projects."""
    # A lead line must be prose that classify() treats as BULLET, not ENTRY.
    # Lines under _PROSE_WORDS (12) that look like labels become ENTRY.
    # Use a longer prose line that won't be mistaken for a heading or label.
    text_with_lead = """\
PROJECTS
This section describes the tools and services I have built during my studies and personal time.

Alpha Tool — Log Reader [GitHub]
Python, Docker, Redis
Built a log aggregation tool that processes 10GB daily.
"""
    parsed = parse_text(text_with_lead)
    found = blocks(parsed)

    assert len(found.lead) == 1
    assert found.lead[0].startswith("This section describes")
    assert len(found.projects) == 1
    assert found.projects[0][0] == "Alpha Tool — Log Reader [GitHub]"


def test_blocks_with_no_projects() -> None:
    """A section with no title has no projects.

    A short prose line becomes a project entry via _looks_like_a_label.
    To get no projects, use text that classify() treats as prose (>=12 words).
    """
    text_no_projects = """\
PROJECTS
This is a longer sentence that will not be classified as a project title or label.
"""
    parsed = parse_text(text_no_projects)
    found = blocks(parsed)

    assert len(found.projects) == 0
    assert len(found.lead) == 1
    assert found.lead[0].startswith("This is a longer")
