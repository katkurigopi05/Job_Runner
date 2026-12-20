"""Persist validated Dice selections and their scoring tasks in one transaction."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, time

import structlog
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Posting, PostingSourceRef
from packages.core.posting_identity import (
    DICE_SOURCE,
    dice_detail_key,
    employer_job_key,
    is_dice_url,
    lock_posting_identities,
    postings_by_dice_detail_key,
    postings_by_employer_key,
)
from packages.core.queue import enqueue
from packages.core.schemas_search import EmploymentType, WorkArrangement
from packages.crawler.extract import ExtractedPosting, posting_hash
from packages.matching.dice import DiceImportedJob, DiceImportResult, DiceJob, Disposition

RESCORE_KIND = "rescore"
MANUAL_APPLICATION_MESSAGE = "Open the posting and complete this Dice application manually."
_WORK_ARRANGEMENTS: dict[str, WorkArrangement] = {
    "Remote": "remote",
    "Hybrid": "hybrid",
    "On-Site": "onsite",
}
_EMPLOYMENT_TYPES: dict[str, EmploymentType] = {
    "FULLTIME": "full_time",
    "PARTTIME": "part_time",
    "CONTRACTS": "contract",
}
log = structlog.get_logger(__name__)


def _posting(job: DiceJob, key: str | None) -> Posting:
    work = _WORK_ARRANGEMENTS.get(job.workplace_types[0]) if len(job.workplace_types) == 1 else None
    employment = _EMPLOYMENT_TYPES.get(job.employment or "")
    posted = datetime.combine(job.posted_date, time.min, tzinfo=UTC) if job.posted_date else None
    item = ExtractedPosting(
        external_id=job.id,
        url=job.apply_url or job.posting_url,
        title=job.title,
        location=job.location,
        description_raw=job.description,
        published_at=posted,
        work_arrangement=work,
        employment_type=employment,
    )
    return Posting(
        ats_type=DICE_SOURCE,
        external_id=job.id,
        url=item.url,
        employer_job_key=key,
        title=job.title,
        location=job.location,
        description_raw=job.description,
        work_arrangement=work,
        is_remote=None if work is None else work == "remote",
        employment_type=employment,
        willing_to_sponsor=job.willing_to_sponsor,
        published_at=posted,
        last_seen_at=datetime.now(UTC),
        content_hash=posting_hash(item),
    )


async def persist_dice_jobs(session: AsyncSession, jobs: list[DiceJob]) -> DiceImportResult:
    prepared = [
        (job, dice_detail_key(job.posting_url), employer_job_key(job.apply_url or ""))
        for job in jobs
    ]
    if any(detail is None for _, detail, _ in prepared):
        raise ValueError("A Dice result is missing a valid detail URL")

    outcomes: list[DiceImportedJob] = []
    counts: dict[Disposition, int] = {"created": 0, "already_imported": 0, "matched_existing": 0}
    if prepared:
        await lock_posting_identities(session)
    employers = await postings_by_employer_key(session, {key for _, _, key in prepared if key})

    detail_postings = await postings_by_dice_detail_key(
        session, {detail for _, detail, _ in prepared if detail}
    )
    details = {key: posting.id for key, posting in detail_postings.items()}

    for job, detail, key in prepared:
        assert detail is not None
        ref = await session.get(PostingSourceRef, (DICE_SOURCE, job.id))
        disposition: Disposition
        posting_id: uuid.UUID | None
        if ref is not None:
            posting_id = ref.posting_id
            disposition = "already_imported"
        else:
            employer = employers.get(key) if key else None
            posting_id = details.get(detail) or (employer.id if employer is not None else None)
            if posting_id is None:
                posting = _posting(job, key)
                session.add(posting)
                await session.flush()
                posting_id = posting.id
                if key:
                    employers[key] = posting
                await enqueue(session, RESCORE_KIND, {"dice_posting_id": str(posting_id)})
                disposition = "created"
            else:
                disposition = "matched_existing"

            session.add(
                PostingSourceRef(
                    source=DICE_SOURCE,
                    external_id=job.id,
                    posting_id=posting_id,
                    detail_url=job.posting_url,
                    detail_key=detail,
                    company_name=job.company,
                )
            )
            details[detail] = posting_id
        counts[disposition] += 1
        outcomes.append(
            DiceImportedJob(dice_id=job.id, posting_id=posting_id, disposition=disposition)
        )
    log.info("dice_import_processed", **counts)
    return DiceImportResult(jobs=outcomes, **counts)


async def requires_manual_application(
    session: AsyncSession, url: str, posting_id: uuid.UUID | None = None
) -> bool:
    if is_dice_url(url):
        return True
    key = employer_job_key(url)
    predicates = [Posting.url == url]
    if posting_id is not None:
        predicates.append(Posting.id == posting_id)
    if key is not None:
        predicates.extend(
            (Posting.employer_job_key == key, Posting.employer_job_collision_key == key)
        )
    return (
        await session.scalar(
            select(Posting.id).where(Posting.ats_type == DICE_SOURCE, or_(*predicates)).limit(1)
        )
        is not None
    )
