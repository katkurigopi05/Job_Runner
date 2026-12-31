"""Every reader of the search area keeps the same postings, on the shipped rule.

Owner, 2026-12-24: California in any working mode, the rest of the United
States remote only. The rest of the suite runs with the loose reading
(`conftest.LOOSE_AREA`), because most of its postings give no location.
"""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from packages.career.analytics import _in_area_ids
from packages.core.config import get_settings
from packages.core.models import Match, Posting, Profile
from packages.matching.embed import LexicalEmbedder
from packages.matching.filters import location_matches
from packages.matching.graph_rag import _outside_area
from packages.matching.posting_stats import posting_stats
from packages.matching.retrieve import _open_area_total, retrieve
from packages.matching.stats_schema import StatsRequest

LEXICAL = LexicalEmbedder()
BODY = "Train ranking models in PyTorch."
REMOTE = f"{BODY} This role is fully remote."

#: Title, location, description, and whether the rule keeps it.
JOBS = [
    ("on-site San Jose", "San Jose, CA", BODY, True),
    ("hybrid Oakland", "Hybrid - Oakland, CA", BODY, True),
    ("remote US and Canada", "Remote (United States); Remote (Canada)", BODY, True),
    ("remote in the text", "United States", REMOTE, True),
    ("Denver remote in the text", "Denver, CO", REMOTE, True),
    ("country only", "United States", BODY, False),
    ("no location", None, BODY, False),
    ("on-site Denver", "Denver, CO", BODY, False),
    ("unread town", "Zamudio", BODY, False),
    ("London", "London, UK", BODY, False),
]
KEPT = {name for name, _, _, kept in JOBS if kept}


@pytest.fixture(autouse=True)
def shipped_area(monkeypatch):
    monkeypatch.setenv("SEARCH_US_ONLY", "true")
    monkeypatch.setenv("SEARCH_REMOTE_OUTSIDE_CALIFORNIA", "true")
    monkeypatch.delenv("SEARCH_UNSTATED_LOCATION")
    monkeypatch.setenv("SEARCH_UNSTATED_LOCATION", "false")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


async def _jobs(session) -> dict[uuid.UUID, str]:
    names = {}
    for name, location, body, _ in JOBS:
        title = f"Machine Learning Engineer, {name.replace('London', 'Search')}"
        posting = Posting(
            url=f"https://x.test/{uuid.uuid4().hex}",
            title="Machine Learning Engineer",
            location=location,
            description_raw=f"{body} Team {uuid.uuid4().hex[:8]}.",
            description_embedding=LEXICAL.encode_one(f"{title}\n{body}"),
            embedding_model=LEXICAL.name,
        )
        session.add(posting)
        await session.flush()
        names[posting.id] = name
    return names


async def test_the_assistant_the_counts_and_the_graph_agree(db_session) -> None:
    names = await _jobs(db_session)

    found = await retrieve(db_session, "machine learning engineer jobs", limit=20)
    stats = await posting_stats(db_session, StatsRequest())
    total = await _open_area_total(db_session, area=True)
    postings = (await db_session.scalars(select(Posting))).all()

    assert {names[passage.posting_id] for passage in found.passages} == KEPT
    assert stats.total == total == len(KEPT)
    assert {names[p.id] for p in postings if not _outside_area(p)} == KEPT


async def test_a_job_outside_the_rule_is_not_scored(db_session) -> None:
    names = await _jobs(db_session)
    profile = Profile(label="Any", location="San Francisco, CA")

    postings = (await db_session.scalars(select(Posting))).all()

    assert {names[p.id] for p in postings if location_matches(profile, p)} == KEPT


async def test_salary_trends_read_the_boards_fields_only(db_session) -> None:
    # They never read a description, so a job remote only in its text is not there.
    names = await _jobs(db_session)

    kept = {names[ident] for ident in await _in_area_ids(db_session)}

    assert kept == KEPT - {"remote in the text", "Denver remote in the text"}


async def test_the_matches_list_and_its_switch(
    client: AsyncClient, worker_session, complete_candidate
) -> None:
    names = await _jobs(worker_session)
    profile_id = uuid.UUID(complete_candidate["profile_id"])
    worker_session.add_all(
        Match(profile_id=profile_id, posting_id=ident, score=0.8, reasons_json={})
        for ident in names
    )
    await worker_session.commit()

    async def shown(**params) -> set[str]:
        query = {"profile_id": str(profile_id), "limit": 100, **params}
        response = await client.get("/matches", params=query)
        assert response.status_code == 200, response.text
        return {names[uuid.UUID(row["posting_id"])] for row in response.json()}

    assert await shown() == KEPT
    found = await client.get("/matches/find", params={"q": "learning machine", "limit": 25})
    assert {names[uuid.UUID(row["posting_id"])] for row in found.json()} == KEPT
    assert await shown(allow_unknown_location=True) == KEPT | {
        "country only",
        "no location",
        "unread town",
    }
