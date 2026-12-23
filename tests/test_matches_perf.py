"""Guard the amount of data loaded for a match page without relying on wall time."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import event

from apps.api.routers import matches
from packages.core.models import Match, Posting

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def ranked_postings(worker_session, complete_candidate):
    profile_id = uuid.UUID(complete_candidate["profile_id"])
    postings = [
        Posting(
            url=f"https://example.com/perf/{i}",
            title=f"Role {i}",
            location="San Francisco, CA",
            description_raw="Kubernetes" if i == 119 else "Python",
        )
        for i in range(120)
    ]
    worker_session.add_all(postings)
    await worker_session.flush()
    worker_session.add_all(
        Match(profile_id=profile_id, posting_id=p.id, score=1 - i / 120)
        for i, p in enumerate(postings)
    )
    await worker_session.commit()


@pytest.fixture
def executed_sql(engine):
    """Ignore fixture inserts, which include all mapped columns."""
    seen: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("SELECT"):
            seen.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    yield seen
    event.remove(engine.sync_engine, "before_cursor_execute", record)


async def test_the_feed_never_selects_the_embedding(
    client: AsyncClient, executed_sql: list[str], ranked_postings
) -> None:
    """The regression. `select(Match, Posting)` loads every mapped column
    unless told otherwise, and nothing here reads the vector."""
    assert (await client.get("/matches")).status_code == 200

    selects = [s for s in executed_sql if "description_embedding" in s]
    assert not selects, (
        "GET /matches is loading description_embedding again — "
        f"{len(selects)} statement(s) reference it"
    )


async def test_only_a_batch_of_descriptions_is_read_for_the_desk(
    client: AsyncClient, executed_sql: list[str], ranked_postings, monkeypatch
) -> None:
    checked = []
    original = matches.filter_matches

    def count(posting, filters):
        checked.append(posting.id)
        return original(posting, filters)

    monkeypatch.setattr(matches, "filter_matches", count)
    response = await client.get("/matches?limit=6&include_applied=false")
    assert response.status_code == 200
    assert [r["title"] for r in response.json()] == [f"Role {i}" for i in range(6)]
    assert 6 <= len(checked) < 120
    # `IS NULL` is answered from the row's null bitmap: the text is not read.
    untested = [s.replace("postings.description_raw IS NULL", "") for s in executed_sql]
    reads = [s for s in untested if "description_raw" in s]
    assert len(reads) == 1
    assert "matches.id IN" in reads[0]


async def test_a_narrow_filter_continues_beyond_the_first_batch(
    client: AsyncClient, ranked_postings
) -> None:
    response = await client.get("/matches?limit=1&keywords=kubernetes")
    assert response.status_code == 200
    assert [r["title"] for r in response.json()] == ["Role 119"]
