"""Review 170's three ways an employer's bullet still took a posting phrase (§2.1).

1. A phrase the rewrite formed from words the source had apart.
2. A Projects line holding the employer's text lent the employer its scope,
   and which section came first changed the outcome.
3. A Certifications line parsed from the résumé itself backed Experience.

Each is checked with the guard on (refused) and off (kept, marked unverified).
"""

from __future__ import annotations

import uuid
from datetime import date

import pytest

from packages.core.config import get_settings
from packages.llm.provider import StubProvider
from packages.tailor.guard import CorpusItem, SourceCorpus
from packages.tailor.insights import build_insights
from packages.tailor.keywords import borrowed_terms, scoped_terms, split_terms
from packages.tailor.parse import ParsedResume
from packages.tailor.rewrite import tailor_bullet, vet

TERM = "web services"
EMPLOYER = "Built backend applications for the web."
BORROWED = "Built backend applications and web services for the web."


def _forbidden(corpus: SourceCorpus, bullet: str, section: str | None = None) -> tuple[str, ...]:
    terms = split_terms([TERM], corpus)
    return tuple(scoped_terms(terms, corpus, corpus.locate(bullet, section=section)).missing)


def _vet(
    corpus: SourceCorpus, original: str, candidate: str, *, guard: bool
) -> tuple[bool, list[str]]:
    accepted, _, report = vet(
        original, candidate, corpus, _forbidden(corpus, original), fabrication_guard=guard
    )
    return accepted, list(report.waived)


def _unverified(accepted: bool, waived: list[str]) -> bool:
    return accepted and any(f"'{TERM}'" in reason for reason in waived)


# --- 1. A phrase formed from words the source had apart.

APART = "Built services and backend applications for the web."
JOINED = "Built web services and backend applications for the web."


def test_a_phrase_formed_from_separate_words_counts_as_borrowed() -> None:
    assert borrowed_terms(APART, JOINED, (TERM,)) == [TERM]


def test_a_phrase_the_source_already_had_is_not_borrowed() -> None:
    had = "Built web services for the web."
    assert borrowed_terms(had, "Built web services, for the web.", (TERM,)) == []


def test_a_phrase_across_a_line_break_in_the_source_is_still_new() -> None:
    assert borrowed_terms("Built for the web\nservices team", JOINED, (TERM,)) == [TERM]


def _apart_corpus(*extra: str) -> SourceCorpus:
    resume = ParsedResume(sections={"experience": ["Acme Corp", APART, *extra]})
    return SourceCorpus.from_resume(resume)


def test_guard_on_refuses_a_phrase_formed_from_separate_words() -> None:
    assert not _vet(_apart_corpus(), APART, JOINED, guard=True)[0]


def test_guard_off_keeps_a_phrase_formed_from_separate_words_unverified() -> None:
    assert _unverified(*_vet(_apart_corpus(), APART, JOINED, guard=False))


def test_a_formed_phrase_the_entry_backs_is_kept() -> None:
    own = f"{APART} Shipped web services."
    resume = ParsedResume(sections={"experience": ["Acme Corp", own]})
    corpus = SourceCorpus.from_resume(resume)
    accepted, waived = _vet(corpus, own, f"{JOINED} Shipped web services.", guard=True)

    assert accepted
    assert waived == []


# --- 2. The bullet's own section and entry, not the first line containing it.

SHADOW = f"{EMPLOYER} Built web services."


def _section_of(item: CorpusItem | None) -> str | None:
    return item.section if item is not None else None


def _shadowed(*, projects_first: bool) -> dict[str, list[str]]:
    experience = ["Acme Corp", EMPLOYER]
    projects = ["Widget", SHADOW]
    if projects_first:
        return {"projects": projects, "experience": experience}
    return {"experience": experience, "projects": projects}


@pytest.mark.parametrize("projects_first", [True, False])
def test_a_projects_line_containing_the_bullet_lends_it_no_scope(projects_first: bool) -> None:
    corpus = SourceCorpus.from_resume(
        ParsedResume(sections=_shadowed(projects_first=projects_first))
    )

    assert _section_of(corpus.locate(EMPLOYER)) == "experience"
    assert not _vet(corpus, EMPLOYER, BORROWED, guard=True)[0]
    assert _unverified(*_vet(corpus, EMPLOYER, BORROWED, guard=False))


def test_the_section_given_picks_the_line_when_two_sections_hold_it() -> None:
    sections = {"projects": ["Widget", EMPLOYER], "experience": ["Acme Corp", EMPLOYER]}
    corpus = SourceCorpus.from_resume(ParsedResume(sections=sections))

    assert _section_of(corpus.locate(EMPLOYER, section="experience")) == "experience"
    assert _section_of(corpus.locate(EMPLOYER, section="projects")) == "projects"
    assert corpus.locate(EMPLOYER, section="skills") is None


@pytest.mark.parametrize("projects_first", [True, False])
async def test_tailor_bullet_forbids_the_phrase_whatever_the_section_order(
    projects_first: bool,
) -> None:
    corpus = SourceCorpus.from_resume(
        ParsedResume(sections=_shadowed(projects_first=projects_first))
    )
    provider = StubProvider({"Original bullet:": BORROWED})
    terms = split_terms([TERM], corpus)
    rewrite = await tailor_bullet(provider, EMPLOYER, TERM, corpus, terms, section="experience")

    assert rewrite.guard_refused
    assert f"OFF-LIMITS TERMS (never use):\n{TERM}" in provider.calls[-1][1]


async def test_tailor_bullet_with_the_guard_off_keeps_the_phrase_unverified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TAILOR_FABRICATION_GUARD", "false")
    get_settings.cache_clear()
    try:
        corpus = SourceCorpus.from_resume(ParsedResume(sections=_shadowed(projects_first=True)))
        provider = StubProvider({"Original bullet:": BORROWED})
        terms = split_terms([TERM], corpus)
        rewrite = await tailor_bullet(provider, EMPLOYER, TERM, corpus, terms, section="experience")
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()

    assert rewrite.tailored == BORROWED
    assert any(f"'{TERM}'" in reason for reason in rewrite.unverified)


@pytest.mark.parametrize("projects_first", [True, False])
def test_the_review_diff_marks_the_phrase_unverified_whatever_the_order(
    projects_first: bool,
) -> None:
    source = _shadowed(projects_first=projects_first)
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
    statuses = {term.status for term in explanation.terms if TERM in term.term}
    assert statuses == {"unverified"}


# --- 3. A Certifications line parsed from the résumé itself.

CERTIFICATE = "Web Services Fundamentals"


def _native_certificate() -> SourceCorpus:
    sections = {"experience": ["Acme Corp", EMPLOYER], "certifications": [CERTIFICATE]}
    return SourceCorpus.from_resume(ParsedResume(sections=sections))


def test_guard_on_a_native_certification_does_not_back_experience() -> None:
    assert not _vet(_native_certificate(), EMPLOYER, BORROWED, guard=True)[0]


def test_guard_off_a_native_certification_phrase_is_kept_unverified() -> None:
    assert _unverified(*_vet(_native_certificate(), EMPLOYER, BORROWED, guard=False))


def test_a_native_certification_still_backs_skills_and_certifications() -> None:
    corpus = _native_certificate()

    assert TERM in corpus.shared_text_for("skills")
    assert TERM in corpus.shared_text_for("certifications")
    assert TERM not in corpus.shared_text_for("experience")
    assert "fundamentals" not in corpus.shared_for("experience")
    assert "fundamentals" in corpus.shared_for("skills")
