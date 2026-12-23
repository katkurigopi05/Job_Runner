"""Whether each changed bullet of a saved draft still stands under its own entry, once.

`line_edit.safe_edits` and `rewrite.vet` judge what a changed bullet says. The
draft comes back from the browser as a list of lines, so where the bullet
stands is a separate question: true under one employer, it is false under another.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from packages.tailor.bullets import LineKind, classify
from packages.tailor.guard import line_key
from packages.tailor.parse import ParsedResume

#: The lines that open an entry: an employer and a title may be two lines.
Heading = tuple[str, ...]


@dataclass(frozen=True)
class _Place:
    """One source line: its section, its position there and the entry above it."""

    section: str
    index: int
    heading: Heading


def misplaced(
    resume: ParsedResume,
    sections: Mapping[str, Sequence[str]],
    *,
    line_edits: Sequence[tuple[str, str, str]] = (),
    rewrites: Sequence[tuple[str, str]] = (),
    owner_edits: Sequence[str] = (),
) -> list[str]:
    """Changed bullets in `sections` under another entry, or there more than once.

    `resume` is what the draft was built from. A bullet nobody changed and a
    line the owner typed are not judged. An entry is known by its heading, as
    `bullets.classify` reads it, so a heading read as a bullet opens none.
    """
    places = _places(resume)
    unjudged = {line_key(line) for lines in resume.sections.values() for line in lines}
    unjudged |= {line_key(line) for line in owner_edits}
    homes = _homes(places, line_edits, rewrites)
    source_headings = {(p.section, p.heading) for at in places.values() for p in at}
    refused: list[str] = []
    used: frozenset[_Place] = frozenset()
    for section, lines in sections.items():
        headings = _headings(lines)
        shown = frozenset(headings)
        for line, heading in zip(lines, headings, strict=True):
            key = line_key(line)
            if key in unjudged or key not in homes:
                continue
            others = [h for name, h in source_headings if name == section]
            free = [
                place
                for place in homes[key]
                if place not in used
                and place.section == section
                and _is_same_entry(place.heading, heading, others, shown)
            ]
            if free:
                used |= {free[0]}
            elif line not in refused:
                refused = [*refused, line]
    return refused


def _places(resume: ParsedResume) -> dict[str, list[_Place]]:
    """Where each line of the source stands, by `line_key`."""
    found: dict[str, list[_Place]] = {}
    for section, lines in resume.sections.items():
        for index, (line, heading) in enumerate(zip(lines, _headings(lines), strict=True)):
            found.setdefault(line_key(line), []).append(_Place(section, index, heading))
    return found


def _homes(
    places: Mapping[str, Sequence[_Place]],
    line_edits: Sequence[tuple[str, str, str]],
    rewrites: Sequence[tuple[str, str]],
) -> dict[str, frozenset[_Place]]:
    """The source places each changed wording may take. A rewrite names no position."""
    changes = [
        *((original, tailored, line_id) for line_id, original, tailored in line_edits),
        *((original, tailored, None) for original, tailored in rewrites),
    ]
    homes: dict[str, frozenset[_Place]] = {}
    for original, tailored, line_id in changes:
        at = frozenset(
            place
            for place in places.get(line_key(original), ())
            if line_id in (None, f"{place.section}:{place.index}")
        )
        key = line_key(tailored)
        homes[key] = homes.get(key, frozenset()) | at
    return homes


def _headings(lines: Sequence[str]) -> list[Heading]:
    """The heading each line stands under. A tool list between two bullets opens nothing."""
    over: list[Heading] = []
    heading: Heading = ()
    is_open = False
    for line in lines:
        if not line.strip():
            over.append(heading)
            continue
        kind = classify(line)
        if kind is LineKind.ENTRY:
            heading = (*heading, line_key(line)) if is_open else (line_key(line),)
            is_open = True
        elif kind is LineKind.BULLET:
            is_open = False
        over.append(heading)
    return over


def _is_same_entry(
    home: Heading, heading: Heading, others: Sequence[Heading], shown: frozenset[Heading]
) -> bool:
    """Whether `heading` is `home`, or is `home` as the owner retyped it.

    Retyped means `home` itself is gone from the draft and no line of `heading`
    belongs to another entry.
    """
    if heading == home:
        return True
    elsewhere = {line for other in others for line in other} - set(home)
    return bool(heading) and home not in shown and not elsewhere & set(heading)
