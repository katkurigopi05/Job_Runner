"""Finished practices, kept as one write-once JSON file each in local storage.

Text only: what was asked, what was answered and how it was judged. Everything that is
remembered is worked out from these files (`memory.py`), so deleting one undoes it.
"""

from __future__ import annotations

import json
from typing import Literal
from uuid import UUID

from packages.core.storage import StorageBackend
from packages.interview.anyjob.contracts import Frozen, Skill
from packages.interview.anyjob.exam_contracts import digest_of
from packages.interview.anyjob.export import PracticeExport

_DIRECTORY = "interview-practices"


class Chosen(Frozen):
    """Why a daily practice asked about a skill, as the person was told it."""

    skill: str
    kind: Literal["recall", "weak", "new"]
    why: str


class PracticeRecord(Frozen):
    format: Literal["jobrunner.practice-record"] = "jobrunner.practice-record"
    version: Literal[1] = 1
    id: UUID
    practice: PracticeExport
    #: What the job was found to need, those never asked about included.
    skills: tuple[Skill, ...]
    #: Empty for every other kind of practice.
    chosen: tuple[Chosen, ...] = ()


def _key(practice_id: UUID | str) -> str:
    return f"{_DIRECTORY}/{UUID(str(practice_id))}.json"


def _body(record: PracticeRecord) -> dict[str, object]:
    body = record.model_dump(mode="json")
    rubric = body["practice"]["rubric"]
    if rubric is not None:
        # A set has no order of its own, and the digest needs one.
        rubric["critical_skills"] = sorted(rubric["critical_skills"])
    return body


def keep(storage: StorageBackend, record: PracticeRecord) -> None:
    key = _key(record.id)
    body = _body(record)
    data = json.dumps({"digest": digest_of(body), "record": body}, ensure_ascii=False).encode()
    if storage.exists(key):
        raise FileExistsError(key)
    written = storage.put_new(key, data)
    if written != key:
        storage.delete(written)
        raise FileExistsError(key)


def read(storage: StorageBackend, practice_id: UUID | str) -> PracticeRecord:
    saved = json.loads(storage.get(_key(practice_id)))
    if not isinstance(saved, dict) or "record" not in saved:
        raise ValueError(f"Invalid practice record: {practice_id}")
    if saved.get("digest") != digest_of(saved["record"]):
        raise ValueError(f"Practice digest differs: {practice_id}")
    record = PracticeRecord.model_validate(saved["record"])
    if record.id != UUID(str(practice_id)):
        raise ValueError(f"Practice ID differs: {practice_id}")
    return record


def newest_first(storage: StorageBackend) -> tuple[list[PracticeRecord], list[str]]:
    """Every practice that can be read, and the names of the files that cannot."""
    records, broken = [], []
    for path in sorted(storage.path_for(_DIRECTORY).glob("*.json")):
        try:
            records.append(read(storage, path.stem))
        except (ValueError, OSError, RecursionError):
            broken.append(path.stem)
    records.sort(key=lambda one: one.practice.ended_at or one.practice.started_at, reverse=True)
    return records, broken


def delete(storage: StorageBackend, practice_id: UUID | str) -> None:
    storage.delete(_key(practice_id))
