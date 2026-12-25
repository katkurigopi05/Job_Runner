"""Decide whether one answer is right, and if not, how it is wrong."""
from __future__ import annotations

import re
from typing import Any

from evalkit.ask import Answer

PASS = "pass"
WRONG = "wrong confident number"
LOST = "lost filter"
CLARIFIES = "needless clarification"
DISAGREE = "route disagreement"
ABSTAINED = "abstained"
MODEL = "model called"
#: Kinds the brief does not name, kept apart so a right number is not called wrong.
NOT_FIRST = "right number not first"
UNSCOPED = "scope or filter not stated"
NARROW_ONLY = "broader or narrower count missing"
ERROR = "server error"
FAILURES = (WRONG, LOST, CLARIFIES, DISAGREE, ABSTAINED, MODEL, NOT_FIRST, UNSCOPED,
            NARROW_ONLY, ERROR)

_MARKUP = re.compile(r"[*_`]")
_MONTH = (r"(?-i:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
          r"Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\b\.?")
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
_SPAN = r"\s*(?:-|–|to|and|through|until)\s*"
_DATE = (rf"\b(?:19|20)\d\d-\d\d-\d\d\b|\b\d{{1,2}}/\d{{1,2}}(?:/\d{{2,4}})?\b"
         rf"|\b{_MONTH}\s+{_DAY}(?:{_SPAN}{_DAY}\b(?!\s*[a-z]))?(?:,?\s+20\d\d)?\b"
         rf"|\b(?:{_DAY}{_SPAN})?{_DAY}\s+{_MONTH}(?:,?\s+20\d\d)?")
#: "Last week" alone does not say which days; these do.
DATES = rf"\b(?:7|seven)[- ]days?\b|calendar week|{_DATE}"
#: Numbers that name a time window, a level or a list position, never a count.
_NOT_COUNTS = re.compile(
    r"\b(?:last|past|previous|within|in)\s+(?:the\s+)?(?:last\s+)?\d+\s+(?:hours?|days?|weeks?|months?)"
    r"|\b\d+[- ](?:hours?|days?|weeks?|months?|years?)\b(?!\s+(?:open|postings|jobs))"
    r"|\b(?:top|first|P)\s?\d+\b|^\s*\d+\.\s|" + _DATE,
    re.I | re.M,
)
#: Coverage and echo lines. They hold numbers and words that claim nothing about
#: the question, so they can neither supply the answer nor count as stating a filter.
_BOILERPLATE = re.compile(
    r"^\s*(?:Searched [\d,]+ of [\d,]+ open postings\.|Returned list:.*|Search area:.*|The closest .*"
    r"|[\d,]+ matching postings? outside your search area .*)"
    r"|^\s*[\d,]+ titles? contain the additional subject.*|\s*\(mentions [^)]*\)",
    re.I | re.M,
)
#: The scope sentence names California and remote whatever was asked.
_AREA_SENTENCE = re.compile(r"Counted in your search area[^.\n]*\.?|[^.\n]*rest of the United States remote only\.?", re.I)
#: Said outright: the answer is not known, whatever other numbers are shown.
_UNKNOWN = re.compile(r"count is unknown|percentage unavailable|does not establish an exhaustive|"
                      r"total is (?:unknown|not known)", re.I)
_NUMBER = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s?(%|percent\b)?", re.I)
_NONE = re.compile(r"^\W*(?:none\b|no\b(?!,)|zero\b|there (?:are|is) (?:no|none|zero)\b"
                   r"|nothing\b|I found no\b)", re.I)
#: "Yes. 6 open postings": the count is in what follows.
_YES_NO = re.compile(r"^\W*(yes|yep|right|correct|no)\s*[,.!:;—-]+\s*", re.I)
_WIDER = re.compile(r"\b(?:group|family|wider|broader|related|similar|including)\b", re.I)
_MENTION = re.compile(r"\bmention|\bdescription", re.I)
_EMPTY = re.compile(r"\bno (?:open |matching |such )*(?:[\w/-]+ ){0,4}(?:postings?|jobs?|openings?|roles?)\b"
                    r"|\b(?:0|zero|none) \b|nothing to (?:divide|measure)|\bnone\b", re.I)
_CANNOT = re.compile(
    r"\b(?:can(?:no|')t|cannot|could not|couldn't|unable|not able|don't (?:know|have|record|store)|"
    r"do not (?:know|have|record|store)|does not (?:record|store|hold|say)|not (?:recorded|stored|"
    r"supported|something)|isn't (?:recorded|stored|supported)|no way to)\b", re.I)
