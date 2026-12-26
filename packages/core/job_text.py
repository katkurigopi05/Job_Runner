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

# A page can be one line of 200,000 digits. So every repeat below has an end, a
# number is looked for only where one starts (`\b`), and a single space is read
# as a space: `_pieces` has evened the text by then.
_ABOUT = r"(?:(?:over|about|around|almost|nearly|under|at least|(?:more|less|fewer) than)\s)?"
_COUNT = rf"{_ABOUT}\b\d[\d,.]{{0,11}}k?\+?"
_AGO = rf"(?:{_COUNT}|an?)\s(?:second|minute|hour|day|week|month|year)s?\sago"
_POSTED = (
    r"(?:this\s(?:job|role|position)\swas\s)?"
    r"(?:re-?)?(?:posted|published|listed|opened|updated)(?:\son)?:?"
)
_PEOPLE = r"(?:people|person|candidates?|others?)"
_THIS_JOB = r"this\s(?:job|role|position|posting|page)"
_APPLIED = (
    r"(?:applied"
    r"|clicked\s(?:on\s)?(?:the\s)?[\"“'‘]?apply(?:\snow)?[\"”'’]?(?:\sbutton)?"
    rf"|started\s(?:an|their|the)\sapplication|(?:saved|bookmarked)\s{_THIS_JOB})"
)
_LATELY = (
    r"(?:so\sfar|today|this\sweek|"
    rf"in\sthe\s(?:last|past)\s(?:{_COUNT}\s)?(?:hour|day|week|month)s?)"
)

_UNIT = r"(?:hour|day|week|month)s?"
#: Whole numbers only, so `_TIME_LEFT` reads every one that counts as a countdown.
_LEFT = rf"{_ABOUT}\b\d{{1,4}}\+?"
_CLOSES = rf"(?:(?:{_THIS_JOB}|(?:the\s)?applications?(?:\swindow)?)\s)?clos(?:es?|ing)"
_CLOSINGS = (
    rf"{_CLOSES}\s(?:in\s(?:{_LEFT}|an?)\s{_UNIT}|today|tomorrow)",
    rf"{_LEFT}\s{_UNIT}\s(?:left|remaining)(?:\sto\sapply)?",
)
_CLOSING = re.compile(rf"\b(?:{'|'.join(_CLOSINGS)})", re.IGNORECASE)
_TIME_LEFT = re.compile(r"\b(\d{1,4}|an?)\+?\s(hour|day|week|month)", re.IGNORECASE)
_HOURS_IN = {"hour": 1, "day": 24, "week": 7 * 24, "month": 30 * 24}

_COUNTERS = (
    rf"(?:{_POSTED}\s)?{_AGO}",
    rf"{_POSTED}\s(?:today|yesterday|just\snow|recently)",
    r"(?:just|recently)\sposted",
    rf"{_COUNT}\sapplicants?(?:\sso\sfar)?",
    rf"(?:applicants|views):?\s{_COUNT}",
    # Never "10 applications" alone: in an IT job those are programs to run.
    rf"{_COUNT}\sapplications?\s(?:received|submitted|so\sfar)",
    rf"{_COUNT}\s(?:{_PEOPLE}\s)?(?:(?:has|have)\s)?(?:already\s)?{_APPLIED}"
    rf"(?:\s(?:to|for)\s{_THIS_JOB})?(?:\s{_LATELY})?",
    r"be\sthe\sfirst\sto\sapply",
    rf"be\s(?:among|one\sof)\sthe\sfirst\s{_COUNT}\sapplicants?",
    rf"{_COUNT}\s(?:(?:job|page|total)\s)?views?",
    rf"(?:{_THIS_JOB}\s(?:was|has\sbeen)\s)?viewed\s{_COUNT}\stimes?",
    rf"{_COUNT}\s{_PEOPLE}\s(?:(?:is|are)\s)?(?:viewing|viewed|looking\sat)\s{_THIS_JOB}",
    *_CLOSINGS,
)
_COUNTER = rf"(?:{'|'.join(_COUNTERS)})"
_ONLY_COUNTERS = re.compile(
    rf"{_COUNTER}(?:(?:\s?[,;]\s?|\sand\s){_COUNTER}){{0,9}}", re.IGNORECASE
)
#: Longer than any statement made of counters alone.
_LONGEST_COUNTER = 200

#: Where a page puts one statement beside another: a dash, the end of a
#: sentence, then a line, a bar or a dot. The first two are made into lines.
_DASH = re.compile(r"[^\S\r\n][-–—]\s")
_SENTENCE_END = re.compile(r"([.!?])\s")
_BETWEEN = re.compile(r"[\r\n|·•]")
_AROUND = " \t()[].,;:!*"


def _pieces(text: str) -> list[str]:
    apart = _SENTENCE_END.sub(r"\1\n", _DASH.sub("\n", text))
    evened = (" ".join(piece.split()) for piece in _BETWEEN.split(apart))
    return [piece for piece in evened if piece]


def _is_counter(piece: str) -> bool:
    statement = piece.strip(_AROUND)
    return len(statement) <= _LONGEST_COUNTER and bool(_ONLY_COUNTERS.fullmatch(statement))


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
    count = 1 if left[1].lower() in ("a", "an") else int(left[1])
    return count, _HOURS_IN[left[2].lower()]


def same_closing(now: Sequence[Sequence[str | int]], then: Sequence[Sequence[str | int]]) -> bool:
    """Whether two readings of a page's countdowns can be of the same deadlines.

    A countdown is rounded to its unit, up or down but the same way each time,
    so two readings of one deadline in one unit are less than that unit apart.
    A deadline brought forward by a single unit is not seen: that is what a
    countdown does by itself. When the unit changes the finer one decides, or
    "1 week" becoming "1 day" would pass as rounding. A page that rounds "9
    days" to "1 week" then costs the owner a second look.
    """
    return len(now) == len(then) and all(
        abs(datetime.fromisoformat(str(at)) - datetime.fromisoformat(str(was)))
        < timedelta(hours=min(int(unit), int(old_unit)))
        for (at, unit), (was, old_unit) in zip(now, then, strict=True)
    )
