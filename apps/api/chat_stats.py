"""Word the counts a question asked for. Every number comes from `posting_stats`.

A title the question names is answered twice: the postings whose title says those
words, then the wider role in the role table, because "AI engineer" and "AI / ML
engineer" are different questions with different answers.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.config import get_settings
from packages.core.models import Company, Posting
from packages.core.schemas import ChatCountFact, ChatReply, ChatSource
from packages.matching.gaps import skill_label
from packages.matching.posting_stats import Counted, counted_postings, window_bounds
from packages.matching.question_words import spellings
from packages.matching.roles import alias_label, display_name
from packages.matching.stat_plan import QuestionKind, StatPlan
from packages.matching.stat_question import parse_stat_question
from packages.matching.stats_schema import (
    GroupBy,
    ListingState,
    Place,
    PostingStats,
    StatsRequest,
    WorkMode,
)
from packages.matching.title_spelling import title_corrections, unknown_names

#: Postings listed under a count, taken from the rows that were counted.
LISTED = 15
MORE_LISTED = 45

_MODES = {WorkMode.ANY: "", WorkMode.REMOTE: "remote", WorkMode.NOT_REMOTE: "on-site or hybrid"}
_STATES = {
    ListingState.OPEN: "open",
    ListingState.CLOSED: "closed",
    ListingState.ANY: "open or closed",
}


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _quoted(words: str) -> str:
    return " or ".join(f"“{alias_label(part)}”" for part in spellings(words))


def _by_title(request: StatsRequest, title: str) -> StatsRequest:
    return StatsRequest.model_validate({**request.model_dump(), "roles": (), "title": title})


def _window(verb: str, window: str) -> str:
    if window.split()[0].isdigit():
        return f"{verb} in the last {window}"
    zone = ZoneInfo("America/Los_Angeles")
    start, end = (when.astimezone(zone) for when in window_bounds(window, datetime.now(UTC)))
    if window.startswith("in "):
        window = f"in {start:%B} {start.year}"
    elif not window.startswith("since last"):
        window = re.sub(r"since (\w+day)", lambda day: f"since {day[1].capitalize()}", window)
    last = end - timedelta(days=1)
    dates = f"{start:%b} {start.day}"
    if last.date() != start.date():
        dates += f" to {last:%b} {last.day}"
    return f"{verb} {window} ({dates})"


def _where(request: StatsRequest) -> str:
    place = {
        Place.OUTSIDE: "outside your search area",
        Place.UNSTATED: "that state no location",
        Place.SEARCH_AREA: "in your search area",
        Place.EVERYWHERE: "in every location",
        Place.CALIFORNIA: "with an office in California",
        Place.BAY_AREA: "with an office in "
        + (" or ".join(city.title() for city in request.cities) or "the Bay Area"),
    }[request.place]
    return f"whose location names {request.located}, {place}" if request.located else place


def describe(request: StatsRequest, *, number: int | None = None, where: bool = True) -> str:
    """The postings a request counts, in words that name every filter it applies."""
    words = [_STATES[request.state], _MODES[request.work_mode], request.level or ""]
    words.append(" or ".join(request.ranks))
    if request.without_ranks:
        words.append(f"not {' or '.join(request.without_ranks)}")
    words.append(" or ".join(map(display_name, request.roles)))
    words.append("posting" if number == 1 else "postings")
    if request.title:
        words.append(f"with {_quoted(request.title)} in the title")
    if request.exact_title:
        words.append(f"titled exactly “{alias_label(request.exact_title)}”")
    if request.any_titles:
        words.append(f"with {' or '.join(map(_quoted, request.any_titles))} in the title")
    if request.without_titles:
        left_out = " or ".join(_quoted(title) for title in request.without_titles)
        words.append(f"without {left_out} in the title")
    if request.skills:
        words.append(f"that mention {' and '.join(map(skill_label, request.skills))}")
    if request.mentions:
        words.append(f"whose description mentions {_quoted(request.mentions)}")
    if request.company:
        words.append(f"at {request.company.title()}")
    if request.without_company:
        words.append(f"not at {request.without_company.title()}")
    if request.without_place:
        words.append(f"not in {request.without_place.title()}")
    if request.first_seen:
        words.append(_window("first seen by the app", request.first_seen))
    if request.published:
        words.append(_window("posted", request.published))
    if where:
        words.append(_where(request))
    return " ".join(word for word in words if word)


def _area_line(request: StatsRequest, outside: int = 0) -> str | None:
    if request.place is Place.EVERYWHERE:
        return "Every location is counted, not only your search area."
    if request.place is Place.UNSTATED:
        return "Your search area leaves these out, because they could be anywhere."
    if request.place is not Place.SEARCH_AREA:
        return None
    settings = get_settings()
    if not settings.search_us_only:
        return "Your search area has no location limit."
    area = (
        "California in any working mode, or remote in the US"
        if settings.search_remote_outside_california
        else "the United States"
    )
    verb = "is" if outside == 1 else "are"
    more = f" {outside:,} more {verb} outside your search area." if outside else ""
    return f"Your search area is {area}.{more}"


def _wider(title: PostingStats, role: PostingStats, name: str) -> str:
    """The wider role beside the title count, and how much of one is in the other."""
    if role.total == title.total == (role.matching or 0):
        return f"The wider {name} group has the same {role.total:,}."
    held = role.matching or 0
    line = f"The wider {name} group has {role.total:,}"
    if not title.total:
        return f"{line}."
    if held == title.total:
        return f"{line}, including {'that one' if held == 1 else f'those {held:,}'}."
    return f"{line}, including {held:,} of those {title.total:,}."


@dataclass(frozen=True)
class Answer:
    text: str
    facts: tuple[ChatCountFact, ...] = ()
    #: The postings behind the first number, newest first.
    counted: Counted | None = None


@dataclass(frozen=True)
class _Pair:
    """One set of postings counted by its title words, and by its wider role."""

    request: StatsRequest
    title: str | None

    @property
    def lead(self) -> StatsRequest:
        return _by_title(self.request, self.title) if self.title else self.request

    @property
    def wide(self) -> StatsRequest | None:
        """The wider role, measuring how many of it carry the title words."""
        if not self.title:
            return None
        return self.request.model_copy(update={"share_title": self.lead.title})


def _fact(key: str, value: int, request: StatsRequest, unit: str = "postings") -> ChatCountFact:
    return ChatCountFact.model_validate(
        {
            "key": key,
            "value": value,
            "unit": unit,
            "predicate": describe(request, where=False),
            "scope": _where(request),
        }
    )


def _role_name(request: StatsRequest) -> str:
    return " or ".join(map(display_name, request.roles))


def _evidence_lines(stats: PostingStats, request: StatsRequest) -> list[str]:
    """What a skill or a phrase in a description does and does not show."""
    lines = []
    if request.skills:
        lines.append(f"{stats.required or 0:,} of them list it as required.")
    if stats.undescribed:
        verb = "has" if stats.undescribed == 1 else "have"
        lines.append(f"{stats.undescribed:,} more {verb} no description yet to check.")
    return lines


async def _together(session: AsyncSession, plan: StatPlan) -> Answer:
    """Several jobs asked about at once: all of them, then each."""
    both = plan.requests[0]
    pairs = [_Pair(named.request, named.title) for named in plan.either]
    asked = (both, *(pair.lead for pair in pairs), *(pair.request for pair in pairs))
    first, *others = await counted_postings(session, asked)
    each, wide = others[: len(pairs)], others[len(pairs) :]
    lines = [f"{first.stats.total:,} {describe(both, number=first.stats.total)}."]
    for named, pair, title, role in zip(plan.either, pairs, each, wide, strict=True):
        label = alias_label(named.title or pair.request.title or "")
        line = f"- {label}: {title.stats.total:,}"
        if named.title:
            line += f" (wider {_role_name(pair.request)} group: {role.stats.total:,})"
        lines.append(line)
    if area := _area_line(both):
        lines.append(area)
    return Answer("\n".join(lines), (_fact("counted", first.stats.total, both),), first)


async def _count(session: AsyncSession, plan: StatPlan) -> Answer:
    if plan.either:
        return await _together(session, plan)
    titles = plan.titles or (plan.title,) * len(plan.requests)
    pairs = [_Pair(request, title) for request, title in zip(plan.requests, titles, strict=True)]
    asked: list[StatsRequest] = []
    for pair in pairs:
        asked += [pair.lead, *([pair.wide] if pair.wide else [])]
    only = pairs[0] if len(pairs) == 1 else None
    if only and only.lead.place is Place.SEARCH_AREA:
        asked.append(only.lead.model_copy(update={"place": Place.EVERYWHERE}))
    results = iter(await counted_postings(session, asked))
    lines: list[str] = []
    facts: list[ChatCountFact] = []
    first: Counted | None = None
    for pair in pairs:
        lead = next(results)
        first = first or lead
        stats = lead.stats
        if not stats.company_known:
            return Answer(
                f"No employer in the database is called "
                f"“{pair.lead.company or pair.lead.without_company}”, so there is "
                "nothing to count."
            )
        if plan.companies:
            noun, verb = ("employer", "has") if stats.companies == 1 else ("employers", "have")
            lines.append(
                f"{stats.companies:,} {noun} {verb} {describe(pair.lead)} "
                f"({stats.total:,} {'posting' if stats.total == 1 else 'postings'})."
            )
            facts.append(_fact("companies", stats.companies, pair.lead, "companies"))
        else:
            lines.append(f"{stats.total:,} {describe(pair.lead, number=stats.total)}.")
        facts.append(_fact("counted", stats.total, pair.lead))
        if pair.wide:
            wide = next(results).stats
            name = _role_name(pair.request)
            lines.append(
                f"The wider {name} group is at {wide.companies:,} employers "
                f"({wide.total:,} postings)."
                if plan.companies
                else _wider(stats, wide, name)
            )
            facts.append(_fact("wider_role", wide.total, pair.request))
        if not stats.total and (names := await unknown_names(session, (pair.lead,))):
            lines.append(f"No job title in the database says “{names[0]}”.")
        lines.extend(_evidence_lines(stats, pair.lead))
        if stats.undated:
            verb = "says" if stats.undated == 1 else "say"
            lines.append(f"{stats.undated:,} more {verb} no posting date and are not counted.")
    everywhere = next(results, None)
    outside = everywhere.stats.total - first.stats.total if everywhere and first else 0
    if only and everywhere and first and only.lead == StatsRequest():
        total, companies = everywhere.stats.total, everywhere.stats.companies
        lines.append(
            f"The whole database has {total:,} open posting{'' if total == 1 else 's'} "
            f"from {companies:,} {'company' if companies == 1 else 'companies'}."
        )
        facts += [
            _fact("open_total", total, everywhere_request := asked[-1]),
            _fact("open_companies", companies, everywhere_request, "companies"),
            _fact("in_area", first.stats.total, only.lead),
        ]
    if area := _area_line(plan.subject, outside if len(pairs) == 1 else 0):
        lines.append(area)
    return Answer("\n".join(lines), tuple(facts), first if only else None)


def _percent(part: PostingStats, whole: PostingStats) -> str:
    return f"{100 * part.total / whole.total:.3g}%"


def _adjectives(request: StatsRequest) -> str:
    """What one word can say of a posting: "remote", "senior", "not lead"."""
    ranks = " or ".join(request.ranks)
    without = f"not {' or '.join(request.without_ranks)}" if request.without_ranks else ""
    return " ".join(filter(None, (_MODES[request.work_mode], request.level, ranks, without)))


def _apart_from(whole: StatsRequest, part: StatsRequest) -> str:
    """What makes the part a part, without repeating what both are."""
    plain = StatsRequest()
    same = {
        name: getattr(plain, name)
        for name in StatsRequest.model_fields
        if getattr(part, name) == getattr(whole, name)
    }
    only = part.model_copy(update=same)
    adjectives = _adjectives(only)
    if adjectives and only == plain.model_copy(
        update={
            name: getattr(only, name) for name in ("work_mode", "level", "ranks", "without_ranks")
        }
    ):
        return adjectives
    placed = only.place is not plain.place or only.located is not None
    return describe(only, where=placed).removeprefix("open ")


async def _share(session: AsyncSession, plan: StatPlan) -> Answer:
    part, whole = (
        _Pair(request, title) for request, title in zip(plan.requests, plan.titles, strict=True)
    )
    asked = [part.lead, whole.lead, part.request, whole.request]
    lead, of, wide, wide_of = (item.stats for item in await counted_postings(session, asked))
    subject = describe(whole.lead, number=of.total)
    if not of.total:
        return Answer(f"There are no {subject}, so there is no share to give.")
    lines = [
        f"{_percent(lead, of)} of the {of.total:,} {subject} are "
        f"{_apart_from(whole.lead, part.lead)} ({lead.total:,} of {of.total:,})."
    ]
    if part.title and wide_of.total:
        lines.append(
            f"For the wider {_role_name(part.request)} group it is {_percent(wide, wide_of)} "
            f"({wide.total:,} of {wide_of.total:,})."
        )
    if area := _area_line(whole.request):
        lines.append(area)
    facts = (_fact("counted", lead.total, part.lead), _fact("of", of.total, whole.lead))
    return Answer("\n".join(lines), facts)


def _to_one(first: int, second: int) -> str:
    """ "1.5 to 1", with the smaller side as the one."""
    if not first or not second:
        return ""
    if first == second:
        return ", the same number of each"
    large = f"{max(first, second) / min(first, second):.1f}".removesuffix(".0")
    return f", about {f'{large} to 1' if first > second else f'1 to {large}'}"


def _jobs(number: int, name: str) -> str:
    return f"{number:,} {name} {'job' if number == 1 else 'jobs'}"


def _short_name(pair: _Pair) -> str:
    """What to call one side of a ratio, before the word "jobs"."""
    if title := pair.title or pair.request.title:
        ranks = " or ".join(pair.request.ranks)
        return f"{ranks} {alias_label(title)}".strip()
    if pair.request.company:
        return pair.request.company.title()
    return _adjectives(pair.request) or _role_name(pair.request) or "open"


async def _ratio(session: AsyncSession, plan: StatPlan) -> Answer:
    pairs = [
        _Pair(request, title) for request, title in zip(plan.requests, plan.titles, strict=True)
    ]
    asked = [pair.lead for pair in pairs] + [pair.request for pair in pairs]
    first, second, wide_first, wide_second = (
        item.stats.total for item in await counted_postings(session, asked)
    )
    names = [_short_name(pair) for pair in pairs]
    sides = f"{_jobs(first, names[0])} and {_jobs(second, names[1])}{_to_one(first, second)}."
    lines = [sides]
    if plan.is_summed:
        states = {request.state for request in plan.requests}
        state = f"{states.pop()} " if len(states) == 1 and "any" not in states else ""
        lines = [f"{first + second:,} {state}jobs between them.", sides]
    elif any(pair.title for pair in pairs):
        wider = [_role_name(pair.request) or name for pair, name in zip(pairs, names, strict=True)]
        lines = [
            f"{sides} That is by the words in the title.",
            f"By the wider groups: {_jobs(wide_first, wider[0])} and "
            f"{_jobs(wide_second, wider[1])}{_to_one(wide_first, wide_second)}.",
        ]
        if (first - second) * (wide_first - wide_second) < 0:
            lines.append("The two disagree: which job has more depends on which titles you count.")
    if area := _area_line(plan.requests[0]):
        lines.append(area)
    facts = (
        _fact("counted", first, pairs[0].lead),
        _fact("compared", second, pairs[1].lead),
    )
    return Answer("\n".join(lines), facts)


def _companies(stats: PostingStats) -> str:
    return (
        ", ".join(
            f"{_one_line(group.label).replace('|', '&#124;')} ({group.count:,})"
            for group in stats.groups
        )
        or "—"
    )


async def _comparison(session: AsyncSession, plan: StatPlan) -> Answer:
    leads = [
        _Pair(request, title).lead.model_copy(
            update={"share_work_mode": WorkMode.ANY, "group_by": None}
        )
        for request, title in zip(plan.requests[::2], plan.titles, strict=True)
    ]
    results = [item.stats for item in await counted_postings(session, (*plan.requests, *leads))]
    rows = zip(
        plan.requests[::2], results[0:4:2], results[1:4:2], plan.titles, results[4:], strict=True
    )
    lines = [
        "| Role | Title says it | Wider group | Remote | California | Top 3 employers |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
        *(
            f"| {alias_label(title) if title else _role_name(request) or request.title} "
            f"| {named.total:,} | {wide.total:,} | {wide.matching or 0:,} "
            f"| {california.total:,} | {_companies(wide)} |"
            for request, wide, california, title, named in rows
        ),
        "Remote, California and the employers are counted over the wider group.",
    ]
    if area := _area_line(plan.requests[0]):
        lines.append(area)
    return Answer("\n".join(lines))


def _group_name(request: StatsRequest, label: str) -> str:
    return _one_line(alias_label(label) if request.group_by is GroupBy.TITLE else label)


def _group_lines(request: StatsRequest, stats: PostingStats, *, most: bool) -> list[str]:
    groups = stats.groups
    subject = describe(request, number=stats.total)
    lines = [f"{stats.total:,} {subject}."]
    if groups and most:
        leader, *runners_up = groups
        lines = [
            f"{_group_name(request, leader.label)} has the most: {leader.count:,} of the "
            f"{stats.total:,} {subject}."
        ]
        groups = tuple(runners_up)
    lines.extend(f"- {_group_name(request, group.label)}: {group.count:,}" for group in groups)
    if stats.other and request.group_by is not None:
        label = {
            GroupBy.COMPANY: "at other companies",
            GroupBy.ROLE: "in other roles",
            GroupBy.TITLE: "with other titles",
        }
        lines.append(f"{stats.other:,} more {label[request.group_by]}.")
    if request.group_by is GroupBy.TITLE:
        lines.append("Titles are compared without words for level, such as senior.")
    if request.group_by is GroupBy.ROLE:
        verb = "has" if stats.unclassified == 1 else "have"
        lines.append(f"{stats.unclassified:,} {verb} a title outside the role table.")
    elif stats.unclassified:
        noun = "company" if request.group_by is GroupBy.COMPANY else "title"
        lines.append(f"{stats.unclassified:,} have no identified {noun}.")
    return lines


async def _group(session: AsyncSession, plan: StatPlan) -> Answer:
    pair = _Pair(plan.requests[0], plan.title)
    counted = await counted_postings(session, (pair.lead, *([pair.wide] if pair.wide else [])))
    stats = counted[0].stats
    most = plan.kind is QuestionKind.MOST
    lines = _group_lines(pair.lead, stats, most=most)
    if pair.wide:
        wide, name = counted[1].stats, _role_name(pair.request)
        lines.append(_wider(stats, wide, name))
        if most and wide.groups:
            leaders = wide.model_copy(update={"groups": wide.groups[:3]})
            lines.append(f"Most in the wider group: {_companies(leaders)}.")
    if area := _area_line(pair.lead):
        lines.append(area)
    return Answer("\n".join(lines), (_fact("counted", stats.total, pair.lead),))


def _salary_lines(jobs: str, stats: PostingStats) -> list[str]:
    bounds = [
        f"${value:,.0f}" for value in (stats.median_low, stats.median_high) if value is not None
    ]
    if bounds:
        return [
            f"Typical yearly pay is {' to '.join(bounds)} in USD.",
            f"{stats.salary_count:,} of the {stats.total:,} {jobs} list a yearly salary in USD; "
            "this is the median of their ranges.",
        ]
    return [
        f"{stats.salary_count:,} of the {stats.total:,} {jobs} list a yearly salary in USD, "
        "too few to say what is typical."
    ]


def _top_paid_lines(jobs: str, stats: PostingStats) -> list[str]:
    if not stats.top_paid:
        return [f"None of the {stats.total:,} {jobs} lists a yearly salary in USD."]
    (best, pay), *others = stats.top_paid
    return [
        f"The best paid is {_one_line(best)}, up to ${pay:,.0f} a year.",
        *(f"- {_one_line(job)}: up to ${amount:,.0f}" for job, amount in others),
        f"{stats.salary_count:,} of the {stats.total:,} {jobs} list a yearly salary in USD, "
        "and only those are ranked.",
    ]


def _skill_lines(jobs: str, stats: PostingStats) -> list[str]:
    coverage = f"The app has read {stats.skills_read:,} of the {stats.total:,} {jobs}."
    if not stats.groups:
        return [f"No required skills were recorded for the {jobs}.", coverage]
    lead = stats.groups[0]
    return [
        f"{_one_line(lead.label)} is required most often, by {lead.count:,} postings.",
        *(f"- {_one_line(group.label)}: {group.count:,}" for group in stats.groups[1:]),
        coverage,
    ]


async def _measure(session: AsyncSession, plan: StatPlan) -> Answer:
    """Pay and skills, over the wider role: too few postings list either to use one title."""
    request = plan.requests[0]
    pair = _Pair(request, plan.title)
    asked = pair.wide or request
    stats = (await counted_postings(session, (asked,)))[0].stats
    jobs = describe(request, number=stats.total)
    write = {
        QuestionKind.SALARY: _salary_lines,
        QuestionKind.TOP_PAID: _top_paid_lines,
        QuestionKind.SKILLS: _skill_lines,
    }[plan.kind]
    lines = write(jobs, stats)
    if plan.title:
        verb = "has" if stats.matching == 1 else "have"
        lines.append(f"{stats.matching or 0:,} of them {verb} {_quoted(plan.title)} in the title.")
    if area := _area_line(request):
        lines.append(area)
    return Answer("\n".join(lines))


async def answer_stat_question(session: AsyncSession, plan: StatPlan) -> Answer:
    if plan.kind is QuestionKind.UNCLEAR:
        return Answer(
            "I can't tell which jobs you mean. Name them in the question, such as "
            "“how many AI engineer jobs are remote”."
        )
    if plan.kind is QuestionKind.UNREAD and not plan.unread:
        return Answer(
            "I did not count, because I could not read that question well enough and a number "
            "could be wrong. Name the job and each limit in one sentence, such as “how many "
            "remote data engineer jobs are in Oakland”."
        )
    if plan.kind is QuestionKind.UNREAD:
        words = ", ".join(f"“{part}”" for part in plan.unread)
        return Answer(
            f"I did not count, because I could not read {words} together with the other "
            "filters in that question, and a number without it would be wrong. Ask for one "
            "of the two on its own."
        )
    write = {
        QuestionKind.COUNTS: _count,
        QuestionKind.SHARE: _share,
        QuestionKind.RATIO: _ratio,
        QuestionKind.COMPARE: _comparison,
        QuestionKind.GROUP: _group,
        QuestionKind.MOST: _group,
    }.get(plan.kind, _measure)
    answer = await write(session, plan)
    if not plan.corrected:
        return answer
    read_as = "; ".join(f"“{typed}” as “{meant}”" for typed, meant in plan.corrected)
    return Answer(f"{answer.text}\nI read {read_as}.", answer.facts, answer.counted)


async def _listed(session: AsyncSession, ids: Sequence[object]) -> list[ChatSource]:
    rows = await session.execute(
        select(Posting.id, Posting.title, Company.name, Posting.location, Posting.url)
        .outerjoin(Company, Company.id == Posting.company_id)
        .where(Posting.id.in_(ids))
    )
    found = {row.id: row for row in rows}
    return [
        ChatSource(
            label=f"P{place}",
            posting_id=found[ident].id,
            title=found[ident].title or "Untitled",
            company=found[ident].name,
            location=found[ident].location,
            url=found[ident].url,
        )
        for place, ident in enumerate(ids, 1)
        if ident in found
    ]


async def respell(
    session: AsyncSession, question: str, plan: StatPlan, earlier: Sequence[str]
) -> StatPlan:
    """The plan again, with a title word no posting holds read as the one meant."""
    fixes = await title_corrections(session, (*plan.requests, *(n.request for n in plan.either)))
    if not fixes:
        return plan

    def spelled(text: str) -> str:
        for typed, meant in fixes.items():
            text = re.sub(rf"\b{re.escape(typed)}", meant, text, flags=re.IGNORECASE)
        return text

    again = parse_stat_question(spelled(question), [spelled(asked) for asked in earlier])
    if again is None:
        return plan
    return replace(again, corrected=(*again.corrected, *fixes.items()))


async def names_nothing_here(
    session: AsyncSession, question: str, plan: StatPlan | None, earlier: Sequence[str]
) -> bool:
    """A title or an employer no posting has: a word the rules may have misread."""
    if plan is None or plan.settled or not plan.requests:
        return False
    plan = await respell(session, question, plan, earlier)
    return bool(await unknown_names(session, plan.requests))


async def stat_reply(session: AsyncSession, plan: StatPlan) -> ChatReply:
    """The answer, its count badges, and the postings that were counted."""
    answer = await answer_stat_question(session, plan)
    ids = answer.counted.posting_ids if answer.counted else ()
    listed = await _listed(session, ids[: LISTED + MORE_LISTED]) if ids else []
    return ChatReply(
        reply=answer.text,
        provider="facts",
        grounded=True,
        shared_mail=False,
        count_facts=list(answer.facts),
        sources=listed[:LISTED],
        postings_work_mode="remote" if plan.subject.work_mode is WorkMode.REMOTE else None,
        more_sources=[source.model_copy(update={"label": ""}) for source in listed[LISTED:]],
    )
