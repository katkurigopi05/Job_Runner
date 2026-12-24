"""Hard-filter reports, using synthetic rows in read-only database queries."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from apps.api.deps import db_session
from apps.api.main import app
from packages.core.enums import CitizenshipStatus
from packages.core.models import Company, MatchCheck, Posting, Profile
from packages.matching.filters import apply_filters
from packages.matching.hidden import HiddenBy, hidden_counts, hidden_postings, kind_of
from tests.conftest import TEST_DATABASE_URL


def _filter_reasons(*, profile_fields=None, **posting_fields):
    profile = Profile(**(profile_fields or {}))
    posting = Posting(**posting_fields)
    return apply_filters(profile, posting).reasons


@pytest.mark.parametrize(
    ("kind", "profile_fields", "posting_fields"),
    [
        (HiddenBy.PLACE, {"location": "San Francisco, CA"}, {"location": "Toronto, Canada"}),
        (
            HiddenBy.SPONSORSHIP,
            {"needs_sponsorship": True},
            {"description_raw": "We do not offer visa sponsorship."},
        ),
        (
            HiddenBy.CITIZENSHIP,
            {"citizenship_status": CitizenshipStatus.PERMANENT_RESIDENT},
            {"description_raw": "US citizens only."},
        ),
        (HiddenBy.CLEARANCE, {}, {"description_raw": "Active security clearance required."}),
        (HiddenBy.LEVEL, {"target_seniority": "senior"}, {"title": "Software Engineer Intern"}),
        (
            HiddenBy.EXPERIENCE,
            {"max_required_experience_years": 3},
            {
                "description_raw": (
                    "Minimum qualifications:\n- 7+ years of experience in software engineering."
                )
            },
        ),
        (HiddenBy.OTHER, {}, {"closed_at": datetime(2026, 12, 1, tzinfo=UTC)}),
    ],
)
def test_kind_of_real_filter_output(kind, profile_fields, posting_fields):
    reasons = _filter_reasons(profile_fields=profile_fields, **posting_fields)
    assert len(reasons) == 1
    assert kind_of(reasons[0]) == kind


def _synthetic_table(model, rows):
    table = model.__table__
    selects = [
        select(*(literal(value, table.c[name].type).label(name) for name, value in row.items()))
        for row in rows
    ]
    statement = union_all(*selects) if len(selects) > 1 else selects[0]
    return statement.cte(table.name)


@pytest_asyncio.fixture
async def hidden_data():
    profile_id, other_profile, company_id = uuid4(), uuid4(), uuid4()
    place = _filter_reasons(
        profile_fields={"location": "San Francisco, CA"}, location="Toronto, Canada"
    )
    clearance = _filter_reasons(description_raw="Active security clearance required.")
    assert place and clearance

    postings = []
    checks = []
    for day, title, reasons, owner, closed in [
        (1, "Backend Software Engineer", place, profile_id, False),
        (2, "Frontend Software Engineer", place + clearance, profile_id, False),
        (3, "Cashier", place, profile_id, False),
        (4, "Closed Software Engineer", place, profile_id, True),
        (5, "Other Profile Software Engineer", place, other_profile, False),
    ]:
        posting_id = uuid4()
        seen = datetime(2026, 12, day, tzinfo=UTC)
        postings.append(
            dict(
                id=posting_id,
                company_id=company_id,
                title=title,
                location="Toronto, Canada",
                url=f"https://example.com/jobs/{day}",
                first_seen_at=seen,
                published_at=None,
                closed_at=seen if closed else None,
            )
        )
        checks.append(dict(profile_id=owner, posting_id=posting_id, reasons_json=reasons))
    tables = (
        _synthetic_table(Posting, postings),
        _synthetic_table(MatchCheck, checks),
        _synthetic_table(Company, [dict(id=company_id, name="Example")]),
    )

    class SyntheticSession(AsyncSession):
        async def execute(self, statement, *args, **kwargs):
            return await super().execute(statement.add_cte(*tables), *args, **kwargs)

    engine = create_async_engine(
        TEST_DATABASE_URL,
        connect_args={"server_settings": {"default_transaction_read_only": "on"}},
    )
    try:
        async with SyntheticSession(engine) as session:
            yield session, profile_id, place + clearance
    finally:
        await engine.dispose()


async def test_hidden_counts(hidden_data):
    session, profile_id, _ = hidden_data
    counts = await hidden_counts(session, profile_id, it_only=False)
    assert [(count.kind, count.total, count.only) for count in counts[:2]] == [
        (HiddenBy.PLACE, 3, 2),
        (HiddenBy.CLEARANCE, 1, 0),
    ]
    assert len(counts) == len(HiddenBy)
    assert all(count.total == count.only == 0 for count in counts[2:])

    it_roles = await hidden_counts(session, profile_id, it_only=True)
    assert (it_roles[0].kind, it_roles[0].total) == (HiddenBy.PLACE, 2)


async def test_hidden_postings_filters_before_pagination(hidden_data):
    session, profile_id, reasons = hidden_data
    all_jobs = await hidden_postings(
        session, profile_id, HiddenBy.PLACE, it_only=False, limit=50, offset=0
    )
    assert [job.title for job in all_jobs] == [
        "Cashier",
        "Frontend Software Engineer",
        "Backend Software Engineer",
    ]

    first = await hidden_postings(
        session, profile_id, HiddenBy.PLACE, it_only=True, limit=1, offset=0
    )
    assert len(first) == 1
    assert first[0].model_dump(mode="json") == {
        "title": "Frontend Software Engineer",
        "company": "Example",
        "place": "Toronto, Canada",
        "url": "https://example.com/jobs/2",
        "reasons": reasons,
        "reason_kinds": ["place", "clearance"],
    }

    second = await hidden_postings(
        session, profile_id, HiddenBy.PLACE, it_only=True, limit=1, offset=1
    )
    assert [job.title for job in second] == ["Backend Software Engineer"]


async def test_hidden_routes(hidden_data, monkeypatch):
    session, profile_id, _ = hidden_data
    monkeypatch.setitem(app.dependency_overrides, db_session, lambda: session)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost") as client:
        params = {"profile_id": str(profile_id)}
        counts = await client.get("/hidden", params={**params, "it_only": False})
        assert counts.status_code == 200
        assert counts.json()[0] == {"kind": "place", "total": 3, "only": 2}

        postings = await client.get("/hidden/place", params=params)
        assert postings.status_code == 200
        assert [job["title"] for job in postings.json()] == [
            "Frontend Software Engineer",
            "Backend Software Engineer",
        ]

        page = await client.get("/hidden/place", params={**params, "limit": 1, "offset": 1})
        assert page.status_code == 200
        assert [job["title"] for job in page.json()] == ["Backend Software Engineer"]
        all_counts = await client.get("/hidden")
        assert all_counts.status_code == 200
        assert all_counts.json()[:2] == [
            {"kind": "place", "total": 3, "only": 2},
            {"kind": "clearance", "total": 1, "only": 0},
        ]

        all_postings = await client.get("/hidden/place")
        assert all_postings.status_code == 200
        assert [job["title"] for job in all_postings.json()] == [
            "Other Profile Software Engineer",
            "Frontend Software Engineer",
            "Backend Software Engineer",
        ]
        assert (await client.get("/hidden/unknown", params=params)).status_code == 400
