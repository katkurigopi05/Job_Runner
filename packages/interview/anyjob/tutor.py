"""Which step a lesson takes next, and what the learner showed. No model, no clock.

Every value here is replaced, never changed: a reply drafted for a revision that is
then dropped leaves the lesson where it was.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from typing import Literal

from packages.interview.anyjob.contracts import Frozen, Step

Shown = Literal["yes", "partly", "no"]
Result = Literal["without_help", "with_help", "not_yet"]

#: Answers to a skill's first moment. The transfer comes after them, once.
MAX_TRIES = 3

_NOT_CARRIED = "Shown once, but not yet in a new moment."


@dataclass(frozen=True)
class Outcome:
    """The best a learner did with one skill they answered about."""

    skill_id: str
    result: Result
    #: The transfer was answered, and the skill was not fully there.
    was_not_carried: bool = False


@dataclass(frozen=True)
class Progress:
    """The step just asked, and everything shown before it."""

    skill_ids: tuple[str, ...]
    step: Step = "try"
    at: int = 0
    tries: int = 1
    has_had_help: bool = False
    outcomes: tuple[Outcome, ...] = ()
    #: False while later skills are still being read.
    is_whole: bool = True

    @property
    def needs_more(self) -> bool:
        """An answer now could end the last skill known, and more are being read."""
        is_last = self.at + 1 >= len(self.skill_ids)
        can_move_on = self.step == "transfer" or self.tries >= MAX_TRIES
        return not self.is_whole and self.step != "close" and is_last and can_move_on

    def knowing(self, skill_ids: Sequence[str], *, is_whole: bool) -> Progress:
        """The same place, with the skills read since. They only ever join at the end."""
        return replace(self, skill_ids=tuple(skill_ids), is_whole=is_whole)

    @property
    def skill_id(self) -> str | None:
        return None if self.step == "close" else self.skill_ids[self.at]

    def after(self, shown: Shown, *, is_time_up: bool = False) -> Progress:
        """The step that follows an answer which showed the skill this much."""
        if self.step == "close":
            return self
        noted = replace(self, outcomes=self._outcomes(shown))
        return replace(noted, step="close") if is_time_up else noted._next(shown)

    def _outcomes(self, shown: Shown) -> tuple[Outcome, ...]:
        skill_id = self.skill_ids[self.at]
        before = next((item for item in self.outcomes if item.skill_id == skill_id), None)
        kept = tuple(item for item in self.outcomes if item is not before)
        if self.step == "transfer" and before is not None and shown != "yes":
            return (*kept, replace(before, was_not_carried=True))
        result: Result = "not_yet"
        if shown == "yes":
            is_helped = self.has_had_help and self.step != "transfer"
            result = "with_help" if is_helped else "without_help"
        return (*kept, Outcome(skill_id, result))

    def _next(self, shown: Shown) -> Progress:
        if self.step == "transfer":
            return self._next_skill()
        if shown == "yes":
            return replace(self, step="transfer")
        if self.tries >= MAX_TRIES:
            return self._next_skill()
        step: Step = "hint" if shown == "partly" and self.step != "hint" else "example"
        return replace(self, step=step, tries=self.tries + 1, has_had_help=True)

    def _next_skill(self) -> Progress:
        if self.at + 1 < len(self.skill_ids):
            return Progress(
                self.skill_ids, at=self.at + 1, outcomes=self.outcomes, is_whole=self.is_whole
            )
        if not self.is_whole:
            raise ValueError("The next skill is still being read.")
        return replace(self, step="close")


class TaughtSkill(Frozen):
    skill: str
    note: str = ""


class NextPractice(Frozen):
    """One thing to do, and when the first of today's skills comes back."""

    on: date
    skill: str
    action: str


class LessonSummary(Frozen):
    """How a lesson ended. It has no score, because teaching never gives a mark."""

    state: Literal["taught"] = "taught"
    without_help: tuple[TaughtSkill, ...] = ()
    with_help: tuple[TaughtSkill, ...] = ()
    not_yet: tuple[TaughtSkill, ...] = ()
    not_reached: tuple[str, ...] = ()
    #: The skill to begin with next time; empty when every one was shown without help.
    try_first: str = ""
    #: Worked out from everything saved, so it is never saved itself.
    next: NextPractice | None = None


def summarise(progress: Progress | None, names: Mapping[str, str]) -> LessonSummary:
    """`names` holds every skill the job was found to need, by ID, in order."""
    outcomes = progress.outcomes if progress else ()
    answered = {outcome.skill_id for outcome in outcomes}

    def having(result: Result) -> tuple[TaughtSkill, ...]:
        return tuple(
            TaughtSkill(
                skill=names[outcome.skill_id],
                note=_NOT_CARRIED if outcome.was_not_carried else "",
            )
            for outcome in outcomes
            if outcome.result == result
        )

    without_help, with_help, not_yet = (
        having("without_help"),
        having("with_help"),
        having("not_yet"),
    )
    not_reached = tuple(name for skill_id, name in names.items() if skill_id not in answered)
    weakest_first = (
        *(item.skill for item in not_yet),
        *(item.skill for item in with_help),
        *(item.skill for item in without_help if item.note),
        *not_reached,
    )
    return LessonSummary(
        without_help=without_help,
        with_help=with_help,
        not_yet=not_yet,
        not_reached=not_reached,
        try_first=next(iter(weakest_first), ""),
    )
