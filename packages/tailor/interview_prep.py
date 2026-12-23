"""What each interviewer is likely to look at, word for word from a plan."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from packages.tailor.plan_contract import DocumentPlan, Need


class Prep(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    audience: Literal["Recruiter", "Hiring manager", "Engineer"]
    #: What they are likely to ask about.
    expect: tuple[str, ...]
    #: Résumé lines or evidence, never reworded.
    answer_with: tuple[str, ...]


def prepare(plan: DocumentPlan) -> tuple[Prep, ...]:
    """The recruiter, the hiring manager and the engineer, in that order."""
    return _recruiter(plan), _hiring_manager(plan), _engineer(plan)


def _recruiter(plan: DocumentPlan) -> Prep:
    return Prep(
        audience="Recruiter",
        expect=(*plan.concerns, *plan.unknowns),
        answer_with=tuple(line.text for line in plan.lead_with[:1]),
    )


def _hiring_manager(plan: DocumentPlan) -> Prep:
    required = [need for need in plan.top_needs if need.required]
    # A line may serve another of the choices than the one the need is named for.
    backed = {term for need in required if need.sources for term in _choices(need)}
    return Prep(
        audience="Hiring manager",
        expect=tuple(
            f"How you have used {need.term}"
            if need.sources
            else f"{' or '.join(_choices(need))}: your résumé does not show it"
            for need in required
        ),
        answer_with=tuple(line.text for line in plan.lead_with if backed & set(line.serves)),
    )


def _engineer(plan: DocumentPlan) -> Prep:
    backed = [need for need in plan.top_needs if need.sources]
    excerpts = (source.excerpt for need in backed for source in need.sources)
    return Prep(
        audience="Engineer",
        expect=tuple(f"{need.term}: the detail behind this" for need in backed),
        answer_with=tuple(dict.fromkeys(excerpts)),
    )


def _choices(need: Need) -> tuple[str, ...]:
    return need.term, *need.or_any
