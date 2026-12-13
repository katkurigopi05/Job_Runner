"""Rendering the academic CV: every section, in the CV's order, nothing cut.

A CV is as long as it is. These read the rendered PDF back with the same
extractor the résumé's round-trip tests use, because the PDF is what an
employer's parser receives.
"""

from __future__ import annotations

import io

from pypdf import PdfReader

from packages.core.models import Project
from packages.tailor.assemble import render_resume
from packages.tailor.cv import REPOSITORIES_HEADING, build_cv, cv_options
from packages.tailor.cv_details import CvDetails, CvEntry
from packages.tailor.parse import parse_text

RESUME = """Sam Example
sam@example.com
Summary
Analytics graduate student working on forecasting and optimization.
Education
Master of Science in Business Analytics, Example University, Jan 2025 - Dec 2026
Skills
Python, SQL, R
Projects
Demand Forecaster [GitHub]
Built a weekly demand forecast in Python with statsmodels.
"""


def _text(pdf: bytes) -> str:
    reader = PdfReader(io.BytesIO(pdf))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def _squashed(text: str) -> str:
    return " ".join(text.split()).casefold()


def _repo(name: str, description: str) -> Project:
    return Project(
        name=name,
        url=f"https://github.com/example/{name}",
        description=description,
        language="Python",
        topics_json=[],
        is_private=False,
        is_fork=False,
    )


def _details(appointments: int = 1) -> CvDetails:
    return CvDetails(
        research_interests=("Stochastic optimization",),
        research=tuple(
            CvEntry(
                title=f"Research Assistant {index}",
                organization="Example Lab",
                dates="Jan 2025 - Present",
                bullets=(
                    f"Built simulation model number {index} in Python for staffing rules.",
                    f"Wrote cleaning scripts for survey wave {index} of the lab study.",
                ),
            )
            for index in range(1, appointments + 1)
        ),
        teaching=(
            CvEntry(
                title="Teaching Assistant",
                organization="Example University",
                bullets=("Led weekly lab sessions on regression for 40 students.",),
            ),
        ),
        publications=("S. Example. A Paper Title. Example Conference, 2026.",),
    )


def test_every_cv_section_is_printed_in_order() -> None:
    cv = build_cv(parse_text(RESUME), _details())
    repos = [_repo("queue-sim", "A queueing simulator for staffing studies.")]

    text = _squashed(_text(render_resume(cv, repos, cv_options()).pdf))

    order = [
        "research interests",
        "education",
        "research experience",
        "teaching experience",
        "projects",
        REPOSITORIES_HEADING.casefold(),
        "publications",
        "skills",
    ]
    positions = [text.index(heading) for heading in order]
    assert positions == sorted(positions)


def test_the_resume_projects_come_before_the_other_repositories() -> None:
    cv = build_cv(parse_text(RESUME), _details())
    repos = [_repo("queue-sim", "A queueing simulator for staffing studies.")]

    text = _squashed(_text(render_resume(cv, repos, cv_options()).pdf))

    assert text.index("demand forecaster") < text.index("queue-sim")
    assert "selected project experience" not in text


def test_a_long_cv_runs_to_more_pages_and_drops_nothing() -> None:
    cv = build_cv(parse_text(RESUME), _details(appointments=12))

    rendered = render_resume(cv, [], cv_options())
    text = _squashed(_text(rendered.pdf))

    assert rendered.pages >= 2
    for index in range(1, 13):
        assert f"simulation model number {index} in python" in text
        assert f"survey wave {index} of the lab study" in text


def test_the_resume_layout_still_prints_repositories_first() -> None:
    from packages.tailor.assemble import AssemblyOptions

    resume = parse_text(RESUME)
    repos = [_repo("queue-sim", "A queueing simulator for staffing studies.")]

    text = _squashed(
        _text(render_resume(resume, repos, AssemblyOptions(replace_source_projects=False)).pdf)
    )

    assert text.index("queue-sim") < text.index("demand forecaster")
    assert "selected project experience" in text
