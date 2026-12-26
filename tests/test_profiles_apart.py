"""One owner, two profiles: what is done under one never reaches the other.

The two made-up profiles share a candidate, which is the hard case. Records of
two *candidates* were already kept apart; these share résumés, postings and the
owner's one application per job, so each query has to name the profile itself.
"""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.ats.answers import build_answers
from packages.ats.base import Question, QuestionKind
from packages.core.models import (
    Application,
    Candidate,
    Company,
    Match,
    MatchCheck,
    Posting,
    PostingLabel,
    Profile,
    Resume,
)
from packages.matching.canonical import assign
from packages.matching.embed import LexicalEmbedder
from packages.matching.pick_resume import choose_base_resume
from packages.matching.rescore import rescore
from tests.conftest import _attach_resume
from tests.test_matches_groups_api import BODY
from tests.test_pick_resume import BACKEND, DATA, _candidate, _resume
from tests.test_review_resume_edit import EDIT, _parked

pytestmark = pytest.mark.asyncio

BACKEND_POSTING = (
    "Senior Backend Engineer\nPython, PostgreSQL, Django and Kubernetes. REST APIs, Redis."
)


@pytest.fixture
async def pair(client: AsyncClient, complete_candidate: dict[str, str]) -> dict[str, str]:
    """`engineer` and `analyst`, each with a résumé of its own."""
    candidate_id = complete_candidate["candidate_id"]
    created = await client.post(
        "/profiles",
        json={
            "candidate_id": candidate_id,
            "label": "analyst",
            "phone": "+1-555-0199",
            "location": "Denver, CO",
            "work_auth": "Permanent resident",
            "needs_sponsorship": False,
            "salary_expectation": "$90,000",
            "answers": {"notice_period": "Four weeks"},
        },
    )
    assert created.status_code == 201, created.text
    analyst = created.json()["id"]
    await _attach_resume(client, candidate_id, analyst)
    return {
        "candidate_id": candidate_id,
        "engineer": complete_candidate["profile_id"],
        "analyst": analyst,
    }


@pytest.fixture
async def listings(worker_session: AsyncSession, pair: dict[str, str]) -> dict[str, uuid.UUID]:
    """One job on two sites. Each profile has a match on each copy."""
    company = Company(name="Apart Co")
    worker_session.add(company)
    await worker_session.flush()
    copies = [
        Posting(
            company_id=company.id,
            external_id=str(number),
            ats_type=ats,
            url=url,
            title="Backend Engineer",
            location="Remote — US",
            description_raw=BODY,
        )
        for number, (ats, url) in enumerate(
            [
                ("greenhouse", "https://boards.greenhouse.io/apart/jobs/1"),
                ("jsonld", "https://apart.example/careers/data"),
            ]
        )
    ]
    worker_session.add_all(copies)
    await worker_session.flush()
    await assign(worker_session, [copy.id for copy in copies])
    assert copies[0].canonical_job_id == copies[1].canonical_job_id is not None
    matches = {
        (name, number): Match(
            profile_id=uuid.UUID(pair[name]), posting_id=copy.id, score=score, reasons_json={}
        )
        for name, score in (("engineer", 0.9), ("analyst", 0.8))
        for number, copy in enumerate(copies)
    }
    worker_session.add_all(matches.values())
    await worker_session.commit()
    return {
        "posting": copies[0].id,
        "engineer_match": matches["engineer", 0].id,
        "analyst_match": matches["analyst", 0].id,
    }


async def _undecided(client: AsyncClient, **params: str) -> list[str]:
    response = await client.get("/matches", params={"undecided_only": "true", **params})
    assert response.status_code == 200, response.text
    return [row["profile_id"] for row in response.json()]


# --- 1. search filters -----------------------------------------------------


async def test_a_saved_search_of_one_profile_leaves_the_others(client, pair) -> None:
    scopes = {name: {"scope": f"profile:{pair[name]}"} for name in ("engineer", "analyst")}
    for name, words in (("engineer", "spark"), ("analyst", "tableau")):
        saved = await client.put(
            "/search-preferences/default",
            params=scopes[name],
            json={"filters": {"keywords": words}},
        )
        assert saved.status_code == 200, saved.text

    await client.put(
        "/search-preferences/default",
        params=scopes["engineer"],
        json={"filters": {"keywords": "kafka"}},
    )
    other = await client.get("/search-preferences/default", params=scopes["analyst"])
    assert other.json()["filters"] == {"keywords": "tableau"}

    await client.delete("/search-preferences/default", params=scopes["engineer"])
    other = await client.get("/search-preferences/default", params=scopes["analyst"])
    assert other.json()["filters"] == {"keywords": "tableau"}


