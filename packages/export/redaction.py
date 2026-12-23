"""Match saved private values in the text fields of an application export."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from packages.export.canonical import canonical

if TYPE_CHECKING:
    from packages.export.job_folder import PrivateContact, PrivateDetails

Patterns = tuple[re.Pattern[str], ...]

_REDACTED = "[redacted]"
#: Stands in for a redaction in the final check. No pattern reads across it.
_WALL = "\0"
_NUMBER = re.compile(r"[+-]?(?:\d+(?:[.,]\d+)*|\.\d+)(?:e[+-]?\d+)?", re.IGNORECASE)
_AMOUNT = re.compile(r"(?<![\w.,])(\d{1,3}(?:[, ]\d{3})+|\d+)(?:\.(\d{1,3}))?\s?(k)?(?![^\W_])")
_CURRENCY = r"(?:usd|cad|aud|eur|gbp|inr)"
_STREET_NUMBER = re.compile(r"^(?:\d+[a-z]?\b|p\.?\s*o\.?\s+box\s+\d+)")
_STREET_TYPE = (
    r"(?:street|st|avenue|ave|road|rd|lane|ln|drive|dr|court|ct|boulevard|blvd|place|pl|way"
    r"|terrace|ter|circle|cir|parkway|pkwy|highway|hwy)"
)
_STREET = re.compile(rf"^(\d+[a-z]?(?:\W+\w+){{1,4}}?)\W+{_STREET_TYPE}\b")
_ZIP = re.compile(r"\b\d{5}(?:-\d{4})?$")
_EMAIL = re.compile(r"[^\s@<>()\[\],;:\"]+@[\w-]+(?:\.[\w-]+)+")
_PHONE = re.compile(r"\+?\d[\d\s().-]{8,}\d")
_LINK_HOST = r"(?:[\w-]+\.)+[a-z]{2,}"
_LINK_REST = r"/?(?:[?#][^\s<>\0]*)?"
_CODE_HOSTS = {"github.com", "gitlab.com", "bitbucket.org"}
#: An id this application made. Three letters of a name can turn up inside one.
_GENERATED_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|[0-9a-f]{64}")

#: Between two words of a value: spaces, punctuation or a new line.
_GAP = r"(?:[^\w\0]|_)+"
#: Between two digits. The letters are the dashes of other alphabets.
_DIGIT_GAP = r"(?:[^\w\0]|[_ー一ـ\u1173])*"
#: Inside a word that a narrow column or a PDF broke in two.
_BREAK = r"(?:-?[^\S\n]{0,8}\n\s{0,8})?"
_MIN_BROKEN, _MAX_BROKEN = 6, 200
#: Shorter words also occur inside ids and other words, so digits end them too.
_MIN_BESIDE_DIGITS = 5
_MIN_NUMBER = 6
_MIN_FREE_AMOUNT = 10_000


class ExportRefused(ValueError):
    """A private value is still in the text. The message never quotes it."""


def is_saved_answer(value: str) -> bool:
    value = value.strip()
    return (
        len(value) >= 5
        and value.casefold() not in {"yes", "no", "true", "false"}
        and _NUMBER.fullmatch(value) is None
    )


def _is_uncased(char: str) -> bool:
    """A letter of a script such as Chinese, where words are not set apart."""
    return char.isalpha() and char.upper() == char.lower()


def _bounded(pattern: str, value: str) -> str:
    """Keep the match from starting or ending inside a longer word."""
    beside_digits = r"[^\W\d_]" if len(value) >= _MIN_BESIDE_DIGITS else r"[^\W_]"

    def edge(char: str) -> str | None:
        if not char.isalnum() or _is_uncased(char):
            return None
        return r"[^\W_]" if char.isdigit() else beside_digits

    before, after = edge(value[0]), edge(value[-1])
    return (f"(?<!{before})" if before else "") + pattern + (f"(?!{after})" if after else "")


def _spelled(value: str) -> str:
    """The value's own characters, whole or broken over two lines."""
    is_breakable = _MIN_BROKEN <= len(value) <= _MAX_BROKEN
    return _GAP.join(
        (_BREAK if is_breakable else "").join(map(re.escape, word)) for word in value.split()
    )


def _literal(value: str) -> Iterator[str]:
    if value := canonical(value).text.strip():
        yield _bounded(_spelled(value), value)


def _name(value: str, *, public: bool) -> Iterator[str]:
    yield from _literal(value)
    words = re.findall(r"[^\W_]+", canonical(value).text)
    if len(words) >= 2:
        gap = _GAP if sum(map(len, words)) < _MIN_BROKEN else rf"(?:{_GAP})?"
        for order in (words, [words[-1], *words[:-1]], [words[0], words[-1]]):
            yield _bounded(gap.join(map(_spelled, order)), "".join(order))
    if not public:
        for word in words:
            if len(word) >= 3 or (len(word) == 2 and _is_uncased(word[0])):
                yield from _literal(word)


