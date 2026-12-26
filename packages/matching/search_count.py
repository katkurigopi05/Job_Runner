"""A count the rules have no filter for, handed to the search in the words it reads."""

from __future__ import annotations

import re

from packages.matching.question_vocab import POSTINGS, USES
from packages.matching.question_words import Asks, read
from packages.matching.skill_vocab import normalize_skill

_ASKED_POLITELY = (
    r"^(?:(?:do you know|any idea|can you (?:tell me|say)|could you (?:tell me|say)|i wonder"
    r"|i want to know|tell me|please) )+"
)

#: "How many jobs with …", "how many jobs build …": one thing, said straight after the noun.
#: What the owner would like or could do is not in a posting's words.
_COUNTS_WHAT_FOLLOWS = re.compile(
    rf"how many (?:open )?(?:job )?{POSTINGS} "
    r"(?!.*\b(?:would|could|should|might|may|can|i|i'd|me|my|we|us|our)\b)\w"
)


def _is_plainly_asked(said: str, rest: tuple[str, ...]) -> bool:
    """One thing asked about, named as such: a skill, a benefit, what a job "needs"."""
    named = [words for words in rest if words != "percentage"]
    if len(named) != 1:
        return False
    return bool(
        re.match(USES, f"{named[0]} ")
        or normalize_skill(named[0])
        or _COUNTS_WHAT_FOLLOWS.match(said)
    )


def search_count(question: str, *, is_plain: bool = False) -> str | None:
    """A count the search has to answer (a skill, a benefit), in the words it reads.

    `is_plain` leaves out a question with more in it than that one thing, which the
    search would look for word by word: "I might move to Denver. How many jobs?".
    """
    reading = read(question)
    if reading.asks is not Asks.COUNT or not reading.rest or reading.refers_back:
        return None
    if not reading.names_postings or reading.narrows:
        return None
    said = f"how many {re.sub(_ASKED_POLITELY, '', reading.said)}"
    if is_plain and not _is_plainly_asked(said, tuple(reading.rest)):
        return None
    return said
