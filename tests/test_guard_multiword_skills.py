"""A skill of several words is backed by the résumé that lists it.

A phrase is never one token, so `keywords.split_terms` looks for it in
`SourceCorpus.text`. `from_resume` took that text from `raw_lines` alone, and a
résumé holding only sections had none: "Power BI" was called missing from the
Skills line that names it, while "Python" beside it was found.
"""

from __future__ import annotations

import pytest

from packages.tailor.guard import SourceCorpus
from packages.tailor.keywords import split_terms
from packages.tailor.parse import Contact, ParsedResume, parse_text

SECTIONS = {
    "skills": ["Power BI, Apache Spark, Python"],
    "experience": ["Acme Corp", "Ran Azure Data Factory loads."],
}
BACKED = ["Power BI", "Apache Spark", "Azure Data Factory", "Python"]


def test_a_resume_with_only_sections_backs_its_multiword_skills() -> None:
    corpus = SourceCorpus.from_resume(ParsedResume(sections=SECTIONS))

    report = split_terms(BACKED, corpus)

    assert report.supported == BACKED
    assert report.missing == []


def test_a_parsed_resume_backs_its_multiword_skills() -> None:
    text = "Jane Doe\n\nSkills\nPower BI, Apache Spark\n\nExperience\nAcme Corp\n- Built reports.\n"

    report = split_terms(["Power BI", "Apache Spark"], SourceCorpus.from_resume(parse_text(text)))

    assert report.supported == ["Power BI", "Apache Spark"]


@pytest.mark.parametrize(
    "lines",
    [
        ["Power tools, BI reporting"],
        ["Raised the power", "BI reporting"],
        ["Power BIOS tuning"],
    ],
)
def test_the_words_of_a_skill_apart_do_not_back_it(lines: list[str]) -> None:
    corpus = SourceCorpus.from_resume(ParsedResume(sections={"skills": lines}))

    assert split_terms(["Power BI"], corpus).missing == ["Power BI"]


def test_raw_lines_stay_the_authority_when_the_resume_has_them() -> None:
    """A tailored résumé keeps its source's `raw_lines`, so a phrase only the
    rewritten section holds is not the source's."""
    resume = ParsedResume(
        sections={"skills": ["Power BI, Python"]}, raw_lines=["Skills", "BI, Power tools, Python"]
    )

    corpus = SourceCorpus.from_resume(resume)

    assert split_terms(["Power BI"], corpus).missing == ["Power BI"]
    assert corpus.text == "skills\nbi, power tools, python"


def test_a_line_from_another_source_is_not_read_as_the_resumes_text() -> None:
    internship = "Built Azure Data Factory loads."
    certificate = "Power BI Data Analyst"
    resume = ParsedResume(
        sections={"experience": ["Acme Corp", internship], "certifications": [certificate]}
    )

    corpus = SourceCorpus.from_resume(
        resume, kinds={internship: "internship", certificate: "certification"}
    )

    assert corpus.text == "acme corp"


def test_the_fallback_text_changes_no_token_or_entry() -> None:
    contact = Contact(name="Jane Doe")
    bare = ParsedResume(contact=contact, preamble=["Data engineer"], sections=SECTIONS)
    full = bare.model_copy(
        update={"raw_lines": ["Jane Doe", "Data engineer", *SECTIONS["skills"]]},
    )

    without, with_raw = SourceCorpus.from_resume(bare), SourceCorpus.from_resume(full)

    assert without.tokens == with_raw.tokens
    assert without.shared == with_raw.shared
    assert without.items == with_raw.items
    assert "jane doe\n" in without.text
    assert "data engineer\n" in without.text