async def test_narrowing_one_profile_leaves_the_others_matches_and_scores(db_session) -> None:
    candidate = await _candidate(db_session)
    base = await _resume(db_session, candidate, BACKEND, 1)
    engineer, analyst = (
        Profile(
            candidate_id=candidate.id,
            label=label,
            base_resume_id=base.id,
            location="San Francisco, CA",
        )
        for label in ("engineer", "analyst")
    )
    posting = Posting(
        url="https://boards.greenhouse.io/apart/jobs/9",
        title="Backend Engineer",
        location="San Francisco, CA",
        description_raw="Python and PostgreSQL. 8+ years of experience required.",
        content_hash="apart-9",
    )
    db_session.add_all([engineer, analyst, posting])
    await db_session.flush()

    async def stored(profile: Profile) -> list[tuple]:
        rows = await db_session.execute(
            select(Match.id, Match.score, Match.reasons_json).where(Match.profile_id == profile.id)
        )
        return [tuple(row) for row in rows]

    await rescore(db_session)
    before = await stored(analyst)
    assert len(before) == len(await stored(engineer)) == 1

    engineer.max_required_experience_years = 2
    await db_session.flush()
    await rescore(db_session)

    assert await stored(engineer) == []
    assert await stored(analyst) == before
    assert analyst.max_required_experience_years is None
    refused = await db_session.scalars(select(MatchCheck.profile_id))
    assert list(refused) == [engineer.id]


# --- 2. hidden, declined, graded ------------------------------------------


async def test_a_skip_under_one_profile_is_not_a_skip_under_the_other(
    client, worker_session, pair, listings
) -> None:
    skipped = await client.post(
        f"/matches/{listings['engineer_match']}/decision",
        json={"decision": "skipped", "reason": "company"},
    )
    assert skipped.status_code == 200, skipped.text

    decided = await worker_session.execute(
        select(Match.profile_id).where(Match.decision.is_not(None))
    )
    assert [str(row.profile_id) for row in decided] == [pair["engineer"]]
    assert await _undecided(client, profile_id=pair["analyst"]) == [pair["analyst"]]
    assert await _undecided(client, profile_id=pair["engineer"]) == []


async def test_the_feed_of_every_profile_keeps_a_job_only_one_skipped(
    client, pair, listings
) -> None:
    """The dashboard's feed names no profile, and one job is listed on two sites.

    The other copy's decision was read across every profile, so a skip by one
    took the job from both.
    """
    assert sorted(await _undecided(client)) == sorted([pair["engineer"], pair["analyst"]])

    await client.post(
        f"/matches/{listings['engineer_match']}/decision", json={"decision": "skipped"}
    )

    assert await _undecided(client) == [pair["analyst"]]
    shown = (await client.get("/matches")).json()
    decisions = {
        card["profile_id"]: {source["decision"] for source in card["sources"]} for card in shown
    }
    assert decisions[pair["analyst"]] == {None}
    assert decisions[pair["engineer"]] == {"skipped", None}


async def test_a_grade_under_one_profile_is_not_the_others(
    client, worker_session, pair, listings
) -> None:
    graded = await client.post(
        "/labels",
        json={
            "profile_id": pair["engineer"],
            "posting_id": str(listings["posting"]),
            "relevance": 3,
        },
    )
    assert graded.status_code in (200, 201), graded.text

    labels = list(await worker_session.scalars(select(PostingLabel.profile_id)))
    assert [str(owner) for owner in labels] == [pair["engineer"]]
    summary = await client.get("/labels/summary", params={"profile_id": pair["analyst"]})
    assert summary.json()["total"] == 0


# --- 3. résumés ------------------------------------------------------------


