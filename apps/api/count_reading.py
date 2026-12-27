"""The chat's own model reads a counting question the rules could not.

It fills a form (`packages/matching/question_form.py`) and answers nothing: the
count is the same code either way. With no model, or an answer that does not hold
up, the rules' own reply stands, which says what was not read.
"""

from __future__ import annotations

import asyncio
import re

import structlog
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.chat_applications import OwnCount, own_count_of
from apps.api.errors import ApiError
from apps.api.provider_errors import PROVIDER_FAILURES
from packages.llm.prompts import CHAT_COUNT_FORM_SYSTEM
from packages.llm.provider import LLMProvider
from packages.llm.structured import extract_json
from packages.matching.form_check import limits_an_own_count, names_left_out, problems_with
from packages.matching.form_names import with_second_employer
from packages.matching.question_form import (
    CountForm,
    Invented,
    Jobs,
    NotRead,
    asks_outright,
    leans_back,
    plan_of,
    points_back,
    swaps_the_job,
    without_idle_whole,
)
from packages.matching.question_vocab import COMPANIES, FIELDS, POSTINGS, TITLE_NOUNS
from packages.matching.question_words import plain, singular, spelled
from packages.matching.stat_plan import QuestionKind, StatPlan, summed
from packages.matching.stats_schema import StatsRequest

log = structlog.get_logger(__name__)

_ANSWER_TOKENS = 400
#: The first answer, and one more after being told what is wrong.
_TRIES = 2
_TIMEOUT_SECONDS = 30.0
#: Turns a follow-up can lean on.
_EARLIER = 4
#: Signs that a number is asked for. The form can still say "not a count".
_NUMBER_ASKED = re.compile(
    r"\bhow (?:many|much|big|large|common)\b|\b(?:number|numbers|count|counts|counted|total"
    r"|totals|tally|sum|sums|figure|figures|quantity|volume|amount|percent|percentage|share"
    r"|ratio|proportion|fraction|portion|average|most|fewest|majority|half|biggest|largest"
    r"|split|breakdown)\b|%|\b(?:are|is) there\b|\bdo we (?:have|hold)\b|\bbreak .*\bdown\b"
    r"|\bmore\b.*\b(?:or|than)\b|\b(?:add|adds|added)(?: (?:it|them|that|those|these))? up\b"
    r"|\bcomes? to\b|\baltogether\b"
    r"|\bcombined\b|\b(?:plus|minus|hits|divided?)\b|\bat all\b|\btop \w+\b|="
    r"|\b(?:exact|exactly|loads|lots|plenty|few|dozens|hundreds|thousands|rare|scarce|thin|plentiful"
    r"|tons|heaps)\b|\ba single\b|\b(?:by|per) (?:employer|company|title|role)\b",
    re.I,
)


_ABOUT_THEIRS = re.compile(r"\b(?:my|mine|i|i've)\b.*\bapplications?\b", re.I)
_HAS_TEXT = re.compile(
    r"\b(?:have|has|with|without|lack|lacks|missing|no|need|needs)"
    r"(?: (?:a|an|any|no|the|their|its|full|job|saved|stored))* descriptions?\b"
)


def sounds_like_a_count(question: str) -> bool:
    texts = (question, plain(question), spelled(question))
    return any(_NUMBER_ASKED.search(text) for text in texts)


def _is_about_postings(question: str) -> bool:
    """It names a job, an employer or a posting. "How many are waiting on me?" does not."""
    text = spelled(question)
    said = re.findall(r"[a-z]+", text)
    if any(singular(word) in TITLE_NOUNS for word in said):
        return True
    # How many postings have a description at all is counted in code already.
    if _HAS_TEXT.search(text):
        return False
    naming = rf"{POSTINGS}|{COMPANIES}|gigs?|ads?|titles?|hiring|list|database|db|descriptions?"
    naming = rf"{naming}|everything|anything"
    return any(word in FIELDS or re.fullmatch(naming, word) for word in said)


def _prompt(question: str, earlier: list[str]) -> str:
    before = "".join(f"- {asked}\n" for asked in earlier[-_EARLIER:])
    return f"{f'Earlier questions:\n{before}\n' if before else ''}Question: {question}"


def _put_right(answer: str, problems: tuple[str, ...]) -> str:
    listed = "\n".join(f"- {problem}" for problem in problems)
    return (
        f"Your form was:\n{answer.strip()}\n\nWhat is wrong with it:\n{listed}\n\n"
        "Fill in the whole form again. A word left out belongs in the field it names, in "
        '"cannot_hold" if it is a limit no field holds, or in a list called "chatter" if it '
        "sets no limit at all."
    )


