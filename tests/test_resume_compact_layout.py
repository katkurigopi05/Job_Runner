"""The compact one-page layout (`RESUME_LAYOUT=compact`).

Owner, 2026-12-10: build the layout of a résumé prompt nine friends were placed
with. US Letter, Times New Roman at 8.4pt on 9.4pt leading, 0.55in side and
0.38in top and bottom margins, dates flush right, hyphens for dashes, one page,
and Education first: Header, Education, Summary, Skills, Experience, Projects,
Awards.

It is a second layout beside the template, never a change to it: the standard
style is still the template character for character (`test_resume_style.py`),
and its readable limits still refuse 8.4pt. Only a compact style may go that
small. Words never change; dashes are typography.
"""

from __future__ import annotations

import io

import pytest
from pydantic import ValidationError

from packages.core.config import Settings
from packages.core.enums import ResumeFont, ResumeLayout
from packages.tailor.assemble import (
    COMPACT_SECTIONS,
    SECTION_ORDER,
    AssemblyOptions,
    assemble_html,
    render_resume,
)
from packages.tailor.parse import parse_text
from packages.tailor.publish import assembly_options, house_options
from packages.tailor.style import COMPACT_STYLE, ResumeStyle, face_available, resume_css, uses_face

RESUME = """\
Jane Doe
jane@example.com | (555) 123-4567
SUMMARY
Data engineer who builds batch and streaming pipelines.
EXPERIENCE
Acme Corp Jan 2021 – Present
Python, Postgres
Built the nightly ingest in Python and cut its runtime in half.
Moved reporting from spreadsheets to Postgres views — used by four teams.
SKILLS
Languages: Python, SQL
EDUCATION
State University Aug 2016 – May 2020
Bachelor of Science in Computer Science
AWARDS
Dean's List 2019
"""


def _compact(**update: object) -> AssemblyOptions:
    settings = Settings(resume_layout="compact", _env_file=None, **update)
    return house_options(settings)


# --------------------------------------------------------------------------
# The style
# --------------------------------------------------------------------------


def test_the_compact_style_is_the_prompts_numbers() -> None:
    assert COMPACT_STYLE.font is ResumeFont.TIMES
    assert COMPACT_STYLE.body_pt == 8.4
    assert COMPACT_STYLE.line_height == pytest.approx(9.4 / 8.4, abs=0.005)
    assert COMPACT_STYLE.margin_in == 0.55
    assert COMPACT_STYLE.margin_top_bottom_in == 0.38
    assert COMPACT_STYLE.dates_flush_right is True

    css = resume_css(COMPACT_STYLE)
    assert "@page { size: Letter; margin: 0.38in 0.55in; }" in css
    assert "font-size: 8.4pt" in css
    assert '"Times New Roman"' in css


def test_only_a_compact_style_goes_below_the_readable_limits() -> None:
    with pytest.raises(ValidationError):
        ResumeStyle(body_pt=8.4)
    with pytest.raises(ValidationError):
        ResumeStyle(margin_top_bottom_in=0.38)
    ResumeStyle(compact=True, body_pt=8.4, line_height=1.12, margin_top_bottom_in=0.38)
    with pytest.raises(ValidationError):
        ResumeStyle(compact=True, body_pt=7.5)


def test_dates_flush_right_is_the_compact_styles_alone() -> None:
    assert "margin-left: auto" not in resume_css(ResumeStyle())
    assert "margin-left: auto" in resume_css(COMPACT_STYLE)
    assert "float" not in resume_css(COMPACT_STYLE)


# --------------------------------------------------------------------------
# The order and the dashes
# --------------------------------------------------------------------------


def test_compact_puts_education_first_and_drops_no_section() -> None:
    assert COMPACT_SECTIONS[:6] == (
        "education",
        "summary",
        "skills",
        "experience",
        "projects",
        "awards",
    )
    assert set(COMPACT_SECTIONS) == set(SECTION_ORDER)


def test_sections_are_set_in_the_compact_order() -> None:
    body = assemble_html(parse_text(RESUME), None, _compact())
    headings = [body.index(f"<h2>{title}</h2>") for title in ("Education", "Summary", "Skills")]
    assert headings == sorted(headings)
    assert body.index("<h2>Skills</h2>") < body.index("<h2>Experience</h2>")
    assert body.index("<h2>Experience</h2>") < body.index("<h2>Awards</h2>")


