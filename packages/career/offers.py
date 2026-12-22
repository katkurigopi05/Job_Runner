"""Offer arithmetic (contract §C). Plain Decimal sums, never a model.

first year   = base + base x bonus% + equity per year + sign-on
steady state = base + base x bonus% + equity per year

The decision matrix is the owner's criteria, their weights (0-10) and their
scores (1-5): weighted total = sum of weight x score over the known criteria.
A criterion the owner has not scored yet adds nothing.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import ROUND_HALF_UP, Decimal

from packages.career.contracts import Criterion

CENT = Decimal("0.01")
HUNDRED = Decimal(100)
MIN_SCORE = 1
MAX_SCORE = 5


def _cents(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def bonus_amount(base: Decimal, bonus_target_pct: Decimal) -> Decimal:
    return _cents(base * bonus_target_pct / HUNDRED)


def steady_state_total(
    base: Decimal, bonus_target_pct: Decimal, equity_per_year: Decimal
) -> Decimal:
    return _cents(base + bonus_amount(base, bonus_target_pct) + equity_per_year)


def first_year_total(
    base: Decimal, bonus_target_pct: Decimal, equity_per_year: Decimal, sign_on: Decimal
) -> Decimal:
    return _cents(steady_state_total(base, bonus_target_pct, equity_per_year) + sign_on)


def check_scores(scores: Mapping[str, int], criteria: Iterable[Criterion]) -> dict[str, int]:
    """The scores, if every name is a known criterion and every score is 1-5.

    Raises ValueError naming the first problem, so the router can say it.
    """
    known = {criterion.name for criterion in criteria}
    for name, score in scores.items():
        if name not in known:
            raise ValueError(f"Unknown criterion: {name}. Set it in the criteria first.")
        if isinstance(score, bool) or not MIN_SCORE <= score <= MAX_SCORE:
            raise ValueError(f"Score for {name} must be {MIN_SCORE}-{MAX_SCORE}.")
    return dict(scores)


def known_scores(scores: Mapping[str, int], criteria: Iterable[Criterion]) -> dict[str, int]:
    """Only the scores for criteria that still exist (a renamed one drops out)."""
    known = {criterion.name for criterion in criteria}
    return {name: score for name, score in scores.items() if name in known}


def weighted_total(scores: Mapping[str, int], criteria: Iterable[Criterion]) -> float:
    return float(sum(c.weight * scores.get(c.name, 0) for c in criteria))
