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
from packages.tailor.guard import SourceCorpus
from packages.tailor.insights import build_insights
from packages.tailor.keywords import scoped_terms, split_terms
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


# --- 2. The bullet's own section and entry, not the first line containing it.

SHADOW = f"{EMPLOYER} Built web services."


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

    assert corpus.locate(EMPLOYER).section == "experience"
    assert not _vet(corpus, EMPLOYER, BORROWED, guard=True)[0]
    assert _unverified(*_vet(corpus, EMPLOYER, BORROWED, guard=False))


def test_the_section_given_picks_the_line_when_two_sections_hold_it() -> None:
    sections = {"projects": ["Widget", EMPLOYER], "experience": ["Acme Corp", EMPLOYER]}
    corpus = SourceCorpus.from_resume(ParsedResume(sections=sections))

    assert corpus.locate(EMPLOYER, section="experience").section == "experience"
    assert corpus.locate(EMPLOYER, section="projects").section == "projects"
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
