"""Employers a filled question form put in the wrong place, or left out.

"Acorn and Birch, how many between them" has no one field for the second name, so a
model files it as a title, or drops it. Either way one employer's jobs would be given
as the answer for both.
"""

from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Company, Posting
from packages.matching.question_form import CountForm, NotRead, values_of
from packages.matching.question_vocab import words
from packages.matching.question_words import plain, singular
from packages.matching.slips import abbreviates

_JOINED = r"(?:and|or|nor|plus|versus|vs)"
_LISTED = rf"(?:\| )?{_JOINED}(?: (?:at|from|for|with))?"
_NAME = r"[a-z0-9+#.'&]+"
#: "At Acorn and nothing else", "at Acorn and nowhere other": nobody's name.
_NOBODY = frozenset({"nothing", "nobody", "none", "nowhere", "else", "elsewhere"})
#: Written with a capital, and never an employer: a day the owner mentions limits nothing.
_CALENDAR = words(
    """
    monday tuesday wednesday thursday friday saturday sunday january february march april
    may june july august september october november december christmas easter
    """
)
#: A capital letter after a word: not one that only starts a sentence.
_CAPITAL = r"(?<=[\w,;:] )[A-Z][\w'&.+#-]*"
_CAPITAL_PAIR = r"\b([A-Z][\w'&+#-]*),? (?:and|or|&|plus|versus|vs\.?) (?=[A-Z])"


async def _is_held(session: AsyncSession, column: object, name: str) -> bool:
    pattern = rf"(?<!\w){re.escape(name)}(?!\w)"
    held = select(column).where(column.op("~*")(pattern)).limit(1)  # type: ignore[attr-defined, call-overload]
    return await session.scalar(held) is not None


async def _with_both_apart(session: AsyncSession, form: CountForm) -> CountForm:
    """The employer "Acorn and Birch", when nobody is called that and each of the two is."""
    name = form.jobs.employer or ""
    names = re.split(r"\s+(?:and|or|&|plus)\s+", name.strip(), flags=re.I)
    if len(names) != 2 or await _is_held(session, Company.name, name.strip()):
        return form
    if not all([await _is_held(session, Company.name, one) for one in names]):
        return form
    return _with_second(form, names[0], names[1])


def _with_second(form: CountForm, first: str, second: str) -> CountForm:
    """Two groups of jobs, alike in everything but the employer."""
    if form.asks != "count" or form.unit != "jobs" or form.by or form.jobs.more_titles:
        raise NotRead((second,))
    return form.model_copy(
        update={
            "jobs": form.jobs.model_copy(update={"employer": first}),
            "compared_with": form.jobs.model_copy(update={"employer": second}),
        }
    )


async def with_second_employer(session: AsyncSession, form: CountForm) -> CountForm:
    """The form with an employer filed as a title counted as the second employer.

    Raises `NotRead` with the names it cannot place: a third employer, or one not here.
    """
    jobs = form.jobs
    if not jobs.employer or form.compared_with is not None:
        return form
    named = [title for title in (jobs.title, *jobs.more_titles) if title]
    titles: list[str] = []
    employers: list[str] = []
    for name in named:
        if await _is_held(session, Posting.title, singular(plain(name))):
            titles.append(name)
        elif await _is_held(session, Company.name, name.strip()):
            employers.append(name)
        elif jobs.title:
            # A title nothing holds may be misspelt, which is asked about later.
            titles.append(name)
        else:
            raise NotRead((name,))
    if not employers:
        return await _with_both_apart(session, form)
    if len(employers) > 1:
        raise NotRead(tuple(employers))
    update = {"title": titles[0] if titles else None, "more_titles": tuple(titles[1:])}
    kept = form.model_copy(update={"jobs": jobs.model_copy(update=update)})
    return _with_second(kept, jobs.employer, employers[0])


def names_beside(form: CountForm, question: str) -> set[str]:
    """The words joined to an employer of the form: "Acorn and Birch", "Birch or Acorn".

    In "works at Acorn and says", the small letter shows the word is no name. Where the
    employer has a small one too, nothing shows it, and the word is taken for a name.
    """
    text = plain(question)
    capitals = {plain(word) for word in re.findall(r"\b[A-Z][\w'&.+#-]*", question)}
    found: set[str] = set()
    sides = (form.jobs, form.compared_with) if form.compared_with else (form.jobs,)
    for employer in {plain(side.employer) for side in sides if side.employer}:
        at = rf"(?<!\S){re.escape(employer)}(?!\S)"
        for pattern in (rf"{at} {_LISTED} ({_NAME})", rf"({_NAME}) {_LISTED} {at}"):
            beside = re.findall(pattern, text)
            is_told_apart = employer.split()[0] in capitals
            found.update(word for word in beside if word in capitals or not is_told_apart)
    return found - _NOBODY - _CALENDAR


def names_written(form: CountForm, question: str) -> set[str]:
    """The words the owner wrote as names, by their capital letter.

    None where most words have one, as in a heading, for then it says nothing. Nor the
    first letters of a name the form holds in full.
    """
    typed_words = re.findall(r"[A-Za-z][\w'&.+#-]*", question)
    if sum(word[0].isupper() for word in typed_words) * 2 > len(typed_words):
        return set()
    typed = {*re.findall(_CAPITAL, question), *re.findall(_CAPITAL_PAIR, question)}
    found = {part for word in typed for part in re.findall(r"[a-z0-9+#.]+", plain(word))}
    held = [*values_of(form.jobs), *values_of(form.compared_with)]
    found -= _CALENDAR
    return {word for word in found if not any(abbreviates(word, plain(name)) for name in held)}
