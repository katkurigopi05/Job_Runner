"""Two counts in one question: each with its own limits, or one limit for both.

"How many nurses and how many drivers" is two questions. "Remote nurse and driver
jobs" is one limit over two jobs.
"""

from __future__ import annotations

import re
from dataclasses import replace

from packages.matching.question_vocab import (
    COMPANIES,
    HIRING,
    POSTINGS,
    TITLE_NOUNS,
)
from packages.matching.question_words import read
from packages.matching.roles import exact_role
from packages.matching.stat_plan import (
    AS_ONE,
    PART,
    Named,
    QuestionKind,
    StatPlan,
    against,
    halves,
    joined,
    named_from,
    subject,
)
from packages.matching.stats_schema import (
    StatsRequest,
)

#: What the end of "A to B at Acorn" says of both.
_SAID_OF_BOTH = ("company", "place", "cities", "located", "first_seen", "published")
_JOB = ("title", "exact_title", "any_titles", "roles", "skills", "mentions")
_RUNGS = ("level", "ranks", "without_ranks")


def with_shared_end(first: Named, second: Named) -> Named:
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


POLITELY = (
    r"(?:(?:can|could|would) you (?:please )?(?:tell me|say|show me)|do you know|tell me|please)"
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
    sides = halves(re.sub(r"\b(?:are|is)\b ?", "", text), r"(?:how many )?", _NEXT_JOB)
    if sides is None:
        return None
    first, second = (subject(half) for half in sides)
    if not (first and second and _job_of(first) and _job_of(second)):
        return None
    first = with_shared_end(first, second)
    if not re.search(rf"\b{POSTINGS}\b", sides[0]):
        unset = _limits(Named(StatsRequest()))
        has_a_rung = any(getattr(second.request, field) for field in _RUNGS)
        shared = {
            field: getattr(first.request, field)
            for field, value in _limits(second).items()
            if value == unset[field] and not (field in _RUNGS and has_a_rung)
        }
        second = replace(second, request=second.request.model_copy(update=shared))
    kept_apart = first.request.without_titles not in ((), second.request.without_titles)
    if _limits(first) == _limits(second) and not kept_apart:
        return _either_of(first, second)
    unread = StatPlan(QuestionKind.UNREAD, (), StatsRequest(), unread=(sides[1],), settled=True)
    return against(first, second) or unread


def _either_of(first: Named, second: Named) -> StatPlan | None:
    """Two jobs under the same limits: one count over both, and each."""
    titles = [named.title or named.request.title for named in (first, second)]
    if not all(titles):
        return None
    alone = {"title": None, "exact_title": None, "roles": (), "any_titles": tuple(titles)}
    # "Nurses and drivers, no managers": what is left out at the end is left out of both.
    left_out = {"without_titles": second.request.without_titles}
    first = replace(first, request=first.request.model_copy(update=left_out))
    both = first.request.model_copy(update=alone)
    return StatPlan(QuestionKind.COUNTS, (both,), both, either=(first, second))


def _asked_apart(text: str) -> str:
    """The question with "how many" put where its second count starts without it."""
    text = re.sub(rf"\b{POLITELY} (?=how many\b)", "", text)
    text = re.sub(r"\b(?:what|how) about\b", "how many", text)
    text = re.sub(r" (?:vs|compared (?:to|with)) ", " versus ", text)
    text = re.sub(rf" {AS_ONE}$", "", text)
    first, joined, second = text.partition(" versus ")
    if joined and re.search(rf"\b{POSTINGS}\b", first) and "how many" not in second:
        return f"{first} versus how many {second}"
    if " how many " in text.removeprefix("how many "):
        return text
    return re.sub(rf" and (?={POSTINGS} (?:at|in|from|for)\b)", " and how many ", text)


def _leaning(second: str, first: str, one: Named, *, is_name: bool = False) -> Named | None:
    """The second count, read with the job of the first: "how many are at Birch?"."""
    base = subject(re.split(r" (?:are|is) ", first)[0])
    if base is None:
        return None
    asked = one.request
    # "At Acorn and how many at Birch", "in Denver versus Chicago": a name in the same slot.
    slot = "at" if asked.company else "in" if asked.located or asked.cities else ""
    bare = second.removeprefix("at ").removeprefix("in ")
    in_slot = f"jobs {slot} {bare}" if slot else second
    for words in (in_slot,) if is_name else (second, in_slot):
        read_as = read(words)
        if not (read_as.rest or read_as.asks or read_as.group_by):
            return named_from(read_as, base)
    return None


def _is_guessed(named: Named | None) -> bool:
    """A title no list of jobs knows, which may be a name instead."""
    title = str(named and (named.title or named.request.title) or "")
    return bool(title) and not (exact_role(title) or title.split()[-1] in TITLE_NOUNS)


def two_questions(text: str) -> StatPlan | None:
    """ "How many A and how many B": two questions, each with only what is said in it.

    The second may lean on the job of the first: "how many are on-site in Boston?".
    """
    if not text.startswith("how many ") or re.search(rf"\b{PART}\b", text):
        return None
    first, *others = _asked_apart(text).removeprefix("how many ").split(" how many ")
    said = first.split()
    while said and said[-1] in _JOINS:
        said.pop()
    if not others or said == first.split() or re.match(r"of\b|(?:for|in) each\b", others[0]):
        return None
    first, second = " ".join(said), others[0]
    one, other = (subject(re.sub(r"\b(?:are|is|there)\b ?", "", half)) for half in (first, second))
    if one and not _job_of(one) and not re.search(rf"\b{POSTINGS}\b", first):
        return None  # "How many remote and how many on-site nurse jobs": the job is said last.
    if one and not (other and (_job_of(other) or re.search(rf"\b{POSTINGS}\b", second))):
        other = _leaning(second, first, one)
    elif one and one.request.company and _is_guessed(other):
        # "At Acorn and what about Birch": the second name is an employer too.
        is_job = re.search(rf"\b{POSTINGS}\b", second) or second.endswith("s")
        other = None if is_job else _leaning(second, first, one, is_name=True)
    is_two = len(others) == 1 and not re.search(rf"\b{COMPANIES}\b", text)
    if not (one and other and is_two) or one.request == other.request:
        unread = (second,)
        return StatPlan(QuestionKind.UNREAD, (), StatsRequest(), unread=unread, settled=not is_two)
    return against(one, other) or StatPlan(
        QuestionKind.COUNTS,
        (one.request, other.request),
        joined(one.request, other.request),
        titles=(one.title, other.title),
    )


def after_employers(text: str) -> str:
    """ "How many employers have nurse or driver jobs", without who has them."""
    said = re.split(rf"\b{COMPANIES}\b", text, maxsplit=1)[-1].split()
    while said and said[0] in HIRING | {"are", "have", "has", "that", "with"}:
        said.pop(0)
    return " ".join(said)


def _job_of(named: Named) -> bool:
    return any(getattr(named.request, field) for field in _JOB)
