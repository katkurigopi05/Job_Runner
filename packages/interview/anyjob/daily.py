"""Today's short practice: up to three cold questions, help once each, then a next date.

It is a lesson over skills that are already known, so it needs no reading of the job. Every
question is a new moment: one that was used before would test the memory of the answer.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from uuid import UUID

from packages.interview.anyjob.contracts import JobSnapshot, Step
from packages.interview.anyjob.memory import JobMemory, TodayItem, weakness
from packages.interview.anyjob.role_map import SkillsRead
from packages.interview.anyjob.tutor import NextPractice, Progress, Shown
from packages.interview.anyjob.tutor_turn import details_of, told

MINUTES = 8


@dataclass(frozen=True)
class DailyProgress(Progress):
    """Asked cold in a new moment, helped once if it was not all there, then the next."""

    step: Step = "transfer"

    def _next(self, shown: Shown) -> Progress:
        if shown == "yes" or self.step != "transfer":
            return self._next_skill()
        step: Step = "hint" if shown == "partly" else "example"
        return replace(self, step=step, tries=self.tries + 1, has_had_help=True)

    def _next_skill(self) -> Progress:
        if self.at + 1 >= len(self.skill_ids):
            return replace(self, step="close")
        return DailyProgress(self.skill_ids, at=self.at + 1, outcomes=self.outcomes)


def daily_snapshot(job: JobSnapshot) -> JobSnapshot:
    """The same job without the résumé, which a drill has no use for."""
    return job.model_copy(update={"mode": "daily", "minutes": MINUTES, "facts": ()})


@dataclass(frozen=True)
class DailyPlan:
    job_key: str
    items: tuple[TodayItem, ...]

    def skills(self) -> SkillsRead:
        """Numbered afresh, because skills of two practices can carry the same ID."""
        skills = tuple(
            item.skill.skill.model_copy(update={"id": f"s{number}"})
            for number, item in enumerate(self.items, 1)
        )
        return SkillsRead({one.id: one.name for one in skills}, skills, is_whole=True)

    def opening(self, snapshot: JobSnapshot) -> str:
        """The first message, the same for the whole practice."""
        read = self.skills()
        used = {
            skill.id: list(item.skill.asked)
            for skill, item in zip(read.skills, self.items, strict=True)
            if item.skill.asked
        }
        job = {
            "title": snapshot.title,
            "level": snapshot.level,
            "employer": snapshot.employer,
            "language": snapshot.language,
            "job_text": {passage.id: passage.text for passage in snapshot.passages},
            "skills": dict(read.names),
            "moments_already_used": used,
        }
        first = DailyProgress(tuple(read.names))
        return (
            json.dumps(job, ensure_ascii=False, indent=1)
            + f"\n\n[Tutor notes: begin with {told(first, read.names)}. A new moment is never a "
            f"moment like one already used. Skill details: "
            f"{details_of(read.skills[:1], is_begun=True)}]"
        )


def next_practice(memory: JobMemory, practice_id: UUID) -> NextPractice | None:
    """One thing to do after a practice, and the day the first of its skills comes back."""
    practised = [
        (one.due_on, one)
        for one in memory.skills
        if one.due_on is not None and one.attempts[-1].practice_id == practice_id
    ]
    if not practised:
        return None
    on, first = min(practised, key=lambda pair: pair[0])
    weakest = min((one for _, one in practised), key=weakness)
    action = (
        "Nothing to repeat today."
        if weakest.standing == "alone"
        else "Before then, say aloud what you would do. "
        f"What a good answer needs: {weakest.skill.strong}"
    )
    return NextPractice(on=on, skill=first.skill.name, action=action)
