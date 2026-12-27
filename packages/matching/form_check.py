"""What a filled question form missed, told back to the model that filled it.

A form can be valid and still leave out a word: "acorn driver postings" with only
the employer kept is a confident wrong number. Every word of the question that the
database knows, and every word that changes a count, has to be in the form somewhere.
"""

from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Company, Posting
from packages.matching.form_names import names_beside, names_written
from packages.matching.question_form import CountForm, Jobs, values_of
from packages.matching.question_vocab import (
    ANY_MODE,
    COMPANIES,
    EVERYWHERE,
    EXCEPT,
    FILLER,
    HIRING,
    JOINING,
    NOT_REMOTE,
    OUTSIDE,
    PERIOD,
    POSTINGS,
    REMOTE,
    STORED,
    STRUCTURE,
    TITLE_NOUNS,
    TOGETHER,
    words,
)
from packages.matching.question_words import plain, singular
from packages.matching.skill_vocab import find_skills, normalize_skill
from packages.matching.slips import one_edit_apart
from packages.matching.stat_plan import StatPlan
from packages.matching.stats_schema import ListingState, Place, WorkMode
from packages.matching.title_spelling import title_corrections, unknown_names

#: Ways of asking for a number. The form's `asks` holds them.
_ASKING = words(
    """
    percent percentage share ratio proportion fraction portion majority half average most
    fewest least more less than leading biggest largest top common frequent breakdown versus
    vs gig gigs distinct unique different every only not no non minus excluding except
    excludes without other new
    """
)
_PLAIN = FILLER | JOINING | TOGETHER | HIRING | STRUCTURE | _ASKING
_CLOSED = r"\b(?:closed|expired|archived)\b"
#: Which date a period is about. When a posting closed is not one the database holds.
_STARTED = (
    r"\b(?:added|posted|published|advertised|listed|new|found|crawled|appeared|opened|seen"
    r"|(?:put|went|gone|going) (?:up|live|online))\b"
)
#: A clause that says what is counted, or adds a limit to it.
_COUNTING = (
    rf"\b(?:how many|how much|number|count|total|tally|sum|gigs?|ads?|{POSTINGS}|{COMPANIES})\b"
    r"|^ *(?:(?:and|but|or) )?(?:in|at|near|around|from|for|with|without|only|just|not|no|non"
    r"|except|excluding|minus)\b|\bonly\b"
)
_TWO_PHRASES = r"\b(?:or|nor|not|without|except|excluding|minus)\b"
_RUNG = (
    r"\b(?:senior|snr|sr|junior|jnr|jr|entry level|mid level|staff|principal|lead"
    r"|interns?|internships?)\b"
)
_LEFT_OUT = rf"\b(?:{EXCEPT}|not|non|except|excluding|minus)\b"
#: "There is not a single one", "do we not have any": whether there are any, not a limit.
_NOT_ANY = r"\b(?:(?:is|are) not (?:a|any|even)|not (?:a single|one|have any|got any))\b"
#: A field the database holds, said to be empty: no description says so.
_EMPTY_FIELD = (
    r"\b(?:date|location|place|salary|pay|title|description|link|url)s?\b.*"
    r"\b(?:missing|blank|empty|unknown|unset)\b"
    r"|\b(?:missing|blank|empty|unknown|unset|no|without)\b.*"
    r"\b(?:date|location|place|salary|pay|title|description|link|url)s?\b"
)
_WORD = r"[a-z0-9+#.]+"
#: Where a posting is published, which "posted" already says.
_EMPLOYERS_PAGE = (
    r"(?:on|to|at) (?:the |their |its |an? )?(?:employer|company|firm)\W?s?\W? "
    r"(?:own )?(?:web ?|careers? )?(?:site|page)|careers? (?:site|page)"
)
_IN_THE_TEXT = (
    r"\b(?:descri\w*|mention\w*|text|sa(?:y|ys|id)|words?|contain\w*|includ\w*|refer\w*|talk\w*"
    r"|ask\w*|need\w*|requir\w*|want\w*|with|about|offer\w*|list\w*|stat\w*|come up|comes up)\b"
)


def _sides(form: CountForm) -> tuple[Jobs, ...]:
    return (form.jobs, form.compared_with) if form.compared_with else (form.jobs,)


def _held(form: CountForm, *beside: str) -> set[str]:
    """The words of every filter the form fills, and of what is `beside` them."""
    said = [value for side in _sides(form) for value in values_of(side)]
    found = {word for value in (*said, *beside) for word in re.findall(_WORD, plain(value))}
    return found | {singular(word) for word in found}


def _idle_chatter(form: CountForm, question: str) -> tuple[str, ...]:
    """What the form calls chatter, where the owner said it apart from the jobs counted.

    "Driver jobs, cheers from Oakland" sets no limit. In "remote driver jobs at Acorn" no
    word is chatter, whatever the model calls it. Nor is a name joined to an employer's.
    """
    beside = names_beside(form, question)
    idle = [
        clause
        for clause in plain(question).split("|")
        if not re.search(_COUNTING, clause)
        and not any(singular(word) in TITLE_NOUNS for word in clause.split())
    ]
    said = {word for clause in idle for word in clause.split()}
    return tuple(
        word for value in form.chatter for word in plain(value).split() if word in said - beside
    )


def unused_words(form: CountForm, question: str) -> tuple[str, ...]:
    """The question's words no field holds, without those that never limit a count."""
    text = re.sub(
        rf"\b(?:{REMOTE}|{NOT_REMOTE}|{PERIOD}|{_EMPLOYERS_PAGE}|{'|'.join(STORED)}"
        r"|closed|open|expired)\b",
        " ",
        plain(question),
    )
    used = _held(form, *form.cannot_hold, *_idle_chatter(form, question))
    return tuple(
        dict.fromkeys(
            word
            for word in re.findall(_WORD, text)
            if len(word) > 1
            and not word.isdigit()
            and word not in _PLAIN
            and not re.fullmatch(rf"{POSTINGS}|{COMPANIES}", word)
            and singular(word) not in used
            and word not in used
            and not any(len(known) > 3 and one_edit_apart(word, known) for known in used)
        )
    )


