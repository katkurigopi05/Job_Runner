"""Rescoring the whole feed: on the feed's own scale, and without starving the worker.

On 2026-12-28 the Rescore button failed three times. It went through 88,126 postings
in one stretch, so the task that renews the worker's five-minute lease never ran. It
had also picked another embedder than the one the feed is scored with.
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import select

from apps.worker.rescore_job import RESCORE_TASK_KIND, handle_rescore
from packages.core.models import Candidate, Match, Posting, Profile, Project, QueueTask, User
from packages.core.queue import ClaimedTask
from packages.matching import score as scoring
from packages.matching.idf import MIN_DOCUMENTS
from packages.matching.incremental import run_matching_pass
from packages.matching.rescore import rescore

pytestmark = pytest.mark.asyncio

FEED_EMBEDDER = "lexical-idf@2"


async def _profile(session) -> Profile:
    name = uuid.uuid4().hex[:8]
    user = User(email=f"{name}@example.com")
    session.add(user)
    await session.flush()
    candidate = Candidate(user_id=user.id, name="Owner", email=f"{name}@example.com")
    session.add(candidate)
    await session.flush()
    profile = Profile(candidate_id=candidate.id, label=name)
    project = Project(
        candidate_id=candidate.id,
        source="github",
        external_id=name,
        name="telemetry-pipeline",
        full_name=f"owner/{name}",
        url=f"https://github.com/owner/{name}",
        description="python django postgres service handling telemetry ingestion",
        language="Python",
        topics_json=["python", "django", "postgres"],
    )
    session.add_all([profile, project])
    await session.flush()
    return profile


async def _postings(session, count: int) -> list[Posting]:
    made = [
        Posting(
            url=f"https://example.com/jobs/{n}",
            external_id=f"job-{n}",
            title=f"Backend Engineer {n}",
            description_raw=f"python django team benefits role {'postgres ' * (n % 4)} number {n}",
            content_hash=f"hash-{n}",
        )
        for n in range(count)
    ]
    session.add_all(made)
    await session.flush()
    return made


async def _scores(session) -> dict[uuid.UUID, float]:
    rows = await session.execute(select(Match.posting_id, Match.score))
    return {posting_id: float(score) for posting_id, score in rows.all()}


async def test_a_rescore_gives_the_scores_the_crawler_gave(db_session) -> None:
    await _profile(db_session)
    postings = await _postings(db_session, MIN_DOCUMENTS + 5)
    await run_matching_pass(db_session)
    before = await _scores(db_session)
    stamps = {(p.embedding_model, p.embedding_revision) for p in postings}
    assert before and {model for model, _ in stamps} == {FEED_EMBEDDER}

    report = await rescore(db_session)

    assert await _scores(db_session) == pytest.approx(before)
    assert {(p.embedding_model, p.embedding_revision) for p in postings} == stamps
    assert report.embedded == 0


async def test_one_imported_job_is_scored_like_the_rest_of_the_feed(db_session) -> None:
    await _profile(db_session)
    await _postings(db_session, MIN_DOCUMENTS + 5)
    await run_matching_pass(db_session)
    imported = Posting(
        url="https://example.com/jobs/imported",
        external_id="imported",
        title="Backend Engineer",
        description_raw="python django postgres team benefits role",
        content_hash="hash-imported",
    )
    db_session.add(imported)
    await db_session.flush()
    task = QueueTask(kind=RESCORE_TASK_KIND, payload_json={"dice_posting_id": str(imported.id)})

    await handle_rescore(db_session, ClaimedTask(task, False, None))
    alone = (await _scores(db_session))[imported.id]
    await run_matching_pass(db_session, full=True)

    assert imported.embedding_model == FEED_EMBEDDER
    assert alone == pytest.approx((await _scores(db_session))[imported.id])


async def test_a_long_rescore_lets_other_work_run(db_session, monkeypatch) -> None:
    """The lease is renewed by another task on the same loop, so it has to get turns."""
    await _profile(db_session)
    count = scoring.YIELD_EVERY * 4
    await _postings(db_session, count)
    turns = 0
    seen: dict[str, list[int]] = {"embed": [], "score": []}

    async def other_work() -> None:
        nonlocal turns
        while True:
            turns += 1
            await asyncio.sleep(0)

    real_score = scoring.score_posting
    embedder = scoring.get_embedder()
    real_encode = embedder.encode

    def score(*args, **kwargs):
        seen["score"].append(turns)
        return real_score(*args, **kwargs)

    def encode(texts):
        if len(texts) > 1:
            seen["embed"].append(turns)
        return real_encode(texts)

    monkeypatch.setattr(scoring, "score_posting", score)
    monkeypatch.setattr(embedder, "encode", encode)
    other = asyncio.create_task(other_work())
    try:
        await rescore(db_session)
    finally:
        other.cancel()

    assert len(seen["score"]) == count
    assert len(set(seen["score"])) >= 4, "scoring never let another task run"
    assert len(set(seen["embed"])) >= 4, "embedding never let another task run"
