"""What goes on a one-page compact résumé (`packages/tailor/one_page.py`).

Owner, 2026-12-10, from the résumé prompt nine friends were placed with: a
Skills block of at most four rows, written "Python (pandas, NumPy)", the
posting's key terms in bold, and one page.

What holds it to §2.1: nothing here writes a word. Skills rows are kept or
left off whole, a Python-only library moves beside Python and keeps its
spelling, bold is typography, and a project is left off whole. What was left
off is said in the note, because cutting is the owner's call and the owner
has to be able to see it was made.
"""

from __future__ import annotations

import html
import re

import pytest

from packages.core.config import Settings
from packages.tailor.assemble import AssemblyOptions, assemble_html, render_resume
from packages.tailor.one_page import (
    MAX_SKILL_ROWS,
    MIN_PROJECTS,
    compact_skills,
    select_for_one_page,
)
from packages.tailor.parse import ParsedResume, parse_text
from packages.tailor.publish import house_options

SKILLS = """\
SKILLS
Languages: Python, Java, SQL, Rust
Data & Tools: pandas, NumPy, Docker, pytest
Cloud: AWS, Snowflake
Web: React, FastAPI
Big Data: Apache Spark (PySpark), Hadoop
Visualization: Tableau, Power BI
"""


def _project(number: int, stack: str, bullets: int = 3) -> str:
    lines = "\n".join(
        f"Built part {number}.{n} of the {stack.split(',')[0]} service and measured what it cost."
        for n in range(bullets)
    )
    return f"Project {number} — Service Number {number}   [GitHub]\n{stack}\n{lines}\n"


def _resume(projects: str) -> ParsedResume:
    return parse_text(
        "Jane Doe\njane@example.com | (555) 123-4567\n"
        "SUMMARY\nData engineer who builds batch pipelines in Python and Snowflake.\n"
        + SKILLS
        + "PROJECTS\n"
        + projects
        + "EDUCATION\nState University Aug 2016 – May 2020\n"
        "Bachelor of Science in Computer Science\n"
    )


def _compact(**update: object) -> AssemblyOptions:
    options = house_options(Settings(resume_layout="compact", _env_file=None))
    return options.model_copy(update=update)


