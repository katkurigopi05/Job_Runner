"""Browse jobs excluded by the hard filters."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Query

from apps.api.deps import SessionDep
from packages.matching.hidden import (
    HiddenBy,
    HiddenCount,
    HiddenPosting,
    hidden_counts,
    hidden_postings,
)

router = APIRouter(prefix="/hidden", tags=["hidden"])


@router.get("")
async def counts(
    session: SessionDep, profile_id: UUID | None = None, it_only: bool = True
) -> list[HiddenCount]:
    return await hidden_counts(session, profile_id, it_only=it_only)


@router.get("/{kind}")
async def postings(
    kind: HiddenBy,
    session: SessionDep,
    profile_id: UUID | None = None,
    it_only: bool = True,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[HiddenPosting]:
    return await hidden_postings(
        session, profile_id, kind, it_only=it_only, limit=limit, offset=offset
    )
