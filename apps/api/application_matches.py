"""The job title and score beside each application on the list routes."""

from __future__ import annotations

import uuid

from sqlalchemy import ARRAY, and_, any_, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Application, Match, Posting
from packages.core.schemas import ApplicationJob, ApplicationMatch
from packages.matching.employers import employers


async def matches_for(
    session: AsyncSession, application_ids: list[uuid.UUID]
) -> dict[uuid.UUID, ApplicationMatch]:
    """Each application's match under its own profile, in one query.

    An application missing from the answer has no score: unknown, not zero. Most
    applications name their job by address alone, and one address can be stored
    under two boards: the linked posting wins, then an open one, then the best score.
    """
    if not application_ids:
        return {}
    is_linked = Posting.id == Application.posting_id
    rows = await session.execute(
        select(Application.id, Posting.title, Match.score)
        .join(Posting, or_(is_linked, Posting.url == Application.url))
        .join(
            Match,
            and_(Match.posting_id == Posting.id, Match.profile_id == Application.profile_id),
        )
        # One array, however long the list is: a parameter each stops at 32,767.
        .where(Application.id == any_(literal(application_ids, ARRAY(Application.id.type))))
        .distinct(Application.id)
        .order_by(
            Application.id,
            is_linked.desc().nulls_last(),
            Posting.closed_at.is_not(None),
            Match.score.desc(),
            Posting.id,
        )
    )
    return {
        application_id: ApplicationMatch(title=title, score=score)
        for application_id, title, score in rows
    }


async def jobs_for(
    session: AsyncSession, application_ids: list[uuid.UUID]
) -> dict[uuid.UUID, ApplicationJob]:
    """Each application's stored job by name, scored or not, chosen as above."""
    if not application_ids:
        return {}
    is_linked = Posting.id == Application.posting_id
    rows = (
        await session.execute(
            select(Application.id, Posting.id, Posting.title)
            .join(Posting, or_(is_linked, Posting.url == Application.url))
            .outerjoin(
                Match,
                and_(Match.posting_id == Posting.id, Match.profile_id == Application.profile_id),
            )
            .where(Application.id == any_(literal(application_ids, ARRAY(Application.id.type))))
            .distinct(Application.id)
            .order_by(
                Application.id,
                is_linked.desc().nulls_last(),
                # As above, or the name could be one board's and the score another's.
                Match.score.is_(None),
                Posting.closed_at.is_not(None),
                Match.score.desc(),
                Posting.id,
            )
        )
    ).all()
    named = await employers(session, [posting_id for _, posting_id, _ in rows])
    return {
        application_id: ApplicationJob(title=title, company=named.get(posting_id))
        for application_id, posting_id, title in rows
    }
