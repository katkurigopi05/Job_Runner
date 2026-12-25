"""Turn a question about postings into counts to run.

`question_words.read` takes the question apart; this module decides what is
asked of the parts: a count, a share, a comparison, a ranking, a breakdown, or
a change to the question before it. A question with a word no part explains is
never counted without that word.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from enum import StrEnum

from pydantic import ValidationError

from packages.matching.question_words import Asks, Reading, plain, read
from packages.matching.roles import ROLE_ALIASES
from packages.matching.stats_schema import GroupBy, Place, StatMetric, StatsRequest, WorkMode

_COMPANIES_SHOWN = 10
#: The longest follow-up read as a filter on the count before it: "and hybrid?".
_SHORT = 6
_PAY = r"(?:salary|salaries|pay|compensation|wages?)"
_ASK_FOR = r"(?:ask for|need|want|require|look for|call for)"
_LEAD = re.compile(
    r"^(?:(?:please|can you|could you|hey|hi|ok|okay|so|and) )*"
    r"(?:(?:show|tell|give) (?:me |us )?)?(?:what (?:is|are) )?(?:the )?"
)


_ASKED_POLITELY = (
    r"^(?:(?:do you know|any idea|can you (?:tell me|say)|could you (?:tell me|say)|i wonder"
    r"|i want to know|tell me|please) )+"
)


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


_THEM = r"(?:them|those|these|that|it)(?: (?:jobs|postings|ones))?"
_THEM_SAID = "them"
#: One question over one set of postings, so another set can be put in its place.
_KEPT = frozenset(
    {
        QuestionKind.GROUP,
        QuestionKind.MOST,
        QuestionKind.SALARY,
        QuestionKind.TOP_PAID,
        QuestionKind.SKILLS,
    }
)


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
    corrected: tuple[tuple[str, str], ...] = ()

    @property
    def named(self) -> Named:
        return Named(self.subject, self.title)


def _named(reading: Reading, base: Named | None = None) -> Named | None:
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


def _subject(words: str) -> Named | None:
    """One side of a ratio or comparison, or the jobs a ranking is over."""
    reading = read(words)
    if reading.rest or reading.asks or reading.refers_back or reading.group_by:
        return None
    if reading.either or not (reading.names_postings or reading.narrows):
        return None
    return _named(reading)


def _everything(request: StatsRequest) -> StatsRequest:
    """Every posting in the same place and state, for a share to be of."""
    return StatsRequest(
        place=request.place, cities=request.cities, located=request.located, state=request.state
    )


def _share(part: Named, whole: Named | None = None) -> StatPlan | None:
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


def _joined(left: StatsRequest, right: StatsRequest) -> StatsRequest:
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


def _measured(text: str) -> StatPlan | None:
    """Pay and skills: a number read from the postings, not a count of them."""
    for pattern, kind, metric in (
        (
            rf"(?:average|median|typical|mean) {_PAY} (?:of|for|in|on) (.+)"
            rf"|how much (?:do|does) (.+?) (?:pay|make|earn)|(.+) (?:average|median) {_PAY}",
            QuestionKind.SALARY,
            StatMetric.SALARY,
        ),
        (
            r"(?:(?:which|what) (?:are |is )?(?:the )?)?(?:highest|best|top) pa(?:ying|id) (.+)",
            QuestionKind.TOP_PAID,
            StatMetric.SALARY,
        ),
        (
            rf"(?:what|which) skills (?:do|are) (.+) {_ASK_FOR}"
            r"|(?:top|main|(?:most )?(?:asked|wanted|common|required|needed)(?: for)?) skills"
            r" (?:needed |required |wanted )?(?:for|in|of) (.+)",
            QuestionKind.SKILLS,
            StatMetric.SKILLS,
        ),
    ):
        match = re.fullmatch(pattern, text)
        if match and (named := _subject(next(filter(None, match.groups())))):
            request = named.request.model_copy(update={"metric": metric})
            return StatPlan(kind, (request,), named.request, named.title)
    return None


def _ratio(words: str) -> StatPlan | None:
    separator = " to " if " to " in words else " vs " if " vs " in words else " and "
    left, found, right = words.partition(separator)
    first = _subject(left)
    if first is None:
        return None
    if not found:
        return _share(first)
    second = _subject(right)
    if second is None or first.request == second.request:
        return None
    if _everything(first.request) != _everything(second.request):
        return None
    return StatPlan(
        QuestionKind.RATIO,
        (first.request, second.request),
        _joined(first.request, second.request),
        titles=(first.title, second.title),
    )


def _portion(words: str, previous: StatPlan | None) -> StatPlan | None:
    """ "What percent of A are B", or of all postings when it names only A."""
    base, *predicate = re.split(r" (?:that are|are|is) ", words, maxsplit=1)
    said_before = previous.named if previous else None
    whole = said_before if re.fullmatch(_THEM, base) else _subject(base)
    if whole is None:
        return None
    if not predicate:
        return _share(whole)
    asked = read(predicate[0])
    if asked.rest or asked.asks or asked.refers_back or asked == Reading(said=asked.said):
        return None
    if (asked.roles or asked.title) and (whole.request.roles or whole.request.title):
        return None
    part = _named(asked, whole)
    return _share(part, whole) if part is not None else None


def _comparison(left: str, right: str) -> StatPlan | None:
    sides = [_subject(left), _subject(right)]
    if any(side is None or side.request.place is not Place.SEARCH_AREA for side in sides):
        return None
    first, second = (side for side in sides if side is not None)
    if not all(side.request.roles or side.request.title for side in (first, second)):
        return None
    if any(side.request.work_mode is not WorkMode.ANY for side in (first, second)):
        return None
    remote = {"share_work_mode": WorkMode.REMOTE, "group_by": GroupBy.COMPANY, "top": 3}
    requests = tuple(
        side.request.model_copy(update=change)
        for side in (first, second)
        for change in (remote, {"place": Place.CALIFORNIA})
    )
    return StatPlan(
        QuestionKind.COMPARE,
        requests,
        _joined(first.request, second.request),
        titles=(first.title, second.title),
    )


def _group(
    named: Named, group: GroupBy, *, kind: QuestionKind = QuestionKind.GROUP, top: int = 4
) -> StatPlan:
    shown = len(ROLE_ALIASES) if group is GroupBy.ROLE else top
    request = named.request.model_copy(update={"group_by": group, "top": shown})
    return StatPlan(kind, (request,), named.request, named.title)


def _form(text: str, previous: StatPlan | None) -> StatPlan | None:
    """The questions whose two halves mean different things, split where they divide."""
    if measured := _measured(text):
        return measured
    if ratio := re.fullmatch(r"ratio (?:of|between) (.+)", text):
        return _ratio(ratio[1])
    part = r"(?:percent(?:age)?|share|fraction|proportion)"
    if held := re.fullmatch(
        r"how much of (?:(?:our|the|my|your) )?(?:db|database|data base|list|index) "
        r"(?:is|are) (.+)",
        text,
    ):
        return _portion(f"jobs are {held[1]}", None)
    if portion := re.fullmatch(rf"(?:(?:what )?{part}|how much) of (.+)", text):
        return _portion(portion[1], previous)
    # "Out of all jobs, what fraction are remote?"
    if turned := re.fullmatch(
        rf"(?:out )?of (?:all )?(?:the )?(.+?)(?: \|)? (?:what|how much) {part}(?: of them)? "
        r"(?:is|are) (?:for )?(.+)",
        text,
    ):
        return _portion(f"{turned[1]} are {turned[2]}", previous)
    if usual := re.fullmatch(
        r"(?:is|are) most (?:of )?(?:the |our )?(.+?) "
        r"(remote|hybrid|on site|in person|senior|junior|entry level|(?:in|at) .+)",
        text,
    ):
        return _portion(f"{usual[1]} are {usual[2]}", previous)
    if more := re.fullmatch(r"(?:are|is) there more (.+?) (?:or|than) (.+)", text):
        return _ratio(f"{more[1]} to {more[2]}")
    bare = re.fullmatch(rf"(?:what )?{part} (?:(?:is|are) )?(?:for )?(.+)", text)
    if bare and not re.match(rf"{_THEM}(?: |$)", bare[1]):
        return _portion(f"{_THEM_SAID if previous else 'jobs'} are {bare[1]}", previous)
    if sides := re.fullmatch(r"compare (.+?) (?:and|to|with|vs\.?|versus|against) (.+)", text):
        return _comparison(sides[1], sides[2])
    most = re.fullmatch(
        r"(?:(?:which|what) )?(?:companies|employers|firms|company|employer) "
        r"(?:(?:that )?(?:has|have|post|posts|are hiring|is hiring|hire|hires|with) )?the most (.+)"
        r"|who (?:has|is hiring|hires|posts) the most (.+)"
        r"|top (?:companies|employers) (?:for|hiring|with) (.+)",
        text,
    )
    listed = re.fullmatch(
        r"(?:which|what) (?:companies|employers|firms) (?:have|has|are hiring|hire|post|want) "
        r"(?:any |open )?(.+)",
        text,
    )
    if most and (named := _subject(next(filter(None, most.groups())))):
        return _group(named, GroupBy.COMPANY, kind=QuestionKind.MOST, top=_COMPANIES_SHOWN)
    if spread := re.fullmatch(
        r"how (?:are|is) (.+?) (?:spread|split|divided|distributed)(?: out)? "
        r"(?:across|among|between|by|over) (?:the |all )?(companies|employers|roles|titles)",
        text,
    ):
        by = {"roles": GroupBy.ROLE, "titles": GroupBy.TITLE}.get(spread[2], GroupBy.COMPANY)
        if named := _subject(spread[1]):
            return _group(named, by, top=_COMPANIES_SHOWN)
    if re.fullmatch(
        r"(?:which|what) (?:roles|kinds of jobs|jobs) are (?:the )?most common"
        r"|(?:the )?most common (?:roles|jobs)",
        text,
    ):
        return _group(Named(StatsRequest()), GroupBy.ROLE)
    if re.fullmatch(
        r"(?:list |show |rank )?(?:the )?(?:companies|employers) by (?:the )?"
        r"(?:number|count) of (?:open )?(?:jobs|postings|openings|roles)",
        text,
    ):
        return _group(Named(StatsRequest()), GroupBy.COMPANY, top=_COMPANIES_SHOWN)
    if not most and listed and (named := _subject(listed[1])):
        return _group(named, GroupBy.COMPANY, top=_COMPANIES_SHOWN)
    if pair := re.fullmatch(r"how many (.+?) are (.+?) and how many (?:are )?(.+)", text):
        base = _subject(pair[1])
        parts = [read(pair[2]), read(pair[3])]
        if base is None or any(part.rest or part.names_postings for part in parts):
            return None
        counted = [_named(part, base) for part in parts]
        if any(side is None or side.request == base.request for side in counted):
            return None
        return StatPlan(
            QuestionKind.COUNTS,
            tuple(side.request for side in counted if side is not None),
            base.request,
            base.title,
        )
    return None


_SHOW = frozenset(
    ["list", "show", "name", "see", "give", "open", "display", "titles", "links", "which"]
)


def _follow(question: str, reading: Reading, text: str, previous: StatPlan) -> StatPlan | None:
    """A few words that only mean something after a count."""
    said = {word for words in reading.rest for word in words.split()}
    if re.fullmatch(rf"(?:and )?(?:which|what) (?:companies|employers|firms) .*{_THEM}", text) or (
        re.fullmatch(r"(?:and )?(?:at |from )?(?:which|what) (?:companies|employers|firms)", text)
    ):
        return _group(previous.named, GroupBy.COMPANY, top=_COMPANIES_SHOWN)
    if of_all := re.fullmatch(
        r"what (?:percent(?:age)?|share|fraction|proportion) of (.+) (?:is|are) "
        r"(?:that|those|these|this|they|it)",
        text,
    ):
        whole = _subject(of_all[1])
        return _share(previous.named, whole) if whole else None
    if re.fullmatch(
        r"(?:only |just )?(?:with )?(?:the |that )?exact(?:ly)? (?:that )?titles?", text
    ):
        if previous.title is None:
            return None
        request = previous.subject.model_copy(
            update={"exact_title": previous.title, "roles": (), "title": None}
        )
        return StatPlan(QuestionKind.COUNTS, (request,), request)
    if said and said <= _SHOW and not reading.narrows and not reading.names_postings:
        return previous
    starts = r"(?:and|or|but|just|only|what about|how about|same|total)\b"
    is_short = len(text.split()) <= _SHORT and re.match(starts, plain(question))
    if said and is_short and not (reading.names_postings or reading.narrows):
        return StatPlan(QuestionKind.UNREAD, (), StatsRequest(), unread=reading.rest)
    return None


def _again(previous: StatPlan, named: Named) -> StatPlan:
    """The question before, asked of other postings: "what about data engineer"."""
    if previous.kind is QuestionKind.SHARE:
        whole = previous.requests[1]
        again = _share(named, Named(whole, previous.titles[1]) if previous.within else None)
        if again is not None:
            return again
    if len(previous.requests) == 1 and previous.kind in _KEPT:
        asked = previous.requests[0]
        request = named.request.model_copy(
            update={"metric": asked.metric, "group_by": asked.group_by, "top": asked.top}
        )
        return replace(previous, requests=(request,), subject=named.request, title=named.title)
    return StatPlan(
        QuestionKind.COUNTS,
        (named.request,),
        named.request,
        named.title,
        companies=previous.companies,
    )


def _together(reading: Reading, named: Named) -> StatPlan:
    """ "AI engineers and data engineers": one count over both, and each."""
    apart = tuple(
        Named(named.request.model_copy(update={"roles": (role,)}), title)
        if role
        else Named(StatsRequest.model_validate({**named.request.model_dump(), "title": title}))
        for role, title in reading.either
    )
    titles = tuple(title for _, title in reading.either)
    both = StatsRequest.model_validate({**named.request.model_dump(), "any_titles": titles})
    return StatPlan(QuestionKind.COUNTS, (both,), both, either=apart, corrected=reading.corrected)


def _read_plan(question: str, previous: StatPlan | None) -> StatPlan | None:
    text = _LEAD.sub("", plain(question))
    if (form := _form(text, previous)) is not None:
        return form
    reading = read(question)
    if previous and (followed := _follow(question, reading, text, previous)):
        return followed
    if reading.rest:
        about_these = previous is not None and reading.refers_back
        if reading.asks is Asks.COUNT and (reading.narrows or about_these):
            return StatPlan(QuestionKind.UNREAD, (), StatsRequest(), unread=reading.rest)
        return None
    if reading == Reading(said=reading.said):
        return previous if previous else None
    points_back = reading.refers_back or not reading.names_postings
    if points_back and previous is None and (reading.refers_back or reading.group_by):
        asked = reading.asks is not None or reading.group_by is not None
        return StatPlan(QuestionKind.UNCLEAR, (), StatsRequest()) if asked else None
    if reading.asks is Asks.SHARE:
        # Of what it was narrowed from; of every posting there when it was not.
        return _share(previous.named, previous.within) if previous else None
    base = previous.named if previous and points_back else None
    named = _named(reading, base)
    if named is None:
        return None
    if reading.either:
        return _together(reading, named) if reading.asks is Asks.COUNT else None
    if reading.group_by is not None:
        plan = _group(named, reading.group_by)
    elif reading.asks is Asks.COUNT or reading.first_seen or reading.published:
        plan = StatPlan(
            QuestionKind.COUNTS,
            (named.request,),
            named.request,
            named.title,
            companies=reading.companies,
            within=base,
        )
    elif base is not None and previous is not None:
        plan = replace(_again(previous, named), within=base if not reading.roles else None)
    else:
        plan = StatPlan(QuestionKind.LISTED, (named.request,), named.request, named.title)
    return replace(plan, corrected=reading.corrected)


def parse_stat_question(
    question: str, earlier: str | Iterable[str] | None = None
) -> StatPlan | None:
    """The counts to run, or None when the question is not one of them.

    `earlier` holds the owner's own previous questions, oldest first. Each is read
    in turn, so "break that down by company" reaches through "of those, how many
    are remote?". Earlier answers are never read.
    """
    previous: StatPlan | None = None
    for asked in (earlier,) if isinstance(earlier, str) else earlier or ():
        previous = _read_plan(asked, previous)
        if previous and previous.kind in (QuestionKind.UNCLEAR, QuestionKind.UNREAD):
            previous = None
    plan = _read_plan(question, previous)
    return None if plan is None or plan.kind is QuestionKind.LISTED else plan


def search_count(question: str) -> str | None:
    """A count the search has to answer (a skill, a benefit), in the words it reads."""
    reading = read(question)
    if reading.asks is not Asks.COUNT or not reading.rest or reading.refers_back:
        return None
    if not reading.names_postings or reading.narrows:
        return None
    return f"how many {re.sub(_ASKED_POLITELY, '', reading.said)}"
