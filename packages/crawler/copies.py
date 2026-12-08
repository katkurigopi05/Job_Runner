"""One row per posting: a job its employer lists again, word for word, is a copy.

The owner's rule, 2026-12-07: "no single post should be stored more than
once". It replaced the 2026-10-06 decision to leave an employer's repeated
listings alone (`packages/crawler/CLAUDE.md`, §25). That day 349 open postings
repeated another word for word, under a requisition id of their own, and each
was scored, embedded, counted and shown as a job; Accenture listed one 49 times.

**The same post** is the owner's choice of that day: the same company, title
and place (case and surrounding spaces aside) and the same description once
runs of whitespace are collapsed. Not the same title alone: two teams hiring
"Software Engineer" are two jobs, so a posting whose text has not been read
is not compared until it has been.

**A copy is a pointer, not a posting.** Its id and link stay in
`posting_copies`, which does what deleting the row could not:

- the crawler knows the listing next time, instead of storing it again and,
  on a board that lists no text, reading its page again to find out;
- the posting stays open while any listing of it is still on the board;
- a posting whose own listing is withdrawn takes a copy's id and link, so
  applying never follows a dead link to a job that is still open.

**Which row stays**: the one holding the owner's records (`retention._owned`:
an application, a tailored résumé, a grade, a search judgment or a swipe),
otherwise the one seen first. A second row that holds the owner's records is
never folded: that would lose them.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, cast

import structlog
from sqlalchemy import Table, bindparam, delete, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Posting
from packages.core.models_jobs import PostingCopy
from packages.crawler.extract import ExtractedPosting
from packages.crawler.retention import _owned

log = structlog.get_logger(__name__)

#: How titles and places are compared: case and surrounding spaces aside.
TITLE_KEY = func.lower(func.btrim(Posting.title))
PLACE_KEY = func.lower(func.btrim(func.coalesce(Posting.location, "")))

#: Sorts a posting never seen after every dated one.
_NEVER = datetime.max.replace(tzinfo=None)


@dataclass(frozen=True)
class FoldReport:
    #: Posting folded -> the posting it is now a copy of.
    folded: dict[uuid.UUID, uuid.UUID] = field(default_factory=dict)
    #: Twins left as rows because more than one holds the owner's records.
    left_for_owner: int = 0


async def held(session: AsyncSession, company_id: uuid.UUID) -> dict[str, uuid.UUID]:
    """This company's copies: listing id -> the posting it is a copy of."""
    rows = await session.execute(
        select(PostingCopy.external_id, PostingCopy.posting_id)
        .join(Posting, Posting.id == PostingCopy.posting_id)
        .where(Posting.company_id == company_id)
    )
    return dict(rows.tuples().all())


async def stamp(
    session: AsyncSession,
    copies: dict[str, uuid.UUID],
    listed: list[ExtractedPosting],
    seen_at: datetime,
) -> None:
    """Record that these copies are still listed, at the link listed now."""
    if not listed:
        return
    table = cast(Table, PostingCopy.__table__)
    await session.execute(
        update(table)
        .where(
            table.c.posting_id == bindparam("b_posting"),
            table.c.external_id == bindparam("b_external"),
        )
        .values(url=bindparam("b_url"), last_seen_at=seen_at),
        [
            {
                "b_posting": copies[item.external_id],
                "b_external": item.external_id,
                "b_url": item.url,
            }
            for item in listed
        ],
    )


