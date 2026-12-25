"""Answer recognized questions about open postings using database counts."""

from __future__ import annotations

from collections import Counter

from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.config import get_settings
from packages.matching.posting_stats import place_words, posting_stats_many
from packages.matching.retrieve import Retrieval
from packages.matching.roles import display_name, full_title
from packages.matching.stat_question import QuestionKind, StatPlan
from packages.matching.stats_schema import GroupBy, Place, PostingStats, StatsRequest, WorkMode

_MODES = {WorkMode.ANY: "", WorkMode.REMOTE: "remote", WorkMode.NOT_REMOTE: "on-site or hybrid"}


def _label(request: StatsRequest, *, share: bool = False) -> str:
    roles = request.share_roles if share else request.roles
    level = request.share_level if share else request.level
    mode = request.share_work_mode if share else request.work_mode
    return " ".join(
        part for part in (_MODES[mode], level, " or ".join(map(display_name, roles))) if part
    )


def _job_label(request: StatsRequest, *, share: bool = False, singular: bool = False) -> str:
    label = _label(request, share=share)
    return f"{label} {'job' if singular else 'jobs'}".strip()


def _scope(request: StatsRequest) -> str:
    if request.place is not Place.SEARCH_AREA:
        return f"Counted {place_words(request)}."
    settings = get_settings()
    if not settings.search_us_only:
        return "Counted across all locations."
    if not settings.search_remote_outside_california:
        return "Counted in your search area: the US."
    return "Counted in your search area: California, or remote in the US."


def _title_line(exact: int, total: int, name: str, related: str | None) -> str | None:
    if exact == total:
        return None
    rest = "the rest are related titles"
    if related:
        rest += f" such as {_one_line(related)}"
    return f"{exact:,} of them are titled {_one_line(name)}; {rest}."


def card_count_reply(plan: StatPlan, found: Retrieval) -> str | None:
    if found.role_total is None or len(plan.requests) != 1:
        return None
    request = plan.subject
    lines = [f"{found.role_total:,} {_job_label(request, singular=found.role_total == 1)}."]
    if plan.title_kind and found.kinds:
        kinds: Counter[str] = Counter()
        for kind, number in found.kinds:
            kinds[full_title(kind)] += number
        exact = kinds.pop(full_title(plan.title_kind), 0)
        related = max(kinds, key=kinds.__getitem__, default=None)
        if line := _title_line(exact, found.role_total, full_title(plan.title_kind), related):
            lines.append(line)
    return "\n".join((*lines, _scope(request)))


def _comparison(requests: tuple[StatsRequest, ...], stats: tuple[PostingStats, ...]) -> list[str]:
    return [
        f"{sum(item.total for item in stats[::2]):,} jobs across both roles.",
        "| Role | Jobs | Remote | California | Top 3 companies |",
        "| --- | ---: | ---: | ---: | --- |",
        *(
            f"| {_label(request)} | {total.total:,} | {total.matching or 0:,} | "
            f"{california.total:,} | {_companies(total)} |"
            for request, total, california in zip(
                requests[::2], stats[::2], stats[1::2], strict=True
            )
        ),
    ]


def _companies(stats: PostingStats) -> str:
    return (
        ", ".join(
            f"{_one_line(group.label).replace('|', '&#124;')} ({group.count:,})"
            for group in stats.groups
        )
        or "—"
    )


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _ratio(requests: tuple[StatsRequest, ...], results: tuple[PostingStats, ...]) -> str:
    (larger, first), (smaller, second) = sorted(
        zip((item.matching or 0 for item in results), requests, strict=True),
        key=lambda pair: -pair[0],
    )
    if not smaller:
        return (
            f"There are {larger:,} {_job_label(first, share=True, singular=larger == 1)} "
            f"and 0 {_job_label(second, share=True)}."
        )
    return (
        f"There are about {larger / smaller:.1f} {_job_label(first, share=True)} "
        f"for every {_job_label(second, share=True, singular=True)} ({larger:,} to {smaller:,})."
    )


def _group_lines(request: StatsRequest, result: PostingStats, *, most: bool) -> list[str]:
    groups = result.groups
    jobs = _job_label(request, singular=result.total == 1)
    lines = [f"{result.total:,} {jobs}."]
    if groups and most:
        leader, *runners_up = groups
        lines = [f"{_one_line(leader.label)} has the most {_job_label(request)}: {leader.count:,}."]
        groups = tuple(runners_up)
    lines.extend(f"- {_one_line(group.label)}: {group.count:,}" for group in groups)
    if result.other and request.group_by is not None:
        label = {
            GroupBy.COMPANY: "at other companies",
            GroupBy.ROLE: "in other roles",
            GroupBy.TITLE: "with other titles",
        }
        lines.append(f"{result.other:,} more {label[request.group_by]}.")
    if request.group_by is GroupBy.ROLE:
        noun, verb = ("job", "has") if result.unclassified == 1 else ("jobs", "have")
        lines.append(f"{result.unclassified:,} {noun} {verb} a title outside the role table.")
    elif result.unclassified:
        noun = "company" if request.group_by is GroupBy.COMPANY else "title"
        lines.append(f"{result.unclassified:,} jobs have no identified {noun}.")
    return lines