def _text(body: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", body))


# --------------------------------------------------------------------------
# The Skills block
# --------------------------------------------------------------------------


def test_python_libraries_are_written_beside_python() -> None:
    rows, _left_off = compact_skills(SKILLS.splitlines()[1:], asked=())

    assert rows[0] == "Languages: Python (pandas, NumPy, pytest), Java, SQL, Rust"
    assert rows[1] == "Data & Tools: Docker"


def test_no_row_is_paired_without_python_on_it() -> None:
    lines = ["Languages: Java, Go", "Data: pandas, NumPy"]

    rows, _ = compact_skills(lines, asked=())

    assert rows == lines


def test_a_python_that_already_has_brackets_is_left_alone() -> None:
    lines = ["Languages: Python (FastAPI), Java", "Data: pandas, NumPy"]

    rows, _ = compact_skills(lines, asked=())

    assert rows == lines


def test_a_library_inside_brackets_is_not_moved() -> None:
    lines = ["Languages: Python, Java", "ML: PyTorch (pandas, NumPy), XGBoost"]

    rows, _ = compact_skills(lines, asked=())

    assert rows == lines


def test_at_most_four_rows_the_posting_draws_on_most_in_the_owners_order() -> None:
    lines = SKILLS.splitlines()[1:]

    rows, left_off = compact_skills(lines, asked=("tableau", "powerbi", "spark", "aws", "python"))

    assert len(rows) == MAX_SKILL_ROWS
    assert [row.split(":")[0] for row in rows] == [
        "Languages",
        "Cloud",
        "Big Data",
        "Visualization",
    ]
    assert left_off == ("Data & Tools", "Web")


def test_with_nothing_asked_the_first_four_rows_stay() -> None:
    rows, left_off = compact_skills(SKILLS.splitlines()[1:], asked=())

    assert [row.split(":")[0] for row in rows] == ["Languages", "Data & Tools", "Cloud", "Web"]
    assert left_off == ("Big Data", "Visualization")


def test_compacting_skills_writes_no_skill_it_was_not_given() -> None:
    lines = SKILLS.splitlines()[1:]

    rows, _ = compact_skills(lines, asked=("python", "react"))

    given = set(re.findall(r"[\w.+#]+", " ".join(lines)))
    assert set(re.findall(r"[\w.+#]+", " ".join(rows))) <= given


# --------------------------------------------------------------------------
# Bold key terms
# --------------------------------------------------------------------------


def test_the_postings_skills_are_bold_in_the_resumes_own_spelling() -> None:
    resume = _resume(
        _project(1, "Rust, Postgres, Docker", bullets=0)
        + ("Wrote a Postgres schema in Rust that rejects unbalanced entries.\n")
    )

    body = assemble_html(resume, None, _compact(emphasis=("postgresql", "rust")))

    assert "Wrote a <strong>Postgres</strong> schema in <strong>Rust</strong> that" in body


def test_bold_is_on_bullets_and_the_summary_only() -> None:
    resume = _resume(_project(1, "Rust, Postgres, Docker"))

    body = assemble_html(resume, None, _compact(emphasis=("python", "rust", "snowflake")))

    assert "pipelines in <strong>Python</strong> and <strong>Snowflake</strong>." in body
    assert "<strong>Languages:</strong> Python" in body, "a Skills row is not bolded"
    assert "<strong>Rust</strong>, Postgres" not in body, "nor a stack line"


def test_a_bullet_gets_at_most_three_bold_terms_each_once() -> None:
    resume = _resume(
        _project(1, "Rust, Postgres, Docker", bullets=0)
        + "Moved Python, Java, SQL and Rust jobs to Docker, then Python again.\n"
    )

    body = assemble_html(
        resume, None, _compact(emphasis=("python", "java", "sql", "rust", "docker"))
    )
    (bullet,) = [line for line in body.splitlines() if "Moved" in line]

    assert bullet.count("<strong>") == 3
    assert bullet.count("<strong>Python</strong>") == 1


def test_bold_never_splits_a_hyphenated_name() -> None:
    resume = _resume(
        _project(1, "Rust, Postgres, Docker", bullets=0)
        + "Wrote T-SQL triggers, then moved the SQL reports to Postgres.\n"
    )

    body = assemble_html(resume, None, _compact(emphasis=("sql",)))

    assert "T-SQL triggers" in body
    assert "the <strong>SQL</strong> reports" in body


def test_bold_changes_no_word() -> None:
    resume = _resume(_project(1, "Rust, Postgres, Docker") + _project(2, "Snowflake, SQL, dbt"))

    plain = assemble_html(resume, None, _compact())
    bold = assemble_html(resume, None, _compact(emphasis=("rust", "snowflake", "python")))

    assert bold != plain
    assert _text(bold) == _text(plain)


def test_the_standard_layout_bolds_nothing() -> None:
    resume = _resume(_project(1, "Rust, Postgres, Docker"))

    assert "<strong>Rust</strong>" not in assemble_html(resume, None, AssemblyOptions())


# --------------------------------------------------------------------------
# One page
# --------------------------------------------------------------------------


def _many_projects() -> ParsedResume:
    stacks = [
        "Rust, Postgres, Docker",
        "Snowflake, SQL, dbt",
        "React, TypeScript, Node.js",
        "Tableau, Power BI, Excel",
        "Java, Kafka, Kubernetes",
        "Go, Redis, gRPC",
        "Swift, iOS, Xcode",
        "Hadoop, Hive, Pig",
    ]
    return _resume("".join(_project(n, stack, bullets=4) for n, stack in enumerate(stacks, 1)))


def test_a_resume_that_fits_has_nothing_left_off() -> None:
    resume = _resume(_project(1, "Rust, Postgres, Docker") + _project(2, "Snowflake, SQL, dbt"))

    page = select_for_one_page(resume, None, _compact(), asked=(), render=render_resume)

    assert page.rendered.pages == 1
    assert page.left_off == ()
    assert page.resume.sections["projects"] == resume.sections["projects"]


def test_projects_the_posting_draws_on_least_are_left_off_until_one_page() -> None:
    resume = _many_projects()
    assert render_resume(resume, None, _compact()).pages > 1

    page = select_for_one_page(
        resume, None, _compact(), asked=("kafka", "kubernetes", "snowflake"), render=render_resume
    )

    assert page.rendered.pages == 1
    kept = "\n".join(page.resume.sections["projects"])
    assert "Project 5 —" in kept and "Project 2 —" in kept, "the asked-for projects stay"
    assert page.left_off, "something had to go"
    assert all(title.startswith("Project ") for title in page.left_off)
    assert "Project 8 — Service Number 8" in page.left_off, "ties go from the bottom"
    assert page.rendered.note is not None
    assert "Left off to fit one page: " in page.rendered.note


def test_what_is_kept_is_word_for_word_the_source() -> None:
    resume = _many_projects()

    page = select_for_one_page(resume, None, _compact(), asked=("kafka",), render=render_resume)

    source = resume.sections["projects"]
    kept = page.resume.sections["projects"]
    assert all(line in source for line in kept)
    assert page.resume.raw_lines == resume.raw_lines, "the guard's sources are untouched"
    assert resume.sections["projects"] == source, "the input is not mutated"


def test_a_smaller_project_goes_back_on_when_a_large_one_made_room() -> None:
    """Taken off in order, the large project is what makes the page fit, and
    the small one taken off before it fits again in the room that left."""
    big = "\n".join(
        f"Built part {n} of the ingest path and measured what it cost." for n in range(40)
    )
    resume = _resume(
        _project(1, "Kafka, Kubernetes, Docker")
        + _project(2, "Kafka, Snowflake, SQL")
        + f"Project 3 — Big Service   [GitHub]\nRust, Postgres, Docker\n{big}\n"
        + _project(4, "Go, Redis, gRPC")
    )

    page = select_for_one_page(
        resume, None, _compact(), asked=("kafka", "kubernetes"), render=render_resume
    )

    assert page.rendered.pages == 1
    assert page.left_off == ("Project 3 — Big Service",)
    assert "Project 4 — Service Number 4   [GitHub]" in page.resume.sections["projects"]


def test_never_fewer_than_two_projects_and_a_spill_is_said() -> None:
    long_bullets = "\n".join(
        f"Built part {n} of the ingest path and measured what it cost, twice, carefully."
        for n in range(40)
    )
    resume = _resume(
        f"Project 1 — Big One   [GitHub]\nRust, Postgres, Docker\n{long_bullets}\n"
        f"Project 2 — Big Two   [GitHub]\nSnowflake, SQL, dbt\n{long_bullets}\n"
        + _project(3, "Go, Redis, gRPC")
    )

    page = select_for_one_page(resume, None, _compact(), asked=(), render=render_resume)

    titles = [line for line in page.resume.sections["projects"] if "[GitHub]" in line]
    assert len(titles) == MIN_PROJECTS
    assert page.rendered.pages > 1
    assert page.rendered.note is not None
    assert "Project 3 — Service Number 3" in page.rendered.note
    assert "Cutting is the owner's call." in page.rendered.note


def test_skills_rows_left_off_are_said() -> None:
    resume = _resume(_project(1, "Rust, Postgres, Docker"))

    page = select_for_one_page(resume, None, _compact(), asked=(), render=render_resume)

    assert len(page.resume.sections["skills"]) == MAX_SKILL_ROWS
    assert page.rendered.note is not None
    assert "Skills rows left off: Big Data, Visualization." in page.rendered.note


@pytest.mark.parametrize("pages", [1, 2])
def test_the_render_it_is_given_is_the_one_it_uses(pages: int) -> None:
    """`publish` passes its own `render_resume`, which tests replace."""
    from packages.tailor.style import Rendered, ResumeStyle

    calls: list[ParsedResume] = []

    def render(resume, projects, options):
        calls.append(resume)
        return Rendered(pdf=b"%PDF", style=ResumeStyle(), pages=pages, pages_before=pages)

    page = select_for_one_page(_many_projects(), None, _compact(), asked=(), render=render)

    assert calls
    assert page.rendered.pages == pages


# --------------------------------------------------------------------------
# Publishing stores what was rendered
# --------------------------------------------------------------------------


async def _candidate(db_session):
    import uuid

    from packages.core.models import Candidate, User

    suffix = uuid.uuid4().hex[:8]
    user = User(email=f"o-{suffix}@example.com")
    db_session.add(user)
    await db_session.flush()
    candidate = Candidate(user_id=user.id, name="Owner", email=f"c-{suffix}@example.com")
    db_session.add(candidate)
    await db_session.flush()
    return candidate


@pytest.mark.asyncio
async def test_publishing_compact_stores_the_one_page_it_rendered(db_session, monkeypatch) -> None:
    """`parsed_json` is "the parsed form of what was rendered": a project left
    off the page is left off the stored résumé too, so an edit at review and
    the PDF an employer receives are the same document."""
    from packages.tailor import publish as publish_mod
    from packages.tailor.rewrite import TailorResult
    from packages.tailor.style import Rendered, ResumeStyle

    seen: list[tuple[str, ...]] = []

    def render(resume, projects, options):
        seen.append(options.emphasis)
        titles = [line for line in resume.sections.get("projects", []) if "[GitHub]" in line]
        pages = 1 if len(titles) <= 3 else 2
        return Rendered(pdf=b"%PDF-1.4", style=ResumeStyle(), pages=pages, pages_before=pages)

    monkeypatch.setattr(publish_mod, "render_resume", render)
    candidate = await _candidate(db_session)
    parsed = _many_projects()

    published = await publish_mod.publish_tailored(
        db_session,
        candidate_id=candidate.id,
        parsed=parsed,
        result=TailorResult(bullets=[]),
        posting_text="Requirements: 3+ years of Kafka and Kubernetes. Snowflake preferred.",
        options=_compact(),
    )

    assert published is not None
    stored = ParsedResume.model_validate(published.parsed_json)
    titles = [line for line in stored.sections["projects"] if "[GitHub]" in line]
    assert len(titles) == 3
    assert any("Project 5" in title for title in titles)
    assert stored.raw_lines == parsed.raw_lines
    assert len(stored.sections["skills"]) == MAX_SKILL_ROWS
    note = published.parsed_json[publish_mod.STYLE_STAMP]["note"]
    assert "Left off to fit one page: " in note
    assert {"kafka", "kubernetes"} <= set(seen[-1]), "the posting's skills are bolded"


@pytest.mark.asyncio
async def test_publishing_standard_renders_once_and_trims_nothing(db_session, monkeypatch) -> None:
    from packages.tailor import publish as publish_mod
    from packages.tailor.rewrite import TailorResult
    from packages.tailor.style import Rendered, ResumeStyle

    calls: list[AssemblyOptions] = []

    def render(resume, projects, options):
        calls.append(options)
        return Rendered(pdf=b"%PDF-1.4", style=ResumeStyle(), pages=3, pages_before=3)

    monkeypatch.setattr(publish_mod, "render_resume", render)
    candidate = await _candidate(db_session)
    parsed = _many_projects()

    published = await publish_mod.publish_tailored(
        db_session,
        candidate_id=candidate.id,
        parsed=parsed,
        result=TailorResult(bullets=[]),
        posting_text="Requirements: Kafka.",
        options=AssemblyOptions(),
    )

    assert published is not None
    assert len(calls) == 1 and calls[0].emphasis == ()
    stored = ParsedResume.model_validate(published.parsed_json)
    assert stored.sections["projects"] == parsed.sections["projects"]


# --------------------------------------------------------------------------
# The cache
# --------------------------------------------------------------------------


def _key() -> str | None:
    import uuid

    from packages.tailor.cache import tailoring_key

    return tailoring_key(
        source_resume_id=uuid.UUID(int=1),
        content_hash="posting-hash",
        projects=None,
        provider="stub",
        model=None,
    )


def test_a_compact_tailoring_is_not_served_in_the_standard_layout(monkeypatch) -> None:
    """A cached document is the PDF as it was set. Switching layout has to
    miss, or the owner keeps receiving three-page résumés after choosing one."""
    from packages.core.config import get_settings

    standard = _key()
    monkeypatch.setenv("RESUME_LAYOUT", "compact")
    get_settings.cache_clear()
    try:
        compact = _key()
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()

    assert compact != standard
    assert _key() == standard, "the standard key is the key from before compact existed"


# --------------------------------------------------------------------------
# Reading the page back
# --------------------------------------------------------------------------


def test_a_one_page_pdf_is_held_to_the_page_it_was_rendered_from() -> None:
    """A targeted document is read back before it is attached. Held to the
    whole résumé, every project left off reads as a lost figure and a lost
    technology, and in compact nothing would ever be attached."""
    import uuid

    from packages.core.models import Resume
    from packages.core.storage import get_storage
    from packages.tailor.dispatch import hold_to_pdf
    from packages.tailor.rewrite import TailorResult

    resume = _many_projects()
    page = select_for_one_page(resume, None, _compact(), asked=("kafka",), render=render_resume)
    assert "Project 8 — Service Number 8" in page.left_off
    key = f"resumes/{uuid.uuid4()}/v2/tailored.pdf"
    get_storage().put(key, page.rendered.pdf)
    published = Resume(
        candidate_id=uuid.uuid4(),
        version=2,
        storage_ref=key,
        parsed_json=page.resume.model_dump(mode="json"),
        tailored_key="cached",
    )

    verdict = hold_to_pdf(
        published, resume, TailorResult(bullets=[]), "Kafka and Hadoop.", ("Kafka", "Hadoop")
    )

    assert verdict.ok, verdict.reason
    assert published.tailored_key == "cached"


def test_a_page_that_lost_what_it_was_rendered_from_is_still_refused() -> None:
    """Held to the page, not excused from it: a term the stored page says
    and the PDF does not is still missing."""
    import uuid

    from packages.core.models import Resume
    from packages.core.storage import get_storage
    from packages.tailor.dispatch import hold_to_pdf
    from packages.tailor.rewrite import TailorResult

    resume = _many_projects()
    page = select_for_one_page(resume, None, _compact(), asked=("kafka",), render=render_resume)
    other = select_for_one_page(
        _resume(_project(1, "Rust, Postgres, Docker")),
        None,
        _compact(),
        asked=(),
        render=render_resume,
    )
    key = f"resumes/{uuid.uuid4()}/v2/tailored.pdf"
    get_storage().put(key, other.rendered.pdf)
    published = Resume(
        candidate_id=uuid.uuid4(),
        version=2,
        storage_ref=key,
        parsed_json=page.resume.model_dump(mode="json"),
        tailored_key="cached",
    )

    verdict = hold_to_pdf(published, resume, TailorResult(bullets=[]), "Kafka.", ("Kafka",))

    assert not verdict.ok
    assert published.tailored_key is None