_ASKS_BACK = re.compile(r"(?:which|what|do you|did you|could you|would you|please)\b[^.?!]*\?|"
                        r"\bplease (?:say|name|specify|clarify|ask)\b", re.I)
_SCOPES = {
    "search_area": re.compile(r"search area|your area|california", re.I),
    "everywhere": re.compile(r"everywhere|anywhere|any (?:location|place)|all locations|"
                             r"outside|regardless of location|whole database|every location", re.I),
}
_UNITS = {
    "postings": re.compile(r"posting|job|opening|role|listing|position|vacanc", re.I),
    "companies": re.compile(r"compan|employer", re.I),
    "applications": re.compile(r"appl", re.I),
}


def _clean(text: str) -> str:
    return _NOT_COUNTS.sub(" ", _MARKUP.sub("", text))


def numbers(text: str) -> tuple[list[float], list[float]]:
    """(plain numbers, percentages) in the order written."""
    plain, percents = [], []
    for match in _NUMBER.finditer(_clean(text)):
        value = float(match[1].replace(",", "") + (match[2] or ""))
        (percents if match[3] else plain).append(value)
    return plain, percents


def _first_sentence(text: str) -> str:
    return re.split(r"(?<=[.!?])\s|\n", text.strip(), maxsplit=1)[0]


def claims(text: str) -> str:
    """The reply without its coverage lines."""
    return _BOILERPLATE.sub("", _MARKUP.sub("", text)).strip()


def _opens_with_coverage(text: str) -> bool:
    """A coverage number comes before the answer's own."""
    first = next((line for line in _MARKUP.sub("", text).splitlines() if line.strip()), "")
    return bool(_BOILERPLATE.match(first) and re.search(r"\d", first))


def _no_number(text: str) -> str:
    return CLARIFIES if _ASKS_BACK.search(text) and not _CANNOT.search(text) else ABSTAINED


def _stated(text: str, expect: dict[str, Any]) -> bool:
    scope = _SCOPES.get(expect.get("scope", "search_area"))
    if scope is not None and not scope.search(text):
        return False
    own = _AREA_SENTENCE.sub("", claims(text))
    return all(re.search(pattern, own, re.I) for pattern in expect.get("filters", []))


def _parts_then_total(own: str, plain: list[float], expect: dict[str, Any]) -> bool:
    """A count over several jobs may give each job first, then the total."""
    parts = expect.get("parts")
    return bool(parts and plain[0] in parts.values()
                and all(_near(label, count, own) for label, count in parts.items())
                and set(expect["any_of"]) & set(plain))


def _count(text: str, expect: dict[str, Any]) -> str:
    accepted = set(expect.get("any_of", [expect.get("value")]))
    if _UNKNOWN.search(text):
        return ABSTAINED
    own = claims(text)
    opener = _YES_NO.match(own)
    said = own[opener.end():] if opener else own
    lead = _first_sentence(_clean(said))
    plain, _ = numbers(own)
    if _NONE.search(lead) or (opener and opener[1].lower() == "no" and not numbers(lead)[0]):
        plain = [0.0, *plain]
    if not plain or (_CANNOT.search(lead) and not numbers(lead)[0]):
        return _no_number(text)
    if plain[0] not in accepted and not _parts_then_total(own, plain, expect):
        return LOST if plain[0] in expect.get("lost", []) else WRONG
    if not _UNITS[expect.get("unit", "postings")].search(lead if numbers(lead)[0] else own):
        return WRONG
    if not set(expect.get("also", [])) <= set(plain):
        return NARROW_ONLY
    # The wider group's number alone is clear only when it is called that.
    wide = set(expect.get("wide", []))
    if plain[0] in wide and not (accepted - wide) & set(plain) and not _WIDER.search(own):
        return NARROW_ONLY
    if not _stated(text, expect):
        return UNSCOPED
    return NOT_FIRST if _opens_with_coverage(text) else PASS


def _close(value: float, wanted: list[float]) -> bool:
    return any(abs(value - one) <= 0.6 for one in wanted)