def _salary_lines(request: StatsRequest, result: PostingStats) -> list[str]:
    coverage = (
        f"{result.salary_count:,} of {result.total:,} {_job_label(request)} "
        "list a yearly salary in USD; "
        "this is the median of their ranges."
    )
    bounds = [
        f"${value:,.0f}" for value in (result.median_low, result.median_high) if value is not None
    ]
    if bounds:
        return [f"Typical yearly pay is {' to '.join(bounds)} in USD.", coverage]
    return [
        f"{result.salary_count:,} of {result.total:,} {_job_label(request)} list a yearly salary "
        "in USD, too few to say what is typical."
    ]


def _top_paid_lines(request: StatsRequest, result: PostingStats) -> list[str]:
    jobs = _job_label(request)
    if not result.top_paid:
        return [f"None of the {result.total:,} {jobs} lists a yearly salary in USD."]
    (best, pay), *others = result.top_paid
    return [
        f"The best paid is {_one_line(best)}, up to ${pay:,.0f} a year.",
        *(f"- {_one_line(job)}: up to ${amount:,.0f}" for job, amount in others),
        f"{result.salary_count:,} of {result.total:,} {jobs} list a yearly salary in USD, "
        "and only those are ranked.",
    ]


def _skill_lines(request: StatsRequest, result: PostingStats) -> list[str]:
    jobs = _job_label(request)
    coverage = f"The app has read {result.skills_read:,} of {result.total:,} {jobs}."
    if not result.groups:
        return [f"No required skills were recorded for these {jobs}.", coverage]
    lead = result.groups[0]
    return [
        f"{_one_line(lead.label)} is the top required skill for {jobs} ({lead.count:,} jobs).",
        *(f"- {_one_line(group.label)}: {group.count:,}" for group in result.groups[1:]),
        coverage,
    ]


async def answer_stat_question(session: AsyncSession, plan: StatPlan) -> str:
    kind = plan.kind
    title_kind = (
        plan.title_kind if len(plan.requests) == 1 and len(plan.subject.roles) == 1 else None
    )
    requests = plan.requests
    if title_kind:
        requests = (requests[0].model_copy(update={"title_kind": title_kind}),)
    results = await posting_stats_many(session, requests)
    first = results[0]
    request = requests[0]
    if kind is QuestionKind.COMPARE:
        lines = _comparison(requests, results)
    elif kind is QuestionKind.RATIO:
        lines = [_ratio(requests, results)]
    elif kind is QuestionKind.SHARE:
        part = first.matching or 0
        area = "in your search area" if request.place is Place.SEARCH_AREA else place_words(request)
        denominator = f"{_job_label(request)} {area}"
        portion = _job_label(request, share=True)
        if not request.share_roles and request.roles:
            portion = f"{_label(request, share=True)} {_job_label(request)}"
        if first.percentage is None:
            lines = [f"There are no {denominator} to calculate a share."]
        else:
            lines = [
                f"{first.percentage:g}% of the {denominator} are {portion} "
                f"({part:,} of {first.total:,})."
            ]
    elif kind in (QuestionKind.GROUP, QuestionKind.MOST):
        lines = _group_lines(request, first, most=kind is QuestionKind.MOST)
    elif kind is QuestionKind.SALARY:
        lines = _salary_lines(request, first)
    elif kind is QuestionKind.TOP_PAID:
        lines = _top_paid_lines(request, first)
    elif kind is QuestionKind.SKILLS:
        lines = _skill_lines(request, first)
    else:
        lines = []
        for part_request, result in zip(requests, results, strict=True):
            line = f"{result.total:,} {_job_label(part_request, singular=result.total == 1)}"
            if window := part_request.first_seen:
                when = window if window in {"today", "this week"} else f"in the last {window}"
                verb = "was" if result.total == 1 else "were"
                line += f" {verb} first seen by the app {when}"
            if part_request.place is not Place.SEARCH_AREA and len(requests) > 1:
                line += f" {place_words(part_request)}"
            lines.append(f"{line}.")
    if title_kind and first.title_kind_count is not None:
        whole = first.matching if first.matching is not None else first.total
        if detail := _title_line(
            first.title_kind_count, whole, full_title(title_kind), first.related_title
        ):
            lines.append(detail)
    scope_request = (
        request if all(part.place is request.place for part in requests) else plan.subject
    )
    return "\n".join((*lines, _scope(scope_request)))
