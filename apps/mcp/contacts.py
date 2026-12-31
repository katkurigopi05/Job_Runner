"""Contact details written inside ordinary text, held back from a tool's result.

`shapes.py` leaves out the fields that are private. This is for the ones that
are not a field: a phone number in a note, an address in a cover letter's
sign-off, a résumé line the parser did not read as a contact. Every result
passes through it, because the next tool to return free text will not think to.

Each detail becomes a mark, `[phone 1]`, numbered in the order it is met. A
résumé edit is built from the lines a model was shown, so the marks in it are
turned back into what the résumé says.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import unquote

from packages.llm.privacy import email_spans, phone_spans

MARK = re.compile(r"\[(?:email|phone) \d+\]")

#: Runs of digits that are not a phone number: a link, an id, a moment.
_NOT_A_CONTACT = re.compile(
    r"https?://[^\s<>\"]+"
    r"|\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b"
    r"|\b\d{4}-\d\d-\d\d[T ]\d\d:\d\d[\d:.]*",
    re.IGNORECASE,
)
_NUMBER_IN_A_LINK = re.compile(r"[?&](?:phone|tel|mobile|cell)[a-z_]*=[^&]*\d", re.IGNORECASE)
_AN_ID = re.compile(r"(?:^|_)(?:ids?|sha|digest)$")


class UnknownMark(ValueError):
    """A mark that stands for nothing in the document it is being put back into."""


class Held:
    """The details held back from one document, and the marks that stand for them."""

    def __init__(self) -> None:
        self._marks: dict[str, str] = {}

    def hide(self, value: Any, key: str = "") -> Any:
        """A copy of a JSON value with a mark for each address and number."""
        if isinstance(value, str):
            return value if _AN_ID.search(key) else self._hidden(value)
        if isinstance(value, dict):
            return {name: self.hide(item, str(name)) for name, item in value.items()}
        if isinstance(value, list):
            return [self.hide(item, key) for item in value]
        return value

    def show(self, text: str) -> str:
        """The text with each mark turned back into what it stands for."""
        originals = {mark: detail for detail, mark in self._marks.items()}

        def original(found: re.Match[str]) -> str:
            if found[0] not in originals:
                raise UnknownMark(found[0])
            return originals[found[0]]

        return MARK.sub(original, text)

    def _hidden(self, text: str) -> str:
        pieces, last = [], 0
        for start, end, kind in _details(text):
            pieces += [text[last:start], self._mark(text[start:end], kind)]
            last = end
        return "".join([*pieces, text[last:]])

    def _mark(self, detail: str, kind: str) -> str:
        if detail not in self._marks:
            number = sum(mark.startswith(f"[{kind} ") for mark in self._marks.values()) + 1
            self._marks[detail] = f"[{kind} {number}]"
        return self._marks[detail]


def _details(text: str) -> Iterator[tuple[int, int, str]]:
    """Where the details stand, left to right, none overlapping."""
    kept = []
    found = []
    for match in _NOT_A_CONTACT.finditer(text):
        # A link can carry a detail in its query. Then the whole link goes.
        link = unquote(match[0])
        if email_spans(link):
            found.append((*match.span(), "email"))
        elif _NUMBER_IN_A_LINK.search(link):
            found.append((*match.span(), "phone"))
        else:
            kept.append(match.span())
    found += [(*span, "email") for span in email_spans(text)]
    found += [(*span, "phone") for span in phone_spans(text)]
    last = 0
    for start, end, kind in sorted(found, key=lambda span: (span[0], -span[1])):
        if start < last or any(start < stop and end > begin for begin, stop in kept):
            continue
        yield start, end, kind
        last = end
