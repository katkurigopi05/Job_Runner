"""A résumé and a letter built into PDFs by LaTeX on this machine.

The tests that run LaTeX are skipped where it is not installed, as in CI.
Every rule around it is tested with a stand-in program.
"""

from __future__ import annotations

import io
import stat
from pathlib import Path

import pytest
from pypdf import PdfReader

from packages.core.enums import LatexLook, ResumeLayout
from packages.tailor import latex_build
from packages.tailor.latex_build import (
    LatexFailed,
    LatexMissing,
    build,
    build_letter,
    build_resume,
    find_engine,
    letters_lost,
)
from packages.tailor.latex_export import render_latex, render_letter
from packages.tailor.parse import Contact, ParsedResume
from packages.tailor.publish import studio_options
from tests.latex_reader import latex_words

needs_latex = pytest.mark.skipif(find_engine() is None, reason="LaTeX is not installed")

RESUME = ParsedResume.model_validate(
    {
        "contact": {
            "name": "Jane Doe",
            "email": "jane@example.com",
            "phone": "(555) 010-0199",
            "links": ["github.com/jane-doe"],
        },
        "sections": {
            "summary": ["Engineer who builds data tools & dashboards."],
            "experience": [
                "Platform Engineer, Northwind Freight  Jan 2023 – May 2025",
                "- Cut report time by 40% with a C# and F# pipeline_v2.",
                "- Kept `_private` names, {braces}, $5 budgets and ~/paths as they were.",
            ],
            "skills": ["Languages: Python, C++, C#", "Tools: Docker, Git"],
        },
    }
)
LETTER = """Dear Northwind team,

I cut report time by 40% & kept costs under $5.

Sincerely,
Jane Doe"""


def _stand_in(tmp_path: Path, script: str) -> Path:
    program = tmp_path / "lualatex"
    program.write_text(f"#!/bin/sh\n{script}\n")
    program.chmod(program.stat().st_mode | stat.S_IXUSR)
    return program


# --------------------------------------------------------------------------
# The program
# --------------------------------------------------------------------------


def test_tinytex_is_found_without_being_on_the_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "Library/TinyTeX/bin/universal-darwin"
    folder.mkdir(parents=True)
    program = _stand_in(folder, "exit 0")
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    assert find_engine() == program


def test_no_latex_says_how_to_get_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(latex_build, "find_engine", lambda: None)
    with pytest.raises(LatexMissing, match="TinyTeX"):
        build("x")


def test_a_failed_build_gives_latex_s_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = _stand_in(tmp_path, "echo '! LaTeX Error: File `nope.sty'\"'\"' not found.'; exit 1")
    monkeypatch.setattr(latex_build, "find_engine", lambda: program)
    with pytest.raises(LatexFailed, match="nope.sty"):
        build("x")


def test_a_build_that_hangs_is_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(latex_build, "find_engine", lambda: _stand_in(tmp_path, "exec sleep 30"))
    monkeypatch.setattr(latex_build, "TIME_LIMIT_S", 0.3)
    with pytest.raises(LatexFailed, match="too long"):
        build("x")


def test_latex_gets_no_secrets_no_shell_and_leaves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = tmp_path / "seen"
    program = _stand_in(tmp_path, f'env > {seen}; echo "$@" >> {seen}; pwd >> {seen}; exit 1')
    monkeypatch.setattr(latex_build, "find_engine", lambda: program)
    monkeypatch.setenv("GITHUB_TOKEN", "made-up-token")

    with pytest.raises(LatexFailed):
        build("x")

    said = seen.read_text()
    assert "made-up-token" not in said
    assert "-no-shell-escape" in said
    assert not Path(said.splitlines()[-1]).exists()


# --------------------------------------------------------------------------
# What it prints
# --------------------------------------------------------------------------


def test_letters_lost_ignores_line_breaks_and_case_and_counts_a_missing_line() -> None:
    assert letters_lost("Built a data-\nbase. ﬁne", "BUILT A DATABASE fine") == 0
    assert letters_lost("Built it. Shipped it.", "Built it.") == len("Shippedit")


