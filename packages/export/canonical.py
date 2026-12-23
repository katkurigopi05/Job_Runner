"""Read text the way a person would, so one spelling of a value finds the others.

Case, accents, dashes, digits, ligatures, invisible characters, HTML entities
and URL escapes are all ways to write the same words. `canonical` reduces them
to one, and remembers which part of the original each character came from.
"""

from __future__ import annotations

import html
import re
import unicodedata
from functools import lru_cache
from typing import NamedTuple
from urllib.parse import unquote

_ESCAPED = re.compile(
    # A browser reads a numbered entity without its semicolon as well.
    r"(?:%[0-9a-f]{2})+|&(?:#\d{1,7};?|#x[0-9a-f]{1,6};?|[a-z][a-z0-9]{1,30};)",
    re.IGNORECASE,
)
#: A link inside a link is encoded twice. The final check reads deeper than this.
_DECODE_PASSES = 3
_INVISIBLE = {"Cf", "Mn"}
_APOSTROPHES = "‘’ʼ′`´"
_MINUS = "\u2212"


class Canonical(NamedTuple):
    """`text[i]` was read from `original[starts[i]:ends[i]]`."""

    text: str
    starts: tuple[int, ...]
    ends: tuple[int, ...]


@lru_cache(maxsize=4096)
def _fold(char: str) -> str:
    if char in _APOSTROPHES:
        return "'"
    folded = []
    for part in unicodedata.normalize("NFKD", unicodedata.normalize("NFKD", char).casefold()):
        category = unicodedata.category(part)
        if category in _INVISIBLE:
            continue
        digit = unicodedata.digit(part, None)
        if digit is not None:
            folded.append(str(digit))
        else:
            folded.append("-" if category == "Pd" or part == _MINUS else part)
    return "".join(folded)


def _decoded(source: Canonical) -> Canonical:
    """Undo one level of URL escapes and HTML entities."""
    chars: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    last = 0
    for found in _ESCAPED.finditer(source.text):
        begin, end = found.span()
        escaped = found.group()
        plain = unquote(escaped) if escaped[0] == "%" else html.unescape(escaped)
        chars += [source.text[last:begin], plain]
        starts += [*source.starts[last:begin], *[source.starts[begin]] * len(plain)]
        ends += [*source.ends[last:begin], *[source.ends[end - 1]] * len(plain)]
        last = end
    if not last:
        return source
    chars.append(source.text[last:])
    return Canonical("".join(chars), (*starts, *source.starts[last:]), (*ends, *source.ends[last:]))


def canonical(value: str) -> Canonical:
    read = Canonical(value, tuple(range(len(value))), tuple(range(1, len(value) + 1)))
    for _ in range(_DECODE_PASSES):
        read = _decoded(read)
    folded = [_fold(char) for char in read.text]
    return Canonical(
        "".join(folded),
        tuple(at for at, part in zip(read.starts, folded, strict=True) for _ in part),
        tuple(at for at, part in zip(read.ends, folded, strict=True) for _ in part),
    )
