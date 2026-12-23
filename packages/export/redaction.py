"""Match saved private values in the text fields of an application export."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from packages.export.canonical import Canonical, canonical
from packages.export.spellings import ORDINARY_WORDS, STREET_ENDINGS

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
_STREET_TYPE = rf"(?:{'|'.join(STREET_ENDINGS)})"
#: Up to the last ending, so "Park View Road" is not cut at "View".
_STREET = re.compile(rf"^(\d+[a-z]?(?:\W+\w+){{1,4}})\W+{_STREET_TYPE}\b")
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
_MIN_SAVED_ANSWER = 5
_PLAIN_ANSWERS = {"yes", "no", "true", "false", "none", "n/a"}
#: The group of a pattern that counts only where the text has no small letter.
_CAPITALS = "capitals"
_MIN_FREE_AMOUNT = 10_000
#: Fewer words than this after an address in a message are not worth hiding.
_MIN_QUOTED_WORDS = 3

_AT = r"\s*(?:@|[\[(]\s*at\s*[\])])\s*"
_DOT = r"(?:\.|\s*[\[(]\s*dot\s*[\])]\s*)"
#: Between an ordinary word and the rest of a name. A full stop starts a new sentence.
_BESIDE = r"[\s,_-]{1,3}"
#: Before an initial: not a letter, and not the first half of "e.g."
_NEW_WORD = r"(?<![^\W_])(?<![^\W_]\.)"


class ExportRefused(ValueError):
    """A private value is still in the text. The message never quotes it."""


def is_saved_answer(value: str) -> bool:
    value = value.strip()
    return (
        len(value) >= _MIN_SAVED_ANSWER
        and value.casefold() not in _PLAIN_ANSWERS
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
        # "K mark", "I will" and "a lead" are not an initial and a last name.
        initial = words[0][0]
        needs_dot = initial in "ai" or words[-1] in ORDINARY_WORDS
        dot = r"\.\s{0,3}" if needs_dot else _GAP
        yield _bounded(f"{initial}{dot}{_spelled(words[-1])}", "".join(words))
    if public:
        return
    for word in words:
        if word in ORDINARY_WORDS and len(words) >= 2:
            yield from _beside(word, [other for other in words if other != word])
        elif len(word) >= 3 or (len(word) == 2 and _is_uncased(word[0])):
            yield from _literal(word)


def _beside(word: str, others: list[str]) -> Iterator[str]:
    """A name that is also an ordinary word, next to another part of the name."""
    spelled = _spelled(word)
    initials = "".join(sorted({other[0] for other in others}))
    for other in others:
        # The initial of a middle name may stand between two names.
        middle = "" if other in ORDINARY_WORDS else rf"(?:[{initials}]\.?{_BESIDE})?"
        gap = _BESIDE + middle
        yield _bounded(f"{spelled}{gap}{_spelled(other)}", word + other)
        yield _bounded(f"{_spelled(other)}{gap}{spelled}", other + word)
    yield _bounded(rf"{spelled}{_BESIDE}[{initials}]\.", f"{word}.")
    yield rf"{_NEW_WORD}[{initials}]\.\s{{0,3}}{spelled}(?![^\W_])"


def _email(value: str) -> Iterator[str]:
    """The address, with whatever tag was or was not saved after its `+`."""
    value = canonical(value).text.strip()
    mailbox, _, domain = value.rpartition("@")
    mailbox = mailbox.split("+", 1)[0]
    if not mailbox or not domain:
        yield from _literal(value)
        return
    tag = r"(?:\+[^@<>\0]{0,80})?"
    mailbox, domain = (_spelled(part).replace(r"\.", _DOT) for part in (mailbox, domain))
    yield _bounded(rf"{mailbox}{_BREAK}{tag}{_AT}{domain}", value)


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
    spelled = re.sub(r"\\-|_", "[-_]", _spelled(account))
    outside = r"(?<![\w.-])"
    yield (
        rf"{outside}{prefix}{_LINK_HOST}(?:/[^/\s?#<>\0]+)*/{_BREAK}[@~]?{spelled}"
        rf"(?![^\W_]){_LINK_REST}"
    )
    if len(account) >= 4:
        yield rf"{outside}{prefix}{spelled}\.{_LINK_HOST}(?:/[^\s<>\0]*)?"
    if not public:
        yield _bounded(spelled, account)


def _address(value: str, *, public: bool) -> Iterator[str]:
    value = canonical(value).text
    parts = [part.strip() for part in value.split(",") if part.strip()]
    if not parts:
        return
    if _STREET_NUMBER.match(parts[0]) or not public:
        for whole in (value, parts[0]):
            if not _ZIP.fullmatch(whole.strip()):
                yield from _literal(whole)
    if street := _STREET.match(parts[0]):
        yield rf"{_bounded(_spelled(street[1]), street[1])}(?:{_GAP}{_STREET_TYPE}\b\.?)?"
    if public:
        return
    for part in parts:
        if len(part) >= 4 and not _ZIP.fullmatch(part):
            yield from _literal(part)
    if code := _ZIP.search(value.strip()):
        yield from _zip(code[0], [_ZIP.sub("", part).strip() for part in parts])
    locality = parts[:-1] if _ZIP.fullmatch(parts[-1]) else parts
    if len(locality) >= 2:
        state = _ZIP.sub("", locality[-1]).strip()
        if state:
            yield _bounded(rf"{_spelled(locality[-2])}{_GAP}{_spelled(state)}", "".join(locality))


def _zip(code: str, places: list[str]) -> Iterator[str]:
    """The code after a part of the address, or labelled. Alone it is any number."""
    number = rf"{code[:5]}(?:-\d{{4}})?(?!\d)"
    yield rf"(?<![^\W_])(?:zip|postal)(?:\s?code)?\W{{0,3}}{number}"
    for place in filter(None, places):
        # A state may be spelled out between the city and the code.
        state = rf"(?:[^\W\d_]+{_GAP}){{0,2}}" if len(place) >= 4 else ""
        yield _bounded(rf"{_spelled(place)}{_GAP}{state}{number}", place + code)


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


def _work_authorization(value: str) -> Iterator[str]:
    """`TN` and `OPT` count only in capitals, or "opt in" would be hidden as well."""
    value = canonical(value).text.strip()
    is_short = 2 <= len(value) < _MIN_SAVED_ANSWER
    if is_short and value not in _PLAIN_ANSWERS and not _NUMBER.fullmatch(value):
        yield _bounded(f"(?P<{_CAPITALS}>{_spelled(value)})", value)
    else:
        yield from _answer(value)


def _mail(value: str) -> Iterator[str]:
    yield from _literal(value)
    text = canonical(value).text
    addresses = list(_EMAIL.finditer(text))
    ends = [*(address.start() for address in addresses), len(text)][1:]
    for address, end in zip(addresses, ends, strict=True):
        yield from _email(address[0])
        after = re.sub(r"^[\W_]+|[\W_]+$", "", text[address.end() : end])
        if len(after.split()) >= _MIN_QUOTED_WORDS:
            yield from _literal(after)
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
    for value in private.work_authorization_answers:
        yield from _work_authorization(value)
    for value in private.other_values:
        yield from _answer(value)
    for value in private.recruiter_mail:
        yield from _mail(value)


def pattern_for(private: PrivateDetails, *, public: bool) -> Patterns:
    """One pattern for each spelling, to be matched against canonical text."""
    return tuple(re.compile(pattern) for pattern in sorted(set(_patterns(private, public=public))))


def _found(patterns: Patterns, read: Canonical, original: str) -> Iterator[re.Match[str]]:
    for pattern in patterns:
        for match in pattern.finditer(read.text):
            if not match.group():
                continue
            written = original[read.starts[match.start()] : read.ends[match.end() - 1]]
            if _CAPITALS in pattern.groupindex and any(map(str.islower, written)):
                continue
            yield match


def _spans(patterns: Patterns, value: str) -> Iterable[tuple[int, int]]:
    """Where the private values are in `value`, joined where they touch."""
    read = canonical(value)
    _, starts, ends = read
    found = sorted(
        (
            starts[match.start()],
            # Up to the next character kept, so a trailing accent goes as well.
            max(ends[match.end() - 1], (*starts[match.end() : match.end() + 1], len(value))[0]),
        )
        for match in _found(patterns, read, value)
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
            walled = value.replace(_REDACTED, _WALL)
            once = canonical(walled)
            for read, original in ((once, walled), (canonical(once.text), once.text)):
                if any(_found(self.patterns or (), read, original)):
                    raise ExportRefused(
                        f"Export refused because {self.filename} contains a known private value"
                    )
