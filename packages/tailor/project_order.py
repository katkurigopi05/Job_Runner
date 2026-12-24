"""Which of a résumé's projects a posting should see first.

The model picks and writes nothing. It is shown the projects under numbers and
answers with the numbers, best first; the lines move whole. So nothing can be
added, reworded or lost, whichever model answers and whatever
`TAILOR_FABRICATION_GUARD` says. On with `TAILOR_PROJECT_ORDER=true`; one call
per posting.

Why a model and not a count of the skills asked for (2026-12-23, ten live
postings, Qwen4): a count rewards a project that lists many tools over one
that did the work the job describes. All 20 answers listed every project once.

An answer that is not every number once is not used, and the résumé keeps the
owner's order. Work history is never reordered: its order is its dates.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import structlog
from pydantic import BaseModel, Field

from packages.core.config import Settings, get_settings
from packages.llm.prompts import TAILOR_PROJECT_ORDER_SYSTEM
from packages.llm.structured import extract_json
from packages.tailor.ats import requirements_text
from packages.tailor.bullets import LineKind, classify
from packages.tailor.parse import ParsedResume

if TYPE_CHECKING:
    from packages.llm.provider import LLMProvider

log = structlog.get_logger(__name__)

PROJECTS_SECTION = "projects"

#: What the model is shown: enough of a project to know its work, and the part
#: of a posting that says what it asks for.
_PROJECT_CHARS = 700
_POSTING_CHARS = 3500
#: A list of numbers is short. A model that explains itself is cut off here.
_MAX_TOKENS = 120


@dataclass(frozen=True)
class ProjectBlocks:
    """The Projects section, cut into projects. Every line is in exactly one place."""

    #: Lines above the first project's title.
    lead: tuple[str, ...]
    #: Each project's lines, its title first.
    projects: tuple[tuple[str, ...], ...]

    @property
    def titles(self) -> list[str]:
        return [project[0] for project in self.projects]


class ProjectOrder(BaseModel):
    """The order a posting's résumé shows its projects in."""

    #: Positions in the source résumé, in their new order. Empty when unchanged.
    order: list[int] = Field(default_factory=list)
    #: Why the model's answer was not used. None when it was.
    refused: str | None = None
    provider_failed: bool = False


def blocks(lines: Sequence[str]) -> ProjectBlocks:
    """Cut the section at each title. Titles in a row head one project."""
    lead: list[str] = []
    projects: list[list[str]] = []
    after_title = False
    for line in lines:
        is_title = classify(line) is LineKind.ENTRY
        if is_title and not after_title:
            projects.append([line])
        elif projects:
            projects[-1].append(line)
        else:
            lead.append(line)
        after_title = is_title
    return ProjectBlocks(tuple(lead), tuple(tuple(project) for project in projects))


def wanted(parsed: ParsedResume, settings: Settings | None = None) -> bool:
    """Whether tailoring orders this résumé's projects for the posting."""
    if not (settings or get_settings()).tailor_project_order:
        return False
    return len(blocks(parsed.section(PROJECTS_SECTION)).projects) > 1


def read_order(answer: str, count: int) -> list[int] | None:
    """The model's numbers as positions, or None unless each of `count` is there once."""
    try:
        numbers = extract_json(answer)
    except (ValueError, json.JSONDecodeError):
        return None
    if not isinstance(numbers, list) or any(type(number) is not int for number in numbers):
        return None
    if sorted(numbers) != list(range(1, count + 1)):
        return None
    return [number - 1 for number in numbers]


def reordered(parsed: ParsedResume, order: Sequence[int]) -> ParsedResume:
    """A copy of `parsed` with its projects in `order`. No line is changed.

    An order for another number of projects changes nothing: it was made for
    another résumé, and a project left out is a project lost.
    """
    found = blocks(parsed.section(PROJECTS_SECTION))
    if sorted(order) != list(range(len(found.projects))):
        return parsed
    lines = [*found.lead, *(line for index in order for line in found.projects[index])]
    return parsed.model_copy(
        update={"sections": {**parsed.sections, PROJECTS_SECTION: lines}}, deep=True
    )


def _user_prompt(projects: Sequence[Sequence[str]], posting_text: str) -> str:
    asked = (requirements_text(posting_text).strip() or posting_text.strip())[:_POSTING_CHARS]
    listed = "\n".join(
        f"{number}. {' '.join(project)[:_PROJECT_CHARS]}"
        for number, project in enumerate(projects, start=1)
    )
    return f"Job:\n{asked}\n\nProjects:\n{listed}"


async def order_projects(
    provider: LLMProvider, parsed: ParsedResume, posting_text: str
) -> ProjectOrder:
    """Ask which projects fit the posting best. The owner's order when that fails."""
    projects = blocks(parsed.section(PROJECTS_SECTION)).projects
    try:
        answer = await provider.complete(
            TAILOR_PROJECT_ORDER_SYSTEM.text,
            _user_prompt(projects, posting_text),
            max_tokens=_MAX_TOKENS,
            # The same posting should get the same order twice.
            temperature=0.0,
        )
    except Exception as exc:  # noqa: BLE001 - a provider failure keeps the owner's order
        log.warning("project_order_provider_failed", error=type(exc).__name__)
        return ProjectOrder(refused=f"provider error: {type(exc).__name__}", provider_failed=True)

    order = read_order(answer, len(projects))
    if order is None:
        log.info("project_order_refused", projects=len(projects))
        return ProjectOrder(refused="the model did not list every project once")
    if order == sorted(order):
        return ProjectOrder()
    return ProjectOrder(order=order)


__all__ = [
    "PROJECTS_SECTION",
    "ProjectBlocks",
    "ProjectOrder",
    "blocks",
    "order_projects",
    "read_order",
    "reordered",
    "wanted",
]
