"""Find one stored job by its company and title, best match first.

The feed's keywords read whole descriptions for a phrase. Someone looking for
one job types a company and part of a title, in any order.
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.config import get_settings
from packages.core.models import Company, Match, Posting
from packages.core.schemas import FoundJobOut
from packages.crawler.leads import is_unread
from packages.matching.search import SearchFilters
from packages.matching.search import matches as in_search

#: Best-scored jobs read for one search, before the search area is checked.
CANDIDATES = 200


async def find_jobs(session: AsyncSession, words: str, *, limit: int) -> list[FoundJobOut]:
    """Open jobs in the search area whose title and company hold every word."""
    asked = words.lower().split()
    if not asked:
        return []
    named = func.lower(func.concat_ws(" ", Posting.title, Company.name))
    best = func.max(Match.score)
    rows = await session.execute(
        select(Posting, Company.name)
        .join(Match, Match.posting_id == Posting.id)
        .outerjoin(Company, Company.id == Posting.company_id)
        .where(
            Posting.closed_at.is_(None),
            ~is_unread(),
            *(named.contains(word, autoescape=True) for word in asked),
        )
        .group_by(Posting.id, Company.name)
        .order_by(best.desc(), Posting.id)
        .limit(CANDIDATES)
    )
    settings = get_settings()
    area = SearchFilters(
        us_only=settings.search_us_only,
        remote_outside_california=settings.search_remote_outside_california,
        allow_unknown_location=settings.search_unstated_location,
    )
    found = [
        FoundJobOut(
            posting_id=posting.id,
            title=posting.title,
            company=company,
            location=posting.location,
            has_description=bool((posting.description_raw or "").strip()),
        )
        for posting, company in rows
        if in_search(posting, area).kept
    ]
    return found[:limit]
