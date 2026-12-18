"""A hard monthly stop for the paid search providers' free tiers (CLAUDE.md §11).

The owner approved Brave Search and Tavily on 2026-12-15, inside their free
allowance only: 1,000 credits a month each. `reserve` runs before every call
and spends the call's credits in one statement that refuses to pass the
allowance, so concurrent searches cannot overshoot it, and a refused call
sends nothing. A call that then fails still counts, because the provider
usually bills it. Logs carry the provider, the month and the count only.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Final, Literal

import structlog
from pydantic import BaseModel
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core import db
from packages.core.config import get_settings
from packages.core.models_ops import SearchUsage

log = structlog.get_logger(__name__)

Provider = Literal["brave", "tavily"]
PROVIDERS: Final[tuple[Provider, ...]] = ("brave", "tavily")
NAMES: Final[dict[Provider, str]] = {"brave": "Brave", "tavily": "Tavily"}
#: Tavily bills a basic search 1 credit and an advanced one 2. Brave bills 1 a request.
TAVILY_CREDITS: Final[dict[str, int]] = {"basic": 1, "advanced": 2}

#: Spend `:credits` only while the month stays within `:allowance`; no row when refused.
_RESERVE = text(
    "INSERT INTO search_usage (provider, month, used) VALUES (:provider, :month, :credits) "
    "ON CONFLICT (provider, month) DO UPDATE SET used = search_usage.used + EXCLUDED.used "
    "WHERE search_usage.used + EXCLUDED.used <= :allowance "
    "RETURNING used"
)


class SearchRefused(Exception):
    """No request was sent. `message` is fixed text, safe to show the owner."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class AllowanceUsedUp(SearchRefused):
    def __init__(self, provider: Provider, allowance: int) -> None:
        super().__init__(
            f"{NAMES[provider]}'s free monthly allowance ({allowance:,}) is used up; "
            "it resets on the 1st."
        )
        self.provider = provider


class AllowanceUnchecked(SearchRefused):
    def __init__(self, provider: Provider) -> None:
        super().__init__(
            f"{NAMES[provider]}'s free monthly allowance could not be checked, so nothing was sent."
        )
        self.provider = provider


class Usage(BaseModel):
    provider: Provider
    month: str
    used: int
    allowance: int
    remaining: int


def month_of(now: datetime) -> str:
    """The UTC month, `YYYY-MM`: the allowance resets at 00:00 UTC on the 1st."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("month_of needs a timezone-aware datetime")
    return now.astimezone(UTC).strftime("%Y-%m")


def allowance(provider: Provider) -> int:
    settings = get_settings()
    return {
        "brave": settings.brave_monthly_allowance,
        "tavily": settings.tavily_monthly_allowance,
    }[provider]


def tavily_credits(depth: str) -> int:
    """What a Tavily search of this depth costs. An unknown depth is refused, not guessed."""
    if depth not in TAVILY_CREDITS:
        raise ValueError(f"Unknown Tavily search depth: {depth!r}")
    return TAVILY_CREDITS[depth]


async def reserve(provider: Provider, credits: int = 1, *, now: datetime | None = None) -> int:
    """Spend a call's credits before it is sent. Returns this month's count.

    Raises `AllowanceUsedUp` when the call would pass the allowance, and
    `AllowanceUnchecked` when the count cannot be read: either way, send nothing.
    The count is committed in its own transaction, apart from the caller's.
    """
    if credits < 1:
        raise ValueError("A search costs at least one credit.")
    limit = allowance(provider)
    month = month_of(now or datetime.now(UTC))
    if credits > limit:
        log.warning("search_allowance_used_up", provider=provider, month=month, allowance=limit)
        raise AllowanceUsedUp(provider, limit)
    try:
        async with db.get_sessionmaker()() as session:
            used = await session.scalar(
                _RESERVE,
                {"provider": provider, "month": month, "credits": credits, "allowance": limit},
            )
            await session.commit()
    except (SQLAlchemyError, OSError) as exc:
        log.error(
            "search_allowance_unchecked",
            provider=provider,
            month=month,
            error=type(exc).__name__,
        )
        raise AllowanceUnchecked(provider) from None
    if used is None:
        log.warning("search_allowance_used_up", provider=provider, month=month, allowance=limit)
        raise AllowanceUsedUp(provider, limit)
    log.info("search_allowance_spent", provider=provider, month=month, used=used)
    return int(used)


async def usage(session: AsyncSession, *, now: datetime | None = None) -> list[Usage]:
    """This month's credits used and remaining, per provider, zero when none were spent."""
    month = month_of(now or datetime.now(UTC))
    rows = await session.execute(
        select(SearchUsage.provider, SearchUsage.used).where(SearchUsage.month == month)
    )
    spent = {provider: used for provider, used in rows.all()}
    result = []
    for provider in PROVIDERS:
        limit = allowance(provider)
        used = int(spent.get(provider, 0))
        result.append(
            Usage(
                provider=provider,
                month=month,
                used=used,
                allowance=limit,
                remaining=max(0, limit - used),
            )
        )
    return result


__all__ = [
    "PROVIDERS",
    "TAVILY_CREDITS",
    "AllowanceUnchecked",
    "AllowanceUsedUp",
    "SearchRefused",
    "Usage",
    "allowance",
    "month_of",
    "reserve",
    "tavily_credits",
    "usage",
]
