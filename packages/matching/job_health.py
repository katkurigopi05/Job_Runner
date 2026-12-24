"""Read the job-health tier of the stored matches again, after its rules change.

A match keeps the tier it was scored with, in `reasons_json["legitimacy"]`.
Scoring every posting again would write the same tier, and with it every score
and explanation, so this writes that one key and nothing else.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Sequence
from typing import Any

from sqlalchemy import Text, bindparam, func, literal, select, update
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Match, Posting
from packages.matching.idf import load_active
from packages.matching.legitimacy import assess, sibling_index
from packages.matching.score import closed_listings

#: Matches read, and written, in one transaction.
BATCH = 1000


async def refresh(session: AsyncSession, *, write: bool) -> Counter[str]:
    """Count the changes from tier to tier over the open matches, and store them if `write`.

    Ends its transaction after each batch. Goes by match id, so a run that
    stops can be started again: findings that already read as they would now
    are not written.
    """
    changes: Counter[str] = Counter()
    frequencies, _ = await load_active(session)
    last = uuid.UUID(int=0)
    while rows := await _open_matches(session, after=last):
        closed = sibling_index(await closed_listings(session, [row[2] for row in rows]))
        fresh: list[dict[str, Any]] = []
        for match_id, stored, posting in rows:
            now = assess(posting, sibling_ids=closed, frequencies=frequencies).as_dict()
            was = stored.get("tier")
            changes[f"{was} -> {now['tier']}" if was != now["tier"] else "same tier"] += 1
            if now != stored:
                fresh.append({"match_id": match_id, "found": now})
        last = rows[-1][0]
        if write and fresh:
            await _store(session, fresh)
        # With nothing stored this only ends the read, so the next batch sees
        # what the workers have written since.
        await session.commit()
        session.expunge_all()
    return changes


async def _open_matches(session: AsyncSession, *, after: uuid.UUID) -> Sequence[Any]:
    found = await session.execute(
        select(Match.id, Match.reasons_json["legitimacy"], Posting)
        .join(Posting, Posting.id == Match.posting_id)
        .where(
            Match.id > after,
            Posting.closed_at.is_(None),
            func.jsonb_typeof(Match.reasons_json["legitimacy"]) == "object",
        )
        .order_by(Match.id)
        .limit(BATCH)
    )
    return found.all()


async def _store(session: AsyncSession, fresh: list[dict[str, Any]]) -> None:
    """One key of `reasons_json`, set in the database, so a score written meanwhile stays."""
    connection = await session.connection()
    await connection.execute(
        update(Match)
        .where(Match.id == bindparam("match_id"))
        .values(
            reasons_json=func.jsonb_set(
                Match.reasons_json,
                literal(["legitimacy"], ARRAY(Text)),
                bindparam("found", type_=JSONB),
            )
        ),
        fresh,
    )
