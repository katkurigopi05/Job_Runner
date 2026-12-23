"""Leads: jobs known only from the career-ops Map, whose text nobody here has read.

A Map card names a job, an employer and a link, and no description. Until the
employer's own page or board has been read it is a lead: the feed keeps it
apart from the jobs, and the API refuses to apply to it or tailor for it. That
is worked out from what is stored (the id a card is given, and the missing
text), so a lead becomes an ordinary job the moment either changes:

- its page is read by the existing re-check (`discover.verify_open`), or
- its employer's board lists it, and the listing takes the lead's row over
  (`adopt`), keeping the owner's decision on it.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from sqlalchemy import ColumnElement, String, and_, any_, func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased
from sqlalchemy.orm.util import AliasedClass

from packages.core.models import Company, Posting
from packages.core.models_jobs import PostingCopy
from packages.core.posting_identity import employer_job_key
from packages.crawler.aggregators import SOURCES
from packages.crawler.career_ops_map import SOURCE_NAME
from packages.crawler.extract import ExtractedPosting
from packages.matching.titles import expand

UNCHECKED_MESSAGE = (
    "This job is a lead from the career-ops Map and has not been checked with the employer. "
    "It can be applied to and tailored for once the employer's page has been read."
)

_MAP_PREFIX = f"{SOURCE_NAME}:"
#: Ids given by a source that is not the employer (`aggregators.aggregator_posting`).
_AGGREGATOR_PREFIXES = (_MAP_PREFIX, *(f"{source.name}:" for source in SOURCES))

type _PostingEntity = type[Posting] | AliasedClass[Posting]


def _from_map(entity: _PostingEntity = Posting) -> ColumnElement[bool]:
    # Never NULL: a posting with no id must pass `NOT is_unread()`.
    return func.coalesce(entity.external_id, "").startswith(_MAP_PREFIX, autoescape=True)


def is_unread(entity: _PostingEntity = Posting) -> ColumnElement[bool]:
    """A Map card with no description. True or false, never NULL."""
    return and_(_from_map(entity), func.coalesce(entity.description_raw, "").op("!~")(r"\S"))


def is_lead() -> ColumnElement[bool]:
    """An unread Map card whose job no other posting holds."""
    grouped, linked = aliased(Posting), aliased(Posting)
    return and_(
        is_unread(),
        # Two subqueries rather than one OR, which Postgres cannot hash.
        ~select(grouped.id)
        .where(grouped.canonical_job_id == Posting.canonical_job_id, ~is_unread(grouped))
        .exists(),
        ~select(linked.id).where(linked.url == Posting.url, ~is_unread(linked)).exists(),
    )


async def is_unchecked_job(
    session: AsyncSession, url: str, posting_id: uuid.UUID | None = None
) -> bool:
    """Whether everything held about the job at `url` is an unread Map card."""
    same_job = [Posting.url == url]
    if posting_id is not None:
        same_job.append(Posting.id == posting_id)
    if (key := employer_job_key(url)) is not None:
        same_job += [Posting.employer_job_key == key, Posting.employer_job_collision_key == key]
    unread = (await session.scalars(select(is_unread()).where(or_(*same_job)))).all()
    return bool(unread) and all(unread)


async def is_held(session: AsyncSession, url: str) -> bool:
    """Whether a posting, or a recorded copy of one, already has this link or job."""
    same_job = [Posting.url == url]
    if (key := employer_job_key(url)) is not None:
        same_job += [Posting.employer_job_key == key, Posting.employer_job_collision_key == key]
    if await session.scalar(select(Posting.id).where(or_(*same_job)).limit(1)) is not None:
        return True
    copy = select(PostingCopy.posting_id).where(PostingCopy.url == url).limit(1)
    return await session.scalar(copy) is not None


def _one_of(column: InstrumentedAttribute[Any], values: Iterable[str]) -> ColumnElement[bool]:
    """`IN`, as one array: a big board's links and keys pass asyncpg's 32,767 values."""
    return column == any_(literal(list(values), ARRAY(String)))


async def adopt(
    session: AsyncSession, company: Company, extracted: Iterable[ExtractedPosting]
) -> None:
    """Hand each Map posting to the board listing that names the same job.

    Run before a board is stored, so the ordinary upsert then writes the
    employer's version onto the row. Without it the listing was refused as a
    repeat of the lead's job, and the lead, absent from the board under its
    Map id, was closed: the job left the feed altogether.
    """
    listed = [i for i in extracted if not i.external_id.startswith(_AGGREGATOR_PREFIXES)]
    if not listed:
        return
    by_url = {item.url: item for item in listed}
    by_key = {key: item for item in listed if (key := employer_job_key(item.url)) is not None}
    # Columns, not `Posting` objects: the upsert that follows writes past the
    # session, which would keep serving the row as it was here.
    found = (
        await session.execute(
            select(
                Posting.id,
                Posting.url,
                Posting.employer_job_key,
                Posting.employer_job_collision_key,
            )
            .where(
                _from_map(),
                or_(
                    _one_of(Posting.url, by_url),
                    _one_of(Posting.employer_job_key, by_key),
                    _one_of(Posting.employer_job_collision_key, by_key),
                ),
            )
            .order_by(Posting.first_seen_at, Posting.id)
        )
    ).all()
    if not found:
        return
    taken = set(
        await session.scalars(
            select(Posting.external_id).where(
                Posting.company_id == company.id,
                _one_of(Posting.external_id, [item.external_id for item in listed]),
            )
        )
    )
    for posting in found:
        key = posting.employer_job_key or posting.employer_job_collision_key
        item = by_url.get(posting.url) or by_key.get(key or "")
        if item is None or item.external_id in taken:
            continue
        taken = taken | {item.external_id}
        await session.execute(
            update(Posting)
            .where(Posting.id == posting.id)
            .values(company_id=company.id, external_id=item.external_id, ats_type=item.ats_type)
        )


def title_words(title: str | None) -> frozenset[str]:
    return frozenset(expand(title, keep_original=False).lower().split())


def title_relevance(title: str | None, wanted: Iterable[str]) -> float:
    """How much of the closest wanted title this one shares: 0 none, 1 the same words."""
    words = title_words(title)
    if not words:
        return 0.0
    return max(
        (len(words & other) / len(words | other) for other in map(title_words, wanted)),
        default=0.0,
    )
