"""Measure recorded interview invitations by historical match score, read-only."""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.db import get_engine, get_sessionmaker
from packages.core.enums import ApplicationStatus, Classification, Outcome
from packages.core.models import Application, InboundMessage
from packages.evals.feedback import outcomes

WINDOW = timedelta(days=14)


async def evaluate(session: AsyncSession) -> dict[str, Any]:
    now = await session.scalar(text("SELECT now()"))
    if await session.scalar(text("SELECT to_regclass('llm_traces')")) is None:
        submitted_ids = (
            await session.scalars(
                select(Application.id).where(Application.status == ApplicationStatus.SUBMITTED)
            )
        ).all()
        return {
            "status": "blocked",
            "reasons": ["Historical score traces are unavailable"],
            "submitted": len(submitted_ids),
            "follow_up_days": WINDOW.days,
        }

    submitted = [
        row for row in await outcomes(session) if row["status"] == ApplicationStatus.SUBMITTED
    ]
    invitations = defaultdict(list)
    for app_id, at in await session.execute(
        select(InboundMessage.application_id, InboundMessage.at).where(
            InboundMessage.classification == Classification.INTERVIEW,
            InboundMessage.link_method == "alias",
        )
    ):
        invitations[app_id].append(at)
    counts: Counter[str] = Counter()
    bands: dict[str, Counter[str]] = defaultdict(Counter)
    for row in submitted:
        start = row["submitted_at"]
        score = row["score"]
        if score is None:
            counts["missing_historical_score"] += 1
        if not isinstance(start, datetime):
            counts["missing_submission_time"] += 1
            continue
        cutoff = start + WINDOW
        if cutoff > now:
            counts["censored"] += 1
            continue
        if not isinstance(score, (float, int)) or not 0 <= score <= 1:
            continue
        dates = list(invitations[row["id"]])
        if row["outcome"] == Outcome.INTERVIEW and isinstance(row["outcome_at"], datetime):
            dates.append(row["outcome_at"])
        band = next(
            label
            for label, limit in (
                ("0–0.39", 0.4),
                ("0.40–0.59", 0.6),
                ("0.60–0.79", 0.8),
                ("0.80–1.00", 1.01),
            )
            if score < limit
        )
        bands[band]["mature"] += 1
        bands[band]["recorded_invitations"] += any(start <= at <= cutoff for at in dates)

    report_bands = {
        band: {
            **values,
            "recorded_invitation_rate": values["recorded_invitations"] / values["mature"],
        }
        for band, values in bands.items()
    }
    enough = len(bands) >= 2 and any(b["recorded_invitations"] for b in bands.values())
    return {
        "status": "descriptive" if enough else "insufficient_outcome_data",
        "submitted": len(submitted),
        "follow_up_days": WINDOW.days,
        "coverage": dict(counts),
        "bands": report_bands,
    }


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    try:
        async with get_sessionmaker()() as session:
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            report = await evaluate(session)
    finally:
        await get_engine().dispose()
    report["git_sha"] = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    args.out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(f"{report['status']} — {args.out}")


if __name__ == "__main__":
    asyncio.run(main())