async def test_the_other_profiles_base_is_never_picked(db_session) -> None:
    """The analyst's application stays on the analyst's résumé, however well the
    engineer's reads for the job. A base no profile holds may still be picked."""
    candidate = await _candidate(db_session)
    backend = await _resume(db_session, candidate, BACKEND, 1)
    data = await _resume(db_session, candidate, DATA, 2)
    engineer = Profile(candidate_id=candidate.id, label="engineer", base_resume_id=backend.id)
    analyst = Profile(candidate_id=candidate.id, label="analyst", base_resume_id=data.id)
    db_session.add_all([engineer, analyst])
    await db_session.flush()

    async def picked(profile: Profile) -> uuid.UUID | None:
        choice = await choose_base_resume(
            db_session, profile, BACKEND_POSTING, embedder=LexicalEmbedder()
        )
        return choice.resume_id if choice else None

    assert await picked(analyst) == data.id
    assert await picked(engineer) == backend.id

    spare = await _resume(db_session, candidate, BACKEND, 3)
    assert await picked(analyst) == spare.id


async def test_profiles_on_one_base_both_keep_it(db_session) -> None:
    candidate = await _candidate(db_session)
    shared = await _resume(db_session, candidate, BACKEND, 1)
    profiles = [
        Profile(candidate_id=candidate.id, label=label, base_resume_id=shared.id)
        for label in ("engineer", "analyst")
    ]
    db_session.add_all(profiles)
    await db_session.flush()

    for profile in profiles:
        choice = await choose_base_resume(db_session, profile, BACKEND_POSTING)
        assert choice is not None and choice.resume_id == shared.id


async def test_a_resume_prepared_for_one_profile_is_not_the_others(
    db_session, tmp_path, monkeypatch
) -> None:
    from apps.worker import apply_job

    class Stored:
        def path_for(self, ref: str):
            return tmp_path / ref

    (tmp_path / "night.pdf").write_bytes(b"%PDF")
    monkeypatch.setattr(apply_job, "get_storage", lambda: Stored())
    candidate = await _candidate(db_session)
    posting = Posting(url="https://boards.greenhouse.io/apart/jobs/7", title="Data Engineer")
    tailored = Resume(
        candidate_id=candidate.id, version=5, storage_ref="night.pdf", tailored_key="same-key"
    )
    engineer, analyst = (
        Profile(candidate_id=candidate.id, label=label) for label in ("engineer", "analyst")
    )
    db_session.add_all([posting, tailored, engineer, analyst])
    await db_session.flush()
    db_session.add_all(
        [
            Match(
                profile_id=engineer.id,
                posting_id=posting.id,
                score=0.9,
                tailored_resume_id=tailored.id,
            ),
            Match(profile_id=analyst.id, posting_id=posting.id, score=0.9),
        ]
    )
    application = Application(
        candidate_id=candidate.id, profile_id=analyst.id, posting_id=posting.id, url=posting.url
    )
    db_session.add(application)
    await db_session.flush()

    assert (await apply_job._prepared_resume(db_session, application, analyst, "same-key")) is None
    mine = await apply_job._prepared_resume(db_session, application, engineer, "same-key")
    assert mine is not None and mine.id == tailored.id


async def test_adopting_an_edit_on_one_review_leaves_the_others_base(
    client, worker_session, pair
) -> None:
    """The edited document can be one tailored for this job, so even a profile on
    the same base must not be handed it."""
    base = (await client.get(f"/profiles/{pair['engineer']}")).json()["base_resume_id"]
    await client.post(f"/resumes/{base}/set-base", params={"profile_id": pair["analyst"]})
    application_id = await _parked(
        client,
        {"candidate_id": pair["candidate_id"], "profile_id": pair["engineer"]},
        worker_session,
    )

    edited = await client.post(
        f"/applications/{application_id}/resume/edit", json={**EDIT, "adopt": True}
    )
    assert edited.status_code == 200, edited.text

    bases = {
        name: (await client.get(f"/profiles/{pair[name]}")).json()["base_resume_id"]
        for name in ("engineer", "analyst")
    }
    assert bases == {"engineer": edited.json()["tailored_resume_id"], "analyst": base}


# --- 4 and 5. answers on a form --------------------------------------------


