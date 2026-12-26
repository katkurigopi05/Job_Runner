"""The counts a question asks for, and how two of them stand against each other."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from enum import StrEnum

from pydantic import ValidationError

from packages.matching.question_words import Reading, plain, read
from packages.matching.stats_schema import (
    Place,
    StatsRequest,
    WorkMode,
)

PART = r"(?:percent(?:age)?|share|fraction|proportion|portion)"
AS_ONE = r"\b(?:between them|between the two|combined|altogether|together|added up|in all)\b"


class QuestionKind(StrEnum):
    COUNTS = "counts"
    SHARE = "share"
    RATIO = "ratio"
    COMPARE = "compare"
    GROUP = "group"
    MOST = "most"
    SALARY = "salary"
    TOP_PAID = "top paid"
    SKILLS = "skills"
    #: "Of those" with nothing before it to point at.
    UNCLEAR = "unclear"
    #: A filter was read that cannot be combined with words that were not.
    UNREAD = "unread"
    #: A list was asked for. Only a follow-up reads this one.
    LISTED = "listed"


@dataclass(frozen=True)
class Named:
    """The postings a question names. `title` is the words typed for a role in the
    table: `request` then holds the whole role, and the answer counts both."""

    request: StatsRequest
    title: str | None = None


@dataclass(frozen=True)
class StatPlan:
    kind: QuestionKind
    requests: tuple[StatsRequest, ...]
    subject: StatsRequest
    title: str | None = None
    #: Each job of several asked about together: its own request and title.
    either: tuple[Named, ...] = ()
    #: The titles named for each of `requests`, where a question names two.
    titles: tuple[str | None, ...] = ()
    #: Employers are counted, not postings.
    companies: bool = False
    #: What a narrowed count was narrowed from, for "what percentage is that?".
    within: Named | None = None
    #: The words an UNREAD plan could not read.
    unread: tuple[str, ...] = ()
    #: No count here can do it, however it is worded, so nobody else need read it.
    settled: bool = False
    #: Two employers' jobs "between them": the sum is what was asked.
    is_summed: bool = False
    corrected: tuple[tuple[str, str], ...] = ()

    @property
    def named(self) -> Named:
        return Named(self.subject, self.title)


def named_from(reading: Reading, base: Named | None = None) -> Named | None:
    """The parts a question names, laid over the ones an earlier question did."""
    before = base or Named(StatsRequest())
    update: dict[str, object] = {}
    title = before.title
    if reading.exact_title:
        update |= {"exact_title": reading.exact_title, "roles": (), "title": None}
        title = None
    elif reading.roles:
        update |= {"roles": reading.roles, "title": None, "exact_title": None}
        title = reading.title
    elif reading.title:
        update |= {"title": reading.title, "roles": (), "exact_title": None}
        title = None
    if reading.place or reading.located:
        update |= {
            "place": reading.place or Place.SEARCH_AREA,
            "cities": reading.cities,
            "located": reading.located,
        }
    if reading.without_titles:
        update["without_titles"] = (*before.request.without_titles, *reading.without_titles)
    if reading.ranks or reading.level:
        update |= {"ranks": reading.ranks, "level": reading.level}
    if reading.without_ranks:
        update["without_ranks"] = reading.without_ranks
    if reading.skills:
        update["skills"] = tuple(dict.fromkeys((*before.request.skills, *reading.skills)))
    for part in (
        "company",
        "without_company",
        "without_place",
        "work_mode",
        "state",
        "mentions",
        "first_seen",
        "published",
    ):
        if (value := getattr(reading, part)) is not None:
            update[part] = value
    try:
        return Named(StatsRequest.model_validate({**before.request.model_dump(), **update}), title)
    except ValidationError:
        return None


def subject(words: str) -> Named | None:
    """One side of a ratio or comparison, or the jobs a ranking is over."""
    reading = read(words)
    if reading.rest or reading.asks or reading.refers_back or reading.group_by:
        return None
    if reading.either or not (reading.names_postings or reading.narrows):
        return None
    return named_from(reading)


def _everything(request: StatsRequest) -> StatsRequest:
    """Every posting in the same place and state, for a share to be of."""
    return StatsRequest(
        place=request.place, cities=request.cities, located=request.located, state=request.state
    )


def share(part: Named, whole: Named | None = None) -> StatPlan | None:
    of = whole or Named(_everything(part.request))
    if part.request == of.request and whole is None:
        # "What percent of jobs are in California": the place is the part.
        of = Named(StatsRequest(state=part.request.state))
    if part.request == of.request:
        return None
    return StatPlan(
        QuestionKind.SHARE,
        (part.request, of.request),
        part.request,
        part.title,
        titles=(part.title, of.title),
    )


def joined(left: StatsRequest, right: StatsRequest) -> StatsRequest:
    """What two sides have in common, for a follow-up on both."""
    return StatsRequest(
        roles=tuple(dict.fromkeys((*left.roles, *right.roles)))
        if left.roles and right.roles
        else (),
        level=left.level if left.level == right.level else None,
        ranks=left.ranks if left.ranks == right.ranks else (),
        place=left.place if left.place == right.place else Place.SEARCH_AREA,
        work_mode=left.work_mode if left.work_mode == right.work_mode else WorkMode.ANY,
    )


def halves(text: str, opening: str, between: str) -> tuple[str, str] | None:
    """What stands on each side of `between`, once `opening` has been taken off the front.

    Searched for, not matched as ".+? between .+", which slows down on a long question.
    """
    opened = re.match(opening, text)
    said = text[opened.end() :] if opened else ""
    middle = re.search(between, said)
    if middle is None or not said[: middle.start()] or not said[middle.end() :]:
        return None
    return said[: middle.start()], said[middle.end() :]


def against(first: Named, second: Named | None) -> StatPlan | None:
    if second is None or first.request == second.request:
        return None
    if _everything(first.request) != _everything(second.request):
        return None
    return StatPlan(
        QuestionKind.RATIO,
        (first.request, second.request),
        joined(first.request, second.request),
        titles=(first.title, second.title),
    )


def summed(plan: StatPlan | None, question: str) -> StatPlan | None:
    """The plan, marked when two employers' jobs are wanted as one number.

    Only employers: one job can be in two places or fit two titles, and would count twice.
    """
    if (
        plan is None
        or plan.kind is not QuestionKind.RATIO
        or not re.search(AS_ONE, plain(question))
    ):
        return plan
    one, other = plan.requests
    is_by_employer = one.company and other.company and one.company != other.company
    same = one.model_copy(update={"company": other.company}) == other
    return replace(plan, is_summed=True) if is_by_employer and same else plan
