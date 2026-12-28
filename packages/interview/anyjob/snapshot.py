"""Freezes the selected job. The text is split into passages a quote can point at."""

from __future__ import annotations

import re
from collections.abc import Iterable

from packages.interview.anyjob.contracts import (
    MAX_FACTS,
    Basis,
    Fact,
    JobChoice,
    JobSnapshot,
    Passage,
)

MAX_PASSAGES = 60
MAX_PASSAGE_CHARS = 600
_MIN_PASSAGE_CHARS = 12
_LINES = re.compile(r"\n+|(?<=[.!?;])\s+(?=[^\s])")
_BULLET = re.compile(r"^[\s\-*•·–#]+")

_NOT_SAID = {
    "level": "The level is not stated.",
    "employer": "The employer is not named.",
    "location": "The place is not stated.",
}


def passages_of(description: str) -> tuple[Passage, ...]:
    """The job's text line by line, long lines cut at a space, repeats dropped."""
    kept: dict[str, None] = {}
    for line in _LINES.split(description):
        text = " ".join(_BULLET.sub("", line).split())
        while len(text) > MAX_PASSAGE_CHARS:
            cut = text.rfind(" ", 0, MAX_PASSAGE_CHARS)
            cut = cut if cut > 0 else MAX_PASSAGE_CHARS
            kept.setdefault(text[:cut])
            text = text[cut:].strip()
        if len(text) >= _MIN_PASSAGE_CHARS:
            kept.setdefault(text)
    return tuple(
        Passage(id=f"d{number}", text=text)
        for number, text in enumerate(list(kept)[:MAX_PASSAGES], 1)
    )


def facts_of(lines: Iterable[str]) -> tuple[Fact, ...]:
    texts = dict.fromkeys(" ".join(line.split())[:MAX_PASSAGE_CHARS] for line in lines)
    return tuple(
        Fact(id=f"r{number}", text=text)
        for number, text in enumerate([text for text in texts if text][:MAX_FACTS], 1)
    )


def freeze(
    choice: JobChoice, *, basis: Basis, description: str, resume_lines: Iterable[str] = ()
) -> JobSnapshot:
    """`choice` with its title, employer and place already filled in from the saved job."""
    passages = passages_of(description)
    unknowns = [said for name, said in _NOT_SAID.items() if not getattr(choice, name).strip()]
    if not passages:
        unknowns.append("There is no job description, so this is general practice for the title.")
    return JobSnapshot(
        basis=basis if passages else "title_only",
        title=choice.title.strip(),
        level=choice.level.strip(),
        employer=choice.employer.strip(),
        location=choice.location.strip(),
        language=choice.language.strip() or "English",
        round=choice.round.strip() or "first interview",
        minutes=choice.minutes,
        passages=passages,
        facts=facts_of(resume_lines),
        unknowns=tuple(unknowns),
        mode=choice.mode,
    )
