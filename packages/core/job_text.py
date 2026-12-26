"""A job page's running counters, which are not part of the job.

"Posted 3 days ago" and "127 applicants" read differently on every load. A
counter is left out only where it stands alone: a line, a sentence, or a piece
between dots, bars or dashes. "Screen 127 applicants a week" is a duty, and one
missed counter costs the owner a second look, where one missed duty would send
an application for a job they did not see.

"Closes in 5 days" is left out as a counter too, and its date is kept beside
the text (`closing_times`), so a deadline that moves is still a change.
"""

import re
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta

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
_APPLIED = (
    r"(?:applied|clicked\s+(?:on\s+)?[\"“'‘]?apply(?:\s+now)?[\"”'’]?"
    rf"|started\s+(?:an|their|the)\s+application|(?:saved|bookmarked)\s+{_THIS_JOB})"
)
_LATELY = (
    r"(?:so\s+far|today|this\s+week|"
    rf"in\s+the\s+(?:last|past)\s+(?:{_COUNT}\s+)?(?:hour|day|week|month)s?)"
)

_UNIT = r"(?:hour|day|week|month)s?"
_CLOSES = rf"(?:(?:{_THIS_JOB}|(?:the\s+)?applications?(?:\s+window)?)\s+)?clos(?:es?|ing)"
_CLOSINGS = (
    rf"{_CLOSES}\s+(?:in\s+(?:{_COUNT}|an?)\s+{_UNIT}|today|tomorrow)",
    rf"{_COUNT}\s+{_UNIT}\s+(?:left|remaining)(?:\s+to\s+apply)?",
)
_CLOSING = re.compile("|".join(_CLOSINGS), re.IGNORECASE)
_TIME_LEFT = re.compile(r"(\d[\d,]*|\ban?)\D*?\s+(hour|day|week|month)", re.IGNORECASE)
_HOURS_IN = {"hour": 1, "day": 24, "week": 7 * 24, "month": 30 * 24}

_COUNTERS = (
    rf"(?:{_POSTED}\s+)?{_AGO}",
    rf"{_POSTED}\s+(?:today|yesterday|just\s+now|recently)",
    r"(?:just|recently)\s+posted",
    rf"{_COUNT}\s+applicants?(?:\s+so\s+far)?",
    rf"(?:applicants|views):?\s+{_COUNT}",
    # Never "10 applications" alone: in an IT job those are programs to run.
    rf"{_COUNT}\s+applications?\s+(?:received|submitted|so\s+far)",
    rf"{_COUNT}\s+(?:{_PEOPLE}\s+)?(?:(?:has|have)\s+)?(?:already\s+)?{_APPLIED}"
    rf"(?:\s+(?:to|for)\s+{_THIS_JOB})?(?:\s+{_LATELY})?",
    r"be\s+the\s+first\s+to\s+apply",
    rf"be\s+(?:among|one\s+of)\s+the\s+first\s+{_COUNT}\s+applicants?",
    rf"{_COUNT}\s+(?:(?:job|page|total)\s+)?views?",
    rf"(?:{_THIS_JOB}\s+(?:was|has\s+been)\s+)?viewed\s+{_COUNT}\s+times?",
    rf"{_COUNT}\s+{_PEOPLE}\s+(?:(?:is|are)\s+)?(?:viewing|viewed|looking\s+at)\s+{_THIS_JOB}",
    *_CLOSINGS,
)
_COUNTER = rf"(?:{'|'.join(_COUNTERS)})"
_ONLY_COUNTERS = re.compile(rf"{_COUNTER}(?:(?:\s*[,;]\s*|\s+and\s+){_COUNTER})*", re.IGNORECASE)

#: Where a page puts one statement beside another.
_BETWEEN = re.compile(r"[\r\n|·•]+|\s[-–—]\s|(?<=[.!?])\s+")
_AROUND = " \t()[].,;:!*"


def _pieces(text: str) -> list[str]:
    evened = (" ".join(piece.split()) for piece in _BETWEEN.split(text))
    return [piece for piece in evened if piece]


def _is_counter(piece: str) -> bool:
    return _ONLY_COUNTERS.fullmatch(piece.strip(_AROUND)) is not None


def without_counters(text: str) -> str:
    """The text with its counters left out and its spacing evened."""
    return " ".join(piece for piece in _pieces(text) if not _is_counter(piece))


def closing_times(texts: Iterable[str | None], now: datetime) -> list[list[str | int]]:
    """When each countdown on the page runs out, with the hours in its unit."""
    found: list[tuple[datetime, int]] = []
    for text in texts:
        for piece in filter(_is_counter, _pieces(text or "")):
            for countdown in _CLOSING.finditer(piece):
                count, unit = _time_left(countdown[0])
                found.append((now + timedelta(hours=count * unit), unit))
    return [[at.isoformat(), unit] for at, unit in sorted(found)]


def _time_left(countdown: str) -> tuple[int, int]:
    left = _TIME_LEFT.search(countdown)
    if left is None:  # "closes today", "closes tomorrow"
        return int(countdown.lower().endswith("tomorrow")), _HOURS_IN["day"]
    count = 1 if left[1].lower() in ("a", "an") else int(left[1].replace(",", ""))
    return count, _HOURS_IN[left[2].lower()]


def same_closing(now: Sequence[Sequence[str | int]], then: Sequence[Sequence[str | int]]) -> bool:
    """Whether two readings of a page's countdowns can be of the same deadlines.

    A countdown is rounded to its unit, up or down but the same way each time,
    so two readings of one deadline are always less than one unit apart. A
    deadline put off by a day or more is therefore seen. One brought forward by
    a single unit is not: that is what a countdown does by itself.
    """
    return len(now) == len(then) and all(
        abs(datetime.fromisoformat(str(at)) - datetime.fromisoformat(str(was)))
        < timedelta(hours=max(int(unit), int(old_unit)))
        for (at, unit), (was, old_unit) in zip(now, then, strict=True)
    )
