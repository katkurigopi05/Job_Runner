"""The stored job behind an application's link."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Posting
from packages.core.models_jobs import PostingCopy


async def saved_job(
    session: AsyncSession, url: str, posting_id: uuid.UUID | None = None
) -> Posting | None:
    """The job this link was stored under, by its own link or a copy's.

    An open listing comes before a closed one, and one whose text was read
    before one without it.
    """
    if posting_id is not None:
        return await session.get(Posting, posting_id)
    order = (Posting.closed_at.is_not(None), Posting.description_raw.is_(None), Posting.id)
    found: Posting | None = await session.scalar(
        select(Posting).where(Posting.url == url).order_by(*order).limit(1)
    )
    if found is not None:
        return found
    copied: Posting | None = await session.scalar(
        select(Posting)
        .join(PostingCopy, PostingCopy.posting_id == Posting.id)
        .where(PostingCopy.url == url)
        .order_by(*order)
        .limit(1)
    )
    return copied
