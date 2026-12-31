"""Store a job the owner typed in, with its scoring task, in one transaction.

The link is never opened: everything stored is what the owner pasted.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import structlog
from sqlalchemy import ARRAY, ColumnElement, Select, any_, exists, func, literal, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.config import get_settings
from packages.core.models import Company, Posting, PostingSourceRef
from packages.core.models_jobs import PostingCopy
from packages.core.posting_identity import (
    MANUAL_SOURCE,
    dice_detail_key,
    employer_job_key,
    link_key,
    lock_posting_identities,
    postings_by_dice_detail_key,
    postings_by_employer_key,
)
from packages.core.queue import enqueue
from packages.core.schemas_jobs import ManualDisposition, ManualPostingIn, ManualPostingOut
from packages.crawler.board_directory import normalize_name
from packages.crawler.copies import PLACE_KEY, TITLE_KEY
from packages.crawler.extract import ExtractedPosting, posting_hash
from packages.matching import location_fields
from packages.matching.chunks import normalize as normalize_text
from packages.matching.dice_import import RESCORE_KIND
from packages.matching.locality import area_exclusion

log = structlog.get_logger(__name__)

UNSUPPORTED_SITE_MESSAGE = (
    "Jobrunner cannot fill in this site's form. "
    "Open the posting and complete the application yourself."
)


async def is_hand_added(
    session: AsyncSession, url: str, posting_id: uuid.UUID | None = None
) -> bool:
    """Whether the job applied to is one the owner typed in."""
    same_job = [Posting.url == url]
    if posting_id is not None:
        same_job.append(Posting.id == posting_id)
    found = await session.scalar(
        select(Posting.id).where(Posting.ats_type == MANUAL_SOURCE, or_(*same_job)).limit(1)
    )
    return found is not None


async def typed_companies(
    session: AsyncSession, posting_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, str]:
    """The company the owner typed for each of these postings; the newest, if typed twice."""
    rows = await session.execute(
        select(PostingSourceRef.posting_id, PostingSourceRef.company_name)
        .where(
            PostingSourceRef.source == MANUAL_SOURCE,
            # One array: a parameter each stops at 32,767.
            PostingSourceRef.posting_id
            == any_(literal(list(posting_ids), ARRAY(PostingSourceRef.posting_id.type))),
            PostingSourceRef.company_name.is_not(None),
        )
        .order_by(PostingSourceRef.created_at)
    )
    return {posting_id: name for posting_id, name in rows if name is not None}


def _open_first(row: Any = Posting) -> tuple[Any, ...]:
    """An open listing before a closed one of the same link, and one that has its
    text before one that does not."""
    return (
        row.closed_at.is_not(None),
        row.description_raw.is_(None),
        row.first_seen_at,
        row.id,
    )


def same_host_links(url: str) -> Select[Any]:
    """The links stored for the companies on this link's host: posting, link, copy's link.

    `postings.url` has no index, so the postings are reached through their
    company: one whose careers page is on the host, or whose own site the host
    belongs to.
    """
    host = urlsplit(url).netloc.lower()
    site = func.lower(Company.domain)

    def on_host(link: Any) -> ColumnElement[bool]:
        # The third part of `https://host/path`.
        return func.lower(func.split_part(link, "/", 3)) == host

    # `OFFSET 0` keeps this a lookup per company. Merged into the outer query,
    # it was planned as a hash join that reads every posting.
    listed = (
        select(
            Posting.id,
            Posting.url,
            PostingCopy.url.label("copy_url"),
            Posting.closed_at,
            Posting.description_raw,
            Posting.first_seen_at,
        )
        .outerjoin(PostingCopy, PostingCopy.posting_id == Posting.id)
        .where(
            Posting.company_id == Company.id,
            or_(on_host(Posting.url), on_host(PostingCopy.url)),
        )
        .correlate(Company)
        .offset(0)
        .lateral("listed")
    )
    return (
        select(listed.c.id, listed.c.url, listed.c.copy_url)
        .select_from(Company)
        .join(listed, true())
        .where(
            or_(
                on_host(Company.careers_url),
                site == host,
                func.right(literal(host), func.length(site) + 1) == func.concat(".", site),
            )
        )
        .order_by(*_open_first(listed.c))
    )


async def _by_tagged_link(session: AsyncSession, url: str, key: str) -> Posting | None:
    """The crawled posting whose link differs from this one in tracking tags alone."""
    for posting_id, *links in await session.execute(same_host_links(url)):
        if any(link and link_key(link) == key for link in links):
            return await session.get(Posting, posting_id)
    return None


async def _by_link(session: AsyncSession, url: str, key: str) -> Posting | None:
    """The posting already stored under this link, however it got here."""
    employer = employer_job_key(url)
    if employer and (found := await postings_by_employer_key(session, {employer})):
        return found[employer]
    detail = dice_detail_key(url)
    if detail and (found := await postings_by_dice_detail_key(session, {detail})):
        return found[detail]
    posting: Posting | None = await session.scalar(
        select(Posting)
        .where(
            or_(
                Posting.url == url,
                exists().where(PostingCopy.posting_id == Posting.id, PostingCopy.url == url),
                exists().where(
                    PostingSourceRef.posting_id == Posting.id,
                    PostingSourceRef.source == MANUAL_SOURCE,
                    PostingSourceRef.external_id == key,
                ),
            )
        )
        .order_by(*_open_first())
        .limit(1)
    )
    return posting or await _by_tagged_link(session, url, key)


def _employer_key(name: str) -> str:
    # The shared reading drops every letter outside a-z, so a name with none keeps its own.
    return normalize_name(name) or name.strip().casefold()


async def _has_employer(session: AsyncSession, posting: Posting, company: str) -> bool:
    """Whether the typed company is the one stored for this posting, typed or crawled."""
    typed = (await typed_companies(session, [posting.id])).get(posting.id)
    board = await session.get(Company, posting.company_id) if posting.company_id else None
    names = [name for name in (typed, board.name if board else None) if name]
    return _employer_key(company) in {_employer_key(name) for name in names}


async def _by_text(session: AsyncSession, job: ManualPostingIn) -> Posting | None:
    """An open posting of the same employer with the same title, place and text.

    Read as `copies.fold` reads them. Two employers can post one text, as
    agencies do, so the text alone does not make them one job.
    """
    rows = await session.scalars(
        select(Posting)
        .where(
            func.lower(func.btrim(job.title)) == TITLE_KEY,
            func.lower(func.btrim(job.location)) == PLACE_KEY,
            Posting.closed_at.is_(None),
            Posting.description_raw.is_not(None),
        )
        .order_by(Posting.first_seen_at, Posting.id)
    )
    text = normalize_text(job.description)
    for row in rows:
        same_text = normalize_text(row.description_raw or "") == text
        if same_text and await _has_employer(session, row, job.company):
            return row
    return None


def _posting(job: ManualPostingIn, key: str) -> Posting:
    item = ExtractedPosting(
        external_id=key,
        url=job.url,
        title=job.title,
        location=job.location,
        description_raw=job.description,
    )
    return Posting(
        ats_type=MANUAL_SOURCE,
        url=job.url,
        employer_job_key=employer_job_key(job.url),
        title=job.title,
        location=job.location,
        description_raw=job.description,
        last_seen_at=datetime.now(UTC),
        content_hash=posting_hash(item),
        **location_fields.normalize(job.location, title=job.title, description=job.description),
    )


async def _fill_in(session: AsyncSession, posting: Posting, job: ManualPostingIn) -> bool:
    """Give a stored job with no description the pasted one. False when it has text.

    Only what is missing is written; the place and offices a board gave stay.
    """
    # A crawl may have read the text since; the lock makes this the last word.
    await session.refresh(posting, with_for_update=True)
    if (posting.description_raw or "").strip():
        return False
    posting.title = posting.title or job.title
    posting.location = posting.location or job.location
    posting.description_raw = job.description
    offices = posting.locations_json or []
    reading = location_fields.normalize(
        posting.location,
        title=posting.title,
        description=job.description,
        source_locations=offices,
        work_arrangement_conflict=location_fields.has_work_arrangement_conflict(offices),
    )
    for column, value in reading.items():
        setattr(posting, column, value)
    posting.content_hash = posting_hash(
        ExtractedPosting(
            external_id=posting.external_id or link_key(posting.url),
            url=posting.url,
            title=posting.title,
            location=posting.location,
            description_raw=job.description,
            source_locations=offices,
            work_arrangement=posting.work_arrangement,
            employment_type=posting.employment_type,
        )
    )
    # Both were read from the title alone, so both are read again.
    posting.description_embedding = None
    posting.requirements_version = None
    return True


def _outside_reason(posting: Posting) -> str | None:
    """Why the saved search area leaves it out: the reading `search.matches` makes.

    The Matches page can switch the area for one view, which is not known here.
    """
    settings = get_settings()
    if not settings.search_us_only:
        return None
    return area_exclusion(
        posting.location,
        title=posting.title,
        description=posting.description_raw,
        remote_outside_california=settings.search_remote_outside_california,
        allow_unknown_location=settings.search_unstated_location,
        country_code=posting.country_code,
        state_code=posting.state_code,
        is_remote=posting.is_remote,
        offices=location_fields.office_facts(posting.locations_json),
    )


_SAVED: dict[ManualDisposition, str] = {
    "created": "Saved.",
    "filled": "This job was already saved without a description. Your description was added.",
    "same_link": "This link is already saved, so nothing was added.",
    "same_text": "A job with the same company, title, place and description is already saved, "
    "so nothing was added.",
}


def _message(disposition: ManualDisposition, *, closed: bool, outside: str | None) -> str:
    saved = _SAVED[disposition]
    if closed:
        return f"{saved} It is marked closed, so it will not show in your matches."
    if outside is not None:
        return f"{saved} Your saved search settings keep it out of your matches: {outside}."
    if disposition in ("created", "filled"):
        return (
            f"{saved} With your saved search settings, it will show in your matches "
            "once it is scored, if it fits your profile."
        )
    return saved


async def _queue_scoring(session: AsyncSession, posting: Posting) -> None:
    # The worker's key for "score this one posting"; Dice was its first user.
    await enqueue(session, RESCORE_KIND, {"dice_posting_id": str(posting.id)})


async def _remember_link(
    session: AsyncSession, posting: Posting, job: ManualPostingIn, key: str
) -> None:
    """Keep the pasted link and the typed company beside the posting."""
    if await session.get(PostingSourceRef, (MANUAL_SOURCE, key)) is not None:
        return
    session.add(
        PostingSourceRef(
            source=MANUAL_SOURCE,
            external_id=key,
            posting_id=posting.id,
            detail_url=job.url,
            detail_key=key,
            company_name=job.company,
        )
    )


async def _store(session: AsyncSession, job: ManualPostingIn) -> tuple[Posting, ManualDisposition]:
    key = link_key(job.url)
    if (posting := await _by_link(session, job.url, key)) is not None:
        if not await _fill_in(session, posting, job):
            return posting, "same_link"
        await _queue_scoring(session, posting)
        await _remember_link(session, posting, job, key)
        return posting, "filled"
    if (posting := await _by_text(session, job)) is not None:
        await _remember_link(session, posting, job, key)
        return posting, "same_text"
    posting = _posting(job, key)
    session.add(posting)
    await session.flush()
    await _queue_scoring(session, posting)
    await _remember_link(session, posting, job, key)
    return posting, "created"


async def add_manual_posting(session: AsyncSession, job: ManualPostingIn) -> ManualPostingOut:
    """Store the job, or find the stored one it repeats. Does not commit."""
    await lock_posting_identities(session)
    posting, disposition = await _store(session, job)
    outside = _outside_reason(posting)
    closed = posting.closed_at is not None
    log.info("manual_posting_processed", disposition=disposition, in_search_area=outside is None)
    return ManualPostingOut(
        posting_id=posting.id,
        title=posting.title,
        disposition=disposition,
        closed=closed,
        in_search_area=outside is None,
        outside_reason=outside,
        message=_message(disposition, closed=closed, outside=outside),
    )
