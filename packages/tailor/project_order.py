"""Which of a résumé's projects a posting should see first.

The model picks and writes nothing. It is shown the projects under numbers and
answers with the numbers, best first; the lines move whole. So nothing can be
added, reworded or lost, whichever model answers and whatever
`TAILOR_FABRICATION_GUARD` says. On with `TAILOR_PROJECT_ORDER=true`; one call
per posting, and a second when the first gave no order.

Why a model and not a count of the skills asked for (2026-12-23, ten live
postings, Qwen4): a count rewards a project that lists many tools over one
that did the work the job describes. All 20 answers listed every project once.

An answer that is not every number once is not used. Qwen4 is unsteady here
even at temperature 0 (2027-01-02, one posting asked many times): the numbers
alone, its reasoning and then the numbers, or a single emoji. So it has room to
reason, its last list is the one read, and an unusable answer is asked for once
more in plainer words. After that the résumé keeps the owner's order, which is
a refusal and not a failure: the model did answer.

Nor is an order used whose first two projects show fewer of the skills the
posting asks for than the owner's first two do: the count does not pick the
order, it only stops one that would read as a worse fit.

Work history is never reordered: its order is its dates.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

import structlog
from pydantic import BaseModel, Field

from packages.core.config import Settings, get_settings
from packages.llm.prompts import TAILOR_PROJECT_ORDER_SYSTEM
from packages.llm.provider import AnswerCutOff
from packages.matching.skill_vocab import find_skills
from packages.tailor.ats import posting_skills, requirements_text
from packages.tailor.bullets import _LINK_MARKER_RE, LineKind, classify, split_address
from packages.tailor.guard import _opens_a_project
from packages.tailor.parse import ParsedResume
from packages.tailor.technologies import inventory, names_only_listed

if TYPE_CHECKING:
    from packages.llm.provider import LLMProvider

log = structlog.get_logger(__name__)

PROJECTS_SECTION = "projects"

#: What the model is shown: enough of a project to know its work, and the part
#: of a posting that says what it asks for.
_PROJECT_CHARS = 700
_POSTING_CHARS = 3500
#: Room for a model that reasons before its list: about 400 tokens were seen.
_MAX_TOKENS = 800
#: Added to the question when its answer held no order. The system prompt stays
#: as it is: its digest is in every tailored résumé's cache key.
_ASK_AGAIN = "\n\nReply with only a JSON list: each number from 1 to {count} once, best first."
#: A list of its own. One inside an object answers some other question.
_NUMBER_LIST = re.compile(r"\[[\d,\s]*\](?!\s*\})")
#: The projects a reader sees first, where an order must not lose a skill.
_FIRST_PROJECTS = 2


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
    #: How many times the model was asked.
    calls: int = 1


def _has_a_titles_link(line: str, listed: frozenset[str]) -> bool:
    """Whether a line under a project carries a link only a title should.

    A tools line that ends in the repository's address does not: the address
    says where that project is (`bullets.split_address`).
    """
    if not _LINK_MARKER_RE.search(line):
        return False
    is_tools = classify(line) is LineKind.META or names_only_listed(line, listed)
    return not (is_tools and split_address(line))


def blocks(parsed: ParsedResume) -> ProjectBlocks:
    """The Projects section cut at each title, read the way the guard reads them.

    No projects at all when the boundaries are in doubt: a title with nothing
    under it (`Selected Work` above the first project), or a line under a
    project that carries a link tag, as only titles do. A wrong cut would move
    a bullet away from its own project.
    """
    listed = inventory(parsed)
    lines = parsed.section(PROJECTS_SECTION)
    lead: list[str] = []
    projects: list[list[str]] = []
    after_title = False
    for line in lines:
        is_title = _opens_a_project(line, listed, after_title=after_title)
        if is_title:
            projects.append([line])
        elif projects:
            projects[-1].append(line)
        else:
            lead.append(line)
        after_title = is_title
    in_doubt = any(
        len(project) == 1 or any(_has_a_titles_link(line, listed) for line in project[1:])
        for project in projects
    )
    if in_doubt:
        return ProjectBlocks(tuple(lines), ())
    return ProjectBlocks(tuple(lead), tuple(tuple(project) for project in projects))


def wanted(parsed: ParsedResume, settings: Settings | None = None) -> bool:
    """Whether tailoring orders this résumé's projects for the posting."""
    if not (settings or get_settings()).tailor_project_order:
        return False
    return len(blocks(parsed).projects) > 1


def read_order(answer: str, count: int) -> list[int] | None:
    """The model's numbers as positions, or None unless each of `count` is there once.

    The last list is its answer: reasoning before it can hold others.
    """
    lists = _NUMBER_LIST.findall(answer)
    if not lists:
        return None
    try:
        numbers = json.loads(lists[-1])
    except ValueError:
        return None
    if sorted(numbers) != list(range(1, count + 1)):
        return None
    return [number - 1 for number in numbers]


