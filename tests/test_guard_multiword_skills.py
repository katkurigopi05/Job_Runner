"""A skill of several words is backed by the résumé that lists it.

A phrase is never one token, so `keywords.split_terms` looks for it in
`SourceCorpus.text`. `from_resume` took that text from `raw_lines` alone, and a
résumé holding only sections had none: "Power BI" was called missing from the
Skills line that names it, while "Python" beside it was found.
"""

from __future__ import annotations

import uuid
from datetime import date

import pytest

from packages.core.config import get_settings
from packages.llm.provider import StubProvider
from packages.tailor.guard import SourceCorpus
from packages.tailor.insights import build_insights
from packages.tailor.keywords import scoped_terms, split_terms
from packages.tailor.parse import Contact, ParsedResume, parse_text
from packages.tailor.rewrite import tailor_bullet, vet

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


@pytest.mark.parametrize(
    "line",
    [
        "Power BI, Python",
        "Power  BI, Python",
        "Power\tBI, Python",
        "Power\u00a0BI, Python",
        "Power\u2009BI, Python",
        "Power \u202f BI, Python",
    ],
)
def test_the_same_words_spaced_differently_back_a_skill(line: str) -> None:
    """A PDF can put two spaces, a tab or a non-breaking space between words."""
    corpus = SourceCorpus.from_resume(ParsedResume(sections={"skills": [line]}))

    assert split_terms(["Power BI"], corpus).supported == ["Power BI"]


def test_a_phrase_spaced_differently_is_backed_by_the_plain_line() -> None:
    corpus = SourceCorpus.from_resume(ParsedResume(sections={"skills": ["Power BI"]}))

    assert split_terms(["Power\u00a0 BI"], corpus).supported == ["Power\u00a0 BI"]


@pytest.mark.parametrize("lines", [["Power", "BI"], ["Power \u00a0", "\tBI"]])
def test_a_line_break_still_separates_the_words(lines: list[str]) -> None:
    corpus = SourceCorpus.from_resume(ParsedResume(sections={"skills": lines}))

    assert split_terms(["Power BI"], corpus).missing == ["Power BI"]


def test_words_run_together_are_judged_as_before() -> None:
    """Folding spaces never removes one: "PowerBI" is its own token, as today."""
    joined = SourceCorpus.from_resume(ParsedResume(sections={"skills": ["PowerBI dashboards"]}))
    spaced = SourceCorpus.from_resume(ParsedResume(sections={"skills": ["Power  BI"]}))

    assert split_terms(["Power BI", "PowerBI"], joined).missing == ["Power BI"]
    assert split_terms(["Power BI", "PowerBI"], spaced).missing == ["PowerBI"]


def test_folding_changes_no_token_shared_or_entry() -> None:
    plain = SourceCorpus.from_resume(ParsedResume(sections={"skills": ["Power BI, Python"]}))
    spaced = SourceCorpus.from_resume(
        ParsedResume(sections={"skills": ["Power\u00a0 BI,\tPython"]})
    )

    assert spaced.tokens == plain.tokens
    assert spaced.shared == plain.shared
    assert [i.tokens for i in spaced.items] == [i.tokens for i in plain.items]


# --- Review 157 / brief 169: a phrase backed elsewhere no longer lifts the
# employer's borrowing check. `rewrite` used to forbid only `terms.missing`,
# decided across the whole résumé, so a phrase the Projects section or a
# certification held dropped out of the check for an employer's bullet.
# `scoped_terms` now decides it for the bullet's own entry (§2.1).

EMPLOYER = "Built backend applications for the web."
BORROWED = "Built backend applications and web services for the web."


def _forbidden(corpus: SourceCorpus, bullet: str = EMPLOYER) -> tuple[str, ...]:
    terms = split_terms(["web services"], corpus)
    return tuple(scoped_terms(terms, corpus, corpus.locate(bullet)).missing)


def _vet_borrowed(corpus: SourceCorpus, *, guard: bool = True) -> tuple[bool, list[str]]:
    accepted, _, report = vet(
        EMPLOYER, BORROWED, corpus, _forbidden(corpus), fabrication_guard=guard
    )
    return accepted, list(report.waived)


def _with_project(project: str) -> SourceCorpus:
    resume = ParsedResume(
        sections={"experience": ["Acme Corp", EMPLOYER], "projects": ["Widget", project]},
        raw_lines=["Experience", "Acme Corp", EMPLOYER, "Projects", "Widget", project],
    )
    return SourceCorpus.from_resume(resume)


@pytest.mark.parametrize("space", [" ", "\t"])
def test_a_project_phrase_does_not_back_an_employer_rewrite(space: str) -> None:
    accepted, _ = _vet_borrowed(_with_project(f"Built web{space}services."))

    assert not accepted


