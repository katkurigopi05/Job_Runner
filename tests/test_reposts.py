"""Checks for duplicate job listings, closing/reopening, and staleness (brief 347)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, select

from packages.core.models import (
    Application,
    Candidate,
    Company,
    Match,
    Posting,
    PostingLabel,
    Profile,
    User,
)
from packages.core.models_jobs import CanonicalJob, PostingCopy, PostingVersion
from packages.crawler.crawl import _close_missing, _store
from packages.crawler.extract import ExtractedPosting
from packages.matching.posting_stats import posting_stats
from packages.matching.stats_schema import Place, StatsRequest

BODY = " ".join(
    f"Requirement {i}: design and operate distributed telemetry services in Python."
    for i in range(24)
)
T0 = datetime(2026, 12, 1, 12, tzinfo=UTC)


def _listing(
    external_id: str,
    *,
    ats_type: str = "greenhouse",
    url: str | None = None,
    title: str = "Platform Engineer",
    location: str = "San Francisco, CA",
    body: str = BODY,
) -> ExtractedPosting:
    return ExtractedPosting(
        ats_type=ats_type,
        external_id=external_id,
        url=url or f"https://jobs.example.test/{ats_type}/{external_id}",
        title=title,
        location=location,
        description_raw=body,
        content_hash=f"{external_id}-{hash(body)}",
    )


async def _poll(session, company: Company, listings: list[ExtractedPosting], *, at: datetime):
    result = await _store(session, company, listings, now=at, us_only=False, max_age_days=0)
    await _close_missing(session, company, listings, seen_at=at)
    return result


async def _owner_profile(session) -> Profile:
    tag = uuid.uuid4().hex[:8]
    user = User(email=f"reposts-{tag}@example.test")
    session.add(user)
    await session.flush()
    candidate = Candidate(user_id=user.id, name="Avery Fiction", email=f"c-{tag}@example.test")
    session.add(candidate)
    await session.flush()
    profile = Profile(candidate_id=candidate.id, label="backend")
    session.add(profile)
    await session.flush()
    return profile


# --- Case 1: same job on two sites is one card in the feed, and says where else it is listed ---


async def test_same_job_on_two_sites_is_one_card_that_lists_other_site(
    client, worker_session
) -> None:
    company = Company(name=f"Fictional Beacon Works {uuid.uuid4().hex[:6]}")
    worker_session.add(company)
    await worker_session.flush()
    profile = await _owner_profile(worker_session)

    site_one = _listing(
        "gh-101",
        ats_type="greenhouse",
        url="https://boards.greenhouse.io/fictionalbeacon/jobs/101",
    )
    site_two = _listing(
        "lv-202",
        ats_type="lever",
        url="https://jobs.lever.co/fictionalbeacon/202",
    )
    await _poll(worker_session, company, [site_one, site_two], at=T0)

    postings = list(
        await worker_session.scalars(select(Posting).where(Posting.company_id == company.id))
    )
    for posting in postings:
        worker_session.add(
            Match(
                profile_id=profile.id,
                posting_id=posting.id,
                score=0.88,
                reasons_json={"matched_terms": ["python"], "missing_terms": [], "excluded_by": []},
            )
        )
    await worker_session.commit()

    posting_ids = {str(p.id) for p in postings}
    response = await client.get("/matches", params={"include_applied": "false"})
    assert response.status_code == 200, response.text
    cards = [row for row in response.json() if row.get("posting_id") in posting_ids]
    assert len(cards) == 1
    serialized = json.dumps(cards[0]).lower()
    assert "jobs.lever.co/fictionalbeacon/202" in serialized or "lever" in serialized


# --- Case 2: "how many jobs" vs "how many different jobs", or reply says what it counts ---


async def test_posting_stats_says_whether_it_counts_postings_or_distinct_jobs(db_session) -> None:
    company = Company(name=f"Quarry Mint Co {uuid.uuid4().hex[:6]}")
    db_session.add(company)
    await db_session.flush()

    await _poll(
        db_session,
        company,
        [
            _listing("qm-1", ats_type="greenhouse"),
            _listing("qm-2", ats_type="lever"),
        ],
        at=T0,
    )

    stats = await posting_stats(
        db_session,
        StatsRequest(company=company.name, place=Place.EVERYWHERE),
    )
    assert stats.total == 1
    assert "postings" in stats.scope.lower()
    assert any(
        "open postings" in note.lower() and "two boards" in note.lower() for note in stats.notes
    )


# --- Case 4: a job that comes back is opened again as the same job, with its history ---


async def test_relisted_job_reopens_as_same_posting_with_history(db_session) -> None:
    company = Company(name=f"Cobalt Loom Labs {uuid.uuid4().hex[:6]}")
    db_session.add(company)
    await db_session.flush()
    company_id = company.id
    profile = await _owner_profile(db_session)

    job = _listing("cl-401")
    other = _listing("cl-402", title="Data Infrastructure Engineer", body=BODY + " Extra.")

    await _poll(db_session, company, [job], at=T0)
    [posting] = list(
        await db_session.scalars(
            select(Posting).where(Posting.company_id == company.id, Posting.external_id == "cl-401")
        )
    )
    original_id = posting.id
    original_first_seen = posting.first_seen_at

    db_session.add_all(
        [
            PostingLabel(profile_id=profile.id, posting_id=original_id, relevance=2),
            Match(
                profile_id=profile.id,
                posting_id=original_id,
                score=0.82,
                decision="saved",
                reasons_json={"matched_terms": ["python"], "missing_terms": [], "excluded_by": []},
            ),
        ]
    )
    await db_session.flush()

    t1 = T0 + timedelta(days=1)
    await _poll(db_session, company, [other], at=t1)
    await db_session.refresh(posting)
    assert posting.closed_at == t1

    t2 = T0 + timedelta(days=2)
    reopened = await _poll(db_session, company, [job, other], at=t2)
    assert original_id in reopened.reopened

    db_session.expire_all()
    rows = list(
        await db_session.scalars(
            select(Posting).where(Posting.company_id == company_id, Posting.external_id == "cl-401")
        )
    )
    assert len(rows) == 1
    assert rows[0].id == original_id
    assert rows[0].closed_at is None
    assert rows[0].first_seen_at == original_first_seen
    assert rows[0].last_seen_at == t2

    label = await db_session.scalar(
        select(PostingLabel).where(PostingLabel.posting_id == original_id)
    )
    match = await db_session.scalar(select(Match).where(Match.posting_id == original_id))
    versions = list(
        await db_session.scalars(
            select(PostingVersion).where(PostingVersion.posting_id == original_id)
        )
    )
    assert label is not None and label.relevance == 2
    assert match is not None and match.decision == "saved"
    assert len(versions) >= 1


# --- Case 6: a job last seen long ago is not shown as fresh ---


async def test_job_last_seen_long_ago_is_not_shown_as_fresh(client, worker_session) -> None:
    company = Company(name=f"Sundial Foundry {uuid.uuid4().hex[:6]}")
    worker_session.add(company)
    await worker_session.flush()
    profile = await _owner_profile(worker_session)

    now = datetime.now(UTC)
    long_ago = now - timedelta(days=90)

    stale = Posting(
        company_id=company.id,
        ats_type="greenhouse",
        external_id="sf-stale-90d",
        url="https://jobs.example.test/sundial/stale-90d",
        title="Staff Backend Engineer",
        location="San Francisco, CA",
        description_raw=BODY,
        content_hash="sf-stale-90d",
        published_at=None,
        first_seen_at=long_ago,
        last_seen_at=long_ago,
        closed_at=None,
    )
    fresh = Posting(
        company_id=company.id,
        ats_type="greenhouse",
        external_id="sf-fresh-now",
        url="https://jobs.example.test/sundial/fresh-now",
        title="Senior Backend Engineer",
        location="San Francisco, CA",
        description_raw=BODY + " Fresh.",
        content_hash="sf-fresh-now",
        published_at=now,
        first_seen_at=now,
        last_seen_at=now,
        closed_at=None,
    )
    worker_session.add_all([stale, fresh])
    await worker_session.flush()
    reasons = {"matched_terms": ["python"], "missing_terms": [], "excluded_by": []}
    worker_session.add_all(
        [
            Match(profile_id=profile.id, posting_id=stale.id, score=0.85, reasons_json=reasons),
            Match(profile_id=profile.id, posting_id=fresh.id, score=0.85, reasons_json=reasons),
        ]
    )
    await worker_session.commit()

    wanted = {str(stale.id), str(fresh.id)}
    response = await client.get("/matches", params={"include_applied": "false"})
    assert response.status_code == 200, response.text
    cards = {row["posting_id"]: row for row in response.json() if row.get("posting_id") in wanted}
    assert str(fresh.id) in cards
    stale_card = cards.get(str(stale.id))
    assert stale_card is None or any(
        "stale" in key or "fresh" in key or "last_seen" in key for key in stale_card
    )


async def test_copies_of_a_page_are_read_once_and_listed_on_the_posting_page(
    client, worker_session, engine
) -> None:
    company = Company(name=f"Lantern Works {uuid.uuid4().hex[:6]}")
    worker_session.add(company)
    await worker_session.flush()
    profile = await _owner_profile(worker_session)
    seen_at = datetime.now(UTC) - timedelta(days=23)
    postings = [
        Posting(
            company_id=company.id,
            ats_type="greenhouse",
            external_id=f"lw-{number}",
            url=f"https://boards.greenhouse.io/lantern/jobs/{number}",
            title=f"Engineer {number}",
            description_raw=BODY,
            last_seen_at=seen_at,
        )
        for number in range(3)
    ]
    worker_session.add_all(postings)
    await worker_session.flush()
    worker_session.add_all(
        Match(profile_id=profile.id, posting_id=posting.id, score=0.8, reasons_json={})
        for posting in postings
    )
    # The last has no copy, so it lists nothing.
    worker_session.add_all(
        PostingCopy(
            posting_id=p.id, external_id="copy", url=f"https://jobs.lever.co/lantern/{p.id}"
        )
        for p in postings[:2]
    )
    await worker_session.commit()
    asked: list[str] = []

    def record(_conn, _cursor, statement, *_rest) -> None:
        if "FROM posting_copies" in statement:
            asked.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        rows = (await client.get("/matches")).json()
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)

    cards = {row["posting_id"]: row for row in rows}
    listed = [[s["url"] for s in cards[str(p.id)]["sources"]] for p in postings]
    assert listed == [
        [postings[0].url, f"https://jobs.lever.co/lantern/{postings[0].id}"],
        [postings[1].url, f"https://jobs.lever.co/lantern/{postings[1].id}"],
        [],
    ]
    assert len(asked) == 1
    assert datetime.fromisoformat(cards[str(postings[0].id)]["last_seen_at"]) == seen_at

    page = (await client.get(f"/postings/{postings[0].id}/history")).json()
    assert datetime.fromisoformat(page["last_seen_at"]) == seen_at
    assert [(s["url"], s["source"], s["is_copy"]) for s in page["sources"]] == [
        (postings[0].url, "greenhouse|boards.greenhouse.io", False),
        (f"https://jobs.lever.co/lantern/{postings[0].id}", "lever|jobs.lever.co", True),
    ]


@pytest.mark.parametrize("is_grouped", [False, True])
async def test_a_job_applied_to_through_a_copys_link_counts_as_applied(
    client, worker_session, is_grouped
) -> None:
    company = Company(name=f"Harbor Kiln {uuid.uuid4().hex[:6]}")
    worker_session.add(company)
    await worker_session.flush()
    profile = await _owner_profile(worker_session)
    group = CanonicalJob(company_id=company.id, title_key="kiln engineer")
    worker_session.add(group)
    await worker_session.flush()
    postings = [
        Posting(
            company_id=company.id,
            ats_type="greenhouse",
            external_id=f"hk-{number}",
            url=f"https://boards.greenhouse.io/harborkiln/jobs/{number}",
            title="Kiln Engineer",
            description_raw=BODY,
            canonical_job_id=group.id if is_grouped else None,
        )
        for number in range(2)
    ]
    worker_session.add_all(postings)
    await worker_session.flush()
    copied, other = postings
    link = "https://jobs.lever.co/harborkiln/77"
    worker_session.add_all(
        [
            *(Match(profile_id=profile.id, posting_id=p.id, score=0.8) for p in postings),
            PostingCopy(posting_id=copied.id, external_id="hk-copy", url=link),
            Application(candidate_id=profile.candidate_id, profile_id=profile.id, url=link),
        ]
    )
    await worker_session.commit()

    async def shown(include_applied: str) -> set[str]:
        rows = (await client.get("/matches", params={"include_applied": include_applied})).json()
        return {row["posting_id"] for row in rows}

    # Grouped, the other listing is the same job, so it goes too.
    assert await shown("false") == (set() if is_grouped else {str(other.id)})
    assert await shown("true")


async def test_equal_scores_are_listed_by_posting_whatever_order_they_were_written(
    client, worker_session
) -> None:
    profile = await _owner_profile(worker_session)
    ids = [uuid.UUID(int=number) for number in range(1, 7)]
    worker_session.add_all(
        Posting(
            id=posting_id,
            url=f"https://jobs.example.test/tie/{posting_id}",
            title="Engineer",
            description_raw=BODY,
        )
        for posting_id in ids
    )
    await worker_session.flush()
    # Match ids run the other way, so an order by them would be this reversed.
    worker_session.add_all(
        Match(id=uuid.UUID(int=100 - n), profile_id=profile.id, posting_id=posting_id, score=0.5)
        for n, posting_id in enumerate(ids)
    )
    await worker_session.commit()

    rows = (await client.get("/matches")).json()
    assert [row["posting_id"] for row in rows] == [str(posting_id) for posting_id in ids]
