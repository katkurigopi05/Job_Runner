"""Turn a question about postings into counts to run.

`question_words.read` takes the question apart; this module decides what is
asked of the parts: a count, a share, a comparison, a ranking, a breakdown, or
a change to the question before it. A question with a word no part explains is
never counted without that word.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import replace

from packages.matching.question_vocab import (
    COMPANIES,
    DATES,
    NOT_REMOTE,
    POSTINGS,
    REMOTE,
    UNGROUPED,
    words,
)
from packages.matching.question_words import Asks, Reading, plain, read
from packages.matching.roles import ROLE_ALIASES
from packages.matching.stat_plan import (
    PART,
    Named,
    QuestionKind,
    StatPlan,
    against,
    halves,
    joined,
    named_from,
    share,
    subject,
    summed,
)
from packages.matching.stats_schema import (
    GroupBy,
    ListingState,
    Place,
    StatMetric,
    StatsRequest,
    WorkMode,
)
from packages.matching.two_counts import after_employers, two_counts, two_questions, with_shared_end

COMPANIES_SHOWN = 10
#: The longest follow-up read as a filter on the count before it: "and hybrid?".
_SHORT = 6
_PAY = r"(?:salary|salaries|pay|compensation|wages?)"
_ASK_FOR = r"(?:ask for|need|want|require|look for|call for)"
_LEAD = re.compile(
    r"^(?:(?:please|can you|could you|hey|hi|ok|okay|so|and) )*"
    r"(?:(?:show|tell|give) (?:me |us )?)?(?:what (?:is|are) )?(?:the )?"
)


_HOW_MANY_OR_FEW = words(
    "| just only a an the one two few couple handful bit none any not no hardly barely really even"
    " many lot lots loads tons plenty more less fewer than that have got left ones"
)
#: What the assistant put in front of the owner is not kept, only when a job was found.
_SHOWN = re.compile(
    r"\b(?:did|have) you (?:ever |already |just )?"
    r"(?:show|shown|send|sent|give|given|suggest(?:ed)?|recommend(?:ed)?)\b"
    r"|\byou (?:showed|sent|gave|suggested|recommended) (?:me|us)\b"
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
        if match and (named := subject(next(filter(None, match.groups())))):
            request = named.request.model_copy(update={"metric": metric})
            return StatPlan(kind, (request,), named.request, named.title)
    return None


def _ratio(words: str) -> StatPlan | None:
    separator = " to " if " to " in words else " vs " if " vs " in words else " and "
    left, found, right = words.partition(separator)
    first = subject(left)
    if first is None:
        return None
    if not found:
        return share(first)
    second = subject(right)
    return against(with_shared_end(first, second), second) if second else None


_OF_ALL = frozenset({"", "overall", "of all", "of everything", "of everything open", "of all jobs"})


def _portion(words: str, previous: StatPlan | None) -> StatPlan | None:
    """ "What percent of A are B", or of all postings when it names only A."""
    base, *predicate = re.split(r" (?:that are|are|is|can be|would be) ", words, maxsplit=1)
    said_before = previous.named if previous else None
    whole = said_before if re.fullmatch(_THEM, base) else subject(base)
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
    sides = [subject(left), subject(right)]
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
        joined(first.request, second.request),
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
    if both is None or re.search(rf"\b(?:{PART}|{COMPANIES})\b", text):
        return None
    between, around = (
        " ".join(re.sub(rf"\b(?:how many|are|is|{POSTINGS})\b|\|", " ", said).split())
        for said in (both[1] or both[2] or "", f"{text[: both.start()]} {text[both.end() :]}")
    )
    if between and around and between != around:
        # "Remote engineer jobs and on-site nurse jobs" are two different counts.
        return None
    named = subject(f"{around or between} jobs".strip())
    if named is None:
        return None
    remote, on_site = (
        replace(named, request=named.request.model_copy(update={"work_mode": mode}))
        for mode in (WorkMode.REMOTE, WorkMode.NOT_REMOTE)
    )
    return against(remote, on_site)


_EACH = r"(?: \||,)? (?:how many|the count|count) (?:of|for|in) each"
_USUAL_HEAD = re.compile(r"^(?:is|are) most (?:of )?(?:the |our )?")
_USUAL_MODES = ("remote", "hybrid", "on site", "in person", "senior", "junior", "entry level")


def _usual(text: str) -> tuple[str, str] | None:
    """Split 'are most <subject> <mode or in/at place>' without backtracking."""
    opened = _USUAL_HEAD.match(text)
    if opened is None:
        return None
    said = text[opened.end() :]
    if (where := re.search(r" (?:in|at) ", said)) and where.start() > 0 and where.end() < len(said):
        return said[: where.start()], said[where.start() + 1 :]
    for mode in _USUAL_MODES:
        suffix = f" {mode}"
        if said.endswith(suffix) and len(said) > len(suffix):
            return said[: -len(suffix)], mode
    return None


def _more_of_a_kind(text: str) -> StatPlan | None:
    """ "Which has more senior jobs, nurses or drivers?": the limit is of both."""
    both = r" \| (?:give|show|tell) (?:me |us )?(?:both|the two)(?: numbers| counts)?$"
    text = re.sub(both, "", text)
    asked = re.search(r"\b(?:which|what) (?:one )?(?:has|have) (?:the )?(?:more|most) ", text)
    if asked is None or text[: asked.start()].strip(" |") not in _OF_ALL:
        return None
    said = text[asked.end() :]
    noun = re.search(rf"\b{POSTINGS}\b(?: \|)? ", said)
    one, chosen, other = said[noun.end() :].partition(" or ") if noun else ("", "", "")
    limit = said[: noun.start()] if noun else ""
    return _ratio(f"{limit}{one} to {limit}{other}") if chosen else None


def _form(text: str, previous: StatPlan | None) -> StatPlan | None:
    """The questions whose two halves mean different things, split where they divide."""
    as_share = rf"(?: \|)? (?:as an? {PART}|in {PART}(?: terms)?|{PART} wise)$"
    is_share = re.search(as_share, text) is not None
    text = re.sub(as_share, "", text)
    # "Out of 100 open jobs, how many are on-site, as a percentage?"
    if is_share and (
        out_of := halves(
            text,
            r"(?:out )?of (?:all |every |the )?(?:[1-9]\d* )?",
            r"(?: \|)? how many (?:of them )?(?:are|is|would be|can be) ",
        )
    ):
        return _portion(f"{out_of[0]} are {out_of[1]}", previous)
    if made := re.fullmatch(
        rf"(.+?) (?:(?:make up|makes up|represent|represents|account for|accounts for|are|is) "
        rf"what|as an?) {PART} of (.+)",
        text,
    ):
        part_of, whole_of = subject(made[1]), subject(_ALL.sub("jobs", made[2]))
        return share(part_of, whole_of) if part_of and whole_of else None
    if two := two_questions(text):
        return two
    if modes := _both_modes(text):
        return modes
    if more_than := re.fullmatch(r"(?:is|are) (?:that|those|there) more than (.+)", text):
        return against(previous.named, subject(more_than[1])) if previous else None
    if of_a_kind := _more_of_a_kind(text):
        return of_a_kind
    if larger := halves(
        text, r"(?:do|does|are|is) ", r" (?:outnumber|more common than|bigger than) "
    ) or halves(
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
    part = PART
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
    if usual := _usual(text):
        return _portion(f"{usual[0]} are {usual[1]}", previous)
    if more := halves(
        text,
        r"(?:(?:are|is) there|do we (?:have|hold|see|get)|have we got) more ",
        r" (?:or|than) ",
    ):
        return _ratio(" to ".join(more))
    bare = re.fullmatch(rf"(?:what )?{part} (?:(?:is|are) )?(?:for )?(.+)", text)
    if bare and not re.match(rf"{_THEM}(?: |$)", bare[1]):
        return _portion(f"{_THEM_SAID if previous else 'jobs'} are {bare[1]}", previous)
    if sides := halves(text, r"compare ", r" (?:and|to|with|vs\.?|versus|against) "):
        return _comparison(sides[0], sides[1])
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
    if most and (named := subject(next(filter(None, most.groups())))):
        return grouped(named, GroupBy.COMPANY, kind=QuestionKind.MOST, top=COMPANIES_SHOWN)
    if spread := re.fullmatch(
        r"how (?:are|is) (.+?) (?:spread|split|divided|distributed)(?: out)? "
        r"(?:across|among|between|by|over) (?:the |all )?(companies|employers|roles|titles)",
        text,
    ):
        by = {"roles": GroupBy.ROLE, "titles": GroupBy.TITLE}.get(spread[2], GroupBy.COMPANY)
        if named := subject(spread[1]):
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
    if not most and listed and (named := subject(listed[1])):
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
        rf"what {PART} of (.+) (?:is|are|does|do) (?:that|those|these|this|they|it)"
        r"(?: (?:represent|make up|come to|make))?",
        re.sub(rf"(?: \|)? (?:as an? {PART}|in {PART})$", "", text),
    ):
        whole = subject(_ALL.sub("jobs", of_all[1]))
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


def _without_a_guess(question: str) -> str:
    """ "…, or are there only a handful?" guesses at the answer, and asks nothing more."""
    guess = re.search(r",? or (?:are|is|do|did|does) (?:there|it|they|we|i) ", question, flags=re.I)
    if guess is None or set(plain(question[guess.end() :]).split()) - _HOW_MANY_OR_FEW:
        return question
    return question[: guess.start()]


def _read_plan(question: str, previous: StatPlan | None) -> StatPlan | None:
    if started_over := _FORGET.match(question):
        question, previous = question[started_over.end() :], None
    if (meant := _MEANT.match(question)) and previous:
        question = f"what about {question[meant.end() :]}"
    # "…per company, top 5": how many to show, which every list here already limits.
    typed = question.rstrip(" \t\n?.!")
    at_most = re.search(r"[ ,](?:the )?top \d{1,3}$", typed, flags=re.I)
    question = typed[: at_most.start()].rstrip(" \t\n,") if at_most else question
    question = _without_a_guess(question)
    text = _LEAD.sub("", plain(question))
    if shown := _SHOWN.search(text):
        return StatPlan(QuestionKind.UNREAD, (), StatsRequest(), unread=(shown[0],), settled=True)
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
        apart = two_counts(after_employers(text) if reading.companies else text)
        differ = apart is not None and not apart.either
        if reading.companies and (differ or " and " in text.replace(reading.company or "|", "")):
            # Employers with both, or with either under its own limits, are not counted here.
            both = tuple(title for _, title in reading.either)
            return StatPlan(QuestionKind.UNREAD, (), StatsRequest(), unread=both, settled=True)
        return together(reading, named) if apart is None or reading.companies else apart
    if reading.asks is Asks.COUNT and len(set(reading.ranks)) < len(reading.ranks):
        # "Senior nurse and senior driver jobs": each job says its level.
        return two_counts(text)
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
    plan = summed(_read_plan(question, previous), question)
    return None if plan is None or plan.kind is QuestionKind.LISTED else plan