def _questions() -> list[Question]:
    return [
        Question(key=key, label=label, kind=QuestionKind.TEXT)
        for key, label in (
            ("pay", "Salary expectation"),
            ("auth", "Work authorization"),
            ("phone", "Phone"),
            ("notice_period", "Notice period"),
            ("level", "Desired seniority level"),
            ("years", "Years of experience"),
            ("citizenship_status", "Citizenship status"),
            ("roles", "What roles are you looking for?"),
            ("target_seniority", "Target seniority"),
        )
    ]


def _person() -> Candidate:
    return Candidate(id=uuid.uuid4(), user_id=uuid.uuid4(), name="Ada", email="ada@example.com")


async def test_each_form_is_filled_from_its_own_profile() -> None:
    person = _person()
    engineer = Profile(
        label="engineer",
        phone="111",
        work_auth="US citizen",
        salary_expectation="$180,000",
        answers_kv_json={"notice_period": "Two weeks"},
    )
    analyst = Profile(label="analyst", phone="222", answers_kv_json={})

    first = build_answers(_questions(), person, engineer)
    second = build_answers(_questions(), person, analyst)

    assert (first["pay"], first["auth"]) == ("$180,000", "US citizen")
    # A gap in one is left for the owner, not filled from the other.
    assert second == {"phone": "222"}


async def test_an_answer_given_on_one_review_stays_on_that_application(
    client, worker_session, pair
) -> None:
    ids = {
        name: await _parked(
            client,
            {"candidate_id": pair["candidate_id"], "profile_id": pair[name]},
            worker_session,
            url=f"https://boards.greenhouse.io/apart/jobs/{number}",
        )
        for number, name in ((71, "engineer"), (72, "analyst"))
    }
    before = (await client.get(f"/profiles/{pair['analyst']}")).json()

    approved = await client.post(
        f"/applications/{ids['engineer']}/review",
        json={"approve": True, "answers": {"pay": "$180,000"}},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["review"]["owner_answers"] == {"pay": "$180,000"}

    other = (await client.get(f"/applications/{ids['analyst']}")).json()
    assert "$180,000" not in str(other)
    assert (await client.get(f"/profiles/{pair['analyst']}")).json() == before


async def test_what_the_owner_searches_for_is_never_an_answer() -> None:
    """§1: a search filter is not a statement about the applicant."""
    facts = {"phone": "111", "work_auth": "US citizen", "answers_kv_json": {}}
    plain = Profile(label="engineer", **facts)
    searching = Profile(
        label="engineer",
        **facts,
        target_seniority="staff",
        max_required_experience_years=37,
        citizenship_status="other_authorized",
        min_match_score=0.91,
    )

    filled = build_answers(_questions(), _person(), searching)

    assert filled == {"auth": "US citizen", "phone": "111"}
    assert filled == build_answers(_questions(), _person(), plain)


# --- 6. editing and deleting -----------------------------------------------


async def test_editing_one_profile_leaves_the_other_whole(client, pair) -> None:
    before = (await client.get(f"/profiles/{pair['analyst']}")).json()

    edited = await client.patch(
        f"/profiles/{pair['engineer']}",
        json={
            "label": "renamed",
            "phone": None,
            "work_auth": "Other",
            "salary_expectation": "$1",
            "answers": {"notice_period": "None"},
            "target_seniority": "senior",
        },
    )

    assert edited.status_code == 200, edited.text
    assert (await client.get(f"/profiles/{pair['analyst']}")).json() == before


async def test_deleting_one_profile_leaves_the_other_whole(
    client, worker_session, pair, listings
) -> None:
    """No route deletes a profile, so this is what the database does."""
    await _parked(
        client,
        {"candidate_id": pair["candidate_id"], "profile_id": pair["analyst"]},
        worker_session,
    )
    before = (await client.get(f"/profiles/{pair['analyst']}")).json()

    await worker_session.delete(await worker_session.get_one(Profile, uuid.UUID(pair["engineer"])))
    await worker_session.commit()

    assert (await client.get(f"/profiles/{pair['analyst']}")).json() == before
    assert await worker_session.get(Resume, uuid.UUID(before["base_resume_id"])) is not None
    owners = list(await worker_session.scalars(select(Match.profile_id)))
    assert [str(owner) for owner in owners] == [pair["analyst"]] * 2
    kept = list(await worker_session.scalars(select(Application.profile_id)))
    assert [str(owner) for owner in kept] == [pair["analyst"]]