def _email(value: str) -> Iterator[str]:
    """The address, with whatever tag was or was not saved after its `+`."""
    value = canonical(value).text.strip()
    mailbox, _, domain = value.rpartition("@")
    mailbox = mailbox.split("+", 1)[0]
    if not mailbox or not domain:
        yield from _literal(value)
        return
    tag = r"(?:\+[^@<>\0]{0,80})?"
    at = r"\s*(?:@|[\[(]\s*at\s*[\])])\s*"
    yield _bounded(rf"{_spelled(mailbox)}{_BREAK}{tag}{at}{_spelled(domain)}", value)


def _phone(value: str) -> Iterator[str]:
    value = canonical(value).text.strip()
    yield from _literal(value)
    digits = re.sub(r"\D", "", value)
    if len(digits) < _MIN_NUMBER:
        return
    is_us = len(digits) == 10 and value[0] != "+" or len(digits) == 11 and digits[0] == "1"
    # A number is often written without its country, and abroad with a 0 instead.
    kept, dialled = (10, 3) if is_us else (8, 7)
    prefix = rf"(?:\d{_DIGIT_GAP}){{0,{dialled}}}"
    yield rf"(?<!\d)[+(]{{0,2}}{prefix}\(?{_DIGIT_GAP.join(digits[-kept:])}(?!\d)"


def _account(host: str, path: str) -> str:
    segments = [segment for segment in path.split("/") if segment]
    if not segments:
        return ""
    return (segments[0] if host in _CODE_HOSTS else segments[-1]).lstrip("@~")


def _links(value: str, *, public: bool) -> Iterator[str]:
    value = canonical(value).text.strip()
    if "@" in value and "/" not in value:
        yield from _email(value.removeprefix("mailto:"))
        return
    yield from _literal(value)
    try:
        link = urlsplit(value if "://" in value else f"//{value}")
    except ValueError:
        return
    host = link.netloc.removeprefix("www.")
    if not host:
        return
    prefix = r"(?:https?://)?(?:www\.)?"
    whole = host + link.path.rstrip("/")
    yield rf"(?<![^\W_]){prefix}{_spelled(whole)}(?![^\W_]){_LINK_REST}"
    account = _account(host, link.path)
    if not account:
        return
    spelled = _spelled(account)
    outside = r"(?<![\w.-])"
    yield (
        rf"{outside}{prefix}{_LINK_HOST}(?:/[^/\s?#<>\0]+)*/{_BREAK}[@~]?{spelled}"
        rf"(?![^\W_]){_LINK_REST}"
    )
    if len(account) >= 4:
        yield rf"{outside}{prefix}{spelled}\.{_LINK_HOST}(?:/[^\s<>\0]*)?"
    if not public:
        yield from _literal(account)


def _address(value: str, *, public: bool) -> Iterator[str]:
    value = canonical(value).text
    parts = [part.strip() for part in value.split(",") if part.strip()]
    if not parts:
        return
    if not public or _STREET_NUMBER.match(parts[0]):
        yield from _literal(value)
        yield from _literal(parts[0])
    if street := _STREET.match(parts[0]):
        yield rf"{_bounded(_spelled(street[1]), street[1])}(?:{_GAP}{_STREET_TYPE}\b\.?)?"
    if public:
        return
    for part in parts:
        if len(part) >= 4:
            yield from _literal(part)
    if code := _ZIP.search(value.strip()):
        yield from _literal(code[0])
    locality = parts[:-1] if _ZIP.fullmatch(parts[-1]) else parts
    if len(locality) >= 2:
        state = _ZIP.sub("", locality[-1]).strip()
        if state:
            yield _bounded(rf"{_spelled(locality[-2])}{_GAP}{_spelled(state)}", "".join(locality))


def _amount(whole: str, fraction: str | None, *, is_thousands: bool) -> Iterator[str]:
    whole = re.sub(r"\D", "", whole)
    if is_thousands:
        whole, fraction = whole + (fraction or "").ljust(3, "0"), None
    whole = whole.lstrip("0") or "0"
    groups = re.sub(r"(?<=\d)(?=(?:\d{3})+$)", ",", whole).split(",")
    before = rf"(?<![^\W_])(?<!\d[.,])(?:{_CURRENCY}\s?)?\$?"
    cents = re.escape("." + fraction) if fraction else r"(?:\.0{1,2})?"
    grouped = r"[,.'\s]?".join(groups)
    yield rf"{before}{grouped}{cents}(?:\s?{_CURRENCY})?(?![.,]?\d)(?![^\W_])"
    if not fraction and len(whole) >= 4:
        tail = whole[-3:].rstrip("0")
        short = re.escape(whole[:-3] + ("." + tail if tail else ""))
        rest_of_range = r"(?=\s?-\s?\$?\d+(?:\.\d+)?\s?k(?![^\W_]))"
        yield rf"{before}{short}(?:\s?(?:k|thousand)(?![^\W_])|{rest_of_range})"


