"""A job page's running counters, which are not part of the job.

"Posted 3 days ago" and "127 applicants" read differently on every load. A
counter is left out only where it stands alone: a line, a sentence, or a piece
between dots, bars or dashes. "Screen 127 applicants a week" is a duty, and one
missed counter costs the owner a second look, where one missed duty would send
an application for a job they did not see.
"""

import re

_COUNT = (
    r"(?:(?:over|about|around|almost|nearly|under|at least|(?:more|less|fewer) than)\s+)?"
    r"\d[\d,.]*k?\+?"
)
_AGO = rf"(?:{_COUNT}|an?)\s+(?:second|minute|hour|day|week|month|year)s?\s+ago"
_POSTED = (
    r"(?:this\s+(?:job|role|position)\s+was\s+)?"
    r"(?:re-?)?(?:posted|published|listed|opened|updated)(?:\s+on)?:?"
)
_PEOPLE = r"(?:people|person|candidates?|others?)"
_THIS_JOB = r"this\s+(?:job|role|position|posting|page)"

_COUNTERS = (
    rf"(?:{_POSTED}\s+)?{_AGO}",
    rf"{_POSTED}\s+(?:today|yesterday|just\s+now|recently)",
    r"(?:just|recently)\s+posted",
    rf"{_COUNT}\s+applicants?(?:\s+so\s+far)?",
    rf"(?:applicants|views):?\s+{_COUNT}",
    # Never "10 applications" alone: in an IT job those are programs to run.
    rf"{_COUNT}\s+applications?\s+(?:received|submitted|so\s+far)",
    rf"{_COUNT}\s+(?:{_PEOPLE}\s+)?(?:(?:has|have)\s+)?(?:already\s+)?applied",
    r"be\s+the\s+first\s+to\s+apply",
    rf"be\s+(?:among|one\s+of)\s+the\s+first\s+{_COUNT}\s+applicants?",
    rf"{_COUNT}\s+(?:(?:job|page|total)\s+)?views?",
    rf"(?:{_THIS_JOB}\s+(?:was|has\s+been)\s+)?viewed\s+{_COUNT}\s+times?",
    rf"{_COUNT}\s+{_PEOPLE}\s+(?:(?:is|are)\s+)?(?:viewing|viewed|looking\s+at)\s+{_THIS_JOB}",
    rf"(?:clos(?:es|ing)|applications?\s+closes?)\s+in\s+{_COUNT}\s+(?:hour|day|week|month)s?",
    rf"{_COUNT}\s+(?:hour|day|week)s?\s+(?:left|remaining)(?:\s+to\s+apply)?",
)
_COUNTER = rf"(?:{'|'.join(_COUNTERS)})"
_ONLY_COUNTERS = re.compile(rf"{_COUNTER}(?:(?:\s*[,;]\s*|\s+and\s+){_COUNTER})*", re.IGNORECASE)

#: Where a page puts one statement beside another.
_BETWEEN = re.compile(r"[\r\n|·•]+|\s[-–—]\s|(?<=[.!?])\s+")
_AROUND = " \t()[].,;:!*"


def without_counters(text: str) -> str:
    """The text with its counters left out and its spacing evened."""
    pieces = (" ".join(piece.split()) for piece in _BETWEEN.split(text))
    return " ".join(
        piece for piece in pieces if piece and not _ONLY_COUNTERS.fullmatch(piece.strip(_AROUND))
    )