def _limits_missed(form: CountForm, plan: StatPlan, question: str) -> list[str]:
    """Words that always change a count, and that no request of the plan applies."""
    text = re.sub(rf"{ANY_MODE}|{_NOT_ANY}", " ", plain(question))
    used, asked = _held(form), plan.requests
    held = {
        rf"\b(?:{REMOTE}|{NOT_REMOTE})\b": any(r.work_mode is not WorkMode.ANY for r in asked),
        _RUNG: any(r.level or r.ranks or r.without_ranks for r in asked),
        _CLOSED: any(r.state is not ListingState.OPEN for r in asked),
        rf"\b(?:{PERIOD})\b": any(r.first_seen or r.published for r in asked),
        rf"\b(?:{'|'.join(EVERYWHERE)}|{OUTSIDE})\b": any(
            r.place is not Place.SEARCH_AREA for r in asked
        ),
        _LEFT_OUT: any(
            r.without_titles
            or r.without_ranks
            or r.without_place
            or r.without_company
            or r.work_mode is WorkMode.NOT_REMOTE
            for r in asked
        ),
    }
    missed = []
    for pattern, is_held in held.items():
        found = re.search(pattern, text)
        if found and not is_held and not set(found[0].split()) <= used:
            missed.append(found[0])
    return missed


async def _is_known(session: AsyncSession, word: str) -> bool:
    """Whether an employer, a job title or a place here holds the word, shortest table first."""
    # Not "\M", which never matches after "c++".
    pattern = rf"\m{re.escape(word)}(?!\w)"
    for column in (Company.name, Posting.title, Posting.location):
        held = select(column).where(column.op("~*")(pattern)).limit(1)
        if await session.scalar(held) is not None:
            return True
    return False


async def names_left_out(session: AsyncSession, form: CountForm, question: str) -> tuple[str, ...]:
    """Words of the question that no field holds, though a skill, a title, a place or an
    employer here is called that, or the owner wrote it as a name."""
    named, unused = find_skills(question), unused_words(form, question)
    held = " ".join(
        value for side in _sides(form) for value in (*values_of(side), *form.cannot_hold)
    )
    skills = {skill.key for skill in named}
    written = names_beside(form, question) | names_written(form, question)
    # "Machine learning": each word may be a title's, and the two together are a skill.
    phrases = [
        skill.label
        for skill in named
        if len(skill.label.split()) > 1 and not skill.pattern.search(held)
    ]
    return (
        *phrases,
        *[
            word
            for word in unused
            if word in written or normalize_skill(word) in skills or await _is_known(session, word)
        ],
    )


def limits_an_own_count(question: str) -> bool:
    """A word that narrows or turns round a count of the owner's applications."""
    limit = rf"\b(?:{REMOTE}|{NOT_REMOTE}|never)\b|{_RUNG}|{_LEFT_OUT}|{_CLOSED}"
    return bool(re.search(limit, plain(question)))


async def problems_with(
    session: AsyncSession,
    form: CountForm,
    plan: StatPlan | None,
    question: str,
    *,
    is_last: bool = False,
) -> tuple[str, ...]:
    """What to put right, in words the model that filled the form can act on.

    A title nothing here holds may be a short form or simply not here, so it is
    asked about once and then believed.
    """
    if plan is None:
        return ()
    left = _limits_missed(form, plan, question)
    if form.compared_with and values_of(form.compared_with) and len(plan.requests) < 2:
        left.append("the second group of jobs")
    left += await names_left_out(session, form, question)
    twice = [
        side.title
        for side in _sides(form)
        if side.title and side.not_title and plain(side.title) == plain(side.not_title)
    ]
    problems = [f'You left out "{word}".' for word in dict.fromkeys(left)]
    problems += [f'"{title}" is both counted and left out.' for title in twice]
    if not re.search(_IN_THE_TEXT, plain(question)):
        problems += [
            f'The owner did not say a description holds "{side.description_says}".'
            for side in _sides(form)
            if side.description_says
        ]
    problems += [
        f'"{side.description_says}" is an empty field, not text. No form field holds it.'
        for side in _sides(form)
        if side.description_says and re.search(_EMPTY_FIELD, plain(side.description_says))
    ]
    if not re.search(_STARTED, plain(question)) and any(
        request.state is ListingState.CLOSED and (request.first_seen or request.published)
        for request in plan.requests
    ):
        problems.append(
            "When a posting closed is not stored: that period is a limit no field holds."
        )
    problems += [
        f'"{side.description_says}" is two conditions, not one phrase: no field holds it.'
        for side in _sides(form)
        if side.description_says and re.search(_TWO_PHRASES, plain(side.description_says))
    ]
    problems += [
        f'"{side.not_title}" is a skill, not a title. Jobs without a skill: no field holds it.'
        for side in _sides(form)
        if side.not_title
        and normalize_skill(side.not_title)
        and (side.skills or side.description_says)
    ]
    for typed, meant in (await title_corrections(session, plan.requests)).items():
        problems.append(f'No job title holds "{typed}". "{meant}" is one letter away.')
    if not problems and not is_last:
        problems += [
            f'Nothing here is called "{name}". Written short or misspelt, write it in full.'
            for name in await unknown_names(session, plan.requests)
            if normalize_skill(name) is None
        ]
    return tuple(problems)