def test_plain_dashes_set_hyphens_and_keep_every_word() -> None:
    parsed = parse_text(RESUME)
    standard = assemble_html(parsed, None, AssemblyOptions())
    plain = assemble_html(parsed, None, AssemblyOptions(plain_dashes=True))

    assert "–" in standard and "—" in standard
    assert "–" not in plain and "—" not in plain
    assert "Jan 2021 - Present" in plain
    assert "Postgres views - used by four teams" in plain
    assert plain.count("entry-date") == standard.count("entry-date")
    assert plain == standard.replace("–", "-").replace("—", "-")


def test_the_compact_layout_sets_plain_dashes() -> None:
    body = assemble_html(parse_text(RESUME), None, _compact())
    assert "–" not in body and "—" not in body


# --------------------------------------------------------------------------
# The setting
# --------------------------------------------------------------------------


def test_the_standard_layout_is_still_the_default() -> None:
    options = house_options(Settings(_env_file=None))

    assert options.style == ResumeStyle()
    assert options.sections == SECTION_ORDER
    assert options.plain_dashes is False


def test_the_compact_layout_is_a_setting() -> None:
    options = _compact(resume_max_pages=2)

    assert options.style == COMPACT_STYLE
    assert options.sections == COMPACT_SECTIONS
    assert options.plain_dashes is True
    assert options.max_pages == 1, "compact is one page whatever RESUME_MAX_PAGES says"
    assert options.fit is True


def test_a_face_the_owner_chose_outranks_the_compact_face() -> None:
    assert _compact(resume_font="georgia").style.font is ResumeFont.GEORGIA
    assert _compact().style.font is ResumeFont.TIMES


def test_tailoring_takes_the_compact_layout_from_settings() -> None:
    settings = Settings(resume_layout=ResumeLayout.COMPACT, _env_file=None)

    options = assembly_options(parse_text(RESUME), settings=settings)

    assert options.sections == COMPACT_SECTIONS
    assert options.style == COMPACT_STYLE


# --------------------------------------------------------------------------
# The rendered page
# --------------------------------------------------------------------------


def _text_starts(pdf: bytes, needle: str) -> list[float]:
    """The x position of every run of text on page 1 that contains `needle`."""
    from pypdf import PdfReader

    found: list[float] = []

    def visit(text, cm, tm, *_):
        if needle in text:
            found.append(cm[0] * tm[4] + cm[4])

    PdfReader(io.BytesIO(pdf)).pages[0].extract_text(visitor_text=visit)
    return found


@pytest.mark.skipif(not face_available(ResumeFont.TIMES), reason="Times New Roman not installed")
def test_a_compact_resume_is_one_page_of_times_with_dates_at_the_right() -> None:
    rendered = render_resume(parse_text(RESUME), None, _compact())

    assert rendered.pages == 1
    assert uses_face(rendered.pdf, ResumeFont.TIMES)
    page_right = 8.5 * 72 - 0.55 * 72
    (date_x,) = _text_starts(rendered.pdf, "Jan 2021 - Present")
    (name_x,) = _text_starts(rendered.pdf, "Acme Corp")
    assert name_x == pytest.approx(0.55 * 72, abs=0.5), "the side margin is 0.55in exactly"
    assert date_x > page_right - 110, "the date sits against the right margin"


def test_a_compact_resume_that_runs_over_is_reported_and_not_squeezed() -> None:
    """Compact is already the prompt's own numbers, below the ordinary floor.
    What would get it onto one page is cutting, which is the owner's call."""
    long_resume = RESUME.replace(
        "SKILLS",
        "\n".join(
            f"Shipped part {n} of the ingest path and measured what it cost." for n in range(90)
        )
        + "\nSKILLS",
    )

    rendered = render_resume(parse_text(long_resume), None, _compact())

    assert rendered.pages == 2
    assert rendered.style.body_pt == COMPACT_STYLE.body_pt
    assert rendered.style.margin_in == COMPACT_STYLE.margin_in
    assert rendered.note is not None
    assert "compact layout's 8.4pt" in rendered.note
    assert "9.5pt" not in rendered.note
    assert "Cutting is the owner's call." in rendered.note
