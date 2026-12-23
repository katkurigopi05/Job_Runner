"""The ATS layout: what a résumé parser can trip on is not in it. Fictional data."""

from __future__ import annotations

import io
import uuid

import pytest
from pypdf import PdfReader

from packages.core.config import Settings, get_settings
from packages.core.enums import ResumeLayout
from packages.core.models import Project, Resume
from packages.tailor.assemble import AssemblyOptions, assemble_html, render_resume
from packages.tailor.cache import tailoring_key
from packages.tailor.parse import ParsedResume, parse_resume
from packages.tailor.projects import LINK_ICON
from packages.tailor.publish import (
    house_options,
    layout_of,
    layout_stamps,
    picked_layout,
    reshapes_untouched,
    studio_options,
)
from packages.tailor.style import ResumeStyle, resume_css

RESUME = ParsedResume.model_validate(
    {
        "contact": {
            "name": "Wren Fixture",
            "email": "wren@example.com",
            "phone": "(555) 010-0100",
            "links": ["github.com/wren-fixture"],
        },
        "sections": {
            "summary": ["Engineer who builds pipelines."],
            "experience": [
                "Platform Engineer, Northwind Freight  Jan 2023 – May 2025",
                "Built a parcel scanner in Python.",
            ],
            "projects": ["Parcel Stream", "Built a Kafka consumer that replays scans."],
            "skills": ["Languages: Python, SQL"],
            "education": ["State University  Aug 2016 – May 2020"],
        },
    }
)
REPO = Project(
    id=uuid.UUID(int=1),
    candidate_id=uuid.UUID(int=2),
    source="github",
    name="kit",
    url="https://github.com/wren-fixture/kit",
    description="Helm charts",
    language="Python",
    topics_json=[],
    is_private=False,
)


@pytest.fixture
def options() -> AssemblyOptions:
    return studio_options([REPO], ResumeLayout.ATS)


def test_it_has_one_column_no_table_no_icon_and_nothing_in_the_margins(
    options: AssemblyOptions,
) -> None:
    printed = assemble_html(RESUME, [REPO], options) + resume_css(options.style)
    for unwanted in ("<table", "<img", "<svg", "column", "float", "@top", "@bottom", LINK_ICON):
        assert unwanted not in printed, unwanted


def test_its_text_is_what_a_person_would_type(options: AssemblyOptions) -> None:
    pdf = render_resume(RESUME, [REPO], options).pdf
    lines = PdfReader(io.BytesIO(pdf)).pages[0].extract_text().splitlines()
    assert lines[:2] == [
        "Wren Fixture",
        "wren@example.com | (555) 010-0100 | github.com/wren-fixture",
    ]
    headings = ["Summary", "Experience", "Projects", "Skills", "Education"]
    assert [line for line in lines if line in headings] == headings
    assert "Platform Engineer, Northwind Freight | Jan 2023 – May 2025" in lines
    assert any("https://github.com/wren-fixture/kit" in line for line in lines)
    assert list(parse_resume(pdf, "resume.pdf").sections) == [h.lower() for h in headings]


def test_the_standard_layout_is_the_template_and_the_default() -> None:
    settings = Settings(_env_file=None)
    assert house_options(settings) == house_options(settings, layout=ResumeLayout.STANDARD)
    assert resume_css(house_options(settings).style) == resume_css(ResumeStyle())
    assert assemble_html(RESUME, [REPO], house_options(settings)) == assemble_html(RESUME, [REPO])


def test_a_pick_outranks_the_setting_for_one_document() -> None:
    settings = Settings(resume_layout="compact", _env_file=None)
    assert house_options(settings).layout is ResumeLayout.COMPACT
    assert house_options(settings, layout=ResumeLayout.ATS).layout is ResumeLayout.ATS


def test_each_layout_has_its_own_cache_key(monkeypatch: pytest.MonkeyPatch) -> None:
    keys = set()
    for layout in ResumeLayout:
        monkeypatch.setattr(get_settings(), "resume_layout", layout)
        keys.add(
            tailoring_key(
                source_resume_id=uuid.UUID(int=1),
                content_hash="hash",
                projects=[],
                provider="stub",
                model=None,
            )
        )
        assert reshapes_untouched() is (layout is not ResumeLayout.STANDARD)
    assert len(keys) == len(ResumeLayout)


def test_a_stored_resume_says_its_layout_and_whether_it_was_picked() -> None:
    followed = Resume(parsed_json=layout_stamps(ResumeLayout.COMPACT, picked=False))
    picked = Resume(parsed_json=layout_stamps(ResumeLayout.ATS, picked=True))
    assert (layout_of(followed), picked_layout(followed)) == (ResumeLayout.COMPACT, None)
    assert (layout_of(picked), picked_layout(picked)) == (ResumeLayout.ATS, ResumeLayout.ATS)
    for older in (Resume(parsed_json={}), Resume(parsed_json={"resume_layout": "poster"})):
        assert layout_of(older) is None and picked_layout(older) is None