def reordered(resume: ParsedResume, order: Sequence[int], source: ParsedResume) -> ParsedResume:
    """A copy of `resume` with its projects in `order`. No line is changed.

    `resume` is `source` with some bullets rewritten in place. The cuts are
    read from `source`, because a rewritten bullet can look like a title. An
    order for another number of projects changes nothing: it was made for
    another résumé, and a project left out is a project lost.
    """
    found = blocks(source)
    lines = resume.section(PROJECTS_SECTION)
    if sorted(order) != list(range(len(found.projects))):
        return resume
    if len(lines) != len(source.section(PROJECTS_SECTION)):
        return resume
    start = len(found.lead)
    cut: list[list[str]] = []
    for project in found.projects:
        cut.append(lines[start : start + len(project)])
        start += len(project)
    moved = [*lines[: len(found.lead)], *(line for index in order for line in cut[index])]
    return resume.model_copy(
        update={"sections": {**resume.sections, PROJECTS_SECTION: moved}}, deep=True
    )


def _asked_shown_first(
    resume: ParsedResume, order: Sequence[int], source: ParsedResume, asked: frozenset[str]
) -> int:
    """How many of the `asked` skills the first projects show, in `order`.

    Counted as the one-page layout weighs a project (`one_page.py`): by
    vocabulary key, each once.
    """
    lines = reordered(resume, order, source).section(PROJECTS_SECTION)
    found = blocks(source)
    first = sum(len(found.projects[index]) for index in order[:_FIRST_PROJECTS])
    text = "\n".join(lines[len(found.lead) : len(found.lead) + first])
    return sum(1 for skill in find_skills(text) if skill.key in asked)


def _why_worse(
    resume: ParsedResume, order: Sequence[int], source: ParsedResume, posting_text: str
) -> str | None:
    """Why `order` fits the posting worse than the owner's own, or None if it does not."""
    asked = frozenset(ask.key for ask in posting_skills(posting_text))
    new = _asked_shown_first(resume, order, source, asked)
    owners = _asked_shown_first(resume, range(len(order)), source, asked)
    if new >= owners:
        return None
    return (
        f"the model's order shows {new} of the skills this job asks for "
        f"in the first two projects, and yours shows {owners}"
    )


def titles_shown(source: ParsedResume, order: Sequence[int], shown: ParsedResume) -> list[str]:
    """The projects of `source` that `shown` has, in the order it shows them.

    Read from the document itself, since the one-page layout can leave a
    project off. Empty when nothing was reordered.
    """
    if not order:
        return []
    titles = set(blocks(source).titles)
    return [line for line in shown.section(PROJECTS_SECTION) if line in titles]


def _user_prompt(projects: Sequence[Sequence[str]], posting_text: str) -> str:
    asked = (requirements_text(posting_text).strip() or posting_text.strip())[:_POSTING_CHARS]
    listed = "\n".join(
        f"{number}. {' '.join(project)[:_PROJECT_CHARS]}"
        for number, project in enumerate(projects, start=1)
    )
    return f"Job:\n{asked}\n\nProjects:\n{listed}"


async def _ask(provider: LLMProvider, prompt: str, count: int) -> list[int] | None:
    """The order the model gives, or None when its answer holds none.

    An answer cut off at its limit holds none either. Any other failure of the
    provider is raised.
    """
    try:
        answer = await provider.complete(
            TAILOR_PROJECT_ORDER_SYSTEM.text,
            prompt,
            max_tokens=_MAX_TOKENS,
            # The same posting should get the same order twice.
            temperature=0.0,
        )
    except AnswerCutOff:
        return None
    return read_order(answer, count)


async def order_projects(
    provider: LLMProvider,
    parsed: ParsedResume,
    posting_text: str,
    *,
    shown: ParsedResume | None = None,
) -> ProjectOrder:
    """Ask which projects fit the posting best. The owner's order when that fails.

    `shown` is `parsed` with its rewritten bullets, still in the owner's order:
    the lines the reader will see, so the ones an order is held to.
    """
    projects = blocks(parsed).projects
    prompt, count, calls = _user_prompt(projects, posting_text), len(projects), 1
    try:
        order = await _ask(provider, prompt, count)
        if order is None:
            log.info("project_order_asked_again", projects=count)
            calls = 2
            order = await _ask(provider, prompt + _ASK_AGAIN.format(count=count), count)
    except Exception as exc:  # noqa: BLE001 - a provider failure keeps the owner's order
        log.warning("project_order_provider_failed", error=type(exc).__name__)
        return ProjectOrder(
            refused=f"provider error: {type(exc).__name__}", provider_failed=True, calls=calls
        )

    if order is None:
        log.info("project_order_refused", projects=count)
        return ProjectOrder(refused="the model did not list every project once", calls=calls)
    if order == sorted(order):
        return ProjectOrder(calls=calls)
    worse = _why_worse(shown or parsed, order, parsed, posting_text)
    if worse is not None:
        log.info("project_order_worse", projects=len(projects))
        return ProjectOrder(refused=worse, calls=calls)
    return ProjectOrder(order=order, calls=calls)


__all__ = [
    "PROJECTS_SECTION",
    "ProjectBlocks",
    "ProjectOrder",
    "blocks",
    "order_projects",
    "read_order",
    "reordered",
    "titles_shown",
    "wanted",
]
