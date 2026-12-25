"""Parse posting statistics questions using whole phrases and known role aliases."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import cast

from packages.matching.level import asked_level
from packages.matching.roles import ROLE_ALIASES, alias_label, exact_role, named_in
from packages.matching.stats_schema import GroupBy, Level, Place, StatMetric, StatsRequest, WorkMode

_POSTINGS = r"(?:jobs?|postings?|positions?|openings?|roles?)"
_COUNT = r"(?:how many|(?:(?:the )?(?:total )?number of)|count(?: of)?|total)"
_DATABASE = r" (?:in (?:(?:our|my|the) )?(?:db|data ?base)|in (?:your|my) search area)"
#: What a count question may end with and still ask for the same count.
_TRAILING = (
    r" (?:are there|there are|(?:do|did) (?:we|you|i) have|are(?: open| available)?|right now)"
)
_MODE = {
    "remote": WorkMode.REMOTE,
    "onsite": WorkMode.NOT_REMOTE,
    "on-site": WorkMode.NOT_REMOTE,
    "on site": WorkMode.NOT_REMOTE,
}
_PLACES = {"in california": Place.CALIFORNIA, "in the bay area": Place.BAY_AREA}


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


@dataclass(frozen=True)
class StatPlan:
    kind: QuestionKind
    requests: tuple[StatsRequest, ...]
    subject: StatsRequest
    title_kind: str | None = None


def is_plain_count(plan: StatPlan) -> bool:
    """One count of a role, or of every job, with no other condition."""
    return plan.kind is QuestionKind.COUNTS and plan.requests == (
        StatsRequest(roles=plan.subject.roles),
    )


def _words(question: str) -> str:
    text = " ".join(question.casefold().strip().rstrip("?.!").split())
    text = re.sub(r"^(?:please )?(?:show me|tell me|give me) ", "", text)
    text = re.sub(rf"{_TRAILING}$", "", re.sub(rf"{_DATABASE}$", "", text))
    return re.sub(rf"{_DATABASE}$", "", text)


def card_count_query(question: str) -> str | None:
    """Phrase explicit count requests the way lexical retrieval recognizes them."""
    match = re.fullmatch(
        rf"(?:the )?(?:total )?number of (.+)|(.+ {_POSTINGS}) count", _words(question)
    )
    return f"how many {match[1] or match[2]}" if match else None


def _role(words: str) -> str | None:
    return exact_role(words) or (exact_role(words[:-1]) if words.endswith("s") else None)


def _level(words: str) -> Level | None:
    found = asked_level(words)
    if found and found.said == (words,) and len(found.levels) == 1:
        return cast(Level, found.levels[0])
    return None


def _predicate(subject: StatsRequest, words: str) -> StatsRequest | None:
    if words in _MODE:
        return subject.model_copy(update={"work_mode": _MODE[words]})
    if words in _PLACES:
        return subject.model_copy(update={"place": _PLACES[words]})
    if level := _level(words):
        return subject.model_copy(update={"level": level})
    return None


def _subject(words: str) -> StatsRequest | None:
    words = re.sub(r"^(?:the )?(?:all )?(?:open )?", "", words)
    if clause := re.fullmatch(r"(.+?) (?:are|is|that are) (.+)", words):
        base = _subject(clause[1])
        return _predicate(base, clause[2]) if base is not None else None
    for phrase, place in _PLACES.items():
        if words.endswith(f" {phrase}"):
            base = _subject(words[: -len(phrase) - 1])
            return base.model_copy(update={"place": place}) if base is not None else None
    if re.fullmatch(_POSTINGS, words):
        return StatsRequest()
    words = re.sub(rf"^{_POSTINGS} (?:for|on|as|titled) | {_POSTINGS}$", "", words)
    for phrase, mode in _MODE.items():
        if words == phrase:
            return StatsRequest(work_mode=mode)
        if words.startswith(f"{phrase} "):
            base = _subject(words[len(phrase) + 1 :])
            return base.model_copy(update={"work_mode": mode}) if base is not None else None
    if role := _role(words):
        return StatsRequest(roles=(role,))
    if level := _level(words):
        return StatsRequest(level=level)
    if found := asked_level(words):
        for phrase in found.said:
            if (
                words.startswith(f"{phrase} ")
                and (role := _role(words[len(phrase) + 1 :]))
                and (level := _level(phrase))
            ):
                return StatsRequest(roles=(role,), level=level)
    return None


def _count(subject: StatsRequest) -> StatPlan:
    return StatPlan(QuestionKind.COUNTS, (subject,), subject)


def _combined(left: StatsRequest, right: StatsRequest) -> StatsRequest:
    return StatsRequest(
        roles=tuple(dict.fromkeys((*left.roles, *right.roles)))
        if left.roles and right.roles
        else (),
        level=left.level if left.level == right.level else None,
        place=left.place if left.place == right.place else Place.SEARCH_AREA,
        work_mode=left.work_mode if left.work_mode == right.work_mode else WorkMode.ANY,
    )


def _share(subject: StatsRequest) -> StatsRequest | None:
    request = StatsRequest(
        place=subject.place,
        share_roles=subject.roles,
        share_work_mode=subject.work_mode,
        share_level=subject.level,
    )
    return request if request.asks_share else None


def _parse(text: str) -> StatPlan | None:
    recent = re.fullmatch(
        rf"(?:{_COUNT} )?(?:new )?(.+?) (today|this week|in the last [1-9][0-9]{{0,3}} days?)",
        text,
    )
    if recent and (subject := _subject(recent[1])):
        window = recent[2].removeprefix("in the last ")
        return _count(subject.model_copy(update={"first_seen": window}))
    for pattern, kind, metric in (
        (
            r"(?:what (?:is|s) )?(?:the )?(?:average|median|typical) (?:salary|pay)"
            r" (?:of|for) (.+)",
            QuestionKind.SALARY,
            StatMetric.SALARY,
        ),
        (
            r"(?:(?:what|which) (?:are|is) )?(?:the )?(?:highest|best|top)[- ]pa(?:ying|id) (.+)",
            QuestionKind.TOP_PAID,
            StatMetric.SALARY,
        ),
        (
            r"(?:what skills do (.+) (?:ask for|need|want|require)"
            r"|(?:what are )?(?:the )?(?:top|most (?:asked|wanted)) skills (?:for|in) (.+))",
            QuestionKind.SKILLS,
            StatMetric.SKILLS,
        ),
    ):
        match = re.fullmatch(pattern, text)
        if match and (subject := _subject(next(filter(None, match.groups())))):
            request = subject.model_copy(update={"metric": metric})
            return StatPlan(kind, (request,), subject)

    if ratio := re.fullmatch(r"(?:what (?:is|s) )?(?:the )?ratio of (.+)", text):
        left, separator, right = ratio[1].partition(" to ")
        first = _subject(left)
        if first is None or not (first_share := _share(first)):
            return None
        if not separator:
            return StatPlan(QuestionKind.SHARE, (first_share,), first)
        second = _subject(right)
        if second is None or not (second_share := _share(second)) or first.place != second.place:
            return None
        return StatPlan(QuestionKind.RATIO, (first_share, second_share), _combined(first, second))

    if percent := re.fullmatch(r"(?:what )?(?:percent(?:age)?|share|fraction) of (.+)", text):
        base, *predicate = re.split(r" (?:that are|are|is) ", percent[1], maxsplit=1)
        subject = _subject(base)
        if subject is None:
            return None
        if predicate:
            portion = _predicate(StatsRequest(), predicate[0]) or _subject(predicate[0])
            if portion is None or portion.place is not Place.SEARCH_AREA:
                return None
            if portion.roles and subject.roles and not set(portion.roles) & set(subject.roles):
                return None
            if not (share := _share(portion)):
                return None
            request = subject.model_copy(
                update=share.model_dump(include={"share_roles", "share_work_mode", "share_level"})
            )
            return StatPlan(QuestionKind.SHARE, (request,), subject)
        if share_request := _share(subject):
            return StatPlan(QuestionKind.SHARE, (share_request,), subject)
        return None

    if comparison := re.fullmatch(r"compare (.+?) (?:and|to|with|vs\.?) (.+)", text):
        first, second = _subject(comparison[1]), _subject(comparison[2])
        if first is None or second is None or not first.roles or not second.roles:
            return None
        if any(
            item.work_mode is not WorkMode.ANY or item.place is not Place.SEARCH_AREA
            for item in (first, second)
        ):
            return None
        requests = tuple(
            request
            for subject in (first, second)
            for request in (
                subject.model_copy(
                    update={
                        "share_work_mode": WorkMode.REMOTE,
                        "group_by": GroupBy.COMPANY,
                        "top": 3,
                    }
                ),
                subject.model_copy(update={"place": Place.CALIFORNIA}),
            )
        )
        return StatPlan(QuestionKind.COMPARE, requests, _combined(first, second))

    if most := re.fullmatch(r"which companies (?:have|post) the most (.+)", text):
        return _group(most[1], GroupBy.COMPANY, kind=QuestionKind.MOST, top=10)
    if each := re.fullmatch(rf"(?:{_COUNT} )?(.+) (?:at|for) each company", text):
        return _group(each[1], GroupBy.COMPANY)
    if group := re.fullmatch(rf"(?:{_COUNT} )?(.+) by (role|company|title)", text):
        grouping = GroupBy(group[2])
        return _group(group[1], grouping, top=len(ROLE_ALIASES) if grouping is GroupBy.ROLE else 4)

    if pair := re.fullmatch(r"how many (.+?) are (.+?) and how many (?:are )?(.+)", text):
        base = _subject(pair[1])
        if (
            base is not None
            and (first_count := _predicate(base, pair[2])) is not None
            and (second_count := _predicate(base, pair[3])) is not None
        ):
            return StatPlan(QuestionKind.COUNTS, (first_count, second_count), base)
        return None
    count = re.fullmatch(rf"{_COUNT} (.+)|(.+ {_POSTINGS}) count", text)
    if count and (subject := _subject(count[1] or count[2])) is not None:
        return _count(subject)
    return None


def _group(
    words: str, group: GroupBy, *, kind: QuestionKind = QuestionKind.GROUP, top: int = 4
) -> StatPlan | None:
    subject = _subject(words)
    if subject is None:
        return None
    request = subject.model_copy(update={"group_by": group, "top": top})
    return StatPlan(kind, (request,), subject)


def _follow_up(text: str, previous: StatPlan) -> StatPlan | None:
    if recent := re.fullmatch(
        r"(?:and )?(today|this week|in the last [1-9][0-9]{0,3} days?)", text
    ):
        window = recent[1].removeprefix("in the last ")
        return _count(previous.subject.model_copy(update={"first_seen": window}))
    qualifier = re.fullmatch(
        r"(?:and|(?:and )?how many (?:of (?:them|those|these) )?are) (.+)", text
    )
    if qualifier and (subject := _predicate(previous.subject, qualifier[1])) is not None:
        return _count(subject)
    if change := re.fullmatch(r"what about (.+)", text):
        if (subject := _predicate(previous.subject, change[1])) is not None:
            return _count(subject)
        if role := _role(re.sub(rf" {_POSTINGS}$", "", change[1])):
            roles = (role,)
            subject = previous.subject.model_copy(update={"roles": roles})
            if len(previous.subject.roles) == 1 and previous.kind in (
                QuestionKind.COUNTS,
                QuestionKind.GROUP,
                QuestionKind.MOST,
                QuestionKind.SALARY,
                QuestionKind.TOP_PAID,
                QuestionKind.SKILLS,
                QuestionKind.SHARE,
            ):
                requests = tuple(
                    request.model_copy(
                        update={
                            field: roles
                            for field in ("roles", "share_roles")
                            if getattr(request, field) == previous.subject.roles
                        }
                    )
                    for request in previous.requests
                )
                return StatPlan(previous.kind, requests, subject)
            return _count(subject)
    return None


def parse_stat_question(question: str, previous_question: str | None = None) -> StatPlan | None:
    """Use the previous owner's question only when the new question refers to it."""
    text = _words(question)
    if (plan := _parse(text)) is not None:
        names = named_in(text)
        if len(names) == 1 and len(aliases := next(iter(names.values()))) == 1:
            return StatPlan(
                plan.kind, plan.requests, plan.subject, alias_label(next(iter(aliases)))
            )
        return plan
    if previous_question and (previous := _parse(_words(previous_question))) is not None:
        return _follow_up(text, previous)
    return None
