"""The fabrication guard's switch (CLAUDE.md §2.1), the PDF style, and a résumé for one job."""

from __future__ import annotations

import uuid

import structlog
from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, StrictBool

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from packages.core.enums import ErrorCode, PdfStyle
from packages.core.models import Posting, Profile
from packages.llm import router as llm_router
from packages.llm.provider import LLMError
from packages.tailor import guard_switch, pdf_style
from packages.tailor.for_posting import CannotMake, MadeResume, make_for_posting
from packages.tailor.latex_build import find_engine

log = structlog.get_logger(__name__)
router = APIRouter(prefix="/tailoring", tags=["tailoring"])


class GuardOut(BaseModel):
    on: bool
    #: The API was started with the setting, so the switch cannot change it.
    fixed: bool


class GuardIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    on: StrictBool


@router.get("/guard", response_model=GuardOut)
async def read_guard() -> GuardOut:
    return GuardOut(on=guard_switch.is_on(), fixed=guard_switch.is_fixed())


@router.put("/guard", response_model=GuardOut)
async def switch_guard(body: GuardIn) -> GuardOut:
    """Takes effect with the next tailoring, in the API and in every worker."""
    if guard_switch.is_fixed():
        raise ApiError(
            ErrorCode.INVALID_STATE,
            f"The API was started with {guard_switch.SETTING} set, so it cannot be switched here.",
        )
    guard_switch.save(body.on)
    log.info("fabrication_guard_switched", on=body.on)
    return await read_guard()


class PdfStyleOut(BaseModel):
    style: PdfStyle
    #: The API was started with the setting, so the page cannot change it.
    fixed: bool
    #: Whether LaTeX is here to make anything but the standard style.
    latex_ready: bool


class PdfStyleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    style: PdfStyle


@router.get("/pdf-style", response_model=PdfStyleOut)
async def read_pdf_style() -> PdfStyleOut:
    return PdfStyleOut(
        style=pdf_style.chosen(),
        fixed=pdf_style.is_fixed(),
        latex_ready=find_engine() is not None,
    )


@router.put("/pdf-style", response_model=PdfStyleOut)
async def pick_pdf_style(body: PdfStyleIn) -> PdfStyleOut:
    """Takes effect with the next résumé or letter made. Nothing stored is made again."""
    if pdf_style.is_fixed():
        raise ApiError(
            ErrorCode.INVALID_STATE,
            f"The API was started with {pdf_style.SETTING} set, so it cannot be changed here.",
        )
    if body.style.look is not None and find_engine() is None:
        raise ApiError(
            ErrorCode.INVALID_STATE, "LaTeX is not installed here. Run `make latex` first."
        )
    pdf_style.save(body.style)
    log.info("pdf_style_picked", style=str(body.style))
    return await read_pdf_style()


@router.post("/postings/{posting_id}/resume", response_model=MadeResume)
async def resume_for_posting(
    posting_id: uuid.UUID, profile_id: uuid.UUID, session: SessionDep
) -> MadeResume:
    """The résumé an application to this job would send, made without applying.

    It goes to the provider set for tailoring, which the audit trail records
    (§2.8). Asked again for the same job, the stored one is returned.
    """
    posting = await session.get(Posting, posting_id)
    if posting is None:
        raise ApiError(ErrorCode.NOT_FOUND, "posting not found")
    profile = await session.get(Profile, profile_id)
    if profile is None:
        raise ApiError(ErrorCode.NOT_FOUND, "profile not found")
    try:
        return await make_for_posting(session, profile, posting, llm_router.tailor_resume)
    except (CannotMake, LLMError) as exc:
        await session.rollback()
        raise ApiError(ErrorCode.INVALID_STATE, str(exc)) from exc
