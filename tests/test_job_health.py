"""The job-health warning, from the scorer to the stored match and the shared copy.

On 2026-12-23 it showed on 50,345 of 71,484 open matches, 43,020 of them jobs
whose description had never been read. Its rules are in `test_legitimacy.py`.

- The scorer finds the closed listing of a job listed again. It was only ever
  given the open ones, so the rule could not see it.
- A refresh writes the warning and nothing else, and only when asked to.
- A doubt with nothing seen behind it is not shown.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from packages.core.models import Candidate, Company, Match, Posting, Profile, User
from packages.export.fit import _live_doubts
from packages.matching.embed import LexicalEmbedder
from packages.matching.job_health import refresh
from packages.matching.score import score_and_store

NOW = datetime.now(UTC)
OLD = {
    "tier": "caution",
    "signals": [
        {
            "name": "description_quality",
            "weight": "concerning",
            "finding": "description is 0 words; too short to state a scope",
        }
    ],
    "advisories": [],
}


async def _profile(db_session) -> Profile:
    mail = f"o-{uuid.uuid4().hex[:8]}@example.com"
    user = User(email=mail)
    db_session.add(user)
    await db_session.flush()
    candidate = Candidate(user_id=user.id, name="Owner", email=mail)
    db_session.add(candidate)
    await db_session.flush()
    profile = Profile(candidate_id=candidate.id, label="primary", location="San Francisco, CA, USA")
    db_session.add(profile)
    await db_session.flush()
    return profile


async def _posting(db_session, company: Company, **changes: object) -> Posting:
    values: dict[str, object] = {
        "url": f"https://example.com/jobs/{uuid.uuid4().hex}",
        "title": "Backend Engineer",
        "location": "San Francisco, CA",
        "first_seen_at": NOW - timedelta(days=2),
        **changes,
    }
    posting = Posting(company_id=company.id, **values)
    db_session.add(posting)
    await db_session.flush()
    return posting


async def _company(db_session) -> Company:
    company = Company(name=f"Imaginary {uuid.uuid4().hex[:8]}")
    db_session.add(company)
    await db_session.flush()
    return company


async def test_the_scorer_sees_the_listing_that_closed(db_session) -> None:
    profile, company = await _profile(db_session), await _company(db_session)
    await _posting(db_session, company, closed_at=NOW - timedelta(days=12))
    listed_again = await _posting(db_session, company)
    elsewhere = await _posting(db_session, await _company(db_session))

    await score_and_store(
        db_session, profile, [listed_again, elsewhere], embedder=LexicalEmbedder()
    )

    async def finding(posting: Posting) -> str:
        reasons = await db_session.scalar(
            select(Match.reasons_json).where(Match.posting_id == posting.id)
        )
        signals = {s["name"]: s["finding"] for s in reasons["legitimacy"]["signals"]}
        return signals["reposting"]

    assert await finding(listed_again) == "listed again 10 days after an earlier one closed"
    assert await finding(elsewhere) == "no earlier listing that closed"


async def test_a_refresh_writes_the_warning_and_nothing_else(db_session) -> None:
    profile, company = await _profile(db_session), await _company(db_session)
    unread = await _posting(db_session, company)
    closed = await _posting(db_session, company, title="Closed", closed_at=NOW)
    for posting in (unread, closed):
        db_session.add(
            Match(
                profile_id=profile.id,
                posting_id=posting.id,
                score=0.31,
                reasons_json={"matched_terms": ["python"], "legitimacy": OLD},
            )
        )
    await db_session.flush()

    async def stored(posting_id: uuid.UUID) -> tuple[float, dict]:
        row = await db_session.execute(
            select(Match.score, Match.reasons_json).where(Match.posting_id == posting_id)
        )
        return tuple(row.one())  # type: ignore[return-value]

    unread_id, closed_id = unread.id, closed.id

    counted = await refresh(db_session, write=False)
    assert counted["caution -> unread"] >= 1
    assert (await stored(unread_id))[1]["legitimacy"] == OLD

    await refresh(db_session, write=True)
    score, reasons = await stored(unread_id)
    assert score == 0.31 and reasons["matched_terms"] == ["python"]
    assert reasons["legitimacy"]["tier"] == "unread"
    assert (await stored(closed_id))[1]["legitimacy"] == OLD

    again = await refresh(db_session, write=True)
    assert "caution -> unread" not in again


def test_a_shared_copy_doubts_only_what_was_seen() -> None:
    seen = {"tier": "caution", "signals": OLD["signals"], "advisories": []}
    neutral = [{"name": "freshness", "weight": "neutral", "finding": "open for 70 days"}]

    assert len([*_live_doubts(seen)]) == 2
    assert [*_live_doubts({"tier": "unread", "signals": neutral, "advisories": []})] == []
    assert [*_live_doubts({"tier": "caution", "signals": neutral, "advisories": []})] == []
