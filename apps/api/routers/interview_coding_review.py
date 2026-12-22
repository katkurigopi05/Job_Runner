"""Opt-in AI review for the coding page and the whiteboard (WAVE4_CONTRACT D, E).

The page sends a request only after the owner turned the review on and saw
the disclosure, and says so with `acknowledged: true`; a request without it
is refused before anything is sent, and so, acknowledged or not, is one
whose free text (code, notes, board labels) touches §2.2. This router
builds what leaves from server-side data (`packages.interview.coding.review`),
never from anything the page claims a problem says. The provider is the
owner's choice for that request, with no fallback. Logs carry sizes and timings, never text.
"""

from __future__ import annotations

import json
import time
from typing import Any

import structlog
from fastapi import APIRouter
from pydantic import BaseModel

from apps.api.errors import ApiError
from packages.core.enums import ErrorCode
from packages.interview.coding import review
from packages.interview.coding.contracts import MAX_CODE_BYTES, MAX_SCENE_BYTES
from packages.interview.coding.design_prompts import load_design_prompts
from packages.interview.coding.problems import load_problems
from packages.interview.coding.review import (
    CodingFeedback,
    CodingReviewOut,
    CodingReviewRequest,
    DesignFeedback,
    DesignReviewOut,
    DesignReviewRequest,
    ReviewDisclosures,
    ReviewProviderName,
)
from packages.llm.audit import AuditUnavailable
from packages.llm.provider import LLMError
from packages.llm.quota import QuotaExceeded

router = APIRouter(prefix="/interview", tags=["interview-coding-review"])
log = structlog.get_logger(__name__)


@router.get("/coding/review/disclosure", response_model=ReviewDisclosures)
async def coding_disclosure() -> ReviewDisclosures:
    return review.CODING_DISCLOSURES


@router.get("/design/review/disclosure", response_model=ReviewDisclosures)
async def design_disclosure() -> ReviewDisclosures:
    return review.DESIGN_DISCLOSURES


async def _reviewed[T: BaseModel](
    kind: str, provider_name: ReviewProviderName, system: str, user: str, schema: type[T]
) -> T:
    """One call to the chosen provider, its failures as envelope errors."""
    started = time.monotonic()
    try:
        provider = review.review_provider(provider_name)
        feedback = await review.run_review(provider, system, user, schema)
    except QuotaExceeded as exc:
        raise ApiError(ErrorCode.RATE_LIMITED, str(exc)) from exc
    except (LLMError, AuditUnavailable) as exc:
        log.warning(
            "interview_review_failed", kind=kind, provider=provider_name, error=type(exc).__name__
        )
        raise ApiError(
            ErrorCode.INVALID_STATE, f"The {provider_name} model could not review this: {exc}"
        ) from exc
    log.info(
        "interview_review_done",
        kind=kind,
        provider=provider_name,
        prompt_chars=len(user),
        ms=round((time.monotonic() - started) * 1000),
    )
    return feedback


def _require_consent(body: CodingReviewRequest | DesignReviewRequest) -> None:
    """Every caller, not only the page, must confirm the provider's disclosure."""
    if body.acknowledged is not True:
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            f"Acknowledge what the {body.provider} review sends before asking for one.",
        )


def _refuse_protected(touches: bool) -> None:
    """§2.2 before anything is sent, whether or not the disclosure was acknowledged."""
    if touches:
        raise ApiError(ErrorCode.INVALID_REQUEST, review.PROTECTED_REFUSAL)


@router.post("/coding/review", response_model=CodingReviewOut)
async def review_code(body: CodingReviewRequest) -> CodingReviewOut:
    if len(body.code.encode("utf-8", "surrogatepass")) > MAX_CODE_BYTES:
        raise ApiError(ErrorCode.INVALID_REQUEST, "Code exceeds 64 KiB.")
    _refuse_protected(review.coding_touches_protected(body.code, body.language))
    _require_consent(body)
    problem = load_problems().get(body.problem_id)
    if problem is None:
        raise ApiError(ErrorCode.NOT_FOUND, "Coding problem not found.")
    user = review.coding_prompt(problem, body.language, body.code)
    feedback = await _reviewed("coding", body.provider, review.CODING_SYSTEM, user, CodingFeedback)
    return CodingReviewOut(provider=body.provider, feedback=feedback)


def _scene_size(scene: dict[str, Any]) -> int:
    try:
        encoded = json.dumps(scene, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, "Scene must be valid Excalidraw JSON.") from exc
    return len(encoded.encode("utf-8", "surrogatepass"))


@router.post("/design/review", response_model=DesignReviewOut)
async def review_design(body: DesignReviewRequest) -> DesignReviewOut:
    if _scene_size(body.scene) > MAX_SCENE_BYTES:
        raise ApiError(ErrorCode.INVALID_REQUEST, "Scene exceeds 2 MiB.")
    _refuse_protected(review.design_touches_protected(body.scene, body.notes))
    _require_consent(body)
    prompt = next((p for p in load_design_prompts() if p.id == body.prompt_id), None)
    if prompt is None:
        raise ApiError(ErrorCode.NOT_FOUND, "Design prompt not found.")
    user = review.design_prompt(prompt, body.scene, body.notes)
    feedback = await _reviewed("design", body.provider, review.DESIGN_SYSTEM, user, DesignFeedback)
    return DesignReviewOut(provider=body.provider, feedback=feedback)
