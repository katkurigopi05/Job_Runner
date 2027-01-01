"""A résumé's city, and a project's web address, on every copy the app makes.

Owner, 2026-12-31: the one-page résumés carry a city first on the contact line
and each project's repository address beside its tools. A copy tailored for a
posting is rendered from the stored form, which had no place for a city and
set a tools line with an address in bold, as though it named a project.
"""

from __future__ import annotations

import io

import pytest
from docx import Document

from packages.core.config import Settings
from packages.core.schemas import ResumeContactEdit
from packages.tailor.assemble import COMPACT_SECTIONS, assemble_html, render_resume
from packages.tailor.bullets import LineKind, classify, split_address
from packages.tailor.cover import source_text
from packages.tailor.docx_export import render_docx
from packages.tailor.edit import apply_edit
from packages.tailor.guard import SourceCorpus, _opens_a_project
from packages.tailor.layout import section_headings
from packages.tailor.one_page import select_for_one_page
from packages.tailor.parse import Contact, parse_text
from packages.tailor.publish import house_options
from packages.tailor.technologies import inventory

STACK = "Python, FastAPI, PostgreSQL"
ADDRESS = "github.com/jane-doe/atlas_search"
RESUME = f"""\
Jane Doe
Dublin, CA · (555) 123-4567 · jane@example.com · github.com/jane-doe
EDUCATION
State University Hayward, CA
Bachelor of Science in Computer Science Aug 2016 – May 2020
PROJECTS
Atlas — Search Service
{STACK}  |  {ADDRESS}
Built a search service in Python that answers 40 queries a second.
Ledger — Billing Jobs
Python, Docker  |  github.com/jane-doe/ledger
Moved 12 nightly billing jobs into Docker.
SKILLS
Languages: Python, SQL
Tools: FastAPI, PostgreSQL, Docker
CERTIFICATIONS
Cloud Associate, Sep 2026
"""


def _options(layout: str = "compact", **update: object):
    chosen = house_options(Settings(resume_layout=layout, _env_file=None))
    return chosen.model_copy(
        update={"include_projects": False, "replace_source_projects": False, **update}
    )


# --------------------------------------------------------------------------
# The city
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "city"),
    [
        ("Dublin, CA · (555) 123-4567 · jane@example.com", "Dublin, CA"),
        ("jane@example.com | (555) 123-4567 | San Francisco, CA 94105", "San Francisco, CA 94105"),
        ("Hyderabad, India • jane@example.com", "Hyderabad, India"),
        ("jane@example.com | (555) 123-4567", None),
    ],
)
def test_the_city_is_read_from_the_contact_line(line: str, city: str | None) -> None:
    parsed = parse_text(f"Jane Doe\n{line}\nSKILLS\nPython")
    assert parsed.contact.location == city
    assert parsed.contact.name == "Jane Doe"


def test_a_degree_after_the_name_is_not_a_city() -> None:
    parsed = parse_text("Jane Doe, MD\njane@example.com\nSKILLS\nPython")
    assert parsed.contact.location is None


def test_a_schools_city_is_not_the_owners() -> None:
    parsed = parse_text("Jane Doe\njane@example.com\nEDUCATION\nState University Hayward, CA")
    assert parsed.contact.location is None


@pytest.mark.parametrize("layout", ["standard", "compact", "ats"])
def test_the_city_comes_first_in_every_layout(layout: str) -> None:
    body = assemble_html(parse_text(RESUME), None, _options(layout))
    line = body[body.index("class='contact'") : body.index("</header>")]
    assert line.index("Dublin, CA") < line.index("(555) 123-4567")
    assert line.index("Dublin, CA") < line.index("jane@example.com")


def test_compact_sets_the_phone_before_the_email() -> None:
    line = assemble_html(parse_text(RESUME), None, _options())
    assert line.index("(555) 123-4567") < line.index("mailto:")
    template = assemble_html(parse_text(RESUME), None, _options("standard"))
    assert template.index("mailto:") < template.index("(555) 123-4567")


def test_a_resume_with_no_city_prints_none() -> None:
    parsed = parse_text(RESUME.replace("Dublin, CA · ", ""))
    body = assemble_html(parsed, None, _options())
    assert "<div class='contact'>(555) 123-4567" in body


def test_an_edit_keeps_the_city_and_can_clear_it() -> None:
    parsed = parse_text(RESUME)
    sent = ResumeContactEdit(name="Jane Doe", location="Oakland, CA")
    edited = apply_edit(
        parsed, contact=Contact.model_validate(sent.model_dump()), sections=parsed.sections
    )
    assert edited.contact.location == "Oakland, CA"
    assert "Oakland, CA" in edited.raw_lines
    assert parsed.contact.location == "Dublin, CA"

    cleared = apply_edit(parsed, contact=Contact(name="Jane Doe"), sections=parsed.sections)
    assert cleared.contact.location is None
    assert "Dublin, CA" not in cleared.raw_lines


