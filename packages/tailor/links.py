"""What a line ties to what, and a rewrite that ties it to something else.

The guard reads words and the figures check reads counts. Neither sees true
words put together untruly: "mirrored product events into Snowflake and
replayed refund events into a test queue" rewritten as "replayed refund events
into Snowflake". On 200 edits nobody had tuned against, that was 9 of the 11
false ones it kept (2026-12-24).

This reads how the sentence is built, never what it is about:

- a clause is a unit, and what a preposition adds to it belongs to that unit;
- a word traded for one that only another line of the entry says is that
  line's fact, not another word for this one's;
- a figure stays with what it counts, and keeps its "about" or "up to".

It is coarse on purpose. A pair is refused only when the line ties each half
to something else and the rewrite says neither of those.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from packages.matching.skill_vocab import find_skills
from packages.tailor import figures
from packages.tailor.actions import is_action, same_action
from packages.tailor.aliases import equivalents
from packages.tailor.guard import stem
from packages.tailor.scope import content_words, same_word

#: What joins a clause to where, when, how or for whom.
_PREPOSITION = re.compile(
    r"\b(?:for|to|from|by|with|at|into|onto|through|before|after|on|in|via|across|against|using)\b",
    re.IGNORECASE,
)
_FIGURE = re.compile(r"\d[\d,.]*\d|\d")
#: The two that say opposite things of one word: "before release", "after release".
_ORDER = frozenset({"before", "after"})


@dataclass(frozen=True)
class _Clause:
    #: The words before its first preposition, in order: what was done, and to what.
    head: tuple[str, ...]
    #: What each preposition adds.
    ends: tuple[frozenset[str], ...]

    @property
    def tail(self) -> frozenset[str]:
        return frozenset().union(*self.ends)


def broken(
    original: str,
    candidate: str,
    entry_lines: Iterable[str],
    backed: frozenset[str] = frozenset(),
) -> tuple[str, ...]:
    """Each thing `candidate` ties together that the owner's lines keep apart.

    `backed` is the names another line gives to this same work (`same_work.py`).
    """
    return (
        *_crossed(original, candidate),
        *_taken_from_another_line(original, candidate, entry_lines, backed),
        *_recounted(original, candidate),
        *_unhedged(original, candidate),
    )


def _clauses(text: str) -> list[_Clause]:
    """The clauses of `text` that tie one thing to another. A bare list item ties nothing."""
    found = []
    for part in figures._CLAUSE.split(text):
        joins = [match.group(0).lower() for match in _PREPOSITION.finditer(part)]
        head, *ends = _PREPOSITION.split(part)
        clause = _Clause(
            tuple(map(stem, content_words(head))),
            tuple(_stems(end) | ({join} & _ORDER) for join, end in zip(joins, ends, strict=True)),
        )
        if clause.head and clause.tail:
            found.append(clause)
    return found


def _stems(text: str) -> frozenset[str]:
    return frozenset([*map(stem, content_words(text)), *_FIGURE.findall(text)])


def _crossed(original: str, candidate: str) -> list[str]:
    """Two pairs of one line with their halves traded: A with B's end."""
    ours = _clauses(original)
    if len(ours) < 2:
        return []
    for clause in _clauses(candidate):
        head = _about(clause.head, [one.head for one in ours])
        for end in clause.ends:
            tail = _nearest(end, [one.tail for one in ours])
            if head is None or tail is None or head == tail:
                continue
            # It still says what the line ties the head to, so the end is
            # beside it and not in its place.
            own_end = ours[head].tail - ours[tail].tail
            if own_end & clause.tail.union(clause.head):
                continue
            named = ", ".join(repr(word) for word in _spelled(candidate, end & ours[tail].tail))
            return [f"ties {named} to something your line does not say it of"]
    return []


def _about(head: tuple[str, ...], among: Sequence[tuple[str, ...]]) -> int | None:
    """Which of `among` is the clause `head` is about.

    By the words nearest the preposition first. "Reviewed A for X and B for Y"
    names its verb once, and "reviewed B" is still the second.
    """
    last = min(len(head), *map(len, among))
    if not last:
        return None
    near = _nearest(frozenset(head[-last:]), [frozenset(one[-last:]) for one in among])
    return near if near is not None else _nearest(frozenset(head), [frozenset(o) for o in among])


def _nearest(words: frozenset[str], among: Sequence[frozenset[str]]) -> int | None:
    """Which of `among` shares the most with `words`. None when no single one does."""
    shared = [len(words & one) for one in among]
    most = max(shared)
    return shared.index(most) if most and shared.count(most) == 1 else None


def _spelled(text: str, stems: frozenset[str]) -> list[str]:
    return [word for word in content_words(text) if stem(word) in stems] or sorted(stems)


def _taken_from_another_line(
    original: str, candidate: str, entry_lines: Iterable[str], backed: frozenset[str]
) -> list[str]:
    """A word traded for one only another line of the entry says: that line's method or result.

    A known tool is left to `rewrite.vet`, which asks whether the entry backs
    it, and a verb to `scope`, which asks whether it is the same action.
    """
    had, has = content_words(original), content_words(candidate)
    gone = [word for word in had if not any(same_word(word, other) for other in has)]
    things = [word for word in gone if not is_action(word)]
    if not things:
        return []
    tools = {
        word
        for skill in find_skills(candidate)
        if (found := skill.pattern.search(candidate))
        for word in content_words(found.group(0))
    }
    new = [
        word
        for word in has
        if word not in tools | backed
        and not any(same_word(word, own) for own in had)
        and not any(same_action(word, old) for old in gone)
        and not equivalents(word).intersection(had)
    ]
    others = [content_words(line) for line in entry_lines if line.strip() != original.strip()]
    taken = [word for word in new if any(same_word(word, w) for line in others for w in line)]
    if not taken:
        return []
    return [
        f"says {', '.join(map(repr, taken))} where your line says "
        f"{', '.join(map(repr, things))}: another line of yours says that"
    ]


def _recounted(original: str, candidate: str) -> list[str]:
    """A figure moved onto another thing of the line: "13 models" and tables, to "13 tables"."""
    ours, theirs = figures._counted(original), figures._counted(candidate)
    said = frozenset(stem(word) for word in figures._WORD.findall(original.lower()))
    for key in ours.keys() & theirs.keys():
        figure, counted = ours[key]
        now = theirs[key][1]
        if counted and now and not counted & now and now & said:
            return [f"puts {figure.text!r} on something your line does not count with it"]
    return []


def _unhedged(original: str, candidate: str) -> list[str]:
    """A figure that lost or gained its "about", "over" or "up to"."""
    ours, theirs = _limits(original), _limits(candidate)
    for key in ours.keys() & theirs.keys():
        (figure, was), (_, now) = ours[key], theirs[key]
        if bool(was) != bool(now):
            return [
                f"drops {was!r} before {figure!r}, which changes the figure"
                if was
                else f"adds {now!r} to {figure!r}, which changes the figure"
            ]
    return []


def _limits(text: str) -> dict[object, tuple[str, str]]:
    """Each figure of `text`, with the word that makes it a limit or an estimate."""
    found: dict[object, tuple[str, str]] = {}
    for figure, start, end in figures._placed(text):
        before = figures._COUNT_BEFORE.search(text[max(0, start - figures._COUNT_WINDOW) : start])
        limit = before.group(0).strip().lower() if before else ""
        if limit in {"$", "€", "£", "#"}:
            limit = ""
        found[figure.key] = (figure.text, limit or ("+" if text[end : end + 1] == "+" else ""))
    return found
