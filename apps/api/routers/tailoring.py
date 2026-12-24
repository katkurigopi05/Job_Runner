"""The fabrication guard's switch (CLAUDE.md §2.1), for the dashboard."""

from __future__ import annotations

import structlog
from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, StrictBool

from apps.api.errors import ApiError
from packages.core.enums import ErrorCode
from packages.tailor import guard_switch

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