async def fold(
    session: AsyncSession, company_id: uuid.UUID, posting_ids: list[uuid.UUID]
) -> FoldReport:
    """Fold every open twin of these postings into one row. Does not commit."""
    from packages.matching.chunks import normalize

    if not posting_ids:
        return FoldReport()
    keys = (
        await session.execute(
            select(TITLE_KEY, PLACE_KEY)
            .where(
                Posting.id.in_(posting_ids),
                Posting.company_id == company_id,
                Posting.closed_at.is_(None),
                Posting.description_raw.is_not(None),
            )
            .distinct()
        )
    ).all()
    if not keys:
        return FoldReport()
    rows = (
        await session.execute(
            select(
                Posting.id,
                Posting.external_id,
                Posting.url,
                Posting.first_seen_at,
                Posting.last_seen_at,
                TITLE_KEY.label("title_key"),
                PLACE_KEY.label("place_key"),
                Posting.description_raw,
            ).where(
                Posting.company_id == company_id,
                Posting.closed_at.is_(None),
                Posting.description_raw.is_not(None),
                tuple_(TITLE_KEY, PLACE_KEY).in_([tuple(key) for key in keys]),
            )
        )
    ).all()
    groups: dict[tuple[str, str, str], list[Any]] = defaultdict(list)
    for row in rows:
        text = normalize(row.description_raw or "")
        if text:
            groups[(row.title_key, row.place_key, text)].append(row)
    twins = [group for group in groups.values() if len(group) > 1]
    if not twins:
        return FoldReport()
    members = [row.id for group in twins for row in group]
    owned = set(await session.scalars(select(Posting.id).where(Posting.id.in_(members), _owned())))
    folded: dict[uuid.UUID, uuid.UUID] = {}
    left = 0
    for group in twins:
        mine = [row for row in group if row.id in owned]
        keeper = min(mine or group, key=_age)
        left += len(mine) > 1
        for row in group:
            if row.id != keeper.id and row.id not in owned:
                await _fold_one(session, row, keeper.id)
                folded[row.id] = keeper.id
    if folded:
        log.info("posting_copies_folded", company_id=str(company_id), folded=len(folded))
    if left:
        log.info("posting_copies_left_for_owner", company_id=str(company_id), groups=left)
    await session.flush()
    return FoldReport(folded=folded, left_for_owner=left)


def _age(row: Any) -> tuple[datetime, str, str]:
    seen = row.first_seen_at.replace(tzinfo=None) if row.first_seen_at else _NEVER
    return (seen, row.external_id or "", str(row.id))


async def _fold_one(session: AsyncSession, row: Any, keeper: uuid.UUID) -> None:
    """Record `row`'s listing as a copy of `keeper`, then delete its posting row."""
    if row.external_id:
        await session.execute(
            pg_insert(PostingCopy)
            .values(
                posting_id=keeper,
                external_id=row.external_id,
                url=row.url,
                first_seen_at=row.first_seen_at,
                last_seen_at=row.last_seen_at,
            )
            .on_conflict_do_nothing(constraint="uq_posting_copies_posting_external")
        )
    await session.execute(
        update(PostingCopy).where(PostingCopy.posting_id == row.id).values(posting_id=keeper)
    )
    await session.execute(delete(Posting).where(Posting.id == row.id))


async def take_over(
    session: AsyncSession,
    company_id: uuid.UUID,
    listed: list[ExtractedPosting],
    seen_at: datetime,
) -> list[ExtractedPosting]:
    """After a full read of the board: hand a withdrawn posting's place to a listed copy.

    A posting whose own listing is gone, with a copy listed now, takes that
    copy's id and link; the listings returned are for the caller to store as
    the posting's own, through the ordinary path. Copies the board no longer
    lists are then forgotten. Never after a partial read, where "not listed"
    means nothing.
    """
    by_id = {item.external_id: item for item in listed}
    rows = (
        await session.execute(
            select(Posting.id, PostingCopy.id.label("copy_id"), PostingCopy.external_id)
            .join(PostingCopy, PostingCopy.posting_id == Posting.id)
            .where(
                Posting.company_id == company_id,
                Posting.closed_at.is_(None),
                or_(Posting.last_seen_at.is_(None), Posting.last_seen_at < seen_at),
                PostingCopy.last_seen_at >= seen_at,
            )
            .order_by(Posting.id, PostingCopy.external_id)
        )
    ).all()
    taken: dict[uuid.UUID, ExtractedPosting] = {}
    for row in rows:
        item = by_id.get(row.external_id)
        if row.id in taken or item is None:
            continue
        await session.execute(delete(PostingCopy).where(PostingCopy.id == row.copy_id))
        await session.execute(
            update(Posting)
            .where(Posting.id == row.id)
            .values(external_id=item.external_id, url=item.url)
        )
        taken[row.id] = item
    company_postings = select(Posting.id).where(Posting.company_id == company_id)
    await session.execute(
        delete(PostingCopy).where(
            PostingCopy.posting_id.in_(company_postings),
            or_(PostingCopy.last_seen_at.is_(None), PostingCopy.last_seen_at < seen_at),
        )
    )
    if taken:
        log.info("posting_copies_took_over", company_id=str(company_id), postings=len(taken))
    return list(taken.values())
