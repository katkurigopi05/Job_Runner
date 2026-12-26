"""Store a job the owner typed in, with its scoring task, in one transaction.

The link is never opened: everything stored is what the owner pasted.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime

import structlog
from sqlalchemy import exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.config import get_settings
from packages.core.models import Posting, PostingSourceRef
from packages.core.models_jobs import PostingCopy
from packages.core.posting_identity import (
    MANUAL_SOURCE,
    dice_detail_key,
    employer_job_key,
    lock_posting_identities,
    postings_by_dice_detail_key,
    postings_by_employer_key,
)
from packages.core.queue import enqueue
from packages.core.schemas_jobs import ManualDisposition, ManualPostingIn, ManualPostingOut
from packages.core.submission_identity import submission_key_v1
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
            PostingSourceRef.posting_id.in_(list(posting_ids)),
            PostingSourceRef.company_name.is_not(None),
        )
        .order_by(PostingSourceRef.created_at)
    )
    return {posting_id: name for posting_id, name in rows if name is not None}


async def _by_link(session: AsyncSession, url: str, link_key: str) -> Posting | None:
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
                    PostingSourceRef.external_id == link_key,
                ),
            )
        )
        # An open listing before a closed one of the same link.
        .order_by(Posting.closed_at.is_not(None), Posting.first_seen_at, Posting.id)
        .limit(1)
    )
    return posting


async def _by_text(session: AsyncSession, job: ManualPostingIn) -> Posting | None:
    """An open posting with the same title, place and text, read as `copies.fold` reads them."""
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
    return next((row for row in rows if normalize_text(row.description_raw or "") == text), None)


def _posting(job: ManualPostingIn, link_key: str) -> Posting:
    item = ExtractedPosting(
        external_id=link_key,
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


def _outside_reason(posting: Posting) -> str | None:
    """Why the feed's search area leaves it out: the reading `search.matches` makes."""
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
    "same_link": "This link is already saved, so nothing was added.",
    "same_text": "A job with the same title, place and description is already saved, "
    "so nothing was added.",
}


def _message(disposition: ManualDisposition, *, closed: bool, outside: str | None) -> str:
    saved = _SAVED[disposition]
    if closed:
        return f"{saved} It is marked closed, so it will not show in your matches."
    if outside is not None:
        return f"{saved} It will not show in your matches: {outside}."
    if disposition == "created":
        return f"{saved} It will show in your matches once it is scored, if it fits your profile."
    return saved


async def add_manual_posting(session: AsyncSession, job: ManualPostingIn) -> ManualPostingOut:
    """Store the job, or find the stored one it repeats. Does not commit."""
    await lock_posting_identities(session)
    link_key = submission_key_v1(job.url)
    disposition: ManualDisposition = "same_link"
    posting = await _by_link(session, job.url, link_key)
    if posting is None:
        disposition = "same_text"
        posting = await _by_text(session, job)
        if posting is None:
            disposition = "created"
            posting = _posting(job, link_key)
            session.add(posting)
            await session.flush()
            # The worker's key for "score this one posting"; Dice was its first user.
            await enqueue(session, RESCORE_KIND, {"dice_posting_id": str(posting.id)})
        session.add(
            PostingSourceRef(
                source=MANUAL_SOURCE,
                external_id=link_key,
                posting_id=posting.id,
                detail_url=job.url,
                detail_key=link_key,
                company_name=job.company,
            )
        )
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
