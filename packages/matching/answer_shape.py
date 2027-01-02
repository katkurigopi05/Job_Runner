"""The part of a question that says how to answer, not which jobs to find.

"Find two machine learning engineer jobs in California and say in one sentence
each what they need" asks for two jobs and a sentence on each. On 2027-01-01
"two", "one", "sentence", "each" and "they" were read as what the jobs should be
about: postings whose text says "sentence" came first, and eight were shown.

Phrases rather than words, because "sentence transformers" is a tool and "two
years" is a requirement.
"""

from __future__ import annotations

import re

NUMBER_WORDS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}
_N = rf"(?P<n>\d{{1,2}}|{'|'.join(NUMBER_WORDS)})"
_JOB_NOUN = r"(?:jobs?|roles?|positions?|openings?|postings?|vacanc(?:y|ies)|matches)"
#: A number of these is about the job or its length of time, never how many jobs.
_NOT_A_COUNT = (
    r"(?!\s*(?:\+|-|–|%|percent|years?|yrs?|months?|weeks?|days?|hours?|k\b|of\b|or\s+more|plus\b))"
)

#: "in one sentence each", "with two short bullets per job", "in a few words",
#: ", one line each".
_ANSWER_FORMAT = re.compile(
    rf"(?:\b(?:in|with|using|as)|[,;:–—-])\s+(?:just\s+|only\s+|about\s+)?"
    rf"(?:an?|a\s+few|a\s+couple\s+of|\d{{1,3}}|{'|'.join(NUMBER_WORDS)})\s+"
    r"(?:(?:short|brief|simple|plain|single|quick)\s+)*"
    r"(?:sentences?|lines?|words?|bullets?(?:\s+points?)?|paragraphs?|summary|list|table)\b"
    r"(?:\s+(?:or\s+less|each|for\s+each|per\s+\w+))?",
    re.IGNORECASE,
)
#: "find two", "show me the top 5", "give me three".
_ASKED_FOR = re.compile(
    r"\b(?:find|show|give|list|get|pick|suggest|name|tell|recommend|choose)\s+(?:me\s+|us\s+)?"
    rf"(?:the\s+|my\s+)?(?:(?:top|best|first|closest|newest|latest)\s+)?{_N}\b{_NOT_A_COUNT}",
    re.IGNORECASE,
)
_TOP = re.compile(
    rf"\b(?:top|best|first|closest|newest|latest)\s+{_N}\b{_NOT_A_COUNT}", re.IGNORECASE
)
#: "I want two backend jobs". Only after a word that asks: "One Man Plant
#: Building Engineer jobs" and "Account Executive 4 jobs" are titles.
_WANTED = re.compile(
    rf"\b(?:want|need|like|see|for)\s+(?:just\s+|only\s+)?{_N}\b{_NOT_A_COUNT}"
    rf"(?=(?:\s+[\w/+#.-]+){{0,4}}?\s+{_JOB_NOUN}\b)",
    re.IGNORECASE,
)
_COUNTS = (_ASKED_FOR, _TOP, _WANTED)


#: A question whose answer is words about each job, not a list or a number.
_ASKS_FOR_WORDS = re.compile(
    r"\b(?:explain|describe|summari[sz]e|compare|briefly)\b"
    r"|\b(?:say|tell\s+me)\s+(?:what|why|how)\b"
    r"|\bwhat\s+(?:do|does|would|will|are|is)\b[^?.!]*\b(?:needs?|require[sd]?|wants?|expect(?:s|ed)?"
    r"|ask(?:s|ing)?\s+for|look(?:s|ing)?\s+for|do|doing|involves?|like)\s*(?:[?.!,;]|$|and\b|there\b)",
    re.IGNORECASE,
)


def asks_for_words(question: str) -> bool:
    """Whether the question wants something said about each job it finds."""
    return bool(
        asked_number(question)
        or _ANSWER_FORMAT.search(question)
        or _ASKS_FOR_WORDS.search(question)
    )


def asked_number(question: str) -> int | None:
    """How many jobs the question asks for, or None when it does not say."""
    plain = _ANSWER_FORMAT.sub(" ", question)
    for pattern in _COUNTS:
        if found := pattern.search(plain):
            said = found.group("n").lower()
            return NUMBER_WORDS.get(said) or int(said) or None
    return None


def without_answer_shape(question: str) -> str:
    """`question` without how to answer it and how many jobs to give."""
    plain = _ANSWER_FORMAT.sub(" ", question)
    for pattern in _COUNTS:
        plain = pattern.sub(" ", plain)
    return plain
