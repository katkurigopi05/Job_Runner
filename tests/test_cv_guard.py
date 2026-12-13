"""The fabrication guard on the academic CV (CLAUDE.md §2.1, 2026-12-12).

The CV adds sections a résumé never had. Each is attributed, so a rewrite of
one bullet is backed by that bullet's own entry and the shared sections
(summary, skills, education, certifications, awards) and nothing else:

- a fact does not move from one research appointment to another;
- a research interest is not work done, so it backs no bullet;
- a course is not a project, and a publication's title is not a bullet's.

And the guard does not cry wolf: a rephrase of a CV bullet passes.
Every test runs with the guard on (`tests/conftest.py`).
"""

from __future__ import annotations

import pytest

from packages.tailor.cv import build_cv
from packages.tailor.cv_details import CvDetails, CvEntry
from packages.tailor.guard import SourceCorpus
from packages.tailor.parse import parse_text
from packages.tailor.rewrite import vet

RESUME = """Sam Example
sam@example.com
Summary
Analytics graduate student working on forecasting.
Skills
Python, SQL
Projects
Demand Forecaster [GitHub]
Built a weekly demand forecast in Python with statsmodels.
"""

SIMULATION = "Built a queueing simulation in Python to compare staffing rules."
SURVEY = "Analyzed survey responses in Stata for a lab study."
TEACHING = "Led weekly lab sessions on regression for 40 students."
PROJECT = "Built a weekly demand forecast in Python with statsmodels."

DETAILS = CvDetails(
    research_interests=("Reinforcement learning",),
    coursework=("Bayesian Statistics",),
    research=(
        CvEntry(
            title="Graduate Research Assistant", organization="Example Lab", bullets=(SIMULATION,)
        ),
        CvEntry(title="Research Intern", organization="Survey Center", bullets=(SURVEY,)),
    ),
    teaching=(
        CvEntry(title="Teaching Assistant", organization="Example University", bullets=(TEACHING,)),
    ),
    publications=("S. Example. Graph Neural Networks for Routing. Example Conference, 2026.",),
)


@pytest.fixture
def corpus() -> SourceCorpus:
    return SourceCorpus.from_resume(build_cv(parse_text(RESUME), DETAILS))


def test_a_fact_does_not_move_between_research_appointments(corpus: SourceCorpus) -> None:
    ok, reason, _ = vet(
        SIMULATION,
        "Built a queueing simulation in Python and Stata to compare staffing rules.",
        corpus,
    )

    assert not ok
    assert reason is not None and "stata" in reason.lower()


def test_a_research_interest_backs_no_bullet(corpus: SourceCorpus) -> None:
    ok, _, _ = vet(
        PROJECT,
        "Built a weekly demand forecast in Python with statsmodels and reinforcement learning.",
        corpus,
    )

    assert not ok


def test_a_course_backs_no_bullet(corpus: SourceCorpus) -> None:
    ok, _, _ = vet(
        SIMULATION,
        "Built a Bayesian queueing simulation in Python to compare staffing rules.",
        corpus,
    )

    assert not ok


def test_a_publication_title_backs_no_bullet(corpus: SourceCorpus) -> None:
    ok, _, _ = vet(
        TEACHING,
        "Led weekly lab sessions on regression and graph neural networks for 40 students.",
        corpus,
    )

    assert not ok


def test_a_shared_skill_may_back_a_research_bullet(corpus: SourceCorpus) -> None:
    ok, reason, _ = vet(
        SIMULATION,
        "Built a queueing simulation in Python and SQL to compare staffing rules.",
        corpus,
    )

    assert ok, reason


def test_a_rephrase_of_a_research_bullet_passes(corpus: SourceCorpus) -> None:
    ok, reason, _ = vet(
        SIMULATION,
        "Built a Python queueing simulation that compared staffing rules.",
        corpus,
    )

    assert ok, reason


def test_a_rephrase_of_a_teaching_bullet_passes(corpus: SourceCorpus) -> None:
    ok, reason, _ = vet(
        TEACHING,
        "Led regression lab sessions every week for 40 students.",
        corpus,
    )

    assert ok, reason


def test_a_teaching_bullet_may_not_raise_its_number(corpus: SourceCorpus) -> None:
    ok, _, _ = vet(TEACHING, "Led weekly lab sessions on regression for 400 students.", corpus)

    assert not ok
