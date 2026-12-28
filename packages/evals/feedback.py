"""Owner feedback is a candidate for relabeling, never an automatic relevance grade."""

import json
import logging
import os
import tempfile
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Application, AppliedPosting, Match
from packages.core.models_evals import LLMTrace
from packages.llm import journal


def update_candidates(root: str | Path, match: Match, rank: int | None) -> None:
    path = Path(root) / "evals" / "hard_negatives.jsonl"
    include = match.decision == "skipped" and rank is not None and 1 <= rank <= 10
    try:
        with journal.locked(path, exclusive=True):
            rows = [
                r for r in journal.read_payloads_unlocked(path) if r["match_id"] != str(match.id)
            ]
            if include:
                rows.append(
                    {
                        "match_id": str(match.id),
                        "job_id": str(match.posting_id),
                        "profile_id": str(match.profile_id),
                        "display_rank": rank,
                        "score": match.score,
                        "reason": match.skip_reason,
                        "decided_at": str(match.decided_at),
                    }
                )
            if rows or path.exists():
                with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as tmp:
                    for row in rows:
                        tmp.write(json.dumps(row, sort_keys=True) + "\n")
                os.replace(tmp.name, path)
    except (OSError, ValueError, KeyError):
        logging.getLogger(__name__).warning("Candidate export failed. The decision was saved.")


async def outcomes(session: AsyncSession) -> list[dict[str, object]]:
    """Attribute outcomes to the last recorded score available at application time."""
    trace_id = (
        select(LLMTrace.trace_id)
        .where(
            LLMTrace.job_id == Application.posting_id,
            LLMTrace.profile_id == Application.profile_id,
            LLMTrace.stage == "match",
            LLMTrace.run_id.is_(None),
            LLMTrace.score.is_not(None),
            LLMTrace.created_at <= Application.created_at,
        )
        .order_by(LLMTrace.created_at.desc(), LLMTrace.trace_id)
        .limit(1)
        .correlate(Application)
        .scalar_subquery()
    )
    query = (
        select(
            Application.id,
            Application.status,
            Application.outcome,
            Application.created_at,
            Application.outcome_at,
            AppliedPosting.confirmed_at.label("submitted_at"),
            LLMTrace.trace_id,
            LLMTrace.score,
            LLMTrace.model_id,
            LLMTrace.created_at.label("score_at"),
        )
        .select_from(Application)
        .outerjoin(LLMTrace, LLMTrace.trace_id == trace_id)
        .outerjoin(AppliedPosting, AppliedPosting.application_id == Application.id)
    )
    return [dict(row) for row in (await session.execute(query)).mappings()]
