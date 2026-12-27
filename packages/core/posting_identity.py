"""Strong posting identities shared by local ingestion and migration."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from typing import Protocol
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import String, any_, func, literal, or_, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from packages.ats.ashby import AshbyAdapter
from packages.ats.greenhouse import GreenhouseAdapter
from packages.ats.lever import LeverAdapter
from packages.ats.workable import WorkableAdapter
from packages.core.models import Posting, PostingSourceRef
from packages.core.submission_identity import submission_key_v1

DICE_SOURCE = "dice"
#: A job the owner typed in (`matching/manual_import.py`).
MANUAL_SOURCE = "manual"
#: Sources that store a job before its employer's board has listed it here.
#: The crawler takes such a row over instead of storing the job again.
ADOPTABLE_SOURCES = frozenset({DICE_SOURCE, MANUAL_SOURCE})
_IDENTITY_LOCK = 4_917_208
_DICE_HOSTS = {"dice.com", "www.dice.com"}
_DICE_DETAIL = re.compile(r"/job-detail/[a-zA-Z0-9_-]+/?")


class _ATSIdentity(Protocol):
    @staticmethod
    def company_slug(url: str) -> str | None: ...

    @staticmethod
    def external_id(url: str) -> str | None: ...


_EMPLOYER_ADAPTERS: dict[str, type[_ATSIdentity]] = {
    "boards.greenhouse.io": GreenhouseAdapter,
    "job-boards.greenhouse.io": GreenhouseAdapter,
    "jobs.lever.co": LeverAdapter,
    "jobs.eu.lever.co": LeverAdapter,
    "jobs.ashbyhq.com": AshbyAdapter,
    "apply.workable.com": WorkableAdapter,
}


def employer_job_key(url: str) -> str | None:
    try:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or parts.netloc.lower() != parts.hostname:
            return None
    except ValueError:
        return None

    adapter = _EMPLOYER_ADAPTERS.get(parts.netloc.lower())
    if adapter is None:
        return None
    canonical = urlunsplit(("https", parts.netloc.lower(), parts.path, parts.query, ""))
    company = adapter.company_slug(canonical)
    external_id = adapter.external_id(canonical)
    if not company or not external_id:
        return None
    base = f"/{company}/"
    if adapter is GreenhouseAdapter:
        valid_paths = {f"{base}jobs/{external_id}"}
    elif adapter is WorkableAdapter:
        valid_paths = {f"{base}j/{external_id}", f"{base}j/{external_id}/apply"}
    elif adapter is AshbyAdapter:
        valid_paths = {f"{base}{external_id}", f"{base}{external_id}/application"}
    else:
        valid_paths = {f"{base}{external_id}", f"{base}{external_id}/apply"}
    if parts.path.rstrip("/") not in valid_paths:
        return None
    return submission_key_v1(canonical)


def dice_detail_key(url: str) -> str | None:
    try:
        parts = urlsplit(url)
        if (
            parts.scheme not in {"http", "https"}
            or parts.hostname not in _DICE_HOSTS
            or parts.username is not None
            or parts.port not in (None, 80 if parts.scheme == "http" else 443)
            or not _DICE_DETAIL.fullmatch(parts.path)
        ):
            return None
    except ValueError:
        return None
    return submission_key_v1(urlunsplit(("https", "www.dice.com", parts.path, parts.query, "")))


def is_dice_url(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").rstrip(".")
        return host == "dice.com" or host.endswith(".dice.com")
    except ValueError:
        return False


def link_key(url: str) -> str:
    """One key for a link and the same link with other tracking tags.

    `submission_key_v1`, except that it drops everything after the hash, and
    on some boards that is where the job is named (`#/job/123`, `#job-123`).
    """
    key = submission_key_v1(url)
    route = urlsplit(url).fragment.rstrip("/")
    names_a_job = route.startswith(("/", "!")) or any(char.isdigit() for char in route)
    if not names_a_job:
        return key
    return hashlib.sha256(f"{key}#{route}".encode()).hexdigest()


async def hand_added_by_link(session: AsyncSession, urls: dict[str, str]) -> dict[str, Posting]:
    """Listing id -> the hand-added posting, with no company yet, under the same link.

    A link that several of these listings share names none of them, so it is
    left out. One query, whatever the size of the batch.
    """
    keys = {listing: link_key(url) for listing, url in urls.items()}
    uses = Counter(keys.values())
    single = {key: listing for listing, key in keys.items() if uses[key] == 1}
    if not single:
        return {}
    rows = await session.execute(
        select(PostingSourceRef.external_id, Posting)
        .join(Posting, Posting.id == PostingSourceRef.posting_id)
        .where(
            PostingSourceRef.source == MANUAL_SOURCE,
            # One array: a big board's links pass asyncpg's 32,767 values.
            PostingSourceRef.external_id == any_(literal(list(single), ARRAY(String))),
            Posting.ats_type == MANUAL_SOURCE,
            Posting.company_id.is_(None),
        )
        .execution_options(populate_existing=True)
    )
    return {single[key]: posting for key, posting in rows}


async def lock_posting_identities(session: AsyncSession) -> None:
    # Both batch writers acquire this before looking up identities or writing
    # postings. A single transaction lock avoids lock inversions for overlapping
    # batches, including crawls that persist several pages in one transaction.
    await session.execute(select(func.pg_advisory_xact_lock(_IDENTITY_LOCK)))


async def postings_by_employer_key(session: AsyncSession, keys: set[str]) -> dict[str, Posting]:
    if not keys:
        return {}
    rows = await session.scalars(
        select(Posting)
        .where(
            or_(
                Posting.employer_job_key.in_(keys),
                Posting.employer_job_collision_key.in_(keys),
            )
        )
        .order_by(Posting.id)
    )
    matches: dict[str, Posting] = {}
    for posting in rows:
        key = posting.employer_job_key or posting.employer_job_collision_key
        assert key is not None
        matches.setdefault(key, posting)
    return matches


async def postings_by_dice_detail_key(session: AsyncSession, keys: set[str]) -> dict[str, Posting]:
    if not keys:
        return {}
    refs = await session.execute(
        select(PostingSourceRef.detail_key, Posting)
        .join(Posting, Posting.id == PostingSourceRef.posting_id)
        .where(PostingSourceRef.source == DICE_SOURCE, PostingSourceRef.detail_key.in_(keys))
        .order_by(Posting.id)
    )
    matches: dict[str, Posting] = {}
    for key, posting in refs:
        matches.setdefault(key, posting)
    if keys - matches.keys():
        # A locally stored legacy posting may already have the detail URL
        # without a source reference.
        old = await session.scalars(
            select(Posting)
            .where(Posting.url.ilike("http%://%dice.com/job-detail/%"))
            .order_by(Posting.id)
        )
        for posting in old:
            key = dice_detail_key(posting.url)
            if key is not None and key in keys:
                matches.setdefault(key, posting)
    return matches
