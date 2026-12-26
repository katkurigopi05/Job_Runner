"""Ranking examples: one made-up résumé against 12 made-up jobs.

Verifies the seven feed-ranking properties from brief 352 without modifying
product code. Properties that currently fail are kept as strict xfails with the
responsible file and line.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Candidate, Match, Posting, Profile, Resume, User
from packages.matching.embed import _tokenize_tuple, get_embedder
from packages.matching.score import ScoredPosting, score_and_store, score_posting
from packages.matching.titles import expand as expand_title

RESUME_LINES = [
    "Data Engineer",
    "San Francisco, CA",
    "3 years of experience building batch and streaming data pipelines.",
    "Skills: Python, SQL, Airflow, AWS.",
    "Work authorization: F-1 OPT, requires H-1B visa sponsorship.",
]
RESUME_TEXT = "\n".join(RESUME_LINES)

_LONG_BOILERPLATE = " ".join(
    [
        "We are a mission-driven company building modern enterprise software for global customers.",
        "Our collaborative teams value ownership, curiosity, inclusion, and solid engineering.",
        "Benefits include medical, dental, vision, 401k matching, parental leave, and stipends.",
        "You will partner with product managers, analysts, and stakeholders on quarterly roadmaps.",
        "We celebrate diverse perspectives and invest heavily in mentorship and conferences.",
    ]
    * 5
)


@dataclass(frozen=True)
class JobSpec:
    key: str
    title: str
    description: str
    location: str = "San Francisco, CA"
    country_code: str = "US"
    state_code: str | None = "CA"
    is_remote: bool = False
    willing_to_sponsor: bool | None = None


# 12 made-up jobs in clear intended order: best fits -> ties -> far levels ->
# partial/weak -> unrelated -> excluded (must not be shown).
JOB_SPECS: tuple[JobSpec, ...] = (
    JobSpec(
        key="exact_fit",
        title="Data Engineer",
        description=(
            "Build reliable data pipelines using Python, SQL, Airflow, and AWS. "
            "3+ years experience. Visa sponsorship available. "
            "Compensation: $135,000 - $155,000."
        ),
        willing_to_sponsor=True,
    ),
    JobSpec(
        key="strong_fit_long",
        title="Data Engineer",
        description=(
            f"{_LONG_BOILERPLATE} "
            "Core stack: Python, SQL, Airflow, AWS, Kafka, dbt. "
            "Build scalable ETL workflows. Visa sponsorship provided. Salary $140,000."
        ),
        location="Remote, US",
        state_code=None,
        is_remote=True,
        willing_to_sponsor=True,
    ),
    JobSpec(
        key="strong_fit_unknowns",
        title="Data Engineer",
        description=(
            "Maintain analytics pipelines with Python, SQL, Airflow, and AWS. "
            "Collaborate with data scientists."
        ),
        willing_to_sponsor=None,
    ),
    JobSpec(
        key="tie_alpha",
        title="Backend Data Engineer",
        description=(
            "Design Python, SQL, and AWS services for analytics workloads. "
            "Visa sponsorship available."
        ),
        location="Remote, US",
        state_code=None,
        is_remote=True,
        willing_to_sponsor=True,
    ),
    JobSpec(
        key="tie_beta",
        title="Backend Data Engineer",
        description=(
            "Design Python, SQL, and AWS services for analytics workloads. "
            "Visa sponsorship available."
        ),
        location="Remote, US",
        state_code=None,
        is_remote=True,
        willing_to_sponsor=True,
    ),
    JobSpec(
        key="principal_far_level",
        title="Principal Data Engineer",
        description=(
            "Lead architecture for Python, SQL, Airflow, and AWS platforms. "
            "10+ years of experience required. Visa sponsorship available."
        ),
        willing_to_sponsor=True,
    ),
    JobSpec(
        key="intern_far_level",
        title="Data Engineering Intern",
        description=(
            "Summer internship working with Python, SQL, Airflow, and AWS. "
            "Visa sponsorship available."
        ),
        willing_to_sponsor=True,
    ),
    JobSpec(
        key="partial_fit_short",
        title="Data Engineer",
        description="Write Python and SQL.",
        willing_to_sponsor=True,
    ),
    JobSpec(
        key="single_tool_only",
        title="Frontend Web Developer",
        description=(
            "Build interfaces with React, TypeScript, CSS, Figma, GraphQL, Webpack, "
            "and deploy static assets to AWS. Visa sponsorship available."
        ),
        willing_to_sponsor=True,
    ),
    JobSpec(
        key="unrelated_role",
        title="Corporate Paralegal",
        description=(
            "Draft commercial contracts, manage corporate filings, support compliance "
            "audits and litigation discovery. Visa sponsorship available."
        ),
        willing_to_sponsor=True,
    ),
    JobSpec(
        key="refuses_sponsorship",
        title="Data Engineer",
        description=(
            "Build reliable data pipelines using Python, SQL, Airflow, and AWS. "
            "3+ years experience. We are unable to sponsor visas now or in the future."
        ),
        willing_to_sponsor=False,
    ),
    JobSpec(
        key="outside_search_area",
        title="Data Engineer",
        description=(
            "Build reliable data pipelines using Python, SQL, Airflow, and AWS. "
            "3+ years experience. Visa sponsorship available."
        ),
        location="Berlin, Germany",
        country_code="DE",
        state_code=None,
        is_remote=False,
        willing_to_sponsor=True,
    ),
)


def _make_profile() -> Profile:
    return Profile(
        id=uuid.uuid4(),
        candidate_id=uuid.uuid4(),
        label="ranking-example",
        location="San Francisco, CA",
        work_auth="F-1 OPT",
        needs_sponsorship=True,
        salary_expectation="$130,000",
    )


def _make_postings() -> tuple[dict[str, Posting], list[Posting]]:
    by_key: dict[str, Posting] = {}
    ordered: list[Posting] = []
    for index, spec in enumerate(JOB_SPECS, start=1):
        posting = Posting(
            id=uuid.UUID(int=index),
            ats_type="greenhouse",
            external_id=f"ranking-example-{spec.key}",
            url=f"https://example.com/jobs/{spec.key}",
            title=spec.title,
            location=spec.location,
            country_code=spec.country_code,
            state_code=spec.state_code,
            is_remote=spec.is_remote,
            willing_to_sponsor=spec.willing_to_sponsor,
            description_raw=spec.description,
        )
        by_key[spec.key] = posting
        ordered.append(posting)
    return by_key, ordered


def _score_all() -> tuple[dict[str, Posting], dict[str, ScoredPosting]]:
    profile = _make_profile()
    by_key, _ = _make_postings()
    embedder = get_embedder()
    expanded = expand_title(RESUME_TEXT)
    profile_vector = embedder.encode([expanded])[0]
    results = {
        key: score_posting(
            posting,
            profile,
            profile_vector,
            embedder,
            profile_text_value=expanded,
        )
        for key, posting in by_key.items()
    }
    return by_key, results


async def _seed_db(session: AsyncSession) -> tuple[Profile, dict[str, Posting], list[Posting]]:
    suffix = uuid.uuid4().hex[:8]
    user = User(email=f"ranking-{suffix}@example.com")
    session.add(user)
    await session.flush()

    candidate = Candidate(
        user_id=user.id,
        name="Example Candidate",
        email=f"ranking-{suffix}@example.com",
    )
    session.add(candidate)
    await session.flush()

    resume = Resume(
        candidate_id=candidate.id,
        storage_ref=f"resumes/ranking-{suffix}.pdf",
        parsed_json={"raw_lines": RESUME_LINES},
    )
    session.add(resume)
    await session.flush()

    profile = Profile(
        candidate_id=candidate.id,
        label=f"ranking-{suffix}",
        base_resume_id=resume.id,
        location="San Francisco, CA",
        work_auth="F-1 OPT",
        needs_sponsorship=True,
        salary_expectation="$130,000",
    )
    session.add(profile)

    by_key: dict[str, Posting] = {}
    ordered: list[Posting] = []
    for spec in JOB_SPECS:
        posting = Posting(
            ats_type="greenhouse",
            external_id=f"{spec.key}-{suffix}",
            url=f"https://example.com/jobs/{spec.key}-{suffix}",
            title=spec.title,
            location=spec.location,
            country_code=spec.country_code,
            state_code=spec.state_code,
            is_remote=spec.is_remote,
            willing_to_sponsor=spec.willing_to_sponsor,
            description_raw=spec.description,
        )
        session.add(posting)
        by_key[spec.key] = posting
        ordered.append(posting)

    await session.flush()
    return profile, by_key, ordered


def test_fixture_has_twelve_distinct_jobs() -> None:
    assert len(JOB_SPECS) == 12
    assert len({spec.key for spec in JOB_SPECS}) == 12


# Check 1 (no existing test in the three suites proves this)
def test_full_skill_match_ranks_above_single_shared_tool() -> None:
    _, results = _score_all()
    assert results["exact_fit"].score > results["single_tool_only"].score
    assert results["strong_fit_long"].score > results["single_tool_only"].score


# Check 2 (no existing test in the three suites proves this)
@pytest.mark.xfail(
    strict=True,
    reason=(
        "cosine body similarity normalizes by document length so boilerplate dilutes "
        "more matched skills (packages/matching/score.py:263)"
    ),
)
def test_fewer_skills_in_short_text_does_not_beat_more_skills_in_long_text() -> None:
    _, results = _score_all()
    assert results["strong_fit_long"].score >= results["partial_fit_short"].score


# Check 3 (tests/test_personalized_ranking.py::test_each_applied_preference_explains_itself
# proves preference explanations only, not base matched_terms/missing_terms)
def test_reasons_match_resume_and_posting_text() -> None:
    by_key, results = _score_all()
    resume_tokens = set(_tokenize_tuple(expand_title(RESUME_TEXT)))

    for key, scored in results.items():
        if scored.excluded:
            continue
        posting = by_key[key]
        job_tokens = set(_tokenize_tuple(f"{posting.title or ''}\n{posting.description_raw or ''}"))
        for term in scored.matched_terms:
            assert term in resume_tokens, f"{key}: matched {term!r} absent from résumé"
            assert term in job_tokens, f"{key}: matched {term!r} absent from posting"
        for term in scored.missing_terms:
            assert term in job_tokens, f"{key}: missing {term!r} absent from posting"
            assert term not in resume_tokens, f"{key}: missing {term!r} already in résumé"
        assert set(scored.matched_terms).isdisjoint(scored.missing_terms)

    assert {"python", "sql", "airflow", "aws"} <= set(results["exact_fit"].matched_terms)
    assert "aws" in results["single_tool_only"].matched_terms
    assert {"react", "typescript"} <= set(results["single_tool_only"].missing_terms)


# Check 4 (partially proved by
# tests/test_rescore.py::test_an_excluded_posting_is_not_counted_as_a_created_match and
# tests/test_rescore.py::test_a_match_is_withdrawn_when_the_posting_stops_qualifying)
async def test_excluded_postings_are_not_shown_whatever_their_score(
    db_session: AsyncSession,
) -> None:
    profile, by_key, postings = await _seed_db(db_session)
    scored = await score_and_store(db_session, profile, postings)
    by_id = {item.posting_id: item for item in scored}

    for key in ("refuses_sponsorship", "outside_search_area"):
        item = by_id[str(by_key[key].id)]
        assert item.excluded is True
        assert item.score == 0.0
        assert item.excluded_by

    stored_ids = set(
        (await db_session.scalars(select(Match.posting_id).where(Match.profile_id == profile.id)))
        .all()
    )
    assert by_key["refuses_sponsorship"].id not in stored_ids
    assert by_key["outside_search_area"].id not in stored_ids
    assert by_key["exact_fit"].id in stored_ids


# Check 5a (no existing test in the three suites proves this)
def test_unknown_pay_is_shown_as_unknown() -> None:
    _, results = _score_all()
    unknown = results["strong_fit_unknowns"]
    assert unknown.salary["comparison"] == "unknown"

    dims = {d["name"]: d for d in unknown.rubric["dimensions"]}
    assert dims["salary"]["weight"] == 0.0
    assert dims["salary"]["score"] == 3.0
    assert "does not state" in str(dims["salary"]["finding"]).lower()


# Check 5b (no existing test in the three suites proves this)
@pytest.mark.xfail(
    strict=True,
    reason=(
        "rubric eligibility reports unstated sponsorship as a 5.0 pass instead of unknown "
        "(packages/matching/score.py:286)"
    ),
)
def test_unknown_sponsorship_is_shown_as_unknown_not_pass() -> None:
    _, results = _score_all()
    unknown = results["strong_fit_unknowns"]
    dims = {d["name"]: d for d in unknown.rubric["dimensions"]}
    eligibility = dims["eligibility"]
    assert eligibility["score"] != 5.0
    assert "passes" not in str(eligibility["finding"]).lower()


# Check 6a (no existing test in the three suites proves this)
async def test_same_input_gives_same_order_twice(db_session: AsyncSession) -> None:
    profile, _, postings = await _seed_db(db_session)
    first = await score_and_store(db_session, profile, postings)
    second = await score_and_store(db_session, profile, postings)
    assert [(s.posting_id, s.score) for s in first] == [(s.posting_id, s.score) for s in second]


# Check 6b (no existing test in the three suites proves this)
@pytest.mark.xfail(
    strict=True,
    reason=(
        "score_and_store sorts only by score with no tie-breaker so tied order depends on "
        "input order (packages/matching/score.py:440)"
    ),
)
async def test_tied_scores_have_a_fixed_order_regardless_of_input_order(
    db_session: AsyncSession,
) -> None:
    profile, by_key, _ = await _seed_db(db_session)
    pair = [by_key["tie_alpha"], by_key["tie_beta"]]
    forward = await score_and_store(db_session, profile, pair)
    reversed_order = await score_and_store(db_session, profile, list(reversed(pair)))
    assert forward[0].score == forward[1].score
    assert [s.posting_id for s in forward] == [s.posting_id for s in reversed_order]


# Check 7 (no existing test in the three suites proves this)
async def test_far_levels_principal_and_intern_are_still_shown(
    db_session: AsyncSession,
) -> None:
    profile, by_key, postings = await _seed_db(db_session)
    scored = await score_and_store(db_session, profile, postings)
    by_id = {item.posting_id: item for item in scored}
    stored_ids = set(
        (await db_session.scalars(select(Match.posting_id).where(Match.profile_id == profile.id)))
        .all()
    )

    for key in ("principal_far_level", "intern_far_level"):
        item = by_id[str(by_key[key].id)]
        assert item.excluded is False
        assert item.score > 0.0
        assert by_key[key].id in stored_ids
