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

from packages.matching.question_vocab import (
    COMPANIES,
    DATES,
    HIRING,
    NOT_REMOTE,
    POSTINGS,
    REMOTE,
    UNGROUPED,
)
from packages.matching.question_words import Asks, Reading, plain, read
from packages.matching.roles import ROLE_ALIASES
from packages.matching.stats_schema import (
    GroupBy,
    ListingState,
    Place,
    StatMetric,
    StatsRequest,
    WorkMode,
)

COMPANIES_SHOWN = 10
#: The longest follow-up read as a filter on the count before it: "and hybrid?".
_SHORT = 6
_PAY = r"(?:salary|salaries|pay|compensation|wages?)"
_ASK_FOR = r"(?:ask for|need|want|require|look for|call for)"
_LEAD = re.compile(
    r"^(?:(?:please|can you|could you|hey|hi|ok|okay|so|and) )*"
    r"(?:(?:show|tell|give) (?:me |us )?)?(?:what (?:is|are) )?(?:the )?"
)


#: "Forget that. How many …" starts again; "Sorry, I meant …" swaps what was asked.
_FORGET = re.compile(
    r"^\W*(?:(?:ok|okay|no|actually|please)\W+)*(?:forget|ignore|scratch|never ?mind|drop)"
    r"(?: (?:that|it|this|about (?:that|it)|the last (?:one|question)))?\b\W*",
    re.I,
)
_MEANT = re.compile(
    r"^\W*(?:(?:sorry|oops|no|wait|actually|my bad)\W+)*i (?:meant|mean|was asking about)\b\W*",
    re.I,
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


#: "Everything open", "the whole database": every posting, said without the word.
_ALL = re.compile(
    r"^(?:the )?(?:whole |entire )?(?:everything|all of (?:it|them)|lot|total|database|db|list)"
    r"(?: (?:that is |that's )?(?:open|there|we have))?$"
)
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
    #: No count here can do it, however it is worded, so nobody else need read it.
    settled: bool = False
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


def _subject(words: str) -> Named | None:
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


def _halves(text: str, opening: str, between: str) -> tuple[str, str] | None:
    """What stands on each side of `between`, once `opening` has been taken off the front.

    Searched for, not matched as ".+? between .+", which slows down on a long question.
    """
    opened = re.match(opening, text)
    said = text[opened.end() :] if opened else ""
    middle = re.search(between, said)
    if middle is None or not said[: middle.start()] or not said[middle.end() :]:
        return None
    return said[: middle.start()], said[middle.end() :]


def _ratio(words: str) -> StatPlan | None:
    separator = " to " if " to " in words else " vs " if " vs " in words else " and "
    left, found, right = words.partition(separator)
    first = _subject(left)
    if first is None:
        return None
    if not found:
        return share(first)
    second = _subject(right)
    return against(_with_shared_end(first, second), second) if second else None


#: What the end of "A to B at Acorn" says of both.
_SAID_OF_BOTH = ("company", "place", "cities", "located", "first_seen", "published")
_JOB = ("title", "exact_title", "any_titles", "roles", "skills", "mentions")
_RUNGS = ("level", "ranks", "without_ranks")


def _with_shared_end(first: Named, second: Named) -> Named:
    """ "Remote to on-site accountant jobs": the job named last is the job of both."""
    unset = StatsRequest()
    fields = _SAID_OF_BOTH if _job_of(first) else (*_SAID_OF_BOTH, *_JOB)
    shared = {
        field: getattr(second.request, field)
        for field in fields
        if getattr(first.request, field) == getattr(unset, field)
    }
    return Named(
        first.request.model_copy(update=shared), first.title if _job_of(first) else second.title
    )


def against(first: Named, second: Named | None) -> StatPlan | None:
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


_VERSUS = r"(?:versus|vs|against|compared (?:to|with))"
_NEXT_JOB = rf"(?: \||,)? (?:and|or|{_VERSUS}) (?:how many )?| \| (?:how many )?"
_JOINS = frozenset({"|", "and", "or", "versus", "vs"})


def _limits(named: Named) -> dict[str, object]:
    said = named.request.model_dump(exclude=set(_JOB) | {"without_titles"})
    return {
        field: tuple(value) if isinstance(value, list) else value for field, value in said.items()
    }


def two_counts(text: str) -> StatPlan | None:
    """ "Nurse jobs and remote driver jobs": each with its own limits, or None when they share.

    A limit said once, before two jobs that share their noun, is a limit of both:
    "remote nurse and driver jobs". So is a place, an employer or a date said at the end.
    """
    halves = _halves(re.sub(r"\b(?:are|is)\b ?", "", text), r"(?:how many )?", _NEXT_JOB)
    if halves is None:
        return None
    first, second = (_subject(half) for half in halves)
    if not (first and second and _job_of(first) and _job_of(second)):
        return None
    first = _with_shared_end(first, second)
    if not re.search(rf"\b{POSTINGS}\b", halves[0]):
        unset = _limits(Named(StatsRequest()))
        has_a_rung = any(getattr(second.request, field) for field in _RUNGS)
        shared = {
            field: getattr(first.request, field)
            for field, value in _limits(second).items()
            if value == unset[field] and not (field in _RUNGS and has_a_rung)
        }
        second = replace(second, request=second.request.model_copy(update=shared))
    if _limits(first) == _limits(second):
        return None
    unread = StatPlan(QuestionKind.UNREAD, (), StatsRequest(), unread=(halves[1],), settled=True)
    return against(first, second) or unread


def _two_questions(text: str) -> StatPlan | None:
    """ "How many A and how many B": two questions, each with only what is said in it.

    The second may lean on the job of the first: "how many are on-site in Boston?".
    """
    if not text.startswith("how many ") or re.search(rf"\b{_PART}\b", text):
        return None
    first, *others = text.removeprefix("how many ").split(" how many ")
    said = first.split()
    while said and said[-1] in _JOINS:
        said.pop()
    if not others or said == first.split() or re.match(r"of\b|(?:for|in) each\b", others[0]):
        return None
    first, second = " ".join(said), others[0]
    one, other = (_subject(re.sub(r"\b(?:are|is|there)\b ?", "", half)) for half in (first, second))
    if one and not _job_of(one) and not re.search(rf"\b{POSTINGS}\b", first):
        return None  # "How many remote and how many on-site nurse jobs": the job is said last.
    if one and not (other and (_job_of(other) or re.search(rf"\b{POSTINGS}\b", second))):
        leaning, base = read(second), _subject(re.split(r" (?:are|is) ", first)[0])
        is_read = base and not (leaning.rest or leaning.asks or leaning.group_by)
        other = named_from(leaning, base) if is_read else None
    is_two = len(others) == 1 and not re.search(rf"\b{COMPANIES}\b", text)
    if not (one and other and is_two) or one.request == other.request:
        unread = (second,)
        return StatPlan(QuestionKind.UNREAD, (), StatsRequest(), unread=unread, settled=not is_two)
    return against(one, other) or StatPlan(
        QuestionKind.COUNTS,
        (one.request, other.request),
        _joined(one.request, other.request),
        titles=(one.title, other.title),
    )


def _after_employers(text: str) -> str:
    """ "How many employers have nurse or driver jobs", without who has them."""
    said = re.split(rf"\b{COMPANIES}\b", text, maxsplit=1)[-1].split()
    while said and said[0] in HIRING | {"are", "have", "has", "that", "with"}:
        said.pop(0)
    return " ".join(said)


def _job_of(named: Named) -> bool:
    return any(getattr(named.request, field) for field in _JOB)


def _portion(words: str, previous: StatPlan | None) -> StatPlan | None:
    """ "What percent of A are B", or of all postings when it names only A."""
    base, *predicate = re.split(r" (?:that are|are|is|can be|would be) ", words, maxsplit=1)
    said_before = previous.named if previous else None
    whole = said_before if re.fullmatch(_THEM, base) else _subject(base)
    if whole is None:
        return None
    if not predicate:
        return share(whole)
    asked = read(predicate[0])
    if asked.rest or asked.asks or asked.refers_back or asked == Reading(said=asked.said):
        return None
    if (asked.roles or asked.title) and (whole.request.roles or whole.request.title):
        return None
    part = named_from(asked, whole)
    return share(part, whole) if part is not None else None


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


def grouped(
    named: Named, group: GroupBy, *, kind: QuestionKind = QuestionKind.GROUP, top: int = 4
) -> StatPlan:
    shown = len(ROLE_ALIASES) if group is GroupBy.ROLE else top
    request = named.request.model_copy(update={"group_by": group, "top": shown})
    return StatPlan(kind, (request,), named.request, named.title)


_REMOTE_AND = re.compile(
    rf"(?<!not )\b(?:{REMOTE}) (.*?)(?:\| |and |or |to |vs |versus |, )+(?:how many )?"
    rf"(?:(?:are|is) )?(?:{NOT_REMOTE})\b"
    rf"|\b(?:{NOT_REMOTE}) (.*?)(?:\| |and |or |to |vs |versus |, )+(?:how many )?"
    rf"(?:(?:are|is) )?(?:{REMOTE})\b"
)


def _both_modes(text: str) -> StatPlan | None:
    """ "How many remote, how many on-site": each, because one alone is half an answer."""
    text = re.sub(r" by (?:work mode|remote status|work ?place type)$", " remote and on site", text)
    both = _REMOTE_AND.search(text)
    if both is None or re.search(rf"\b(?:{_PART}|{COMPANIES})\b", text):
        return None
    between, around = (
        " ".join(re.sub(rf"\b(?:how many|are|is|{POSTINGS})\b|\|", " ", said).split())
        for said in (both[1] or both[2] or "", f"{text[: both.start()]} {text[both.end() :]}")
    )
    if between and around and between != around:
        # "Remote engineer jobs and on-site nurse jobs" are two different counts.
        return None
    named = _subject(f"{around or between} jobs".strip())
    if named is None:
        return None
    remote, on_site = (
        replace(named, request=named.request.model_copy(update={"work_mode": mode}))
        for mode in (WorkMode.REMOTE, WorkMode.NOT_REMOTE)
    )
    return against(remote, on_site)


_PART = r"(?:percent(?:age)?|share|fraction|proportion|portion)"
_EACH = r"(?: \||,)? (?:how many|the count|count) (?:of|for|in) each"


def _form(text: str, previous: StatPlan | None) -> StatPlan | None:
    """The questions whose two halves mean different things, split where they divide."""
    as_share = rf"(?: \|)? (?:as an? {_PART}|in {_PART}(?: terms)?|{_PART} wise)$"
    is_share = re.search(as_share, text) is not None
    text = re.sub(as_share, "", text)
    # "Out of 100 open jobs, how many are on-site, as a percentage?"
    if is_share and (
        out_of := _halves(
            text,
            r"(?:out )?of (?:all |every |the )?(?:[1-9]\d* )?",
            r"(?: \|)? how many (?:of them )?(?:are|is|would be|can be) ",
        )
    ):
        return _portion(f"{out_of[0]} are {out_of[1]}", previous)
    if made := re.fullmatch(
        rf"(.+?) (?:(?:make up|makes up|represent|represents|account for|accounts for|are|is) "
        rf"what|as an?) {_PART} of (.+)",
        text,
    ):
        part_of, whole_of = _subject(made[1]), _subject(_ALL.sub("jobs", made[2]))
        return share(part_of, whole_of) if part_of and whole_of else None
    if two := _two_questions(text):
        return two
    if modes := _both_modes(text):
        return modes
    if more_than := re.fullmatch(r"(?:is|are) (?:that|those|there) more than (.+)", text):
        return against(previous.named, _subject(more_than[1])) if previous else None
    if larger := _halves(
        text, r"(?:do|does|are|is) ", r" (?:outnumber|more common than|bigger than) "
    ) or _halves(
        text,
        r"(?:which|what) (?:one )?(?:is|has|are) (?:the )?(?:bigger|larger|more)"
        r"(?: common| jobs| postings)?(?: \|)? ",
        r" or ",
    ):
        return _ratio(" to ".join(larger))
    each = re.fullmatch(rf"(.+?) (?:versus|vs|or|and|to) (.+?){_EACH}", text)
    if each and (two := _ratio(f"{each[1]} to {each[2]}")):
        return two
    if measured := _measured(text):
        return measured
    if ratio := re.fullmatch(r"ratio (?:of|between) (.+)", text):
        return _ratio(ratio[1])
    part = _PART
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
    if more := _halves(
        text,
        r"(?:(?:are|is) there|do we (?:have|hold|see|get)|have we got) more ",
        r" (?:or|than) ",
    ):
        return _ratio(" to ".join(more))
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
        return grouped(named, GroupBy.COMPANY, kind=QuestionKind.MOST, top=COMPANIES_SHOWN)
    if spread := re.fullmatch(
        r"how (?:are|is) (.+?) (?:spread|split|divided|distributed)(?: out)? "
        r"(?:across|among|between|by|over) (?:the |all )?(companies|employers|roles|titles)",
        text,
    ):
        by = {"roles": GroupBy.ROLE, "titles": GroupBy.TITLE}.get(spread[2], GroupBy.COMPANY)
        if named := _subject(spread[1]):
            return grouped(named, by, top=COMPANIES_SHOWN)
    if re.fullmatch(
        r"(?:which|what)(?: job)? titles? (?:is|are) (?:the )?most common"
        r"|(?:the )?most common(?: job)? titles?",
        text,
    ):
        return grouped(Named(StatsRequest()), GroupBy.TITLE, top=COMPANIES_SHOWN)
    if re.fullmatch(
        r"(?:which|what) (?:roles?|kinds? of jobs?|jobs?) (?:is|are) (?:the )?most common"
        r"|(?:the )?most common (?:roles|jobs)",
        text,
    ):
        return grouped(Named(StatsRequest()), GroupBy.ROLE)
    ranked = re.fullmatch(
        r"(?:(?:who|which|what) (?:are|is) )?(?:list |show |rank |name )?(?:the |our )?"
        r"(?:(?:top|biggest|largest)(?: (\d+))? )?(?:companies|employers) "
        r"(?:(?:by|with) (?:the )?(?:most )?(?:(?:number|count) of )?(?:open )?"
        r"(?:jobs|postings|openings|roles)|(?:in|on) (?:the |our |my )?"
        r"(?:db|database|data base|list))",
        text,
    )
    if ranked:
        shown = min(int(ranked[1] or COMPANIES_SHOWN), COMPANIES_SHOWN)
        return grouped(Named(StatsRequest()), GroupBy.COMPANY, top=max(shown, 1))
    if not most and listed and (named := _subject(listed[1])):
        return grouped(named, GroupBy.COMPANY, top=COMPANIES_SHOWN)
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
        return grouped(previous.named, GroupBy.COMPANY, top=COMPANIES_SHOWN)
    if of_all := re.fullmatch(
        rf"what {_PART} of (.+) (?:is|are|does|do) (?:that|those|these|this|they|it)"
        r"(?: (?:represent|make up|come to|make))?",
        re.sub(rf"(?: \|)? (?:as an? {_PART}|in {_PART})$", "", text),
    ):
        whole = _subject(_ALL.sub("jobs", of_all[1]))
        return share(previous.named, whole) if whole else None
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
        again = share(named, Named(whole, previous.titles[1]) if previous.within else None)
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


def together(reading: Reading, named: Named) -> StatPlan:
    """ "AI engineers and data engineers": one count over both, and each."""
    apart = tuple(
        Named(named.request.model_copy(update={"roles": (role,)}), title)
        if role
        else Named(StatsRequest.model_validate({**named.request.model_dump(), "title": title}))
        for role, title in reading.either
    )
    titles = tuple(title for _, title in reading.either)
    both = StatsRequest.model_validate({**named.request.model_dump(), "any_titles": titles})
    if reading.companies:
        # One employer may post both, so each one's number does not add up to the whole.
        return StatPlan(
            QuestionKind.COUNTS, (both,), both, companies=True, corrected=reading.corrected
        )
    return StatPlan(QuestionKind.COUNTS, (both,), both, either=apart, corrected=reading.corrected)


def _read_plan(question: str, previous: StatPlan | None) -> StatPlan | None:
    if started_over := _FORGET.match(question):
        question, previous = question[started_over.end() :], None
    if (meant := _MEANT.match(question)) and previous:
        question = f"what about {question[meant.end() :]}"
    # "…per company, top 5": how many to show, which every list here already limits.
    typed = question.rstrip(" \t\n?.!")
    at_most = re.search(r"[ ,](?:the )?top \d{1,3}$", typed, flags=re.I)
    question = typed[: at_most.start()].rstrip(" \t\n,") if at_most else question
    text = _LEAD.sub("", plain(question))
    if (form := _form(text, previous)) is not None:
        return form
    reading = read(question)
    if previous and (followed := _follow(question, reading, text, previous)):
        return followed
    if (split := UNGROUPED.search(text)) and (reading.names_postings or previous):
        return StatPlan(QuestionKind.UNREAD, (), StatsRequest(), unread=(split[0],), settled=True)
    if reading.rest:
        about_these = previous is not None and reading.refers_back
        lacks = re.search(r"\b(?:no|without|missing|lacks?)\b", " ".join(reading.rest))
        left_out = lacks is not None and "description" not in question.casefold()
        left_out = left_out or bool(set(" ".join(reading.rest).split()) & DATES)
        if reading.asks is Asks.COUNT and (reading.narrows or about_these or left_out):
            return StatPlan(QuestionKind.UNREAD, (), StatsRequest(), unread=reading.rest)
        return None
    # "Closed this week" is when it closed, which is not when it was first seen.
    dated = r"\b(?:first seen|added|found|posted|published|new)\b"
    is_when_closed = reading.state is ListingState.CLOSED and not re.search(dated, text)
    if is_when_closed and (reading.first_seen or reading.published):
        unread = ("closed within a period",)
        return StatPlan(QuestionKind.UNREAD, (), StatsRequest(), unread=unread, settled=True)
    if reading == Reading(said=reading.said):
        return previous if previous else None
    points_back = reading.refers_back or not reading.names_postings
    if points_back and previous is None and (reading.refers_back or reading.group_by):
        asked = reading.asks is not None or reading.group_by is not None
        return StatPlan(QuestionKind.UNCLEAR, (), StatsRequest()) if asked else None
    if reading.asks is Asks.SHARE:
        # Of what it was narrowed from; of every posting there when it was not.
        return share(previous.named, previous.within) if previous else None
    base = previous.named if previous and points_back else None
    named = named_from(reading, base)
    if named is None:
        return None
    if reading.either:
        if reading.asks is not Asks.COUNT:
            return None
        apart = two_counts(_after_employers(text) if reading.companies else text)
        if reading.companies and (apart or " and " in text):
            # Employers with both, or with either under its own limits, are not counted here.
            both = tuple(title for _, title in reading.either)
            return StatPlan(QuestionKind.UNREAD, (), StatsRequest(), unread=both, settled=True)
        return apart or together(reading, named)
    if reading.companies and reading.group_by not in (None, GroupBy.COMPANY):
        return StatPlan(
            QuestionKind.UNREAD, (), StatsRequest(), unread=("employers",), settled=True
        )
    if reading.group_by is not None:
        plan = grouped(named, reading.group_by, top=COMPANIES_SHOWN)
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
