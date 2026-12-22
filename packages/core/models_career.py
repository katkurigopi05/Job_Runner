"""Storage for Wave 5: offers, criteria, calendar events, follow-up drafts."""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from packages.core.models import Base, _pk

_MONEY = Numeric(12, 2)


class Offer(Base):
    __tablename__ = "offers"
    __table_args__ = (
        CheckConstraint(
            "work_arrangement IS NULL OR work_arrangement IN ('onsite', 'hybrid', 'remote')",
            name="ck_offers_work_arrangement",
        ),
    )

    id: Mapped[UUID] = _pk()
    company: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    application_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("applications.id", ondelete="SET NULL")
    )
    base: Mapped[Decimal] = mapped_column(_MONEY)
    bonus_target_pct: Mapped[Decimal] = mapped_column(Numeric(5, 2), server_default="0")
    equity_per_year: Mapped[Decimal] = mapped_column(_MONEY, server_default="0")
    sign_on: Mapped[Decimal] = mapped_column(_MONEY, server_default="0")
    currency: Mapped[str] = mapped_column(Text, server_default="USD")
    location: Mapped[str | None] = mapped_column(Text)
    work_arrangement: Mapped[str | None] = mapped_column(Text)
    pto_days: Mapped[int | None] = mapped_column(Integer)
    start_date: Mapped[date | None] = mapped_column(Date)
    deadline: Mapped[date | None] = mapped_column(Date)
    deadline_reminded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str] = mapped_column(Text, server_default="")
    scores: Mapped[dict[str, int]] = mapped_column(JSONB, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class OfferCriterion(Base):
    __tablename__ = "offer_criteria"

    id: Mapped[UUID] = _pk()
    name: Mapped[str] = mapped_column(Text, unique=True)
    weight: Mapped[int] = mapped_column(Integer)
    position: Mapped[int] = mapped_column(Integer, server_default="0")


class CalendarEvent(Base):
    __tablename__ = "calendar_events"
    __table_args__ = (
        UniqueConstraint("uid", "starts_at", name="uq_calendar_events_occurrence"),
        CheckConstraint("source IN ('upload', 'ical_url')", name="ck_calendar_events_source"),
        Index("ix_calendar_events_starts_at", "starts_at"),
    )

    id: Mapped[UUID] = _pk()
    uid: Mapped[str] = mapped_column(Text)
    # One row per occurrence: a recurring event's instances share a uid.
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    all_day: Mapped[bool] = mapped_column(Boolean, server_default="false")
    all_day_date: Mapped[date | None] = mapped_column(Date)
    summary: Mapped[str] = mapped_column(Text)
    location: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text)  # "upload" or "ical_url"
    application_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("applications.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ApplicationFollowup(Base):
    __tablename__ = "application_followups"
    __table_args__ = (
        CheckConstraint(
            "provider IN ('local', 'kaggle')", name="ck_application_followups_provider"
        ),
        Index("ix_application_followups_application_id", "application_id"),
    )

    id: Mapped[UUID] = _pk()
    application_id: Mapped[UUID] = mapped_column(ForeignKey("applications.id", ondelete="CASCADE"))
    text: Mapped[str] = mapped_column(Text)
    provider: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