def _salary(value: str) -> Iterator[str]:
    value = canonical(value).text.strip()
    if is_saved_answer(value):
        yield from _literal(value)
    is_alone = _AMOUNT.fullmatch(value.removeprefix("$")) is not None
    found = [match.groups() for match in _AMOUNT.finditer(value)]
    has_thousands = any(suffix for _, _, suffix in found)
    for whole, fraction, suffix in found:
        size = int(re.sub(r"\D", "", whole))
        is_thousands = bool(suffix) or (has_thousands and size < 1000)
        if is_alone or is_thousands or size >= _MIN_FREE_AMOUNT:
            yield from _amount(whole, fraction, is_thousands=is_thousands)


def _answer(value: str) -> Iterator[str]:
    """A saved answer can itself be an address, a link or a number."""
    value = canonical(value).text.strip()
    if _EMAIL.fullmatch(value):
        yield from _email(value)
    elif "://" in value and len(value.split()) == 1:
        yield from _links(value, public=False)
    elif re.fullmatch(r"[\d\W_]+", value) and len(re.sub(r"\D", "", value)) >= _MIN_NUMBER:
        yield from _phone(value)
    elif is_saved_answer(value):
        yield from _literal(value)


def _mail(value: str) -> Iterator[str]:
    yield from _literal(value)
    text = canonical(value).text
    for address in _EMAIL.findall(text):
        yield from _email(address)
    for number in _PHONE.findall(text):
        yield from _phone(number)


def _contact_patterns(contact: PrivateContact, *, public: bool) -> Iterator[str]:
    if contact.name:
        yield from _name(contact.name, public=public)
    if contact.email:
        yield from _email(contact.email)
    if contact.phone:
        yield from _phone(contact.phone)
    if contact.address:
        yield from _address(contact.address, public=public)
    for link in contact.profile_links:
        if link.strip():
            yield from _links(link, public=public)


def _patterns(private: PrivateDetails, *, public: bool) -> Iterator[str]:
    for contact in (private, *private.additional_contacts):
        yield from _contact_patterns(contact, public=public)
    if private.reply_alias:
        yield from _email(private.reply_alias)
    if public:
        return
    for salary in private.salary_answers:
        yield from _salary(salary)
    for value in (*private.work_authorization_answers, *private.other_values):
        yield from _answer(value)
    for value in private.recruiter_mail:
        yield from _mail(value)


def pattern_for(private: PrivateDetails, *, public: bool) -> Patterns:
    """One pattern for each spelling, to be matched against canonical text."""
    return tuple(re.compile(pattern) for pattern in sorted(set(_patterns(private, public=public))))


def _spans(patterns: Patterns, value: str) -> Iterable[tuple[int, int]]:
    """Where the private values are in `value`, joined where they touch."""
    text, starts, ends = canonical(value)
    found = sorted(
        (
            starts[match.start()],
            # Up to the next character kept, so a trailing accent goes as well.
            max(ends[match.end() - 1], (*starts[match.end() : match.end() + 1], len(value))[0]),
        )
        for pattern in patterns
        for match in pattern.finditer(text)
        if match.group()
    )
    joined: list[tuple[int, int]] = []
    for start, end in found:
        if joined and start <= joined[-1][1]:
            joined[-1] = (joined[-1][0], max(end, joined[-1][1]))
        else:
            joined.append((start, end))
    return joined


class RedactedFields:
    """Keep the dynamic fields separate from structural text for final verification."""

    def __init__(self, filename: str, patterns: Patterns | None) -> None:
        self.filename = filename
        self.patterns = patterns
        self.values: list[str] = []

    def text(self, value: str) -> str:
        if self.patterns is None or _GENERATED_ID.fullmatch(value):
            return value
        pieces, last = [], 0
        for start, end in _spans(self.patterns, value):
            pieces += [value[last:start], _REDACTED]
            last = end
        result = "".join(pieces) + value[last:]
        self.values.append(result)
        return result

    def json(self, value: object) -> object:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.json(item) for item in value]
        if isinstance(value, dict):
            return {key: self.json(item) for key, item in value.items()}
        return value

    def check(self) -> None:
        """Read what is left again, decoding further than `text` does."""
        for value in self.values:
            once = canonical(value.replace(_REDACTED, _WALL)).text
            for text in (once, canonical(once).text):
                if any(pattern.search(text) for pattern in self.patterns or ()):
                    raise ExportRefused(
                        f"Export refused because {self.filename} contains a known private value"
                    )
