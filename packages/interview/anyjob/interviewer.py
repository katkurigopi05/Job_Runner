"""One interviewer turn: what Qwen4 is told, and what its reply means.

The conversation only grows. Each reply goes back exactly as it was written, so
Qwen4 reads the new answer and nothing else, which is most of the speed.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncGenerator, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any, get_args

from packages.interview.anyjob.contracts import InterviewerTurn, JobSnapshot, Move
from packages.llm.prompts import ANY_JOB_INTERVIEWER
from packages.llm.provider import LLMError, LLMProvider, stream_text

ANSWER_TOKENS = 160
TEMPERATURE = 0.5
MARK = "@@"
_SPACES = re.compile(r"\s+")


def _same(text: str) -> str:
    """Text as a quote is compared: case, spacing and curly quotes do not count."""
    plain = text.replace("’", "'").replace("“", '"').replace("”", '"')
    return _SPACES.sub(" ", plain).strip().casefold()


def quoted(quote: str, source: str) -> bool:
    return bool(quote.strip()) and _same(quote) in _same(source)


def opening(snapshot: JobSnapshot) -> str:
    """The first message: the job and the owner's own lines, all as data.

    It stays the same for the whole round, so Qwen4 reads it once. The skills are
    read beside the talk and come later, in the round notes.
    """
    job = {
        "title": snapshot.title,
        "level": snapshot.level,
        "employer": snapshot.employer,
        "location": snapshot.location,
        "round": snapshot.round,
        "minutes": snapshot.minutes,
        "language": snapshot.language,
        "not_known": list(snapshot.unknowns),
        "job_text": {passage.id: passage.text for passage in snapshot.passages},
        "resume_lines": {fact.id: fact.text for fact in snapshot.facts},
    }
    return (
        json.dumps(job, ensure_ascii=False, indent=1)
        + "\n\nBegin the round: say who you are in this job's terms in a few words, "
        "then ask your first question."
    )


@dataclass
class Reply:
    """A reply as it arrives. `spoken` is safe to say; `raw` is what goes back to Qwen4."""

    raw: str = ""
    _said: int = field(default=0, repr=False)

    @property
    def spoken(self) -> str:
        return self._paragraph().strip()

    def _paragraph(self) -> str:
        """A reply is one paragraph. What Qwen4 writes after it is not for the candidate:
        once it noted "Wait, they changed the subject", and that was spoken (2026-12-28)."""
        text = self.raw.partition(MARK)[0].lstrip()
        end = text.find("\n")
        return text if end < 0 else text[: end + 1]

    def add(self, piece: str) -> str:
        """The new words that can be spoken now. A mark may be half written: hold it."""
        self.raw += piece
        text = self._paragraph()
        if text == self.raw.lstrip() and text.endswith(MARK[0]):
            text = text[:-1]
        new = text[self._said :]
        self._said = max(self._said, len(text))
        return new

    def turn(self, snapshot: JobSnapshot, seq: int, answer: str) -> InterviewerTurn:
        """The finished turn. Words the candidate did not say are not shown as theirs."""
        if not self.spoken:
            raise LLMError("The interviewer said nothing.")
        notes = _notes(self.raw.partition(MARK)[2])
        quote = str(notes.get("quote") or "")
        move = notes.get("move")
        skill = notes.get("skill")
        return InterviewerTurn(
            snapshot_id=snapshot.id,
            seq=seq,
            move=move if move in get_args(Move) else ("probe" if answer else "open"),
            text=self.spoken[:1_200],
            because=quote[:400] if quoted(quote, answer) else "",
            skill_id=skill if isinstance(skill, str) else None,
        )


def _notes(tail: str) -> dict[str, Any]:
    start, end = tail.find("{"), tail.rfind("}")
    try:
        notes = json.loads(tail[start : end + 1]) if start >= 0 else {}
    except ValueError:
        return {}
    return notes if isinstance(notes, dict) else {}


async def ask(
    provider: LLMProvider, first_message: str, turns: Sequence[str], reply: Reply
) -> AsyncGenerator[str, None]:
    """The next reply's spoken words as they are written, gathered in `reply`."""
    pieces = stream_text(
        provider,
        ANY_JOB_INTERVIEWER.text,
        first_message,
        max_tokens=ANSWER_TOKENS,
        temperature=TEMPERATURE,
        turns=turns,
    )
    async with aclosing(pieces):
        async for piece in pieces:
            words = reply.add(piece)
            if words:
                yield words
