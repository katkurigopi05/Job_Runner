"""A product only the Skills section lists says nothing about one project (§2.1)."""

from __future__ import annotations

import pytest

from packages.tailor.guard import SourceCorpus
from packages.tailor.keywords import TermReport, scoped_terms
from packages.tailor.parse import ParsedResume
from packages.tailor.rewrite import judge

FILMS = "Built a model that sorts 900 film plots into 12 genres."
STOCK = "Loaded stock counts into Postgres each night."


def _resume(skills: str) -> ParsedResume:
    lines = [
        "Projects",
        "Film Genres   [GitHub]",
        "Python, pandas",
        f"• {FILMS}",
        "Stock Loader   [GitHub]",
        "Python, Airflow",
        f"• {STOCK}",
        "Skills",
        skills,
    ]
    return ParsedResume(raw_lines=lines, sections={"projects": lines[1:7], "skills": [skills]})


CORPUS = SourceCorpus.from_resume(
    _resume("Tools: Snowflake, Talend, PostgreSQL, Machine learning, CI/CD, REST APIs, ETL")
)


@pytest.mark.parametrize(
    "candidate",
    [
        "Built a model on Snowflake that sorts 900 film plots into 12 genres.",
        # No skill list knows Talend. The résumé lists it and this writes it as a name.
        "Built a model with Talend that sorts 900 film plots into 12 genres.",
        # Another project's tool, refused before this rule as well.
        "Built a model on Airflow that sorts 900 film plots into 12 genres.",
    ],
)
def test_a_product_the_project_never_names_is_refused(candidate: str) -> None:
    refused, _ = judge(FILMS, candidate, CORPUS, fabrication_guard=True)
    assert refused

    kept, marks = judge(FILMS, candidate, CORPUS, fabrication_guard=False)
    assert kept is None and marks


@pytest.mark.parametrize(
    ("line", "candidate"),
    [
        (FILMS, "Built a machine learning model that sorts 900 film plots into 12 genres."),
        (FILMS, "Built a pandas model that sorts 900 film plots into 12 genres."),
        (STOCK, "Loaded stock counts into PostgreSQL each night."),
    ],
)
def test_a_field_and_the_projects_own_tools_still_may(line: str, candidate: str) -> None:
    assert judge(line, candidate, CORPUS, fabrication_guard=True)[0] is None


def test_the_model_is_told_not_to_use_it() -> None:
    terms = TermReport(supported=["snowflake", "machine learning", "python"], missing=[])

    own = scoped_terms(terms, CORPUS, CORPUS.locate(FILMS))

    assert own.missing == ["snowflake"]
    # Asked of the whole résumé, Snowflake is still the owner's.
    assert scoped_terms(terms, CORPUS, None).missing == []
