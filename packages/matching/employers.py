"""The company each stored job is from, by name."""

from __future__ import annotations

import uuid
from collections.abc import Collection

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Company, Posting
from packages.matching.manual_import import typed_companies


async def employers(
    session: AsyncSession, posting_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """The name the owner typed for a job, or else the one its board is kept under."""
    if not posting_ids:
        return {}
    rows = await session.execute(
        select(Posting.id, Company.name)
        .join(Company, Company.id == Posting.company_id)
        .where(Posting.id.in_(list(posting_ids)))
    )
    kept_under = {posting_id: name for posting_id, name in rows}
    return {**kept_under, **await typed_companies(session, posting_ids)}