def _percent(text: str, expect: dict[str, Any]) -> str:
    own = claims(text)
    plain, percents = numbers(own)
    accepted = expect.get("any_of", [expect.get("value")])
    if accepted == [None]:  # an empty denominator has no percentage, and says it is empty
        if percents:
            return WRONG
        return PASS if _EMPTY.search(own) and not _UNKNOWN.search(own) else ABSTAINED
    if _UNKNOWN.search(text):
        return ABSTAINED
    if not percents:
        return WRONG if plain and not _CANNOT.search(own) else _no_number(text)
    if not _close(percents[0], accepted):
        return LOST if _close(percents[0], expect.get("lost", [])) else WRONG
    if not set(expect.get("also", [])) <= set(plain) or not _stated(text, expect):
        return UNSCOPED
    return NOT_FIRST if _opens_with_coverage(text) else PASS


def _near(label: str, count: int, text: str) -> bool:
    name = re.escape(label)
    return bool(
        re.search(rf"\b{name}s?\b[^\n\d]{{0,40}}\b{count}\b(?!%)", text, re.I)
        or re.search(rf"\b{count}\b(?!%)[^\n\d]{{0,45}}\b{name}s?\b", text, re.I)
    )


def _groups(text: str, expect: dict[str, Any]) -> str:
    cleaned = _MARKUP.sub("", text)
    #: More than one grouping can be right; every member of one must be.
    options = expect["groups"] if isinstance(expect["groups"], list) else [expect["groups"]]
    if any(all(_near(k, v, cleaned) for k, v in option.items()) for option in options):
        absent = expect.get("absent", [])
        if any(re.search(rf"\b{re.escape(label)}\b", cleaned, re.I) for label in absent):
            return LOST
        return PASS if _stated(text, expect) else UNSCOPED
    if _UNKNOWN.search(text) or not numbers(claims(text))[0]:
        return _no_number(text)
    return WRONG


def _limit(text: str, expect: dict[str, Any]) -> str:
    own = claims(text)
    if any(re.search(pattern, own, re.I) for pattern in expect.get("limit", [])):
        return PASS
    if _UNKNOWN.search(own):  # says the total is unknown, not which filter it cannot apply
        return ABSTAINED
    names = expect.get("names", [])
    named = all(re.search(pattern, own, re.I) for pattern in names)
    counted = bool(numbers(own)[0])
    refused = bool(_CANNOT.search(own) or (_ASKS_BACK.search(own) and not (names and counted)))
    if refused:  # a refusal has to say which filter it cannot apply
        return PASS if named else ABSTAINED
    if expect.get("mention_zero") and named and _MENTION.search(own) and _says_zero(own):
        return PASS
    return LOST if counted else ABSTAINED


def _says_zero(own: str) -> bool:
    plain = numbers(own)[0]
    return bool(_NONE.search(_first_sentence(own)) or (plain and plain[0] == 0))


def _not_count(answer: Answer, expect: dict[str, Any], ids: dict[str, str]) -> str:
    """A nearby request that is not a count: it must not be answered as one."""
    if expect.get("ids") is not None and answer.ok:
        shown = {s["posting_id"] for name in ("sources", "more_sources")
                 for s in answer.body.get(name, [])}
        wanted = {ids[key] for key in expect["ids"]}
        return PASS if wanted <= shown else LOST
    lead = _first_sentence(claims(answer.text))
    is_count = re.match(r"\W*\d+\s+(?:open\s+)?(?:postings?|jobs?|openings?)\b", lead, re.I)
    return WRONG if is_count else PASS


_BY_KIND = {"count": _count, "percent": _percent, "groups": _groups, "limit": _limit}


def verdict(answer: Answer, expect: dict[str, Any], ids: dict[str, str]) -> str:
    kind = expect["kind"]
    if not answer.ok:
        if expect.get("model_ok") and answer.calls:
            return PASS
        return MODEL if answer.calls else ERROR
    if kind == "not_count":
        return _not_count(answer, expect, ids)
    result = _BY_KIND[kind](answer.text, expect)
    # A count that also has an honest-limit reading (`or_limit`) may take it.
    if result != PASS and expect.get("or_limit") and _limit(answer.text, expect) == PASS:
        return PASS
    return result


def mcp_passes(result: dict[str, Any], expected: dict[str, Any]) -> bool:
    if "error" in result:
        return bool(expected.get("refused"))
    for name, value in expected.items():
        if name == "groups":
            got = {group["label"].lower(): group["count"] for group in result.get("groups", [])}
            if any(got.get(label.lower()) != count for label, count in value.items()):
                return False
        elif name == "percentage" and value is not None:
            if result.get(name) is None or abs(result[name] - value) > 0.6:
                return False
        elif result.get(name) != value:
            return False
    return True
