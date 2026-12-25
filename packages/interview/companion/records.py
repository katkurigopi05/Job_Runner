"""What a companion session may quote, read once when the session starts.

Three kinds of text are kept apart, because only the first is a fact about the
owner:

- `backing`: the submitted résumé, public projects, confirmed internships.
- `beside`: the job description, researched sources and the owner's notes. They
  are untrusted: matched and shown with a label, and never counted as backing.
- `protected`: the saved answers to §2.2 questions, given word for word.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass

from packages.interview.companion.contracts import BesideKind, CompanionContext
from packages.interview.live.contracts import FlagReason
from packages.matching.skill_vocab import find_skills

#: The section of a technology line: it names tools without saying what was done with them.
DECLARED = "declared"

_WORD = re.compile(r"[a-z][a-z'-]+", re.I)
_ENDING = re.compile(r"(?:ing|ed|es|s|e)$")
_DOUBLED = re.compile(r"([bdgmnprt])\1$")
_MIN_STEM = 3
#: Past tenses a résumé line opens with, by the verb a question uses.
_IRREGULAR = {
    "built": "build",
    "chose": "choose",
    "drove": "drive",
    "grew": "grow",
    "led": "lead",
    "ran": "run",
    "taught": "teach",
    "wrote": "write",
}

#: Words an interviewer's question is built from. They say nothing about its subject.
_FRAMING = frozenset(
    re.findall(
        r"\w+",
        """
        a about an and any anything are as ask at be been both but by can could did do does
        describe example experience explain for from gave give had handle handled has have how
        i in into is it its like made make me more most much my of on one or our out over
        please project projects right same say share show situation so some something tell
        than that the their them then there these they thing things this time to up us use
        used using very walk was we were what when where which while who why will with work
        worked working would you your yourself ever many long years year
        after before best biggest code current currently favorite favourite get getting go going got
        hard hardest kind move part proud recent recently take takes through type way well you're
        """,
    )
)


@dataclass(frozen=True)
class Line:
    """One line of text and what it names, indexed once."""

    id: str
    text: str
    reference: str
    url: str | None
    skills: frozenset[str]
    words: frozenset[str]


@dataclass(frozen=True)
class BackingLine(Line):
    section: str
    #: The job, project or degree the line sits under, as the résumé names it.
    entry: str | None


@dataclass(frozen=True)
class BesideLine(Line):
    kind: BesideKind


@dataclass(frozen=True)
class SavedAnswer:
    reason: FlagReason
    label: str
    value: str
    url: str = "/profile"


@dataclass(frozen=True)
class Records:
    context: CompanionContext
    #: Best evidence first: work, then projects, then study, then bare lists.
    backing: tuple[BackingLine, ...]
    beside: tuple[BesideLine, ...]
    #: The posting's own requirement lines, for "why this role".
    requirements: tuple[BesideLine, ...]
    #: Questions the prep plan suggests asking the interviewer.
    ask: tuple[str, ...]
    protected: tuple[SavedAnswer, ...]


def line_id(*parts: str) -> str:
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()[:16]


def subject_words(text: str) -> frozenset[str]:
    """The words that carry a sentence's subject, with common endings taken off."""
    return frozenset(
        _stem(word)
        for word in (found.group(0).lower() for found in _WORD.finditer(text))
        if word not in _FRAMING
    )


def _stem(word: str) -> str:
    word = _IRREGULAR.get(word, word)
    cut = _DOUBLED.sub(r"\1", _ENDING.sub("", word))
    return cut if len(cut) >= _MIN_STEM else word


def skill_keys(texts: Iterable[str]) -> frozenset[str]:
    return frozenset(skill.key for text in texts for skill in find_skills(text))


def backing_line(
    section: str, reference: str, text: str, url: str | None, entry: str | None
) -> BackingLine:
    return BackingLine(
        id=line_id(reference, entry or "", text),
        text=text,
        reference=reference,
        url=url,
        skills=skill_keys([text]),
        words=subject_words(text),
        section=section,
        entry=entry,
    )


def beside_line(kind: BesideKind, reference: str, text: str, url: str | None) -> BesideLine:
    return BesideLine(
        id=line_id(kind, reference, text),
        text=text,
        reference=reference,
        url=url,
        skills=skill_keys([text]),
        words=subject_words(text),
        kind=kind,
    )