def test_a_certification_phrase_does_not_back_an_employer_rewrite() -> None:
    certificate = "Web Services Fundamentals"
    resume = ParsedResume(
        sections={"experience": ["Acme Corp", EMPLOYER], "certifications": [certificate]},
        raw_lines=["Experience", "Acme Corp", EMPLOYER, certificate],
    )

    corpus = SourceCorpus.from_resume(resume, kinds={certificate: "certification"})

    assert not _vet_borrowed(corpus)[0]


def test_a_certification_phrase_still_backs_the_skills_section() -> None:
    certificate = "Web Services Fundamentals"
    resume = ParsedResume(
        sections={"experience": ["Acme Corp", EMPLOYER], "certifications": [certificate]},
        raw_lines=["Experience", "Acme Corp", EMPLOYER, certificate],
    )
    corpus = SourceCorpus.from_resume(resume, kinds={certificate: "certification"})

    assert corpus.shared_text_for("skills").count("web services") == 1
    assert "web services" not in corpus.shared_text_for("experience")


def test_folded_evidence_in_the_same_entry_backs_the_rewrite() -> None:
    own = "Built backend applications for the web.\tShipped web\tservices."
    resume = ParsedResume(sections={"experience": ["Acme Corp", own]}, raw_lines=["Acme Corp", own])
    corpus = SourceCorpus.from_resume(resume)
    candidate = "Built backend applications and web services for the web.\tShipped web\tservices."
    accepted, reason, _ = vet(
        own, candidate, corpus, _forbidden(corpus, own), fabrication_guard=True
    )

    assert accepted, reason


def _with_skills(*projects: str) -> SourceCorpus:
    sections = {"experience": ["Acme Corp", EMPLOYER], "skills": ["Web services, Python"]}
    if projects:
        sections["projects"] = ["Widget", *projects]
    return SourceCorpus.from_resume(ParsedResume(sections=sections))


def test_a_skills_phrase_no_entry_claims_backs_an_employer_rewrite() -> None:
    """§2.1's shared-section allowance: a listed skill no entry claims goes anywhere."""
    assert _vet_borrowed(_with_skills())[0]


def test_a_skills_phrase_another_entry_claims_does_not_back_an_employer() -> None:
    """The résumé already said where it belongs (`SourceCorpus.supports`)."""
    assert not _vet_borrowed(_with_skills("Built web services."))[0]


def test_an_unscoped_bullet_keeps_the_resume_wide_split() -> None:
    corpus = _with_project("Built web services.")
    terms = split_terms(["web services"], corpus)

    assert scoped_terms(terms, corpus, None) == terms


def test_with_the_guard_off_a_project_phrase_is_kept_and_unverified() -> None:
    """§2.1, owner 2026-12-01: kept, and listed as unverified, not as backed."""
    accepted, waived = _vet_borrowed(_with_project("Built web services."), guard=False)

    assert accepted
    assert any("'web services'" in reason for reason in waived)


async def test_tailor_bullet_keeps_a_project_phrase_unverified_with_the_guard_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TAILOR_FABRICATION_GUARD", "false")
    get_settings.cache_clear()
    try:
        corpus = _with_project("Built web services.")
        provider = StubProvider({"Original bullet:": BORROWED})
        terms = split_terms(["web services"], corpus)
        rewrite = await tailor_bullet(provider, EMPLOYER, "web services", corpus, terms)
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()

    assert terms.missing == []
    assert rewrite.tailored == BORROWED
    assert any("'web services'" in reason for reason in rewrite.unverified)
    assert (
        "NOT ON THE RÉSUMÉ (use where they fit this bullet's work):\nweb services"
        in (provider.calls[-1][1])
    )


async def test_tailor_bullet_forbids_a_project_phrase_with_the_guard_on() -> None:
    corpus = _with_project("Built web services.")
    provider = StubProvider({"Original bullet:": BORROWED})
    terms = split_terms(["web services"], corpus)
    rewrite = await tailor_bullet(provider, EMPLOYER, "web services", corpus, terms)

    assert rewrite.guard_refused
    assert "OFF-LIMITS TERMS (never use):\nweb services" in provider.calls[-1][1]
    assert "SUPPORTED TERMS" not in provider.calls[-1][1]


def test_the_review_diff_lists_a_project_phrase_as_unverified_with_the_guard_off() -> None:
    """The review diff re-vets an unrecorded rewrite with the same entry scope."""
    source = {"experience": ["Acme Corp", EMPLOYER], "projects": ["Widget", "Built web services."]}
    tailored = {**source, "experience": ["Acme Corp", BORROWED]}
    insight = build_insights(
        uuid.UUID(int=1),
        ParsedResume(sections=source),
        ParsedResume(sections=tailored),
        posting_title="Engineer",
        posting_text="Requirements:\nWeb services. Build web services for customers.",
        today=date(2026, 12, 21),
        mode="off",
    )

    [explanation] = insight.explanations
    statuses = {term.status for term in explanation.terms if "web services" in term.term}
    assert statuses == {"unverified"}