async def _attempt(
    session: AsyncSession | None,
    answer: str,
    question: str,
    earlier: list[str],
    *,
    is_last: bool,
) -> tuple[StatPlan | OwnCount | None, tuple[str, ...]]:
    """The plan one answer makes, and what is wrong with it."""
    try:
        form = without_idle_whole(CountForm.model_validate(extract_json(answer)), question)
        if form.asks == "applications":
            is_wider = limits_an_own_count(question) or (
                session is not None and await names_left_out(session, form, question)
            )
            return None if is_wider else own_count_of(form, question), ()
        if form.asks != "not_a_count" and form.jobs == Jobs() and _ABOUT_THEIRS.search(question):
            return None, ('It asks about the owner\'s own applications: "asks" is "applications".',)
        if session is not None and form.asks != "not_a_count":
            form = await with_second_employer(session, form)
        plan = summed(plan_of(form, question, earlier), question)
    except Invented as made_up:
        return None, tuple(f'The owner never said "{value}".' for value in made_up.values)
    except (ValidationError, ValueError):
        return None, ("That was not the form.",)
    if session is None:
        return plan, ()
    return plan, await problems_with(session, form, plan, question, is_last=is_last)


async def read_with_model(
    provider: LLMProvider,
    question: str,
    earlier: list[str],
    session: AsyncSession | None = None,
) -> StatPlan | OwnCount | None:
    """The plan the form makes, an unread one naming what it cannot hold, or None.

    Code checks each answer against the question and the database. A fault is told
    back once, and a second faulty answer is not counted. A question that names its own
    jobs is read alone, so nothing asked before it can narrow it.
    """
    earlier = earlier if leans_back(question) or _swaps(question, earlier) else []
    prompt = _prompt(question, earlier)
    try:
        async with asyncio.timeout(_TIMEOUT_SECONDS):
            for attempt in range(1, _TRIES + 1):
                answer = await provider.complete(
                    CHAT_COUNT_FORM_SYSTEM.text,
                    prompt,
                    max_tokens=_ANSWER_TOKENS,
                    temperature=0.0,
                )
                plan, problems = await _attempt(
                    session, answer, question, earlier, is_last=attempt == _TRIES
                )
                if not problems:
                    return plan
                prompt = f"{_prompt(question, earlier)}\n\n{_put_right(answer, problems)}"
    except NotRead as unread:
        if not unread.said:
            return None
        return StatPlan(QuestionKind.UNREAD, (), StatsRequest(), unread=unread.said)
    except (*PROVIDER_FAILURES, ApiError, TimeoutError) as exc:
        log.warning("chat.count_form_failed", error=type(exc).__name__)
        return None
    log.info("chat.count_form_refused", problems=len(problems))
    missed = tuple(re.findall(r'^You left out "(.+)"\.$', "\n".join(problems), re.M))
    # The owner's own applications have a list of their own to be answered from.
    if not missed and (not asks_outright(question) or _ABOUT_THEIRS.search(question)):
        return None
    # "How many" is never left for a model to answer from what it happens to be shown.
    return StatPlan(QuestionKind.UNREAD, (), StatsRequest(), unread=missed)


def needs_reading(question: str, plan: StatPlan | None, earlier: list[str]) -> bool:
    """The rules stopped, and the question still sounds as if a number would answer it.

    "And in Oakland?" asks for a number when the question before it did. "How many of
    them?" with nothing before it is for the owner to put right, not for a model.
    """
    if plan is not None and plan.settled:
        return False
    if plan is not None and plan.kind not in (QuestionKind.UNREAD, QuestionKind.UNCLEAR):
        return False
    if plan is not None and plan.kind is QuestionKind.UNREAD:
        return True
    if _is_about_postings(question) and sounds_like_a_count(question):
        # Unclear with nothing pointed at: the wording was not read, not the jobs missing.
        return (
            plan is None or bool(earlier) or not points_back(question) or not leans_back(question)
        )
    if _swaps(question, earlier):
        return True
    return bool(earlier) and sounds_like_a_count(earlier[-1]) and leans_back(question)


def _swaps(question: str, earlier: list[str]) -> bool:
    """Another job named after a count, with nothing else asked: that count again, for it."""
    if not earlier or sounds_like_a_count(question) or not sounds_like_a_count(earlier[-1]):
        return False
    return swaps_the_job(question)
