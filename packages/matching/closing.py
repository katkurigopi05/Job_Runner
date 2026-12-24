"""When a posting says applications end, read from its own words.

Only a date that directly follows words meaning the end of applying counts.
Between the two, nothing but filler may stand ("is", "on", a weekday, a time),
so a start date, "30 days after" or "at least until" is never read as a
deadline. Anything unclear is `None`: a wrong date here costs an application.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

#: Further ahead than this is a typo or a date about something else.
_MAX_DAYS_AHEAD = 400
#: Filler tokens allowed between the words and the date, whitespace included.
_MAX_FILLERS = 20
#: How far past the date the same sentence is searched for a second one.
_TAIL_CHARS = 160

_LABEL = re.compile(
    r"\b(?:"
    r"applications?\s{1,3}(?:submission\s{1,3})?deadline"
    r"|deadline\s{1,3}(?:to\s{1,3}apply|for\s{1,3}applications?)"
    r"|apply\s{1,3}by"
    r"|applications?\s{1,3}(?:(?:window|period)\s{1,3})?(?:will\s{1,3})?closes?"
    r"|closing\s{1,3}date"
    r"|posting\s{1,3}(?:end|close)\s{1,3}date"
    # "Not accepting applications until" says when they open.
    r"|(?<!not\s)(?<!yet\s)accepting\s{1,3}applications\s{1,3}(?:through|until)"
    r"|applications\s{1,3}(?:(?:are|will\s{1,3}be)\s{1,3})?accepted\s{1,3}(?:through|until)"
    r")\b",
    re.IGNORECASE,
)

_FILLER = re.compile(
    r"\s{1,50}"
    r"|[:,*_()\-\u2013\u2014]"
    r"|<[^<>]{0,200}>"
    r"|&(?:nbsp|\#160);"
    r"|\d{1,2}(?::\d{2}){0,2}\s?(?:[ap]\.m\.|[ap]m\b)"
    r"|\d{1,2}:\d{2}(?!\d)"
    r"|(?:is|are|on|by|at|the|of|for|this|job|role|position|posting|opening|date|end|day"
    r"|through|until|eod|cob|midnight|noon|time|local|eastern|central|mountain|pacific"
    r"|[ecmp][sd]?t|utc|gmt"
    r"|(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?)\b",
    re.IGNORECASE,
)

_MONTH = (
    r"(?P<{0}>jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?"
)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")

_DATE = re.compile(
    r"(?<![\w/])(?:"
    + _MONTH.format("mdy_m")
    + r"\s{0,3}(?P<mdy_d>\d{1,2})(?:st|nd|rd|th)?(?:\s{0,3},\s{0,3}|\s{1,3})(?P<mdy_y>\d{4})"
    r"|(?P<dmy_d>\d{1,2})(?:st|nd|rd|th)?[\s-]{1,3}(?:of\s{1,3})?"
    + _MONTH.format("dmy_m")
    + r"[\s,-]{1,3}(?P<dmy_y>\d{4})"
    r"|(?P<us_m>\d{1,2})/(?P<us_d>\d{1,2})/(?P<us_y>\d{4}|\d{2})"
    r"|(?P<iso_y>\d{4})-(?P<iso_m>\d{2})-(?P<iso_d>\d{2})"
    r")(?![\d/])",
    re.IGNORECASE,
)

_SENTENCE_END = re.compile(r"[.!?;](?=\s|<|$)|\n")
#: Words that give a later date in the sentence a meaning of its own.
_OTHER_LABEL = re.compile(r":(?!\d)|\b(?:start|begin|program|posted|posting)", re.IGNORECASE)


def closing_date(text: str | None, *, seen_on: date) -> date | None:
    """The one day the posting says applications end, or None."""
    if not text:
        return None
    found: set[date] = set()
    for label in _LABEL.finditer(text):
        match = _date_after(text, label.end())
        if match is None:
            continue
        stated = _as_date(match)
        if stated is not None:
            found = found | {stated} | _also_stated(text, match.end())
    if len(found) != 1:
        return None
    (closes,) = found
    return closes if closes <= seen_on + timedelta(days=_MAX_DAYS_AHEAD) else None


def _date_after(text: str, position: int) -> re.Match[str] | None:
    """The date at `position`, stepping over filler and nothing else."""
    for _ in range(_MAX_FILLERS):
        if match := _DATE.match(text, position):
            return match
        filler = _FILLER.match(text, position)
        if filler is None:
            return None
        position = filler.end()
    return None


def _also_stated(text: str, position: int) -> set[date]:
    """Other dates in the rest of the sentence that nothing else explains."""
    tail = text[position : position + _TAIL_CHARS]
    if end := _SENTENCE_END.search(tail):
        tail = tail[: end.start()]
    if other := _OTHER_LABEL.search(tail):
        tail = tail[: other.start()]
    dates = (_as_date(match) for match in _DATE.finditer(tail))
    return {stated for stated in dates if stated is not None}


def _as_date(match: re.Match[str]) -> date | None:
    """The calendar date a match names, or None when there is no such day."""
    form = next(name for name in ("mdy", "dmy", "us", "iso") if match[f"{name}_y"])
    year, month, day = (match[f"{form}_{part}"] for part in "ymd")
    month_number = int(month) if month.isdigit() else _MONTHS.index(month[:3].lower()) + 1
    try:
        return date(int(year) + (2000 if len(year) == 2 else 0), month_number, int(day))
    except ValueError:
        return None
