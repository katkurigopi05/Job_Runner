"""Offline retrieval and reranking, one independently judged pool per profile.

Recall measures raw cosine retrieval. The production scorer then filters and
orders its 50 candidates. A missed or excluded job can contribute only to the
ideal DCG, never to the returned list. Gold labels are only used for grading.
"""

from __future__ import annotations

import json
import math
import uuid
from collections import defaultdict
from statistics import fmean
from typing import Any

from sqlalchemy import text as sql
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Posting, Profile
from packages.matching.embed import Embedder, LexicalEmbedder, cosine
from packages.matching.metrics import kendall_tau
from packages.matching.qwen_scoring import QwenBatch
from packages.matching.score import score_posting
from packages.matching.titles import expand

# Below every possible cosine. All unreturned pairs tie at the bottom for tau.
_UNRETURNED = -2.0


def _dcg(grades: list[int]) -> float:
    return math.fsum((2**grade - 1) / math.log2(rank + 2) for rank, grade in enumerate(grades[:10]))


async def _rank(
    pool: dict[str, dict[str, Any]], embedder: Embedder, session: AsyncSession | None
) -> tuple[list[str], dict[str, float]]:
    first = next(iter(pool.values()))
    text = expand(first["profile_text"])
    profile = Profile(
        location="San Francisco, CA",
        needs_sponsorship=first["needs_sponsorship"],
    )
    if isinstance(embedder, QwenBatch):
        vector = await embedder.query(text)
        await embedder.prepare(
            ((row["title"], row["description"]) for row in pool.values()), retrieval=True
        )
    else:
        vector = embedder.encode([text])[0]
    # Same input as score.embed_postings. Resolve ties by ID, never by grade.
    vectors = embedder.encode([f"{r['title']}\n{r['description']}" for r in pool.values()])
    if session is None:
        raw = {key: cosine(vector, v) for key, v in zip(pool, vectors, strict=True)}
        retrieved = sorted(raw, key=lambda key: (-raw[key], key))[:50]
    else:
        # Read-only pgvector replay. Never mix synthetic rows with the owner's jobs.
        query = sql("""
            SELECT key FROM jsonb_each_text(CAST(:pool AS jsonb))
            ORDER BY CAST(value AS vector) <=> CAST(:profile AS vector), key COLLATE "C"
            LIMIT 50
        """)
        params = {
            "pool": json.dumps(dict(zip(pool, vectors, strict=True))),
            "profile": json.dumps(vector),
        }
        retrieved = list((await session.scalars(query, params)).all())
    scores = {}
    for key in retrieved:
        row = pool[key]
        posting = Posting(
            id=uuid.uuid5(uuid.NAMESPACE_URL, row["job_id"]),
            url=f"https://example.invalid/{row['job_id']}",
            title=row["title"],
            description_raw=row["description"],
            location=row["location"],
        )
        result = score_posting(posting, profile, vector, embedder, profile_text_value=text)
        if not result.excluded:
            scores[key] = result.score
    return retrieved, scores


async def evaluate(
    rows: list[dict[str, Any]],
    baseline_scores: dict[str, float] | None = None,
    embedder: Embedder | None = None,
    session: AsyncSession | None = None,
) -> tuple[dict[str, float], dict[str, float]]:
    """Macro-average recall (grade 2+), nDCG and tau. Sum hard failures across profiles."""
    if not rows:
        raise ValueError("matching evaluation requires labeled pairs")
    groups: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    scores: dict[str, float] = {}
    for row in rows:
        key = f"{row['profile_id']}:{row['job_id']}"
        if key in scores:
            raise ValueError(f"duplicate matching pair {key}")
        if type(row["grade"]) is not int or row["grade"] not in range(4):
            raise ValueError(f"expected grade 0 through 3 for {key}")
        if not isinstance(row["hard_fail"], bool) or not isinstance(row["needs_sponsorship"], bool):
            raise ValueError(f"expected boolean hard_fail and needs_sponsorship for {key}")
        groups[row["profile_id"]][key] = row
        scores[key] = _UNRETURNED
    if baseline_scores is not None and scores.keys() != baseline_scores.keys():
        raise ValueError("baseline scores must cover exactly the same matching pairs")

    active = embedder if embedder is not None else LexicalEmbedder()
    recalls, ndcgs, correlations = [], [], []
    leaks = 0
    for profile_id in sorted(groups):
        pool = groups[profile_id]
        if len({(r["profile_text"], r["needs_sponsorship"]) for r in pool.values()}) != 1:
            raise ValueError(f"inconsistent matching profile {profile_id}")
        retrieved, returned = await _rank(pool, active, session)
        scores.update(returned)
        ranked = sorted(returned, key=lambda key: (-returned[key], key))
        relevant = {k for k, r in pool.items() if r["grade"] >= 2}
        recalls.append(len(relevant.intersection(retrieved)) / len(relevant) if relevant else 0.0)
        ideal = _dcg(sorted((r["grade"] for r in pool.values()), reverse=True))
        gain = _dcg([pool[k]["grade"] for k in ranked[:10]])
        ndcgs.append(gain / ideal if ideal else 0.0)
        leaks += sum(pool[k]["hard_fail"] for k in ranked[:20])
        if baseline_scores is not None:
            correlations.append(
                kendall_tau([scores[k] for k in pool], [baseline_scores[k] for k in pool])
            )

    metrics = {
        "recall_at_50": fmean(recalls),
        "ndcg_at_10": fmean(ndcgs),
        "leakage_at_20": float(leaks),
    }
    if correlations:
        metrics["kendall_tau"] = fmean(correlations)
    return metrics, scores
