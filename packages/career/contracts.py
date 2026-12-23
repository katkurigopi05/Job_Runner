"""Shared models for Wave 5: career analytics, follow-ups, offers, calendar.

Lead-owned (docs/implementation/WAVE5_CONTRACT.md). Builders import from here
and do not redefine these shapes.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StrictInt

# Owner, 2026-12-21: the calendar is in Pacific Time. Stored as UTC, shown in PT.
CALENDAR_TZ = "America/Los_Angeles"
CALENDAR_WINDOW_DAYS = 60
CALENDAR_MIN_REFRESH_S = 30 * 60
MAX_ICS_BYTES = 2 * 1024 * 1024

SMALL_SAMPLE = 5  # below this a group shows counts, never a percentage
MIN_TREND_POINTS = 3
ANALYTICS_CACHE_S = 5 * 60

MAX_NOTES_CHARS = 4_000
MAX_DRAFT_CHARS = 4_000

GroupBy = Literal["source", "company", "resume", "role"]
WorkArrangement = Literal["onsite", "hybrid", "remote"]
DraftProvider = Literal["local", "kaggle"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- A. Career analytics -------------------------------------------------


class ConversionRow(_Model):
    key: str
    submitted: int
    replied: int
    interviewing: int
    offered: int
    rejected: int
    median_days_to_reply: float | None
    small_sample: bool  # submitted < SMALL_SAMPLE: show counts only


class ConversionOut(_Model):
    by: GroupBy
    rows: list[ConversionRow]


class SalaryPoint(_Model):
    role_family: str
    month: str  # YYYY-MM
    postings: int
    median_min_yearly: float | None
    median_max_yearly: float | None


class SkillPoint(_Model):
    skill: str
    week: str  # ISO week start, YYYY-MM-DD
    postings: int
    backed_by_base_resume: bool


# ---- B. Recruiter threads and follow-up drafts ----------------------------


class ThreadMessage(_Model):
    received_at: datetime
    from_addr: str
    subject: str | None
    classification: str | None


class ThreadOut(_Model):
    application_id: UUID
    messages: list[ThreadMessage]
    days_since_last_contact: int | None


class FollowupRequest(_Model):
    provider: DraftProvider = "local"
    share_mail: bool = Field(
        default=False, strict=True
    )  # only meaningful with provider="kaggle" (§14)


class FollowupOut(_Model):
    id: UUID
    application_id: UUID
    text: str = Field(max_length=MAX_DRAFT_CHARS)
    provider: DraftProvider
    created_at: datetime


# ---- C. Offers (owner-entered; never sent to a model, MCP or chat) --------


class OfferIn(_Model):
    company: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=1, max_length=200)
    application_id: UUID | None = None
    base: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    bonus_target_pct: Decimal = Field(default=Decimal(0), ge=0, le=200, decimal_places=2)
    equity_per_year: Decimal = Field(default=Decimal(0), ge=0, max_digits=12, decimal_places=2)
    sign_on: Decimal = Field(default=Decimal(0), ge=0, max_digits=12, decimal_places=2)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    location: str | None = Field(default=None, max_length=200)
    work_arrangement: WorkArrangement | None = None
    pto_days: int | None = Field(default=None, ge=0, le=365)
    start_date: date | None = None
    deadline: date | None = None  # a date in Pacific Time
    notes: str = Field(default="", max_length=MAX_NOTES_CHARS)


class OfferOut(OfferIn):
    id: UUID
    first_year_total: Decimal
    steady_state_total: Decimal
    created_at: datetime
    updated_at: datetime


class Criterion(_Model):
    name: str = Field(min_length=1, max_length=60)
    weight: int = Field(ge=0, le=10)


class CriteriaIn(_Model):
    criteria: list[Criterion] = Field(max_length=12)


class OfferScoreIn(_Model):
    scores: dict[str, StrictInt]  # criterion name -> 1..5, checked in the router


class MatrixRow(_Model):
    offer_id: UUID
    weighted_total: float
    scores: dict[str, int]


# ---- D. Calendar, read-only (Pacific Time) --------------------------------


class CalendarSourceIn(_Model):
    """The private iCal address. A credential: vault only, never echoed."""

    url: HttpUrl


class CalendarSourceOut(_Model):
    configured: bool
    last_refreshed_at: datetime | None
    last_error: str | None


class CalendarEventOut(_Model):
    id: UUID
    uid: str
    summary: str
    location: str | None
    starts_at: datetime  # UTC from the API; the page shows it in CALENDAR_TZ
    ends_at: datetime | None
    all_day: bool
    all_day_date: date | None  # the PT date for an all-day event
    application_id: UUID | None  # set only after the owner confirms
    suggested_application_id: UUID | None


class ConfirmLinkIn(_Model):
    application_id: UUID | None  # None unlinks
