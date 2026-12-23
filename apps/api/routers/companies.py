"""Where the registry has got to — the screen the import path never had.

`/crawl/status` answers "is a crawl running". Nothing answered "did my 3,869
companies get anywhere", and an empty match feed has at least four quite
different causes: nothing imported, candidates still waiting on discovery,
boards waiting on a fetch, or postings fetched and scored under fallback
weighting because the corpus is small. Told apart here rather than guessed at.

Read-only. Starting discovery or a crawl stays a deliberate act at a terminal,
because both make real outbound requests to employers' sites.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Query, Response
from pydantic import HttpUrl, ValidationError
from sqlalchemy import ColumnElement, String, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from packages.core.careers import (
    VERIFY_CAREERS_CORRECTION_TASK_KIND,
    CareersCorrectionIn,
    CareersCorrectionOut,
    CompanyCareersOut,
    CompanyListOut,
    CompanyListQuery,
    CompanySummaryOut,
    VerifyCareersCorrectionTask,
)
from packages.core.enums import ErrorCode, QueueTaskStatus, SourceStatus
from packages.core.models import (
    Company,
    CompanyCareersCorrection,
    CompanyCrawlState,
    Match,
    Posting,
    QueueTask,
    company_board_identity,
)
from packages.core.queue import DEFAULT_MAX_ATTEMPTS, enqueue
from packages.core.schemas import DiscoveryStatusOut, ErrorDetail
from packages.crawler.dispatch import CRAWL_COMPANY_TASK_KIND, DISCOVER_COMPANY_TASK_KIND
from packages.matching.idf import MIN_DOCUMENTS, open_document_count

router = APIRouter(prefix="/companies", tags=["companies"])


async def _count(session: AsyncSession, *where: ColumnElement[bool]) -> int:
    return int(await session.scalar(select(func.count()).select_from(Company).where(*where)) or 0)


async def _queue_depth(session: AsyncSession, kind: str) -> int:
    return int(
        await session.scalar(
            select(func.count())
            .select_from(QueueTask)
            .where(
                QueueTask.kind == kind,
                QueueTask.status.in_(
                    (QueueTaskStatus.PENDING.value, QueueTaskStatus.RUNNING.value)
                ),
            )
        )
        or 0
    )


@router.get("/status", response_model=DiscoveryStatusOut)
async def discovery_status(session: SessionDep) -> DiscoveryStatusOut:
    """Counts by source status, the two queue depths, and matching readiness."""
    documents = await open_document_count(session)
    weighted = documents >= MIN_DOCUMENTS

    next_retry = await session.scalar(
        select(func.min(CompanyCrawlState.discovery_next_at))
        .select_from(CompanyCrawlState)
        .join(Company, Company.id == CompanyCrawlState.company_id)
        .where(Company.source_status == SourceStatus.FAILED.value)
    )

    return DiscoveryStatusOut(
        companies_total=await _count(session),
        pending=await _count(session, Company.source_status == SourceStatus.HINT.value),
        unverified=await _count(session, Company.source_status == SourceStatus.UNVERIFIED.value),
        verified=await _count(session, Company.source_status == SourceStatus.VERIFIED.value),
        retrying=await _count(session, Company.source_status == SourceStatus.FAILED.value),
        retrying_next_at=next_retry,
        needs_review=await _count(session, Company.source_status == SourceStatus.NO_WEBSITE.value),
        discovery_queue=await _queue_depth(session, DISCOVER_COMPANY_TASK_KIND),
        fetch_queue=await _queue_depth(session, CRAWL_COMPANY_TASK_KIND),
        postings_total=int(await session.scalar(select(func.count()).select_from(Posting)) or 0),
        postings_open=int(
            await session.scalar(
                select(func.count()).select_from(Posting).where(Posting.closed_at.is_(None))
            )
            or 0
        ),
        postings_unembedded=int(
            await session.scalar(
                select(func.count())
                .select_from(Posting)
                .where(
                    Posting.closed_at.is_(None),
                    Posting.description_embedding.is_(None),
                )
            )
            or 0
        ),
        matches_total=int(await session.scalar(select(func.count()).select_from(Match)) or 0),
        corpus_documents=documents,
        corpus_min_documents=MIN_DOCUMENTS,
        weighting="idf" if weighted else "unweighted",
        # Spelled out rather than left to be inferred from two numbers. A small
        # corpus does not stop a posting being scored; it makes the weights a
        # weaker description of the domain, and the owner reading a feed should
        # know which of those they are looking at.
        weighting_reason=(
            f"corpus has {documents} documents; IDF weighting active"
            if weighted
            else (
                f"corpus has {documents} of {MIN_DOCUMENTS} documents — scoring runs with the "
                "unweighted embedder, which describes the domain less well. Not a block: "
                "postings are still embedded, scored and listed."
            )
        ),
    )


@router.get("", response_model=CompanyListOut)
async def list_companies(
    query: Annotated[CompanyListQuery, Query()], session: SessionDep
) -> CompanyListOut:
    statement = select(Company)
    if query.q and (name := query.q.strip()):
        statement = statement.where(Company.name.icontains(name, autoescape=True))
    companies = (
        await session.scalars(
            statement.order_by(Company.name, Company.id).offset(query.offset).limit(query.limit + 1)
        )
    ).all()
    return CompanyListOut(
        items=[CompanySummaryOut.model_validate(row) for row in companies[: query.limit]],
        next_offset=query.offset + query.limit if len(companies) > query.limit else None,
    )


_STALE_CORRECTION_MESSAGE = "Verification could not finish. Try submitting the link again."


def _live_verification(attempt_id: InstrumentedAttribute[uuid.UUID] | str) -> ColumnElement[bool]:
    return (
        select(QueueTask.id)
        .where(
            QueueTask.kind == VERIFY_CAREERS_CORRECTION_TASK_KIND,
            QueueTask.payload_json["attempt_id"].astext == cast(attempt_id, String),
            (
                (QueueTask.status == QueueTaskStatus.PENDING.value)
                & (QueueTask.attempts < DEFAULT_MAX_ATTEMPTS)
            )
            | (
                (QueueTask.status == QueueTaskStatus.RUNNING.value)
                & QueueTask.lease_expires_at.is_not(None)
                & (
                    (QueueTask.attempts < DEFAULT_MAX_ATTEMPTS)
                    | (QueueTask.lease_expires_at >= func.clock_timestamp())
                )
            ),
        )
        .exists()
    )


def _careers_out(
    company: Company, correction: CompanyCareersCorrection | None, *, live: bool = True
) -> CompanyCareersOut:
    correction_out = None
    if correction is not None:
        error = None
        status = correction.status
        if status == "pending" and not live:
            status = "failed"
            error = ErrorDetail(code=ErrorCode.INTERNAL_ERROR, message=_STALE_CORRECTION_MESSAGE)
        elif correction.error_code is not None and correction.error_message is not None:
            error = ErrorDetail(code=correction.error_code, message=correction.error_message)
        correction_out = CareersCorrectionOut.model_validate(
            {
                "id": correction.id,
                "candidate_url": correction.candidate_url,
                "status": status,
                "error": error,
            }
        )
    return CompanyCareersOut(
        id=company.id,
        name=company.name,
        domain=company.domain,
        careers_url=company.careers_url,
        correction=correction_out,
    )


@router.get("/{company_id}", response_model=CompanyCareersOut)
async def company_careers(company_id: uuid.UUID, session: SessionDep) -> CompanyCareersOut:
    row = (
        await session.execute(
            select(
                Company,
                CompanyCareersCorrection,
                _live_verification(CompanyCareersCorrection.id),
            )
            .outerjoin(CompanyCareersCorrection, CompanyCareersCorrection.company_id == Company.id)
            .where(Company.id == company_id)
        )
    ).one_or_none()
    if row is None:
        raise ApiError(ErrorCode.NOT_FOUND, "Company not found.")
    company, correction, live = row
    return _careers_out(company, correction, live=live)


@router.patch("/{company_id}/careers-url", response_model=CompanyCareersOut, status_code=202)
async def submit_careers_url(
    company_id: uuid.UUID, body: CareersCorrectionIn, response: Response, session: SessionDep
) -> CompanyCareersOut:
    # The company is the serialization point even when no correction exists yet.
    company = await session.get(Company, company_id, with_for_update=True)
    if company is None:
        raise ApiError(ErrorCode.NOT_FOUND, "Company not found.")
    correction = await session.get(CompanyCareersCorrection, company_id)
    candidate = str(body.careers_url)
    if correction is not None and correction.status == "pending":
        if await session.scalar(select(_live_verification(str(correction.id)))):
            if correction.candidate_url != candidate:
                raise ApiError(
                    ErrorCode.INVALID_STATE, "Wait for the pending careers link to finish."
                )
            return _careers_out(company, correction)
        correction.status = "failed"
        correction.error_code = ErrorCode.INTERNAL_ERROR.value
        correction.error_message = _STALE_CORRECTION_MESSAGE
        correction.updated_at = datetime.now(UTC)

    if company.careers_url:
        try:
            active = str(HttpUrl(company.careers_url))
        except ValidationError:
            active = company.careers_url
        if active == candidate:
            response.status_code = 200
            result = _careers_out(company, correction)
            await session.commit()
            return result

    if correction is None:
        correction = CompanyCareersCorrection(company_id=company_id)
        session.add(correction)
    now = datetime.now(UTC)
    correction.id = uuid.uuid4()
    correction.candidate_url = candidate
    correction.status = "pending"
    correction.error_code = None
    correction.error_message = None
    correction.active_board = company_board_identity(company)
    correction.active_verified_at = company.source_verified_at
    correction.created_at = correction.updated_at = now
    payload = VerifyCareersCorrectionTask(company_id=company_id, attempt_id=correction.id)
    await enqueue(session, VERIFY_CAREERS_CORRECTION_TASK_KIND, payload.model_dump(mode="json"))
    result = _careers_out(company, correction)
    await session.commit()
    return result
