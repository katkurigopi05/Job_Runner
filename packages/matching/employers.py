"""The company each stored job is from, by name."""

from __future__ import annotations

import uuid
from collections.abc import Collection

from sqlalchemy import ARRAY, any_, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Company, Posting, PostingSourceRef
from packages.matching.manual_import import typed_companies


async def employers(
    session: AsyncSession, posting_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """The name the owner typed for a job, else its board's, else its listing's.

    A job read from Dice has no board: the listing is all that names its employer.
    """
    if not posting_ids:
        return {}
    # One array, however long the list is: a parameter each stops at 32,767.
    asked = literal(list(posting_ids), ARRAY(Posting.id.type))
    rows = await session.execute(
        select(Posting.id, Company.name)
        .join(Company, Company.id == Posting.company_id)
        .where(Posting.id == any_(asked))
    )
    listed = await session.execute(
        select(PostingSourceRef.posting_id, PostingSourceRef.company_name)
        .where(
            PostingSourceRef.posting_id == any_(asked),
            PostingSourceRef.company_name.is_not(None),
        )
        .order_by(PostingSourceRef.created_at)
    )
    return {
        **{posting_id: name for posting_id, name in listed if name},
        **{posting_id: name for posting_id, name in rows},
        **await typed_companies(session, posting_ids),
    }
