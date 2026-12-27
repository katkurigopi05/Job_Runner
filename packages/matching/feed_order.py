"""The feed's order, read from the best score down and only as far as a page needs.

Place outranks score in the feed (`locality.rank`), and a place is read in
Python, so no SQL `LIMIT` can choose a page. Reading every match to sort it is
what this replaced: 69,661 rows and one second for a page of six.

Rows read best score first keep that order within a place. So the nearest
place's rows of each read can be handed on before the next read, and most pages
fill from the first. The farther places need every row, and come last.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any, NamedTuple

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from packages.core.models import Match, Posting, Profile
from packages.matching.locality import Locality, locality_of, rank

#: Rows in the first read. On 2026-12-26 a page of 50 filled within the first 149.
FIRST_READ = 512
#: Each later read is this much larger, so a narrow search takes few round trips.
GROWTH = 8
NEAREST = min(rank(place) for place in Locality)


class Ranked(NamedTuple):
    match_id: uuid.UUID
    score: float
    place: int


async def in_feed_order(
    session: AsyncSession,
    conditions: Sequence[ColumnElement[bool]],
    *,
    by_place: bool,
    title_fits: Callable[[str | None], bool] | None = None,
) -> AsyncIterator[list[Ranked]]:
    """Runs of matches in feed order: nearest place first, best score first within it.

    A caller that stops early never causes the rest to be read. `title_fits`
    drops a row by its title alone, before its description is loaded.
    """
    asked = [*conditions, *await _the_only_profile(session)]

    def read(rows: Sequence[Any]) -> list[Ranked]:
        return [
            Ranked(match_id, score, rank(locality_of(location)) if by_place else NEAREST)
            for match_id, score, location, title, _ in rows
            if title_fits is None or title_fits(title)
        ]

    farther: list[Ranked] = []
    after: list[ColumnElement[bool]] = []
    size = FIRST_READ
    while True:
        rows = (
            await session.execute(
                select(Match.id, Match.score, Posting.location, Posting.title, Match.posting_id)
                .join(Posting, Posting.id == Match.posting_id)
                .where(*asked, *after)
                # Equal scores by posting, as `score_and_store` orders them, so a match
                # written again keeps its place. The id parts one posting's profiles.
                .order_by(Match.score.desc(), Match.posting_id, Match.id)
                .limit(size)
            )
        ).all()
        ranked = await run_in_threadpool(read, rows)
        farther.extend(row for row in ranked if row.place != NEAREST)
        if nearest := [row for row in ranked if row.place == NEAREST]:
            yield nearest
        if len(rows) < size:
            break
        after = [_past(rows[-1])]
        size *= GROWTH
    if farther:
        # Stable, so score order holds within each place.
        yield sorted(farther, key=lambda row: row.place)


def _past(last: Any) -> ColumnElement[bool]:
    """Everything the feed's order puts after this row."""
    return or_(
        Match.score < last.score,
        and_(
            Match.score == last.score,
            or_(
                Match.posting_id > last.posting_id,
                and_(Match.posting_id == last.posting_id, Match.id > last.id),
            ),
        ),
    )


async def _the_only_profile(session: AsyncSession) -> list[ColumnElement[bool]]:
    """Name the profile when there is one: true of every match, and what the index starts with."""
    profiles = (await session.scalars(select(Profile.id).limit(2))).all()
    return [Match.profile_id == profiles[0]] if len(profiles) == 1 else []
