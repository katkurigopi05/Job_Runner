"""Read the hard-filter exclusions recorded for open postings."""

from __future__ import annotations

from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Company, MatchCheck, Posting
from packages.matching.it_titles import is_it_role


class HiddenBy(StrEnum):
    PLACE = "place"
    SPONSORSHIP = "sponsorship"
    CITIZENSHIP = "citizenship"
    CLEARANCE = "clearance"
    LEVEL = "level"
    EXPERIENCE = "experience"
    OTHER = "other"


class HiddenCount(BaseModel, frozen=True):
    kind: HiddenBy
    total: int
    only: int


class HiddenPosting(BaseModel, frozen=True):
    title: str | None
    company: str | None
    place: str | None
    url: str
    reasons: tuple[str, ...]
    reason_kinds: tuple[HiddenBy, ...]


def kind_of(reason: str) -> HiddenBy:
    if reason.startswith("location ") and reason.endswith(" is outside the search area"):
        return HiddenBy.PLACE
    if reason == "posting states it cannot sponsor and the profile needs sponsorship":
        return HiddenBy.SPONSORSHIP
    if reason.startswith("posting is restricted to "):
        return HiddenBy.CITIZENSHIP
    if reason == "posting requires a security clearance":
        return HiddenBy.CLEARANCE
    if reason.startswith("seniority mismatch for target "):
        return HiddenBy.LEVEL
    if (
        reason.startswith("posting requires ")
        and "+ years of experience, above the " in reason
        and reason.endswith("-year limit")
    ):
        return HiddenBy.EXPERIENCE
    return HiddenBy.OTHER


def _open_checks(profile_id: UUID | None) -> Select[Any]:
    query = (
        select(MatchCheck.reasons_json)
        .select_from(MatchCheck)
        .join(Posting, Posting.id == MatchCheck.posting_id)
        .where(Posting.closed_at.is_(None))
    )
    if profile_id is not None:
        query = query.where(MatchCheck.profile_id == profile_id)
    return query


async def hidden_counts(
    session: AsyncSession, profile_id: UUID | None, *, it_only: bool
) -> list[HiddenCount]:
    totals = dict.fromkeys(HiddenBy, 0)
    sole = dict.fromkeys(HiddenBy, 0)
    checks = await session.execute(_open_checks(profile_id).add_columns(Posting.title))
    for reasons, title in checks:
        if it_only and not is_it_role(title):
            continue
        kinds = {kind_of(reason) for reason in reasons}
        for kind in kinds:
            totals[kind] += 1
        if len(kinds) == 1:
            (kind,) = kinds
            sole[kind] += 1

    return [
        HiddenCount(kind=kind, total=totals[kind], only=sole[kind])
        for kind in sorted(HiddenBy, key=totals.__getitem__, reverse=True)
    ]


async def hidden_postings(
    session: AsyncSession,
    profile_id: UUID | None,
    kind: HiddenBy,
    *,
    it_only: bool,
    limit: int,
    offset: int,
) -> list[HiddenPosting]:
    query = (
        _open_checks(profile_id)
        .add_columns(Posting.title, Company.name, Posting.location, Posting.url)
        .outerjoin(Company, Company.id == Posting.company_id)
        .order_by(
            func.coalesce(Posting.published_at, Posting.first_seen_at).desc(),
            Posting.id,
            MatchCheck.profile_id,
        )
    )
    page: list[HiddenPosting] = []
    for reasons, title, company, place, url in await session.execute(query):
        if it_only and not is_it_role(title):
            continue
        reason_kinds = tuple(dict.fromkeys(kind_of(reason) for reason in reasons))
        if kind not in reason_kinds:
            continue
        if offset:
            offset -= 1
            continue
        page.append(
            HiddenPosting(
                title=title,
                company=company,
                place=place,
                url=url,
                reasons=reasons,
                reason_kinds=reason_kinds,
            )
        )
        if len(page) == limit:
            break
    return page
