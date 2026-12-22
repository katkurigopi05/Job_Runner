"""Regression checks for the career analytics contract."""

from __future__ import annotations

import inspect
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.routers import analytics as analytics_router
from packages.career import analytics
from packages.career.contracts import ANALYTICS_CACHE_S, ConversionOut, GroupBy
from packages.core.models import Application, Company, InboundMessage, Posting, Profile, Resume
from packages.core.models_skill_links import PostingSkill, ResumeSkill
from packages.tailor.insights import REVIEW_BASIS_KEY


def test_salary_analytics_uses_only_posted_pay() -> None:
    assert "salary_expectation" not in inspect.getsource(analytics)


async def test_conversion_keeps_historical_stages_and_resume(
    db_session: AsyncSession, application: Application
) -> None:
    company = Company(name="Example")
    base = Resume(candidate_id=application.candidate_id, version=2, storage_ref="base.pdf")
    db_session.add_all([company, base])
    await db_session.flush()

    posting = Posting(
        company_id=company.id, url="https://example.com/job", title="Senior Data Engineer"
    )
    db_session.add(posting)
    await db_session.flush()
    tailored = Resume(
        candidate_id=application.candidate_id,
        version=3,
        storage_ref="tailored.pdf",
        tailored_for_posting_id=posting.id,
        parsed_json={REVIEW_BASIS_KEY: {"source_resume_id": str(base.id)}},
    )
    db_session.add(tailored)
    await db_session.flush()

    application.posting_id = posting.id
    application.tailored_resume_id = tailored.id
    application.status = "submitted"
    application.outcome = "rejected"
    application.outcome_at = application.created_at + timedelta(days=8)
    for classification, method, days in [
        ("acknowledgement", "alias", 0),
        ("interview", "inferred", 1),
        ("interview", "alias", 3),
        ("offer", "alias", 5),
    ]:
        db_session.add(
            InboundMessage(
                candidate_id=application.candidate_id,
                application_id=application.id,
                from_addr="recruiter@example.com",
                classification=classification,
                link_method=method,
                at=application.created_at + timedelta(days=days),
            )
        )
    await db_session.flush()

    groups: list[tuple[GroupBy, str]] = [
        ("source", "greenhouse"),
        ("company", "Example"),
        ("resume", "v2"),
        ("role", "data_engineer"),
    ]
    for by, key in groups:
        result = await analytics.conversion(db_session, by)
        (row,) = result.rows
        assert result.by == by
        assert row.key == key
        assert row.submitted == row.replied == row.interviewing == row.offered == row.rejected == 1
        assert row.median_days_to_reply == 3
        assert row.small_sample


async def test_salary_trends_annualize_open_in_area_ranges(db_session: AsyncSession) -> None:
    seen = datetime(2026, 8, 3, tzinfo=UTC)
    for period, low, high in [
        ("hour", 50, 75),
        ("day", 400, 600),
        ("week", 2_000, 3_000),
        ("month", 8_000, 12_000),
        ("year", 104_000, 156_000),
    ]:
        db_session.add(
            Posting(
                url=f"https://example.com/{period}",
                title="Data Engineer",
                location="San Francisco, CA",
                first_seen_at=seen,
                salary_min=low,
                salary_max=high,
                salary_period=period,
            )
        )
    for location, closed_at in [("Austin, TX", None), ("San Francisco, CA", seen)]:
        db_session.add(
            Posting(
                url=f"https://example.com/excluded/{location[:2]}",
                title="Data Engineer",
                location=location,
                is_remote=False,
                first_seen_at=seen,
                closed_at=closed_at,
                salary_min=1,
                salary_period="year",
            )
        )
    await db_session.flush()

    (point,) = await analytics.salary_trends(db_session)
    assert (point.role_family, point.month, point.postings) == ("data_engineer", "2026-08", 5)
    assert (point.median_min_yearly, point.median_max_yearly) == (104_000, 156_000)


async def test_skill_trends_bound_the_window_and_use_resume_links(
    db_session: AsyncSession, application: Application
) -> None:
    base = Resume(candidate_id=application.candidate_id, storage_ref="base.pdf")
    now = datetime.now(UTC)
    recent = now - timedelta(weeks=1)
    posting = Posting(url="https://example.com/recent", first_seen_at=recent)
    old = Posting(url="https://example.com/old", first_seen_at=now - timedelta(weeks=27))
    db_session.add_all([base, posting, old])
    await db_session.flush()

    profile = await db_session.get(Profile, application.profile_id)
    assert profile is not None
    profile.base_resume_id = base.id
    db_session.add(ResumeSkill(resume_id=base.id, skill="python"))
    db_session.add(PostingSkill(posting_id=old.id, skill="old_skill", strength="named"))
    for skill in ["python", *(f"skill_{index:02}" for index in range(30))]:
        db_session.add(PostingSkill(posting_id=posting.id, skill=skill, strength="named"))
    await db_session.flush()

    points = await analytics.skill_trends(db_session)
    assert len(points) == 30
    expected_week = (recent.date() - timedelta(days=recent.weekday())).isoformat()
    assert all(point.week == expected_week and point.postings == 1 for point in points)
    assert [point.skill for point in points if point.backed_by_base_resume] == ["python"]
    assert {"old_skill", "skill_29"}.isdisjoint(point.skill for point in points)


@pytest.mark.parametrize("by", ["team", ""])
async def test_conversion_rejects_unknown_groups(client: AsyncClient, by: str) -> None:
    response = await client.get("/analytics/conversion", params={"by": by})
    assert response.json()["error"]["code"] == "invalid_request"


async def test_conversion_response_is_cached_per_group_until_expiry(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[GroupBy] = []
    now = 100.0

    async def load(_: AsyncSession, by: GroupBy) -> ConversionOut:
        calls.append(by)
        return ConversionOut(by=by, rows=[])

    monkeypatch.setattr(analytics, "conversion", load)
    monkeypatch.setattr(analytics_router, "monotonic", lambda: now)
    monkeypatch.setitem(
        analytics_router._conversion_cache, "source", analytics_router._ReportCache()
    )
    monkeypatch.setitem(
        analytics_router._conversion_cache, "company", analytics_router._ReportCache()
    )

    for by in ["source", "source", "company"]:
        response = await client.get("/analytics/conversion", params={"by": by})
        assert response.status_code == 200
        assert response.json() == {"by": by, "rows": []}
    assert calls == ["source", "company"]

    now += ANALYTICS_CACHE_S
    response = await client.get("/analytics/conversion", params={"by": "source"})
    assert response.status_code == 200
    assert calls == ["source", "company", "source"]
