"""LaTeX source of a résumé: the PDF's words, and nothing a résumé says is a command."""

from __future__ import annotations

import re

import pytest

from packages.core.enums import ResumeLayout
from packages.tailor.latex_export import escape, render_latex
from packages.tailor.parse import ParsedResume
from packages.tailor.publish import studio_options
from tests.latex_reader import body_of, latex_words

EMPLOYER = "Platform Engineer, Northwind Freight  Jan 2023 – May 2025"
#: In TeX Live's full scheme, which is what Overleaf runs.
ON_OVERLEAF = {
    "iftex",
    "cmap",
    "fontenc",
    "inputenc",
    "textcomp",
    "lmodern",
    "fontspec",
    "geometry",
    "enumitem",
    "titlesec",
    "hyperref",
}


def source_of(*bullets: str, layout: ResumeLayout | None = None, **sections: list[str]) -> str:
    resume = ParsedResume.model_validate(
        {
            "contact": {"name": "Zoë & Co_Fixture", "links": ["example.com/a_b~c?x=1&y=50%#top"]},
            "sections": {"experience": [EMPLOYER, *bullets], **sections},
        }
    )
    return render_latex(resume, (), studio_options([], layout))


@pytest.mark.parametrize(
    "line",
    [
        r"Built \input{/etc/passwd} in Python",
        r"Built \write18{rm -rf /} in Python",
        r"Built \immediate\write18 in Python",
        r"Built \end{document} \begin{verbatim} in Python",
        r"Built ^^5cinput{x} and \\ and \% in Python",
        r"Built \ { } $ & # % _ ^ ~ [ ] ` in Python",
        "Built a -- b --- c << d >> ,, '' `` in Python",
        "Built a <script> & a % comment in Python",
        "Built cafés – “fast” … ≥ 3 → 5 for 10 € in Python",
    ],
)
@pytest.mark.parametrize("layout", ResumeLayout)
def test_any_line_comes_out_as_its_own_words(line: str, layout: ResumeLayout) -> None:
    source = source_of(line, layout=layout)
    said = line.replace("–", "-") if layout is ResumeLayout.COMPACT else line
    assert said in latex_words(source)
    assert not re.search(r"\\(input|include|write|immediate|openin|catcode|def)\b", source)
    assert source.count(r"\end{document}") == 1


@pytest.mark.parametrize("character", list("\\{}$&#%_^~"))
def test_no_special_character_survives_alone(character: str) -> None:
    assert escape(character) != character
    assert escape(character).startswith("\\")


def test_a_bracket_after_an_item_is_text_and_not_its_option() -> None:
    assert r"\item {[}beta{]} tool" in source_of(talks=["[beta] tool"])


def test_hidden_control_characters_are_dropped() -> None:
    assert escape("a\x00b\x1bc\x7f\nd") == "abc d"


def test_a_link_keeps_its_address() -> None:
    source = source_of("Built a scanner in Python")
    assert r"\href{https://example.com/a\_b%7Ec?x=1\&y=50\%\#top}" in source.replace(r"\%7E", "%7E")


def test_it_uses_only_packages_overleaf_has() -> None:
    used = re.findall(r"\\usepackage(?:\[[^]]*\])?\{([^}]+)\}", source_of("Built it in Python"))
    assert used and set(used) <= ON_OVERLEAF


def test_it_says_it_was_not_compiled_and_names_letters_pdflatex_lacks() -> None:
    plain, beyond = source_of("Built cafés in Python"), source_of("Built 数 tools in Python")
    assert "not compiled" in plain.splitlines()[0]
    assert "XeLaTeX" not in plain
    assert "U+6570" in beyond and "数" not in beyond.split(r"\documentclass")[0]


def test_the_compact_layout_keeps_its_order() -> None:
    source = source_of("Built it in Python", layout=ResumeLayout.COMPACT, education=["State U"])
    body = body_of(source)
    assert body.index("{Education}") < body.index("{Experience}")
