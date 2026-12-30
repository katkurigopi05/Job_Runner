"""One tutor turn: what Qwen4 is told, and what its reply means.

Qwen4 says how the last answer did before it says anything else. Code reads that
line, takes the step from `tutor.py`, and only then lets the words out. A line that
cannot be used counts as partly, and the words are asked for again to fit.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any, get_args

from packages.interview.anyjob.contracts import InterviewerTurn, JobSnapshot, Move, Skill, Step
from packages.interview.anyjob.interviewer import MARK, TEMPERATURE, quoted
from packages.interview.anyjob.tutor import Progress, Shown
from packages.llm.prompts import ANY_JOB_TUTOR
from packages.llm.provider import LLMError, LLMProvider, stream_text

#: An example says what happened and then asks, so it has more room.
MAX_WORDS, MAX_EXAMPLE_WORDS = 60, 80
#: The unspoken line and the longest step, in a language that needs more tokens too.
LESSON_TOKENS = 320
#: A first line longer than this is not one.
MAX_VERDICT_CHARS = 600
_QUOTE_EDGES = " .,;:!?…\"'“”‘’"
_MOVES: dict[Step, Move] = {"hint": "hint", "example": "clarify", "close": "close"}


def details_of(skills: Sequence[Skill], *, is_begun: bool = False) -> str:
    """The skills a turn is about, as data.

    The moment of a skill already begun was said aloud. Written here again, it came
    back as the new moment too.
    """
    fields = {"name", "strong", "mistake"} | (set() if is_begun else {"situation"})
    return json.dumps(
        {one.id: one.model_dump(include=fields) for one in skills}, ensure_ascii=False
    )


def told(progress: Progress, names: Mapping[str, str]) -> str:
    """One step as the tutor is told it: the skill, its bounds and its length."""
    skill_id = progress.skill_id
    if skill_id is None:
        return f"close, in {MAX_WORDS} words at most"
    limit = MAX_EXAMPLE_WORDS if progress.step == "example" else MAX_WORDS
    text = f"{progress.step} for {skill_id} {names[skill_id]}, in {limit} words at most"
    if progress.step not in ("try", "transfer"):
        return text
    if progress.step == "transfer":
        text += ", in a new moment you make up, in another place and with another problem"
    others = "; ".join(name for one, name in names.items() if one != skill_id)
    apart = f", and it must not be about these other skills: {others}" if others else ""
    return f"{text} (the moment must be one where {names[skill_id]} decides the outcome{apart})"


def welcome(snapshot: JobSnapshot) -> str:
    """What the learner hears while Qwen4 still reads the job, from what they chose alone.

    It is written in English, so a lesson in another language begins without it. The
    space at the end lets the page speak the last sentence at once.
    """
    if snapshot.language != "English":
        return ""
    title, chosen_round = (
        " ".join(text.split()).rstrip(".!?") for text in (snapshot.title, snapshot.round)
    )
    is_daily = snapshot.mode == "daily"
    begins = "today's practice" if is_daily else "a lesson"
    named_round = "" if is_daily else f"The round is: {chosen_round}. "
    return (
        f"This is {begins} for {title}. {named_round}"
        "I describe a moment at work, and you say what you would do. "
    )


def lesson_opening(snapshot: JobSnapshot, first: Skill, names: Mapping[str, str]) -> str:
    """The first message. It stays the same while later skills are read.

    It leaves the résumé out, so no example can be drawn from it.
    """
    job = {
        "title": snapshot.title,
        "level": snapshot.level,
        "employer": snapshot.employer,
        "location": snapshot.location,
        "language": snapshot.language,
        "job_text": {passage.id: passage.text for passage in snapshot.passages},
        "skills": dict(names),
    }
    return (
        json.dumps(job, ensure_ascii=False, indent=1)
        + f"\n\n[Tutor notes: begin the lesson with {told(Progress((first.id,)), names)}. "
        f"Skill details: {details_of([first])}]"
    )


@dataclass
class TutorReply:
    """A reply as it arrives. `after` is where the lesson goes if the reply is kept."""

    skills: Sequence[Skill]
    #: Every skill of the job by ID, those still being read included.
    names: Mapping[str, str]
    before: Progress
    answer: str = ""
    is_time_up: bool = False
    raw: str = ""
    after: Progress | None = None
    quote: str = ""
    #: The first line could not be used, so nothing after it may be spoken.
    is_refused: bool = False
    _words_from: int | None = field(default=None, repr=False)
    _said: int = field(default=0, repr=False)

    def __post_init__(self) -> None:
        if not self.answer:
            self.after = self.before

    @property
    def spoken(self) -> str:
        if self._words_from is None:
            return ""
        return self.raw[self._words_from :].partition(MARK)[0].strip()

    def add(self, piece: str) -> str:
        """The new words that can be spoken now: none until the step is known."""
        self.raw += piece
        if self._words_from is None:
            self._read_verdict(is_whole=False)
        return self._new_words()

    def end(self) -> str:
        """The stream stopped, so an unfinished first line will not be finished."""
        if self._words_from is None:
            self._read_verdict(is_whole=True)
        return self._new_words()

    def _new_words(self) -> str:
        if self._words_from is None or self.is_refused:
            return ""
        rest = self.raw[self._words_from :]
        text = rest.partition(MARK)[0]
        if text == rest and text.endswith(MARK[0]):
            text = text[:-1]
        text = text.lstrip()
        new = text[self._said :]
        self._said = max(self._said, len(text))
        return new

    def _read_verdict(self, *, is_whole: bool) -> None:
        text = self.raw.lstrip()
        begins = len(self.raw) - len(text)
        verdict: dict[str, Any] = {}
        if text.startswith(MARK):
            begins_at = text.find("{")
            try:
                verdict, length = json.JSONDecoder().raw_decode(text[max(begins_at, 0) :])
            except ValueError:
                if not is_whole and len(text) <= MAX_VERDICT_CHARS:
                    return
                self._words_from = len(self.raw)
            else:
                self._words_from = begins + max(begins_at, 0) + length
        elif not is_whole and MARK.startswith(text):
            return
        else:
            self._words_from = begins
        self._decide(verdict)

    def _decide(self, verdict: dict[str, Any]) -> None:
        quote = str(verdict.get("quote") or "").strip(_QUOTE_EDGES)
        self.quote = quote if quoted(quote, self.answer) else ""
        if self.after is not None:
            return
        said = verdict.get("shown")
        shown: Shown | None = next((one for one in get_args(Shown) if one == said), None)
        # A yes moves the lesson on, so it needs the words that earned it.
        if shown is None or (shown == "yes" and not self.quote):
            self.is_refused = True
        else:
            self.after = self._after(shown)

    def _after(self, shown: Shown) -> Progress:
        return self.before.after(shown, is_time_up=self.is_time_up)

    def notes(self) -> str:
        """What the tutor is told beside an answer: the step for each judgement."""
        after = {shown: self._after(shown) for shown in get_args(Shown)}
        judged_as: dict[str, list[str]] = {}
        for shown, progress in after.items():
            judged_as.setdefault(told(progress, self.names), []).append(shown)
        steps = "; ".join(f"if {' or '.join(shown)}, {step}" for step, shown in judged_as.items())
        judged = self.before.skill_id
        details = details_of([one for one in self.skills if one.id == judged], is_begun=True)
        # Told both, the tutor used the next skill's moment as this skill's new one.
        can_transfer = any(
            progress.step == "transfer" and progress.skill_id == judged
            for progress in after.values()
        )
        later = {} if can_transfer else {one.skill_id: one.step for one in after.values()}
        only_then = "".join(
            # A cold question makes up its own moment, so it is not shown the job's.
            f" Only for a step about {one.id}: "
            f"{details_of([one], is_begun=later[one.id] == 'transfer')}."
            for one in self.skills
            if one.id != judged and one.id in later
        )
        return (
            f"[Tutor notes, not said by the learner: the answer is about "
            f"{f'{judged} {self.names[judged]}' if judged else 'no skill'}. Next step: {steps}. "
            f"Skill details: {details}.{only_then}]"
        )

    def settle(self) -> str:
        """Counts the answer as partly, and says so for a second attempt at the words."""
        self.after = self._after("partly")
        self.raw, self.is_refused, self._words_from, self._said = "", False, None, 0
        return (
            "\n\n[Tutor notes: this answer counts as partly. "
            f"Next step: {told(self.after, self.names)}.]"
        )

    def turn(self, snapshot: JobSnapshot, seq: int, answer: str) -> InterviewerTurn:
        if self.after is None or not self.spoken:
            raise LLMError("The tutor said nothing.")
        return InterviewerTurn(
            snapshot_id=snapshot.id,
            seq=seq,
            move=_MOVES.get(self.after.step, "change") if answer else "open",
            text=self.spoken[:1_200],
            because=self.quote[:400],
            skill_id=self.after.skill_id,
            step=self.after.step,
        )


async def teach(
    provider: LLMProvider, first_message: str, turns: Sequence[str], reply: TutorReply
) -> AsyncGenerator[str, None]:
    """The next reply's spoken words, asked for a second time if the first cannot be used."""
    async with aclosing(_attempt(provider, first_message, turns, reply)) as pieces:
        async for words in pieces:
            yield words
    if not reply.is_refused:
        return
    settled = [*turns[:-1], turns[-1] + reply.settle()]
    async with aclosing(_attempt(provider, first_message, settled, reply)) as pieces:
        async for words in pieces:
            yield words


async def _attempt(
    provider: LLMProvider, first_message: str, turns: Sequence[str], reply: TutorReply
) -> AsyncGenerator[str, None]:
    pieces = stream_text(
        provider,
        ANY_JOB_TUTOR.text,
        first_message,
        max_tokens=LESSON_TOKENS,
        temperature=TEMPERATURE,
        turns=turns,
    )
    async with aclosing(pieces):
        async for piece in pieces:
            words = reply.add(piece)
            if reply.is_refused:
                return
            if words:
                yield words
    words = reply.end()
    if words:
        yield words
