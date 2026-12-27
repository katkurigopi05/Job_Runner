"""The feed reads only as far as a page needs, and shows what reading everything would."""

from __future__ import annotations

import random
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import event

from apps.api.routers import resumes
from packages.core.models import Company, Match, Posting
from packages.core.models_jobs import CanonicalJob
from packages.core.models_ranking import RankingPreference
from packages.matching import feed_order
from packages.matching.feed_order import in_feed_order
from packages.matching.locality import locality_of, rank
from packages.matching.personalize import adjust, headroom
from packages.matching.search import title_names_role

pytestmark = pytest.mark.asyncio

PLACES = [
    "San Francisco, CA",
    "Oakland, CA",
    "Los Angeles, CA",
    "Remote - United States",
    "Austin, TX",
    None,
]
TITLES = ["Data Engineer", "Platform Engineer", "Senior Data Engineer", "Account Executive"]


@pytest.fixture(autouse=True)
def short_reads(monkeypatch):
    """Small reads, so sixty matches take several."""
    monkeypatch.setattr(feed_order, "FIRST_READ", 7)
    monkeypatch.setattr(feed_order, "GROWTH", 2)


@pytest.fixture
async def scored(worker_session, complete_candidate) -> list[tuple[Match, Posting]]:
    """Sixty matches over six places, with many equal scores."""
    chance = random.Random(12)
    postings = [
        Posting(
            url=f"https://example.com/order/{i}",
            title=chance.choice(TITLES),
            location=chance.choice(PLACES),
            description_raw="Python. Remote in the United States.",
        )
        for i in range(60)
    ]
    worker_session.add_all(postings)
    await worker_session.flush()
    profile_id = uuid.UUID(complete_candidate["profile_id"])
    matches = [
        Match(profile_id=profile_id, posting_id=p.id, score=chance.randint(0, 9) / 10)
        for p in postings
    ]
    worker_session.add_all(matches)
    await worker_session.commit()
    return list(zip(matches, postings, strict=True))


def sorted_whole(scored, *, by_place: bool = True) -> list[tuple[Match, Posting]]:
    """What the feed did before: read every match, then sort."""
    return sorted(
        scored,
        key=lambda row: (
            rank(locality_of(row[1].location)) if by_place else 0,
            -row[0].score,
            row[0].posting_id,
            row[0].id,
        ),
    )


async def walked(session, **options) -> list[uuid.UUID]:
    runs = in_feed_order(session, [Match.score >= 0], **options)
    return [row.match_id async for run in runs for row in run]


@pytest.mark.parametrize("by_place", [True, False])
async def test_the_whole_walk_is_the_whole_sort(worker_session, scored, by_place: bool) -> None:
    expected = [match.id for match, _ in sorted_whole(scored, by_place=by_place)]
    assert await walked(worker_session, by_place=by_place) == expected


async def test_a_title_test_only_leaves_rows_out(worker_session, scored) -> None:
    def fits(title: str | None) -> bool:
        return title_names_role(title, role="data_engineer")

    expected = [match.id for match, posting in sorted_whole(scored) if fits(posting.title)]
    assert 0 < len(expected) < 60
    assert await walked(worker_session, by_place=True, title_fits=fits) == expected


async def test_stopping_early_reads_once(worker_session, scored, engine) -> None:
    reads: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):
        if "ORDER BY matches.score" in statement:
            reads.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", record)
    try:
        async for _run in in_feed_order(worker_session, [Match.score >= 0], by_place=False):
            break
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", record)
    assert len(reads) == 1


@pytest.mark.parametrize("limit", [1, 5, 20, 60])
async def test_a_page_is_the_top_of_the_whole_order(
    client: AsyncClient, scored, limit: int
) -> None:
    everything = "allow_unknown_location=true&remote_outside_california=false"
    response = await client.get(f"/matches?limit={limit}&{everything}")
    assert response.status_code == 200
    whole = (await client.get(f"/matches?limit=200&{everything}")).json()
    assert [card["id"] for card in response.json()] == [card["id"] for card in whole[:limit]]
    shown = {card["id"] for card in whole}
    expected = [str(match.id) for match, _ in sorted_whole(scored) if str(match.id) in shown]
    assert [card["id"] for card in whole] == expected


async def test_copies_of_one_job_are_one_card_across_reads(
    client: AsyncClient, worker_session, scored
) -> None:
    """Three copies each, spread over the reads. The best-placed copy is the card."""
    company = Company(name="Acorn", careers_url="https://acorn.example/jobs")
    worker_session.add(company)
    await worker_session.flush()
    jobs = [CanonicalJob(company_id=company.id, title_key="engineer") for _ in range(20)]
    worker_session.add_all(jobs)
    await worker_session.flush()
    for i, (_, posting) in enumerate(scored):
        posting.canonical_job_id = jobs[i % 20].id
    await worker_session.commit()

    everything = "allow_unknown_location=true&remote_outside_california=false"
    seen: set[uuid.UUID] = set()
    expected: list[str] = []
    for match, posting in sorted_whole(scored):
        if posting.canonical_job_id not in seen:
            seen.add(posting.canonical_job_id)
            expected.append(str(match.id))
    whole = (await client.get(f"/matches?limit=200&{everything}")).json()
    assert [card["id"] for card in whole] == expected
    page = (await client.get(f"/matches?limit=8&{everything}")).json()
    assert [card["id"] for card in page] == expected[:8]


@pytest.mark.parametrize(
    "weights",
    [{"senior": 0.3}, {"senior": -0.3}, {"senior": 0.25, "platform": -0.2, "data": 0.1}],
)
@pytest.mark.parametrize("limit", [1, 5, 20])
async def test_a_personalized_page_misses_nobody(
    client: AsyncClient, worker_session, scored, weights: dict[str, float], limit: int
) -> None:
    preferences = [
        RankingPreference(scope="global", kind="title_term", value=word, weight=weight)
        for word, weight in weights.items()
    ]
    worker_session.add_all(preferences)
    await worker_session.commit()

    response = await client.get(f"/matches?rank=personalized&limit={limit}")
    assert response.status_code == 200
    found = [card["personalized_score"] for card in response.json()]

    base = (await client.get("/matches?limit=200")).json()
    kept = {card["id"] for card in base}
    best = sorted(
        (
            (rank(locality_of(p.location)), -adjust(m.score, p, None, preferences)[0])
            for m, p in scored
            if str(m.id) in kept
        )
    )
    assert found == pytest.approx([-score for _, score in best[:limit]])


async def test_headroom_counts_only_what_can_raise_a_score() -> None:
    def preference(weight: float) -> RankingPreference:
        return RankingPreference(kind="title_term", value="x", weight=weight)

    assert headroom([preference(-0.3), preference(-0.2)]) == 0
    assert headroom([preference(0.2), preference(-0.3)]) == pytest.approx(0.2)
    assert headroom([preference(0.4), preference(0.4)]) == 0.5


async def test_a_layout_is_measured_once_for_the_same_file(monkeypatch) -> None:
    measured: list[bytes] = []

    def count(data: bytes, *, headings):
        measured.append(data)

    monkeypatch.setattr(resumes, "measure", count)
    resumes._measured.cache_clear()
    for data in (b"one", b"one", b"two"):
        resumes._measured(data, "{}")
    resumes._measured.cache_clear()
    assert measured == [b"one", b"two"]
