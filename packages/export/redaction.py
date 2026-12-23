"""Match saved private values in the text fields of an application export."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import TYPE_CHECKING
from urllib.parse import quote, quote_plus, unquote, unquote_plus, urlsplit

if TYPE_CHECKING:
    from packages.export.job_folder import PrivateContact, PrivateDetails

_REDACTED = "[redacted]"
_NUMBER = re.compile(r"[+-]?(?:\d+(?:[.,]\d+)*|\.\d+)(?:e[+-]?\d+)?", re.IGNORECASE)
_SALARY = re.compile(r"\$?(\d+|\d{1,3}(?:,\d{3})+)(?:\.(\d{1,3}))?(k)?", re.IGNORECASE)
_STREET_NUMBER = re.compile(r"^(?:\d+[a-z]?\b|p\.?\s*o\.?\s+box\s+\d+)", re.IGNORECASE)
_ZIP = re.compile(r"\b\d{5}(?:-\d{4})?$")
_PHONE_SEPARATOR = r"[\s().\-–—]*"
_LINK_HOST = r"(?:[\w-]+\.)+[a-z]{2,}"


def is_saved_answer(value: str) -> bool:
    value = value.strip()
    return (
        len(value) >= 5
        and value.casefold() not in {"yes", "no", "true", "false"}
        and _NUMBER.fullmatch(value) is None
    )


def _literal(value: str) -> Iterator[str]:
    if value := value.strip():
        yield r"\s+".join(map(re.escape, value.split()))
        yield re.escape(quote(value, safe=""))
        yield re.escape(quote_plus(value, safe=""))


def _phone(value: str) -> Iterator[str]:
    digits = re.sub(r"\D", "", value)
    if len(digits) >= 10:
        number = _PHONE_SEPARATOR.join(digits[-10:])
        country = rf"(?:\+?(?:\d{_PHONE_SEPARATOR}){{1,3}}|\+)?"
        yield rf"{country}\(?{number}"
    yield from _literal(value)


def _links(value: str, *, public: bool) -> Iterator[str]:
    yield from _literal(value)
    try:
        link = urlsplit(value if "://" in value else f"//{value}")
    except ValueError:
        return
    host = link.netloc.lower().removeprefix("www.")
    if not host:
        return
    prefix = r"(?:https?://)?(?:www\.)?"
    path = link.path.rstrip("/")
    yield rf"{prefix}{re.escape(host + path)}/?(?:[?#][^\s<>]*)?"
    account = unquote(path.rsplit("/", 1)[-1])
    if not account:
        return
    tail = rf"/{re.escape(account)}/?(?:[?#][^\s<>]*)?"
    yield rf"{prefix}{_LINK_HOST}(?:/[^/\s?#<>]+)*{tail}"
    if not public:
        yield from _literal(account)


def _address(value: str, *, public: bool) -> Iterator[str]:
    parts = [part.strip() for part in value.split(",") if part.strip()]
    if not parts:
        return
    if not public or _STREET_NUMBER.match(parts[0]):
        yield from _literal(value)
        yield from _literal(parts[0])
    if public:
        return
    for part in parts:
        if len(part) >= 4:
            yield from _literal(part)
    locality = list(parts)
    if _ZIP.fullmatch(locality[-1]):
        locality.pop()
    if len(locality) >= 2:
        state = _ZIP.sub("", locality[-1]).strip()
        if state:
            yield rf"{re.escape(locality[-2])}\s*,\s*{re.escape(state)}"


def _salary(value: str) -> Iterator[str]:
    amount = _SALARY.fullmatch(value.strip())
    if amount is None:
        if is_saved_answer(value):
            yield from _literal(value)
        return
    whole, fraction, thousands = amount.groups()
    whole = whole.replace(",", "")
    if thousands:
        whole = (whole + (fraction or "").ljust(3, "0")).lstrip("0") or "0"
        fraction = None
    whole = whole.lstrip("0") or "0"
    grouped = re.sub(r"(?<=\d)(?=(?:\d{3})+$)", ",", whole)
    decimal = "." + fraction if fraction else ""
    yield rf"\$?(?:{grouped}|{whole}){re.escape(decimal)}(?![.,]\d)"
    if not fraction and len(whole) >= 4:
        tail = whole[-3:].rstrip("0")
        short = whole[:-3] + ("." + tail if tail else "")
        yield rf"\$?{re.escape(short)}k"


def _contact_patterns(contact: PrivateContact, *, public: bool) -> Iterator[str]:
    if contact.name:
        yield from _literal(contact.name)
        if not public:
            for part in re.findall(r"[^\W\d_]+", contact.name):
                if len(part) >= 3:
                    yield from _literal(part)
    if contact.email:
        yield from _literal(contact.email)
    if contact.phone:
        yield from _phone(contact.phone)
    if contact.address:
        yield from _address(contact.address, public=public)
    for link in contact.profile_links:
        if link := link.strip():
            yield from _links(link, public=public)


def _patterns(private: PrivateDetails, *, public: bool) -> Iterator[str]:
    for contact in (private, *private.additional_contacts):
        yield from _contact_patterns(contact, public=public)
    if private.reply_alias:
        yield from _literal(private.reply_alias)
    if public:
        return
    for salary in private.salary_answers:
        yield from _salary(salary)
    for value in (*private.work_authorization_answers, *private.other_values):
        if is_saved_answer(value):
            yield from _literal(value)
    for value in private.recruiter_mail:
        yield from _literal(value)


def pattern_for(private: PrivateDetails, *, public: bool) -> re.Pattern[str] | None:
    alternatives = sorted(
        set(_patterns(private, public=public)), key=lambda item: (-len(item), item)
    )
    if not alternatives:
        return None
    return re.compile(r"(?<!\w)(?:" + "|".join(alternatives) + r")(?!\w)", re.IGNORECASE)


class RedactedFields:
    """Keep the dynamic fields separate from structural text for final verification."""

    def __init__(self, filename: str, pattern: re.Pattern[str] | None) -> None:
        self.filename = filename
        self.pattern = pattern
        self.values: list[str] = []

    def text(self, value: str) -> str:
        if self.pattern is None:
            return value
        result = self.pattern.sub(_REDACTED, value)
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
        if self.pattern is None:
            return
        for value in self.values:
            text = value.replace(_REDACTED, " ")
            if any(self.pattern.search(form) for form in (text, unquote(text), unquote_plus(text))):
                raise ValueError(
                    f"Export refused because {self.filename} contains a known private value"
                )
