"""`GET /applications` carries each application's own job title and score."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Application, Match, Posting, Profile

pytestmark = pytest.mark.asyncio

#: More than the feed's page of 50, which is where the score used to come from.
BETTER_MATCHES = 60


def _ids(candidate: dict[str, str]) -> dict[str, uuid.UUID]:
    return {key: uuid.UUID(candidate[key]) for key in ("candidate_id", "profile_id")}


async def _posting(session: AsyncSession, url: str, title: str, **fields) -> Posting:
    posting = Posting(url=url, title=title, location="San Francisco, CA", **fields)
    session.add(posting)
    await session.flush()
    return posting


async def _matches(client: AsyncClient) -> dict[str, dict | None]:
    response = await client.get("/applications")
    assert response.status_code == 200, response.text
    return {row["url"]: row["match"] for row in response.json()}


async def test_a_match_far_down_the_list_still_shows_its_score(
    client: AsyncClient, worker_session: AsyncSession, complete_candidate: dict[str, str]
) -> None:
    ids = _ids(complete_candidate)
    for number in range(BETTER_MATCHES):
        better = await _posting(worker_session, f"https://example.com/better/{number}", "Better")
        worker_session.add(Match(profile_id=ids["profile_id"], posting_id=better.id, score=0.9))
    low = await _posting(worker_session, "https://example.com/low", "Platform Engineer")
    worker_session.add_all(
        [
            Match(profile_id=ids["profile_id"], posting_id=low.id, score=0.12),
            Application(**ids, url=low.url),
        ]
    )
    await worker_session.commit()

    assert await _matches(client) == {low.url: {"title": "Platform Engineer", "score": 0.12}}


async def test_an_application_with_no_match_is_unknown_and_not_zero(
    client: AsyncClient, worker_session: AsyncSession, complete_candidate: dict[str, str]
) -> None:
    ids = _ids(complete_candidate)
    unscored = await _posting(worker_session, "https://example.com/unscored", "Unscored")
    worker_session.add_all(
        [
            Application(**ids, url=unscored.url),
            Application(**ids, url="https://example.com/never-crawled"),
        ]
    )
    await worker_session.commit()

    assert await _matches(client) == {
        unscored.url: None,
        "https://example.com/never-crawled": None,
    }


async def test_another_profiles_score_is_never_shown(
    client: AsyncClient, worker_session: AsyncSession, complete_candidate: dict[str, str]
) -> None:
    ids = _ids(complete_candidate)
    other = Profile(candidate_id=ids["candidate_id"], label="other")
    worker_session.add(other)
    posting = await _posting(worker_session, "https://example.com/shared", "Shared")
    worker_session.add_all(
        [
            Match(profile_id=other.id, posting_id=posting.id, score=0.8),
            Application(**ids, url=posting.url),
        ]
    )
    await worker_session.commit()

    assert await _matches(client) == {posting.url: None}


async def test_the_linked_posting_wins_then_an_open_one_when_an_address_is_stored_twice(
    client: AsyncClient, worker_session: AsyncSession, complete_candidate: dict[str, str]
) -> None:
    ids = _ids(complete_candidate)
    closed = datetime(2026, 1, 1, tzinfo=UTC)
    linked_url, open_url = "https://example.com/linked", "https://example.com/open"
    linked = await _posting(worker_session, linked_url, "Linked", closed_at=closed)
    linked_other = await _posting(worker_session, linked_url, "Not linked")
    old = await _posting(worker_session, open_url, "Closed", closed_at=closed)
    current = await _posting(worker_session, open_url, "Open")
    scores = ((linked, 0.2), (linked_other, 0.9), (old, 0.9), (current, 0.3))
    worker_session.add_all(
        Match(profile_id=ids["profile_id"], posting_id=posting.id, score=score)
        for posting, score in scores
    )
    worker_session.add_all(
        [
            Application(**ids, url=linked_url, posting_id=linked.id),
            Application(**ids, url=open_url),
        ]
    )
    await worker_session.commit()

    assert await _matches(client) == {
        linked_url: {"title": "Linked", "score": 0.2},
        open_url: {"title": "Open", "score": 0.3},
    }


async def test_the_list_costs_the_same_reads_however_long_it_is(
    client: AsyncClient, worker_session: AsyncSession, complete_candidate: dict[str, str], engine
) -> None:
    ids = _ids(complete_candidate)
    reads: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if "FROM applications" in statement and "matches" in statement:
            reads.append(statement)

    async def reads_for(count: int, prefix: str) -> int:
        worker_session.add_all(
            Application(**ids, url=f"https://example.com/{prefix}/{number}")
            for number in range(count)
        )
        await worker_session.commit()
        reads.clear()
        await _matches(client)
        return len(reads)

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        # One for the scores and one for the jobs' names.
        assert await reads_for(1, "few") == await reads_for(5, "many") == 2
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)

    assert not any("description" in statement for statement in reads)
