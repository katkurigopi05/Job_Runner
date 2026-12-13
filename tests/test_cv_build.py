"""Building the academic CV from the résumé, the CV details file and the repositories.

Nothing here asks a model. `build_cv` only copies: every line on the CV is the
résumé's own, a line of the owner's details file as written, or a repository's
own record (CLAUDE.md §2.1, owner's decision 2026-12-12).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from packages.tailor.bullets import LineKind, classify, tailorable_bullets
from packages.tailor.cv import (
    CV_SECTIONS,
    build_cv,
    layout_warnings,
    order_repositories,
    other_repositories,
)
from packages.tailor.cv_details import CvDetails, CvEntry, Reference, Thesis, load_cv_details
from packages.tailor.parse import parse_text

RESUME = """Sam Example
sam@example.com
Summary
Analytics graduate student working on forecasting and optimization.
Education
Master of Science in Business Analytics, Example University, Jan 2025 - Dec 2026
Skills
Python, SQL, R, Gurobi
Projects
Demand Forecaster [GitHub]
Built a weekly demand forecast in Python with statsmodels.
Certifications
Example Cloud Practitioner, 2025
Awards
Dean's List, Example University, 2025
"""

EXAMPLE = Path(__file__).resolve().parents[1] / "seeds" / "cv_details.example.yaml"

DETAILS = CvDetails(
    research_interests=("Stochastic optimization", "Demand forecasting"),
    thesis=Thesis(
        title="Inventory Policies Under Uncertain Lead Times",
        degree="M.S. in Business Analytics",
        institution="Example University",
        advisor="Dr. Example Advisor",
        year="2026",
        bullets=("Compared base-stock and (s, S) policies on simulated demand.",),
    ),
    coursework=("Linear Optimization", "Time Series Analysis"),
    research=(
        CvEntry(
            title="Graduate Research Assistant",
            organization="Example Lab",
            dates="Jan 2025 - Present",
            bullets=("Built a queueing simulation in Python to compare staffing rules.",),
        ),
    ),
    teaching=(
        CvEntry(
            title="Graduate Teaching Assistant",
            organization="Example University",
            dates="Aug 2025 - Dec 2025",
            bullets=("Led weekly lab sessions on regression for 40 students.",),
        ),
    ),
    publications=("S. Example. A Paper Title. Example Conference, 2026.",),
    talks=("A Talk Title. Example Workshop, 2026.",),
    awards=("Dean's List, Example University, 2025", "Example Fellowship, 2026"),
    references=(
        Reference(
            name="Dr. Example Advisor",
            title="Associate Professor",
            organization="Example University",
            contact="advisor@example.edu",
        ),
    ),
)


def _cv():
    return build_cv(parse_text(RESUME), DETAILS)


def test_every_resume_section_is_kept_word_for_word() -> None:
    base = parse_text(RESUME)
    cv = build_cv(base, DETAILS)

    for name in ("summary", "education", "skills", "projects", "certifications"):
        assert cv.section(name) == base.section(name)
    assert cv.contact == base.contact


def test_cv_only_sections_are_copied_as_written() -> None:
    cv = _cv()

    assert cv.section("research_interests") == ["Stochastic optimization", "Demand forecasting"]
    assert cv.section("coursework") == ["Linear Optimization, Time Series Analysis"]
    assert cv.section("publications") == ["S. Example. A Paper Title. Example Conference, 2026."]
    assert cv.section("talks") == ["A Talk Title. Example Workshop, 2026."]
    assert cv.section("research") == [
        "Graduate Research Assistant, Example Lab Jan 2025 - Present",
        "Built a queueing simulation in Python to compare staffing rules.",
    ]
    assert cv.section("references") == [
        "Dr. Example Advisor, Associate Professor, Example University, advisor@example.edu"
    ]


def test_the_thesis_keeps_its_title_degree_and_advisor() -> None:
    thesis = _cv().section("thesis")

    assert thesis[0] == "Inventory Policies Under Uncertain Lead Times"
    assert thesis[1] == (
        "M.S. in Business Analytics, Example University, 2026; Advisor: Dr. Example Advisor"
    )
    assert thesis[-1] == "Compared base-stock and (s, S) policies on simulated demand."


def test_awards_from_both_sources_are_listed_once() -> None:
    assert _cv().section("awards") == [
        "Dean's List, Example University, 2025",
        "Example Fellowship, 2026",
    ]


def test_an_empty_section_is_left_off() -> None:
    cv = build_cv(parse_text(RESUME), CvDetails())

    for name in ("research", "teaching", "publications", "thesis", "references"):
        assert name not in cv.sections


def test_no_details_gives_the_resume_back() -> None:
    base = parse_text(RESUME)

    assert build_cv(base, None).sections == base.sections


def test_every_line_on_the_cv_is_a_source_line() -> None:
    cv = _cv()
    sources = set(cv.raw_lines)

    for lines in cv.sections.values():
        for line in lines:
            assert line in sources


def test_research_and_teaching_bullets_are_the_ones_offered_for_rewriting() -> None:
    _, bullets = tailorable_bullets(_cv())

    assert "Built a queueing simulation in Python to compare staffing rules." in bullets
    assert "Led weekly lab sessions on regression for 40 students." in bullets
    # Printed exactly as written, never offered to a model.
    assert "Compared base-stock and (s, S) policies on simulated demand." not in bullets
    assert not any("Paper Title" in bullet for bullet in bullets)


def test_an_entry_line_leaves_no_separator_before_its_dates() -> None:
    from packages.tailor.dates import trailing_date

    split = trailing_date(_cv().section("research")[0])

    assert split == ("Graduate Research Assistant, Example Lab", "Jan 2025 - Present")


def test_dates_the_renderer_cannot_read_stay_after_a_comma() -> None:
    cv = build_cv(
        parse_text(RESUME),
        CvDetails(
            service=(CvEntry(title="Peer Reviewer", organization="Example Journal", dates="Fall"),)
        ),
    )

    assert cv.section("service") == ["Peer Reviewer, Example Journal, Fall"]


def test_entry_lines_read_as_entries() -> None:
    cv = _cv()

    assert classify(cv.section("research")[0]) is LineKind.ENTRY
    assert classify(cv.section("teaching")[0]) is LineKind.ENTRY


def test_the_example_file_lays_out_cleanly() -> None:
    details = load_cv_details(EXAMPLE)
    assert details is not None

    assert layout_warnings(details) == ()


def test_a_title_that_reads_as_a_sentence_is_warned_about() -> None:
    details = CvDetails(
        research=(CvEntry(title="Developed forecasting models for the lab every week"),)
    )

    warnings = layout_warnings(details)

    assert len(warnings) == 1
    assert "research.0.title" in warnings[0]


def test_a_bullet_that_reads_as_a_title_is_warned_about() -> None:
    details = CvDetails(teaching=(CvEntry(title="Teaching Assistant", bullets=("Statistics",)),))

    warnings = layout_warnings(details)

    assert len(warnings) == 1
    assert "teaching.0.bullets.0" in warnings[0]


def test_the_cv_order_starts_with_research() -> None:
    assert CV_SECTIONS.index("research_interests") < CV_SECTIONS.index("research")
    assert CV_SECTIONS.index("research") < CV_SECTIONS.index("experience")
    assert CV_SECTIONS.index("publications") < CV_SECTIONS.index("skills")


def _repo(name: str, **flags: object) -> SimpleNamespace:
    defaults = {"is_fork": False, "is_private": False, "include": None}
    return SimpleNamespace(name=name, **{**defaults, **flags})


def test_other_repositories_skip_forks_private_excluded_and_listed_projects() -> None:
    cv = _cv()
    repos = [
        _repo("demand-forecaster"),
        _repo("queue-sim"),
        _repo("someone-elses-lib", is_fork=True),
        _repo("secret-work", is_private=True),
        _repo("old-homework", include=False),
        _repo("route-planner"),
    ]

    kept = other_repositories(repos, cv)

    assert [repo.name for repo in kept] == ["queue-sim", "route-planner"]


def _dated(name: str, day: int | None, *, pinned: bool = False) -> SimpleNamespace:
    pushed = datetime(2026, 12, day, tzinfo=UTC) if day else None
    return SimpleNamespace(id=name, name=name, pushed_at=pushed, pinned=pinned)


def test_repositories_ranked_for_the_posting_come_first_and_none_is_lost() -> None:
    old, recent, undated, pinned, ranked = (
        _dated("old", 1),
        _dated("recent", 9),
        _dated("undated", None),
        _dated("pinned", 2, pinned=True),
        _dated("ranked", 3),
    )

    ordered = order_repositories([old, recent, undated, pinned, ranked], [ranked])

    assert [repo.name for repo in ordered] == ["ranked", "pinned", "recent", "old", "undated"]
