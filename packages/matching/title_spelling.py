"""A misspelt title word, set right from the titles in the database.

"Prodct manager" counts nothing. No list of job words is long enough to know
that, and the titles themselves are: a word no title holds is read as the word
one letter away that most of them do. It is only asked about words the reader
does not already know.
"""

from __future__ import annotations

import re

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Company, Posting
from packages.matching.question_vocab import FIELDS, TITLE_NOUNS
from packages.matching.question_words import singular
from packages.matching.slips import one_edit_apart
from packages.matching.stats_schema import StatsRequest

#: Shorter words are one letter from too many others.
_SHORTEST = 5
#: A word this many titles hold is a word, not somebody else's slip.
_COMMON = 3


def _title_words(requests: tuple[StatsRequest, ...]) -> set[str]:
    phrases = [
        phrase
        for request in requests
        for phrase in (request.title, request.exact_title, *request.any_titles)
        if phrase
    ]
    return {word for phrase in phrases for word in re.findall(r"[a-z]+", phrase.casefold())}


async def _common_title_words(session: AsyncSession) -> dict[str, int]:
    """Each word enough open titles hold, counted in the database rather than read from it."""
    word = func.regexp_split_to_table(func.lower(Posting.title), "[^a-z]+").label("word")
    each = select(Posting.id, word).where(Posting.closed_at.is_(None)).distinct().subquery()
    held = func.count().label("held")
    rows = await session.execute(
        select(each.c.word, held).group_by(each.c.word).having(held >= _COMMON)
    )
    return {known: count for known, count in rows if known}


async def title_corrections(
    session: AsyncSession, requests: tuple[StatsRequest, ...]
) -> dict[str, str]:
    """Each asked word no title holds, and the common title word one letter from it."""
    doubtful = {
        word
        for word in _title_words(requests)
        if len(word) >= _SHORTEST and word not in FIELDS and singular(word) not in TITLE_NOUNS
    }
    unknown = set()
    for word in sorted(doubtful):
        # The whole word, as the count matches it: "devop" is not in "DevOps Engineer".
        held = select(Posting.id).where(Posting.title.op("~*")(rf"\m{word}\M")).limit(1)
        if await session.scalar(held) is None:
            unknown.add(word)
    if not unknown:
        return {}
    counts = await _common_title_words(session)
    corrections = {}
    for word in sorted(unknown):
        near = [(count, known) for known, count in counts.items() if one_edit_apart(word, known)]
        if near:
            corrections[word] = max(near)[1]
    return corrections


async def unknown_names(
    session: AsyncSession, requests: tuple[StatsRequest, ...]
) -> tuple[str, ...]:
    """The job titles and employers asked about that hold a word nothing here does."""
    titles = {
        phrase
        for request in requests
        for phrase in (request.title, request.exact_title, *request.any_titles)
        if phrase
    }
    employers = {request.company for request in requests if request.company}
    unknown = []
    for names, column in ((titles, Posting.title), (employers, Company.name)):
        for name in sorted(names):
            if column is Company.name and " and " in name:
                # "Acorn and Birch" may be two employers: only a name held whole is one.
                whole = select(column).where(column.icontains(name, autoescape=True)).limit(1)
                if await session.scalar(whole) is None:
                    unknown.append(name)
                    continue
            for word in re.findall(r"[a-z0-9+#]+", name.casefold()):
                held = select(column).where(column.op("~*")(rf"\m{re.escape(word)}")).limit(1)
                if await session.scalar(held) is None:
                    unknown.append(name)
                    break
    return tuple(unknown)