def test_a_cover_letter_is_written_without_the_city() -> None:
    """A remote model is not told where the owner lives. A name, an email and a
    phone are masked on the way out (`llm.privacy`); a city is not."""
    parsed = parse_text(RESUME)
    sent = source_text(parsed)
    assert "Dublin" not in sent
    assert "State University Hayward, CA" in sent
    assert source_text(parse_text(RESUME.replace("Dublin, CA · ", ""))) == sent.replace(
        " · ", "", 1
    )


def test_a_stored_resume_from_before_the_field_still_loads() -> None:
    assert Contact.model_validate({"name": "Jane Doe", "links": []}).location is None


# --------------------------------------------------------------------------
# A project's address
# --------------------------------------------------------------------------


def test_a_tools_line_with_an_address_is_not_a_project_name() -> None:
    line = f"{STACK}  |  {ADDRESS}"
    assert split_address(line) == (STACK, ADDRESS)
    assert classify(line) is LineKind.META
    assert classify(f"Atlas — Search Service | {ADDRESS}") is LineKind.ENTRY
    assert split_address(f"Moved the docs to {ADDRESS}") is None


def test_an_address_alone_or_on_another_site_is_left_as_it_was() -> None:
    assert split_address(ADDRESS) is None
    assert split_address("Python, SQL | example.com/a/b") is None


@pytest.mark.parametrize("layout", ["standard", "compact", "ats"])
def test_the_address_is_a_link_on_the_tools_line(layout: str) -> None:
    body = assemble_html(parse_text(RESUME), None, _options(layout))
    assert f'<a class="project-link" href="https://{ADDRESS}">{ADDRESS}</a>' in body
    for stack in (STACK, "Python, Docker"):
        line = next(part for part in body.split("\n") if stack in part and "project-link" in part)
        assert line.startswith("<p class='entry-meta'>"), line
        assert "entry-name" not in line


def test_an_address_does_not_open_a_second_project() -> None:
    parsed = parse_text(RESUME)
    lines = parsed.section("projects")
    listed = inventory(parsed)
    opened = [line for line in lines if _opens_a_project(line, listed, after_title=False)]
    assert opened == ["Atlas — Search Service", "Ledger — Billing Jobs"]
    unlisted = "Ruby, Sidekiq | github.com/jane-doe/ledger"
    assert not _opens_a_project(unlisted, listed, after_title=True)


def test_each_bullet_still_answers_to_its_own_project() -> None:
    with_addresses = SourceCorpus.from_resume(parse_text(RESUME))
    plain = parse_text("\n".join(line.split("  |  ")[0] for line in RESUME.splitlines()))
    assert len(with_addresses.items) == len(SourceCorpus.from_resume(plain).items)


def test_the_address_adds_no_technology() -> None:
    terms = inventory(parse_text(RESUME))
    assert {"python", "fastapi", "postgresql"} <= terms
    assert not {term for term in terms if "jane" in term or "atlas" in term or "github" in term}


def test_a_project_left_off_takes_its_address_with_it() -> None:
    calls: list[int] = []

    def render(resume, projects, options):  # type: ignore[no-untyped-def]
        rendered = render_resume(resume, projects, options)
        calls.append(rendered.pages)
        return rendered

    page = select_for_one_page(parse_text(RESUME), [], _options(), asked=("python",), render=render)
    assert page.rendered.pages == 1
    assert page.left_off == ()
    assert len([line for line in page.resume.section("projects") if split_address(line)]) == 2


def test_the_page_reads_back_with_its_city_and_addresses() -> None:
    from packages.tailor.parse import parse_resume

    pdf = render_resume(parse_text(RESUME), None, _options()).pdf
    again = parse_resume(pdf, "resume.pdf")
    assert again.contact.location == "Dublin, CA"
    assert any(ADDRESS in line for line in again.section("projects"))
    # A project's address is not one of the owner's own links.
    assert again.contact.links == ["github.com/jane-doe"]
    listed = inventory(again)
    tools = [line for line in again.section("projects") if line.startswith("Python")]
    assert len(tools) == 2
    assert not any(_opens_a_project(line, listed, after_title=True) for line in tools)


# --------------------------------------------------------------------------
# The order, and the other ways out
# --------------------------------------------------------------------------


def test_the_one_page_layout_follows_the_owners_order() -> None:
    assert COMPACT_SECTIONS[:5] == ("summary", "education", "experience", "projects", "skills")
    body = assemble_html(parse_text(RESUME), None, _options())
    titles = ("Education", "Projects", "Technical Skills", "Certifications")
    found = [body.index(f"<h2>{title}</h2>") for title in titles]
    assert found == sorted(found)
    assert "<h2>Skills</h2>" in assemble_html(parse_text(RESUME), None, _options("standard"))


def test_the_page_check_knows_every_heading_a_layout_prints() -> None:
    """A heading it does not know is never reported as stranded at a page's end."""
    known = section_headings(parse_text(RESUME).sections)
    assert {"skills", "technical skills"} <= known


def test_the_word_copy_has_the_city_and_the_address() -> None:
    document = Document(io.BytesIO(render_docx(parse_text(RESUME))))
    lines = [paragraph.text for paragraph in document.paragraphs]
    assert lines[1].startswith("Dublin, CA | ")
    tools = next(p for p in document.paragraphs if ADDRESS in p.text)
    assert not any(run.bold for run in tools.runs)
