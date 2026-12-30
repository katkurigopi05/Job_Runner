"""What the page is shown of the memory, and the changes the owner can make to it."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from typing import Literal
from uuid import UUID

from packages.core.storage import StorageBackend
from packages.interview.anyjob import exam_records, practice_records
from packages.interview.anyjob.contracts import Frozen, JobSnapshot, Mode
from packages.interview.anyjob.daily import next_practice
from packages.interview.anyjob.memory import (
    JobMemory,
    Kind,
    RememberedSkill,
    Standing,
    job_key,
    plan_today,
    remember,
)
from packages.interview.anyjob.practice_records import Chosen, PracticeRecord
from packages.interview.anyjob.tutor import LessonSummary

#: The day of each interview, by job. The only thing here that is not worked out.
_DATES = "interview-dates.json"


class SkillView(Frozen):
    name: str
    standing: Standing | None
    #: The person's own words from the last answer that was quoted. A claim, not a fact.
    quote: str
    times: int
    last_on: date | None
    due_on: date | None


class TodayView(Frozen):
    skill: str
    kind: Kind
    why: str


class JobView(Frozen):
    key: str
    title: str
    level: str
    employer: str
    last_on: date
    interview_on: date | None
    today: tuple[TodayView, ...]
    skills: tuple[SkillView, ...]


class PracticeView(Frozen):
    id: UUID
    job_key: str
    title: str
    mode: Mode
    ended_at: datetime
    chosen: tuple[Chosen, ...]


class MemoryView(Frozen):
    jobs: tuple[JobView, ...]
    practices: tuple[PracticeView, ...]
    #: Files that were changed or damaged. They are not counted.
    broken: tuple[str, ...]


class PracticeRecords(Frozen):
    format: Literal["jobrunner.practice-records"] = "jobrunner.practice-records"
    version: Literal[1] = 1
    exported_at: datetime
    interview_dates: dict[str, date]
    records: tuple[PracticeRecord, ...]


def today() -> date:
    """By this machine's clock, like the dates of the practices."""
    return datetime.now().astimezone().date()


def _dates(storage: StorageBackend) -> dict[str, date]:
    try:
        saved = json.loads(storage.get(_DATES))
    except FileNotFoundError:
        return {}
    return {key: date.fromisoformat(on) for key, on in saved.items()}


def set_interview_date(storage: StorageBackend, key: str, on: date | None) -> None:
    others = {job: day for job, day in _dates(storage).items() if job != key}
    dates = others if on is None else {**others, key: on}
    body = {job: day.isoformat() for job, day in dates.items()}
    storage.put(_DATES, json.dumps(body, indent=1).encode())


def remembered(storage: StorageBackend) -> list[JobMemory]:
    records, _ = practice_records.newest_first(storage)
    exams, _ = exam_records.newest_first(storage)
    return remember(records, exams, interview_dates=_dates(storage))


def find(storage: StorageBackend, key: str) -> JobMemory | None:
    return next((one for one in remembered(storage) if one.key == key), None)


def _skill_view(one: RememberedSkill) -> SkillView:
    return SkillView(
        name=one.skill.name,
        standing=one.standing,
        quote=next((item.quote for item in reversed(one.attempts) if item.quote), ""),
        times=len(one.attempts),
        last_on=one.last_on,
        due_on=one.due_on,
    )


def _job_view(memory: JobMemory, on: date) -> JobView:
    return JobView(
        key=memory.key,
        title=memory.job.title,
        level=memory.job.level,
        employer=memory.job.employer,
        last_on=memory.last_on,
        interview_on=memory.interview_on,
        today=tuple(
            TodayView(skill=item.skill.skill.name, kind=item.kind, why=item.why)
            for item in plan_today(memory, on)
        ),
        skills=tuple(map(_skill_view, memory.skills)),
    )


def memory_view(storage: StorageBackend, on: date) -> MemoryView:
    records, broken = practice_records.newest_first(storage)
    exams, _ = exam_records.newest_first(storage)
    memories = remember(records, exams, interview_dates=_dates(storage))
    return MemoryView(
        jobs=tuple(_job_view(memory, on) for memory in memories if memory.skills),
        practices=tuple(
            PracticeView(
                id=record.id,
                job_key=job_key(record.practice.job),
                title=record.practice.job.title,
                mode=record.practice.job.mode,
                ended_at=record.practice.ended_at or record.practice.started_at,
                chosen=record.chosen,
            )
            for record in records
        ),
        broken=tuple(broken),
    )


def forget_job(storage: StorageBackend, key: str) -> int:
    """Deletes every practice of one job, and its interview date. Its exams stay."""
    records, _ = practice_records.newest_first(storage)
    gone = [record.id for record in records if job_key(record.practice.job) == key]
    for practice_id in gone:
        practice_records.delete(storage, practice_id)
    set_interview_date(storage, key, None)
    return len(gone)


def export_all(storage: StorageBackend) -> PracticeRecords:
    records, _ = practice_records.newest_first(storage)
    return PracticeRecords(
        exported_at=datetime.now(UTC), interview_dates=_dates(storage), records=tuple(records)
    )


def with_next(
    storage: StorageBackend, practice_id: UUID, job: JobSnapshot, summary: LessonSummary
) -> LessonSummary:
    """The summary with one thing to do and the day to come back."""
    memory = find(storage, job_key(job))
    if memory is None:
        return summary
    return summary.model_copy(update={"next": next_practice(memory, practice_id)})
