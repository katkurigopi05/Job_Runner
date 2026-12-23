"""Verify an owner-supplied lead without changing the board while probing."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from html import unescape

import httpx
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from apps.worker.apply_job import TaskPayloadError
from apps.worker.discover_company_job import verify_board
from packages.core.careers import VerifyCareersCorrectionTask
from packages.core.enums import ErrorCode
from packages.core.models import Company, CompanyCareersCorrection, company_board_identity
from packages.core.queue import ClaimedTask
from packages.crawler.board_directory import Candidate, confirms, normalize_name, registrable_domain
from packages.crawler.defer import defer_if_host_busy, defer_if_zone_full
from packages.crawler.extract import extractor_for
from packages.crawler.fetch import TRANSIENT_FETCH_ERRORS, Blocked, FetchResult, build_fetcher
from packages.crawler.find_boards import Resolved, _probe, board_root, from_url
from packages.crawler.paylocity import PaylocityBoardError, page_data
from packages.crawler.public_transport import PublicTransport
from packages.crawler.rippling import RipplingBoardError, _job_posts, _next_data
from packages.crawler.runs import ensure_state


class CareersThrottled(Exception):
    def __init__(self, delay: float) -> None:
        self.delay = delay
        super().__init__("Careers verification was throttled.")


class CareersTemporarilyUnavailable(Exception):
    message = "Careers verification was temporarily unavailable. Try submitting the link again."

    def __init__(self) -> None:
        super().__init__(self.message)


def _matches(
    correction: CompanyCareersCorrection | None, task: VerifyCareersCorrectionTask
) -> bool:
    return (
        correction is not None
        and correction.status == "pending"
        and correction.id == task.attempt_id
    )


def _fail(correction: CompanyCareersCorrection, code: ErrorCode, message: str) -> None:
    correction.status = "failed"
    correction.error_code = code.value
    correction.error_message = message
    correction.updated_at = datetime.now(UTC)


async def fail_careers_task(
    session: AsyncSession,
    task: VerifyCareersCorrectionTask,
    *,
    throttled: bool,
    temporary: bool,
) -> None:
    await session.get(Company, task.company_id, with_for_update=True)
    correction = await session.get(
        CompanyCareersCorrection, task.company_id, populate_existing=True
    )
    if correction is not None and _matches(correction, task):
        if throttled:
            _fail(
                correction,
                ErrorCode.RATE_LIMITED,
                "The site kept rate limiting verification. Try again later.",
            )
        elif temporary:
            _fail(correction, ErrorCode.INTERNAL_ERROR, CareersTemporarilyUnavailable.message)
        else:
            _fail(
                correction,
                ErrorCode.INTERNAL_ERROR,
                "Verification could not finish. Try submitting the link again.",
            )


def _board_json(vendor: str, response: FetchResult) -> object:
    if not response.ok or (response.final_url or response.url) != response.url:
        # A redirect to an unrelated page cannot establish this ATS board.
        return None
    if vendor == "phenom":
        # The search page's own results, on the employer's own host.
        from packages.crawler.phenom import page_results

        return page_results(response.text, response.url)
    try:
        if vendor == "rippling":
            # Rippling embeds its listing in the board's HTML page.
            return _job_posts(_next_data(response.text))
        if vendor == "paylocity":
            # So does Paylocity, as `window.pageData`.
            return page_data(response.text)
        return json.loads(response.text)
    except (ValueError, RipplingBoardError, PaylocityBoardError):
        return None


def _credible_phenom(payload: dict[str, object]) -> bool:
    data = payload.get("data")
    jobs = data.get("jobs") if isinstance(data, dict) else None
    return (
        payload.get("status") == 200
        and isinstance(jobs, list)
        and _is_total(payload.get("totalHits"), jobs)
        and all(
            isinstance(job, dict) and isinstance(job.get("jobId"), str | int) and job["jobId"]
            for job in jobs
        )
    )


def _is_total(value: object, jobs: list[object]) -> bool:
    """An empty listing counts only when the vendor also reports no jobs."""
    return type(value) is int and value >= 0 and (bool(jobs) or value == 0)


def _all_have_id(jobs: list[object], key: str) -> bool:
    return all(isinstance(job, dict) and isinstance(job.get(key), str) and job[key] for job in jobs)


def _credible_icims(payload: dict[str, object]) -> bool:
    jobs = payload.get("jobs")
    if not isinstance(jobs, list) or not _is_total(payload.get("totalCount"), jobs):
        return False
    return _all_have_id(
        [job.get("data") if isinstance(job, dict) else None for job in jobs], "req_id"
    )


def _credible_oracle(payload: dict[str, object]) -> bool:
    envelopes = payload.get("items")
    if not isinstance(envelopes, list) or len(envelopes) != 1:
        return False
    envelope = envelopes[0]
    if not isinstance(envelope, dict):
        return False
    jobs = envelope.get("requisitionList")
    return (
        isinstance(jobs, list)
        and _is_total(envelope.get("TotalJobsCount"), jobs)
        and _all_have_id(jobs, "Id")
    )


def _credible_rippling(payload: dict[str, object]) -> bool:
    jobs = payload.get("items")
    return (
        isinstance(jobs, list)
        and _is_total(payload.get("totalItems"), jobs)
        and _all_have_id(jobs, "id")
    )


def _credible_paylocity(payload: dict[str, object]) -> bool:
    jobs = payload.get("Jobs")
    return isinstance(jobs, list) and all(
        isinstance(job, dict) and type(job.get("JobId")) is int and job["JobId"] > 0 for job in jobs
    )


def _credible_listing(vendor: str, payload: object) -> bool:
    # Several extractors intentionally return [] for bad payloads. That
    # behavior is useful during polling but cannot prove an empty board.
    if vendor == "lever":
        return isinstance(payload, list) and all(
            isinstance(job, dict) and isinstance(job.get("id"), str) for job in payload
        )
    if vendor == "breezy":
        return isinstance(payload, list) and _all_have_id(payload, "id")
    if not isinstance(payload, dict):
        return False
    if vendor == "icims":
        return _credible_icims(payload)
    if vendor == "phenom":
        return _credible_phenom(payload)
    if vendor == "oracle":
        return _credible_oracle(payload)
    if vendor == "rippling":
        return _credible_rippling(payload)
    if vendor == "paylocity":
        return _credible_paylocity(payload)
    field = {
        "greenhouse": "jobs",
        "ashby": "jobs",
        "workday": "jobPostings",
        "workable": "jobs",
    }.get(vendor)
    jobs = payload.get(field) if field else None
    return isinstance(jobs, list) and all(isinstance(job, dict) for job in jobs)


def _board_names_company(response: FetchResult | None, company_name: str) -> bool:
    if response is None:
        return False
    # A vendor-hosted page titled for the company supplies independent
    # identity evidence when a vendor returns an empty listing.
    title = re.search(r"<title[^>]*>([^<]+)</title\s*>", response.text, re.IGNORECASE)
    if title is None:
        return False
    name = normalize_name(company_name)
    page_name = normalize_name(unescape(title[1]))
    return bool(name) and page_name in {
        name,
        f"{name}careers",
        f"{name}jobs",
        f"jobsat{name}",
        f"careersat{name}",
        f"jobopeningsat{name}",
        f"jobboardat{name}",
        f"jobboardfor{name}",
    }


async def _resolve(
    session: AsyncSession, claimed: ClaimedTask, name: str, domain: str | None, lead: str
) -> tuple[Resolved | None, str]:
    transport = PublicTransport()
    page_responses: dict[str, FetchResult] = {}
    listing_responses: dict[str, FetchResult] = {}
    responses = page_responses

    def remember(response: FetchResult) -> None:
        responses[response.url] = response

    async with (
        transport,
        build_fetcher(
            shared=True, transport=transport, check_redirect_paths=True, response_hook=remember
        ) as fetcher,
    ):
        try:
            await transport.addresses(httpx.URL(lead))
            await defer_if_host_busy(session, claimed, fetcher, lead)
            reading = await from_url(lead, fetcher, follow_guessed_paths=False)
            submitted = None
            if reading.board and not reading.read:
                # URL shape identifies what to probe. The actual submitted path
                # still needs a public, robots-permitted, successful response.
                submitted = await fetcher.fetch(lead)
                if fetcher.throttle is not None:
                    raise CareersThrottled(fetcher.throttle[1])
                if not submitted.ok or (
                    submitted.final_url != lead
                    and board_root(submitted.final_url or "") != reading.board
                ):
                    return None, "The submitted board URL did not return a matching page."
            if fetcher.throttle is not None:
                raise CareersThrottled(fetcher.throttle[1])
            if reading.blocked or transport.refused:
                return (
                    None,
                    "The submitted link or one of its destinations could not be read safely.",
                )
            if reading.board is None:
                if fetcher.transient_failure:
                    raise CareersTemporarilyUnavailable()
                return None, "Enter a supported job board or a careers page that links to one."

            vendor, slug = reading.board
            extractor = extractor_for(vendor)
            if extractor is None:
                return None, "The careers link uses an unsupported job board."
            board = extractor.board_url(slug)
            await defer_if_zone_full(session, claimed, board, ats_type=vendor)
            # Keep listing responses apart from the submitted page, even at the same URL.
            responses = listing_responses
            count, canonical, blocked = await _probe(fetcher, vendor, slug)
            if fetcher.throttle is not None:
                raise CareersThrottled(fetcher.throttle[1])
            if count is None and fetcher.transient_failure:
                raise CareersTemporarilyUnavailable()
            if transport.refused or blocked or count is None:
                return None, "The proposed job board could not be verified."

            response = (
                listing_responses.get(canonical)
                or listing_responses.get(board)
                or page_responses.get(canonical)
                or page_responses.get(board)
            )
            payload = _board_json(vendor, response) if response is not None else None
            trusted_domain = registrable_domain(domain)
            # A link observed on the company's own site establishes identity,
            # provided every HTML source was on that site or the same board.
            sources = [
                item
                for url, item in (page_responses | listing_responses).items()
                if url not in (board, canonical)
            ]
            linked = (
                bool(trusted_domain and reading.read and sources)
                and all(
                    registrable_domain(item.final_url or item.url) == trusted_domain
                    or board_root(item.final_url or item.url) == reading.board
                    for item in sources
                )
                and registrable_domain(lead) == trusted_domain
            )

            credible = _credible_listing(vendor, payload)
            if not credible and (count == 0 or (response and response.final_url != response.url)):
                return None, "The job board did not return a verified listing."
            why = "linked from the company website" if linked else None
            if not why and trusted_domain:
                postings = extractor.parse(response.text, slug) if response and credible else []
                witness = (
                    "slug matches website"
                    if _board_names_company(submitted, name)
                    else "submitted board"
                )
                candidate = Candidate(vendor, slug, witness, name)
                why = confirms(candidate, trusted_domain, postings) if credible else None
            if why is None:
                return (
                    None,
                    "The board did not identify this company. Try its official careers page.",
                )

            return Resolved(name, vendor, slug, canonical, count, source_url=lead), why
        except TRANSIENT_FETCH_ERRORS:
            if fetcher.throttle is not None:
                raise CareersThrottled(fetcher.throttle[1]) from None
            raise CareersTemporarilyUnavailable() from None
        except Blocked:
            if fetcher.throttle is not None:
                raise CareersThrottled(fetcher.throttle[1]) from None
            return None, "The submitted link or one of its destinations could not be read safely."


async def handle_verify_careers_correction(session: AsyncSession, claimed: ClaimedTask) -> None:
    try:
        task = VerifyCareersCorrectionTask.model_validate(claimed.task.payload_json)
    except ValidationError as exc:
        raise TaskPayloadError("Invalid careers correction task") from exc

    company = await session.get(Company, task.company_id)
    correction = await session.get(CompanyCareersCorrection, task.company_id)
    if company is None or correction is None or not _matches(correction, task):
        return

    lead = correction.candidate_url
    outcome, reason = await _resolve(session, claimed, company.name, company.domain, lead)

    # Take locks only for the write, after all remote work. Refresh both rows
    # because the identity map still holds what we read before verification.
    company = await session.get(
        Company, task.company_id, with_for_update=True, populate_existing=True
    )
    correction = await session.get(
        CompanyCareersCorrection, task.company_id, populate_existing=True
    )
    if company is None or correction is None or not _matches(correction, task):
        return
    if (
        company_board_identity(company) != correction.active_board
        or company.source_verified_at != correction.active_verified_at
    ):
        _fail(
            correction,
            ErrorCode.INVALID_STATE,
            "The active board changed. Review it and submit again.",
        )
        return
    if outcome is None:
        _fail(correction, ErrorCode.INVALID_STATE, reason)
        return

    now = datetime.now(UTC)
    evidence = {
        "method": "careers_correction",
        "lead": lead,
        "ats": outcome.ats,
        "slug": outcome.slug,
        "board_url": outcome.board_url,
        "open_jobs": outcome.open_jobs,
        "confirmed_by": reason,
        "at": now.isoformat(),
    }
    async with session.begin_nested() as promotion:
        state = await ensure_state(session, company.id)
        verified = await verify_board(
            session,
            company,
            state,
            outcome,
            evidence=evidence,
            via="url",
            now=now,
            by="owner",
            preserve_on_conflict=True,
        )
        if not verified:
            await promotion.rollback()
    if not verified:
        _fail(correction, ErrorCode.INVALID_STATE, "Another company already uses this job board.")
        return
    correction.status = "verified"
    correction.updated_at = now
