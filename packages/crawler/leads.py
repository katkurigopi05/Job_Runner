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
from datetime import UTC, datetime
from typing import Any
from urllib.parse import SplitResult, parse_qs, urlsplit

from sqlalchemy import (
    ColumnElement,
    String,
    and_,
    any_,
    delete,
    func,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased
from sqlalchemy.orm.util import AliasedClass

from packages.core.models import Company, Match, Posting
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

#: What the owner said about a job, moved together.
_DECISION = (Match.decision, Match.decided_at, Match.skip_reason, Match.decision_note)

type _PostingEntity = type[Posting] | AliasedClass[Posting]


def _from_map(entity: _PostingEntity = Posting) -> ColumnElement[bool]:
    # Never NULL: a posting with no id must pass `NOT is_unread()`.
    return func.coalesce(entity.external_id, "").startswith(_MAP_PREFIX, autoescape=True)


def is_unread(entity: _PostingEntity = Posting) -> ColumnElement[bool]:
    """A Map card with no description. True or false, never NULL.

    `IS NULL`, so no feed query reads the text: `stored_text` keeps a card's
    blank text out of the column.
    """
    return and_(_from_map(entity), entity.description_raw.is_(None))


def stored_text(item: ExtractedPosting) -> str | None:
    """The description to store: none for a Map card whose text is blank."""
    text = item.description_raw
    is_blank_card = item.external_id.startswith(_MAP_PREFIX) and not (text or "").strip()
    return None if is_blank_card else text


def is_lead() -> ColumnElement[bool]:
    """An unread Map card whose job no other open posting holds."""
    grouped, linked = aliased(Posting), aliased(Posting)
    return and_(
        is_unread(),
        # Two subqueries rather than one OR, which Postgres cannot hash.
        ~select(grouped.id)
        .where(
            grouped.canonical_job_id == Posting.canonical_job_id,
            grouped.closed_at.is_(None),
            ~is_unread(grouped),
        )
        .exists(),
        ~select(linked.id)
        .where(linked.url == Posting.url, linked.closed_at.is_(None), ~is_unread(linked))
        .exists(),
    )


def _parts(url: str) -> SplitResult | None:
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    return parts if parts.netloc else None


def _job_key(url: str) -> str | None:
    """`employer_job_key`, whatever the query says.

    A link with a key names its job in the path, so `?ref=1` is the same job.
    The stored key keeps unknown parameters, and is not ours to change.
    """
    parts = _parts(url)
    return employer_job_key(parts._replace(query="", fragment="").geturl()) if parts else None


def _place(parts: SplitResult) -> tuple[str, str, str]:
    """Host, path and any route after the hash, without trailing slashes."""
    route = parts.fragment.rstrip("/") if parts.fragment.startswith(("/", "!")) else ""
    return parts.netloc.lower(), parts.path.rstrip("/"), route


def is_same_job(one: str, other: str) -> bool:
    """Whether two links are one job: the same employer job key, or the same address.

    The address leaves out the query and a trailing slash, unless both links
    give one parameter different values: on many sites that is the job's id.
    So is a route after the hash (`#/job/123`); a plain anchor is not.
    """
    key, other_key = _job_key(one), _job_key(other)
    if key is not None or other_key is not None:
        return key == other_key
    first, second = _parts(one), _parts(other)
    if first is None or second is None:
        return False
    if _place(first) != _place(second):
        return False
    query, other_query = parse_qs(first.query), parse_qs(second.query)
    return all(query[name] == other_query[name] for name in query.keys() & other_query.keys())


def states_another_job(url: str, stated_url: str) -> bool:
    """Whether a page's own link names a different job on an employer's board."""
    key, stated = _job_key(url), _job_key(stated_url)
    return key is not None and stated is not None and key != stated


async def _rows_near(
    session: AsyncSession, url: str, posting_id: uuid.UUID | None = None
) -> list[Any]:
    """Postings that may be the job at `url`; `exact` ones hold its link, id or key."""
    exact = [Posting.url == url]
    if posting_id is not None:
        exact.append(Posting.id == posting_id)
    if (key := employer_job_key(url)) is not None:
        exact += [Posting.employer_job_key == key, Posting.employer_job_collision_key == key]
    near = list(exact)
    if (parts := _parts(url)) is not None:
        path = parts.path.rstrip("/").removesuffix("/application").removesuffix("/apply")
        near.append(Posting.url.icontains(path or parts.netloc, autoescape=True))
    rows = await session.execute(
        select(
            Posting.url,
            Posting.external_id,
            Posting.closed_at,
            is_unread().label("unread"),
            func.coalesce(or_(*exact), False).label("exact"),
        ).where(or_(*near))
    )
    return list(rows)


async def is_unchecked_job(
    session: AsyncSession, url: str, posting_id: uuid.UUID | None = None
) -> bool:
    """Whether the job at `url` is a lead that no open, read posting vouches for.

    A lead is found by any link to its job. What clears it must be exactly the
    job asked for or the lead's: a page address alone can be a list of jobs.
    """
    rows = await _rows_near(session, url, posting_id)
    unread = [row for row in rows if row.unread and (row.exact or is_same_job(row.url, url))]
    if not unread:
        return False
    links = {url, *(row.url for row in unread)}
    keys = {key for link in links if (key := _job_key(link)) is not None}
    return not any(
        row.exact or row.url in links or _job_key(row.url) in keys
        for row in rows
        if not row.unread and row.closed_at is None
    )


def _blocks_a_card(external_id: str | None, closed_at: datetime | None) -> bool:
    """An open posting does, and a closed one only when its employer's board gave it.

    The board said the job is gone, which outranks the Map, and it opens the
    row again if it lists the job again. Nothing re-reads a closed posting
    from any other source, so that one would hide a relisted job for good.
    """
    if closed_at is None:
        return True
    return external_id is not None and not external_id.startswith(_AGGREGATOR_PREFIXES)


async def is_held(session: AsyncSession, url: str) -> bool:
    """Whether a posting, or a recorded copy of one, keeps a card for this job out."""
    key = _job_key(url)
    if any(
        _blocks_a_card(row.external_id, row.closed_at)
        for row in await _rows_near(session, url)
        if row.exact or (key is not None and _job_key(row.url) == key)
    ):
        return True
    copies = await session.execute(
        select(Posting.external_id, Posting.closed_at)
        .join(PostingCopy, PostingCopy.posting_id == Posting.id)
        .where(PostingCopy.url == url)
    )
    return any(_blocks_a_card(row.external_id, row.closed_at) for row in copies)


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

    Any other lead for that job is closed, and its decision goes to the
    board's row (`_fold_leads`).
    """
    listed = [i for i in extracted if not i.external_id.startswith(_AGGREGATOR_PREFIXES)]
    if not listed:
        return
    matched = await _map_rows_listed(session, listed)
    if not matched:
        return
    held = {
        row.external_id: row.id
        for row in await session.execute(
            select(Posting.external_id, Posting.id).where(
                Posting.company_id == company.id,
                _one_of(Posting.external_id, {item.external_id for _, item in matched}),
            )
        )
    }
    surplus: dict[uuid.UUID, uuid.UUID] = {}
    for posting, item in matched:
        if (kept := held.get(item.external_id)) is not None:
            # One whose page was read is an ordinary job, and is left alone.
            if posting.unread:
                surplus = {**surplus, posting.id: kept}
            continue
        held = {**held, item.external_id: posting.id}
        await session.execute(
            update(Posting)
            .where(Posting.id == posting.id)
            .values(company_id=company.id, external_id=item.external_id, ats_type=item.ats_type)
        )
    if surplus:
        await _fold_leads(session, surplus)


async def _map_rows_listed(
    session: AsyncSession, listed: list[ExtractedPosting]
) -> list[tuple[Any, ExtractedPosting]]:
    """Each Map posting for a job on this board, oldest first, with its listing."""
    by_url = {item.url: item for item in listed}
    by_key = {key: item for item in listed if (key := employer_job_key(item.url)) is not None}
    by_job = {key: item for item in listed if (key := _job_key(item.url)) is not None}
    same_job = [
        _one_of(Posting.url, by_url),
        _one_of(Posting.employer_job_key, by_key),
        _one_of(Posting.employer_job_collision_key, by_key),
    ]
    if by_job:  # the stored key of a link with a query is not the plain link's
        same_job.append(Posting.url.contains("?", autoescape=True))
    # Columns, not `Posting` objects: the upsert that follows writes past the
    # session, which would keep serving the row as it was here.
    found = await session.execute(
        select(
            Posting.id,
            Posting.url,
            Posting.employer_job_key,
            Posting.employer_job_collision_key,
            is_unread().label("unread"),
        )
        .where(_from_map(), or_(*same_job))
        .order_by(Posting.first_seen_at, Posting.id)
    )
    return [
        (row, item)
        for row in found
        if (
            item := by_url.get(row.url)
            or by_key.get(row.employer_job_key or row.employer_job_collision_key or "")
            or by_job.get(_job_key(row.url) or "")
        )
        is not None
    ]


async def _fold_leads(session: AsyncSession, surplus: dict[uuid.UUID, uuid.UUID]) -> None:
    """Close these leads, each a second row for the job its value holds.

    The owner's decision moves to the row that stays; of several for one
    profile, the newest is kept. Closed, not deleted: a deleted card would be
    stored again by the next search, and an application may point at it.
    """
    await session.execute(
        update(Posting)
        .where(Posting.id.in_(surplus), Posting.closed_at.is_(None))
        .values(closed_at=func.now())
    )
    decided = (
        await session.execute(
            select(*_DECISION, Match.id, Match.profile_id, Match.posting_id)
            .where(Match.posting_id.in_(surplus), Match.decision.is_not(None))
            .order_by(Match.decided_at.asc().nulls_first(), Match.id)
        )
    ).all()
    if not decided:
        return
    kept = {
        (row.profile_id, row.posting_id): row
        for row in await session.execute(
            select(*_DECISION, Match.id, Match.profile_id, Match.posting_id).where(
                Match.posting_id.in_(set(surplus.values()))
            )
        )
    }
    # Oldest first, so the last one in is the newest.
    newest = {(row.profile_id, surplus[row.posting_id]): row for row in decided}
    moved = {row.id for place, row in newest.items() if place not in kept}
    await session.execute(delete(Match).where(Match.id.in_({r.id for r in decided} - moved)))
    for place, row in newest.items():
        if (current := kept.get(place)) is None:
            # Scored from the lead's title alone: no hash, so it is scored again.
            values: dict[str, Any] = {"posting_id": place[1], "content_hash": None}
            await session.execute(update(Match).where(Match.id == row.id).values(values))
        elif current.decision is None or _decided_at(row) > _decided_at(current):
            values = {column.key: getattr(row, column.key) for column in _DECISION}
            await session.execute(update(Match).where(Match.id == current.id).values(values))


def _decided_at(row: Any) -> datetime:
    return row.decided_at or datetime.min.replace(tzinfo=UTC)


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
