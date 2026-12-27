"""Undo "not for me": a declined match goes back to undecided, with its reason cleared."""

from __future__ import annotations

import uuid

import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Match, Posting


@pytest_asyncio.fixture
async def match(complete_candidate: dict[str, str], worker_session: AsyncSession) -> Match:
    posting = Posting(
        url="https://example.com/undo/1",
        title="Backend Engineer",
        location="San Francisco, CA",
        description_raw="Build Python APIs.",
    )
    worker_session.add(posting)
    await worker_session.flush()
    row = Match(
        profile_id=uuid.UUID(complete_candidate["profile_id"]), posting_id=posting.id, score=0.82
    )
    worker_session.add(row)
    await worker_session.commit()
    return row


async def _undecided(client: AsyncClient, match: Match) -> list[str]:
    params = {"profile_id": str(match.profile_id), "undecided_only": "true"}
    return [row["id"] for row in (await client.get("/matches", params=params)).json()]


async def test_undoing_a_skip_clears_it_and_returns_the_job_to_the_feed(
    client: AsyncClient, match: Match
) -> None:
    route = f"/matches/{match.id}/decision"
    skip = {"decision": "skipped", "reason": "salary", "note": "below target"}
    assert (await client.post(route, json=skip)).status_code == 200
    assert await _undecided(client, match) == []

    undone = await client.delete(route)

    assert undone.status_code == 200
    assert undone.json() == {
        "id": str(match.id),
        "decision": None,
        "decided_at": None,
        "skip_reason": None,
        "decision_note": None,
    }
    assert await _undecided(client, match) == [str(match.id)]
    assert (await client.delete(route)).status_code == 200


async def test_undo_leaves_a_job_kept_since_alone(client: AsyncClient, match: Match) -> None:
    route = f"/matches/{match.id}/decision"
    await client.post(route, json={"decision": "interested"})

    refused = await client.delete(route)

    assert refused.status_code == 409
    assert await _undecided(client, match) == []


async def test_undo_of_an_unknown_match_is_not_found(client: AsyncClient) -> None:
    assert (await client.delete(f"/matches/{uuid.uuid4()}/decision")).status_code == 404
