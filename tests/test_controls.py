"""Control-gate tests for auto-submit threshold, pause/resume, declining, and strict filters.

Covers only the cases not already proven by existing test files:
- Case 1 (threshold half): auto-submit requires a score at or above `profile.min_match_score`.
- Case 4: disabling `apply` via `/crawl/controls` stops new sends at once; resuming sends once.
- Case 5: declining keeps `skip_reason`, drops from `undecided_only=true`, and can be re-decided.
- Case 6: few or zero matches never lower `min_score` or relax a filter.
"""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from apps.worker import apply_job
from apps.worker import run as worker_run
from packages.ats.base import FillReport, Receipt
from packages.core.config import get_settings
from packages.core.enums import ApplicationStatus
from packages.core.models import Match, Posting


class _CountingAdapter:
    name = "greenhouse"

    def __init__(self) -> None:
        self.submitted_urls: list[str] = []

    async def submit(self, page: object) -> Receipt:
        url = str(page)
        self.submitted_urls.append(url)
        return Receipt(submitted=True, ats=self.name, url=url, confirmation_text="Received")


@pytest.fixture
def _auto_submit_enabled(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("AUTO_SUBMIT", "true")
    get_settings.cache_clear()
    yield
    monkeypatch.delenv("AUTO_SUBMIT", raising=False)
    get_settings.cache_clear()


@pytest.fixture
def _counting_pipeline(monkeypatch: pytest.MonkeyPatch) -> _CountingAdapter:
    adapter = _CountingAdapter()

    async def _fake(session, application, candidate, profile):
        await apply_job._decide(
            session, application, profile, FillReport(), adapter, application.url
        )

    monkeypatch.setattr(apply_job, "_run_pipeline", _fake)
    return adapter


async def _drain(worker_id: str = "controls-worker", limit: int = 10) -> int:
    processed = 0
    for _ in range(limit):
        if not await worker_run.run_once(worker_id=worker_id):
            break
        processed += 1
    return processed


async def test_auto_submit_requires_score_at_or_above_profile_threshold(
    client: AsyncClient,
    auto_submit_candidate: dict[str, str],
    _auto_submit_enabled,
    _counting_pipeline: _CountingAdapter,
    score_application,
) -> None:
    """Case 1: global + profile auto_submit still parks when unscored or below min_match_score."""
    profile_id = auto_submit_candidate["profile_id"]
    patched = await client.patch(f"/profiles/{profile_id}", json={"min_match_score": 0.75})
    assert patched.status_code == 200

    unscored_url = "https://boards.greenhouse.io/northwind/jobs/101"
    low_url = "https://boards.greenhouse.io/northwind/jobs/102"
    passing_url = "https://boards.greenhouse.io/northwind/jobs/103"

    unscored_id = (
        await client.post("/applications", json={**auto_submit_candidate, "url": unscored_url})
    ).json()["id"]
    low_id = (
        await client.post("/applications", json={**auto_submit_candidate, "url": low_url})
    ).json()["id"]
    passing_id = (
        await client.post("/applications", json={**auto_submit_candidate, "url": passing_url})
    ).json()["id"]

    await score_application(low_id, profile_id, score=0.50)
    await score_application(passing_id, profile_id, score=0.80)

    assert await _drain() == 3

    unscored = (await client.get(f"/applications/{unscored_id}")).json()
    low = (await client.get(f"/applications/{low_id}")).json()
    passing = (await client.get(f"/applications/{passing_id}")).json()

    assert unscored["status"] == ApplicationStatus.NEEDS_REVIEW
    assert low["status"] == ApplicationStatus.NEEDS_REVIEW
    assert passing["status"] == ApplicationStatus.SUBMITTED
    assert _counting_pipeline.submitted_urls == [passing_url]

    low_events = (await client.get(f"/applications/{low_id}/events")).json()
    assert any(
        (ev.get("payload") or {}).get("reason") == "match score is below the profile's threshold"
        for ev in low_events
    )


async def test_disabling_apply_pauses_new_sends_and_resuming_sends_once(
    client: AsyncClient,
    auto_submit_candidate: dict[str, str],
    _auto_submit_enabled,
    _counting_pipeline: _CountingAdapter,
    score_application,
) -> None:
    """Case 4: removing `apply` from enabled_kinds stops new sends; resuming sends nothing twice."""
    profile_id = auto_submit_candidate["profile_id"]
    first_url = "https://boards.greenhouse.io/contoso/jobs/201"
    second_url = "https://boards.greenhouse.io/contoso/jobs/202"

    first_id = (
        await client.post("/applications", json={**auto_submit_candidate, "url": first_url})
    ).json()["id"]
    await score_application(first_id, profile_id, score=0.90)
    assert await _drain() == 1
    assert (await client.get(f"/applications/{first_id}")).json()["status"] == "submitted"
    assert _counting_pipeline.submitted_urls == [first_url]

    paused = await client.put("/crawl/controls", json={"enabled_kinds": ["rescore"]})
    assert paused.status_code == 200
    assert "apply" not in paused.json()["enabled_kinds"]

    second_id = (
        await client.post("/applications", json={**auto_submit_candidate, "url": second_url})
    ).json()["id"]
    await score_application(second_id, profile_id, score=0.92)

    assert await worker_run.run_once(worker_id="controls-worker") is False
    assert (await client.get(f"/applications/{second_id}")).json()["status"] == "queued"
    assert _counting_pipeline.submitted_urls == [first_url]

    resumed = await client.put("/crawl/controls", json={"enabled_kinds": ["apply", "rescore"]})
    assert resumed.status_code == 200
    assert "apply" in resumed.json()["enabled_kinds"]

    assert await _drain() == 1
    assert await _drain() == 0
    assert (await client.get(f"/applications/{second_id}")).json()["status"] == "submitted"
    assert _counting_pipeline.submitted_urls == [first_url, second_url]


async def test_declining_keeps_reason_hides_from_undecided_feed_and_can_be_redecided(
    client: AsyncClient,
    complete_candidate: dict[str, str],
    worker_session: AsyncSession,
) -> None:
    """Case 5: skipping stores skip_reason, hides from undecided feed, and can be overwritten."""
    profile_id = uuid.UUID(complete_candidate["profile_id"])
    posting = Posting(
        url="https://example.com/controls/decline-1",
        title="Backend Engineer",
        location="San Francisco, CA",
        description_raw="Build Python APIs.",
    )
    worker_session.add(posting)
    await worker_session.flush()
    match = Match(profile_id=profile_id, posting_id=posting.id, score=0.82)
    worker_session.add(match)
    await worker_session.commit()

    before = (await client.get(f"/matches?profile_id={profile_id}&undecided_only=true")).json()
    assert [row["id"] for row in before] == [str(match.id)]

    declined = await client.post(
        f"/matches/{match.id}/decision",
        json={"decision": "skipped", "reason": "salary", "note": "below target"},
    )
    assert declined.status_code == 200
    body = declined.json()
    assert body["decision"] == "skipped"
    assert body["skip_reason"] == "salary"
    assert body["decision_note"] == "below target"

    after_decline = (
        await client.get(f"/matches?profile_id={profile_id}&undecided_only=true")
    ).json()
    assert after_decline == []

    undone = await client.post(f"/matches/{match.id}/decision", json={"decision": "interested"})
    assert undone.status_code == 200
    assert undone.json()["decision"] == "interested"
    assert undone.json()["skip_reason"] is None
    assert (await client.get(f"/matches/summary?profile_id={profile_id}")).json()["interested"] == 1


async def test_few_or_zero_matches_never_lowers_threshold_or_filter(
    client: AsyncClient,
    complete_candidate: dict[str, str],
    worker_session: AsyncSession,
) -> None:
    """Case 6: sparse or empty results keep min_score and explicit filters intact."""
    profile_id = uuid.UUID(complete_candidate["profile_id"])
    specs = [
        ("https://example.com/controls/sparse-1", "Backend Engineer", "San Francisco, CA", 0.20),
        ("https://example.com/controls/sparse-2", "Backend Engineer", "San Francisco, CA", 0.35),
        ("https://example.com/controls/sparse-3", "Backend Engineer", "San Francisco, CA", 0.45),
    ]
    for url, title, location, score in specs:
        posting = Posting(
            url=url,
            title=title,
            location=location,
            description_raw="Onsite Python role.",
        )
        worker_session.add(posting)
        await worker_session.flush()
        worker_session.add(Match(profile_id=profile_id, posting_id=posting.id, score=score))
    await worker_session.commit()

    none_above = (await client.get(f"/matches?profile_id={profile_id}&min_score=0.80")).json()
    assert none_above == []

    only_one = (await client.get(f"/matches?profile_id={profile_id}&min_score=0.40")).json()
    assert len(only_one) == 1
    assert only_one[0]["score"] == pytest.approx(0.45)

    none_remote = (await client.get(f"/matches?profile_id={profile_id}&remote=true")).json()
    assert none_remote == []