@pytest.mark.parametrize("look", LatexLook)
@pytest.mark.parametrize("layout", ResumeLayout)
def test_both_looks_say_the_same_words(look: LatexLook, layout: ResumeLayout) -> None:
    options = studio_options([], layout)
    assert latex_words(render_latex(RESUME, [], options, look)) == latex_words(
        render_latex(RESUME, [], options)
    )


def test_a_letter_keeps_its_words_and_its_line_breaks() -> None:
    source = render_letter(LETTER, RESUME.contact)
    assert r"40\% \& kept costs under \$5." in source
    assert r"Sincerely,\\" in source
    assert latex_words(source).startswith("Jane Doe (555) 010-0199")


@needs_latex
@pytest.mark.parametrize("look", LatexLook)
@pytest.mark.parametrize("layout", ResumeLayout)
def test_a_resume_is_built_with_every_word(look: LatexLook, layout: ResumeLayout) -> None:
    built = build_resume(RESUME, [], studio_options([], layout), look)

    text = PdfReader(io.BytesIO(built.pdf)).pages[0].extract_text()
    assert built.pages == 1 and built.findings == []
    assert "jane@example.com" in text and "C#" in text and "pipeline_v2" in text
    assert "40%" in text and "{braces}, $5" in text
    title = "SUMMARY" if layout is not ResumeLayout.ATS else "Summary"
    assert title in text


@needs_latex
def test_a_resume_that_runs_over_is_set_smaller() -> None:
    options = studio_options([], ResumeLayout.COMPACT)
    bullets = [f"- Built report number {n} for the freight team in Python." for n in range(60)]
    sections = {**RESUME.sections, "experience": [RESUME.sections["experience"][0], *bullets]}
    long = RESUME.model_copy(update={"sections": sections})

    built = build_resume(long, [], options, LatexLook.PLAIN)

    assert built.pages == 1
    assert built.note and "8" in built.note


@needs_latex
def test_a_resume_far_too_long_says_so_and_is_not_cut() -> None:
    bullets = [f"- Built report number {n} for the freight team in Python." for n in range(200)]
    sections = {**RESUME.sections, "experience": [RESUME.sections["experience"][0], *bullets]}
    long = RESUME.model_copy(update={"sections": sections})

    built = build_resume(long, [], studio_options([], ResumeLayout.COMPACT), LatexLook.BLUE)

    assert built.pages > 1 and built.note and "Cutting" in built.note


@needs_latex
@pytest.mark.parametrize("look", LatexLook)
def test_a_letter_is_built_on_one_page(look: LatexLook) -> None:
    built = build_letter(LETTER, RESUME.contact, look)
    text = PdfReader(io.BytesIO(built.pdf)).pages[0].extract_text()
    assert built.pages == 1 and "Dear Northwind team," in text and "$5" in text


@needs_latex
@pytest.mark.parametrize("look", LatexLook)
@pytest.mark.parametrize(
    "links",
    [
        ["github.com/jane-doe"],
        ["linkedin.com/in/jane-doe-example-engineer", "github.com/jane-doe-example-site"],
    ],
)
def test_contact_details_wrap_whole_and_leave_no_stray_dot(
    look: LatexLook, links: list[str]
) -> None:
    """At the letter's own size the last link wrapped and left its dot behind."""
    contact = Contact(
        name="Jane Doe",
        location="Salem, OR",
        phone="(555) 010-0199",
        email="jane.doe.engineer@example.com",
        links=links,
    )
    text = PdfReader(io.BytesIO(build_letter(LETTER, contact, look).pdf)).pages[0].extract_text()
    lines = [line.strip() for line in text.split("Dear")[0].splitlines()[1:] if line.strip()]
    assert len(lines) <= 2
    assert not any(line.startswith("·") or line.endswith("·") for line in lines)
    assert all(link in lines[-1] or link in lines[0] for link in links)


@needs_latex
def test_a_word_the_font_cannot_print_is_an_error_and_not_a_gap() -> None:
    """LaTeX leaves a letter its font lacks out of the page and calls the build a success."""
    with pytest.raises(LatexFailed, match="left out"):
        build_letter("Dear 数 team,", Contact(name="Jane Doe"), LatexLook.PLAIN)
