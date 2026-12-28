"""Write-once exam records in local storage."""

import json
from uuid import UUID

from packages.core.storage import StorageBackend
from packages.interview.anyjob.exam_contracts import SealedExam, digest_of

_DIRECTORY = "interview-exams"


def _key(exam_id: UUID | str) -> str:
    return f"{_DIRECTORY}/{UUID(str(exam_id))}.json"


def seal(storage: StorageBackend, exam: SealedExam) -> str:
    key = _key(exam.id)
    if storage.exists(key):
        raise FileExistsError(key)
    body = exam.model_dump(mode="json")
    body["spec"]["rubric"]["critical_skills"] = sorted(exam.spec.rubric.critical_skills)
    data = json.dumps({"digest": exam.digest, "exam": body}, ensure_ascii=False).encode()
    written = storage.put_new(key, data)
    if written != key:
        storage.delete(written)
        raise FileExistsError(key)
    return key


def read(storage: StorageBackend, exam_id: UUID | str) -> SealedExam:
    record = json.loads(storage.get(_key(exam_id)))
    if not isinstance(record, dict) or "exam" not in record:
        raise ValueError(f"Invalid exam record: {exam_id}")
    body = record["exam"]
    if record.get("digest") != digest_of(body):
        raise ValueError(f"Exam digest differs: {exam_id}")
    exam = SealedExam.model_validate(body)
    if exam.id != UUID(str(exam_id)):
        raise ValueError(f"Exam ID differs: {exam_id}")
    return exam


def newest_first(storage: StorageBackend) -> tuple[list[SealedExam], list[str]]:
    exams = []
    broken = []
    for path in sorted(storage.path_for(_DIRECTORY).glob("*.json")):
        try:
            exams.append(read(storage, path.stem))
        except (ValueError, OSError, RecursionError):
            broken.append(path.stem)
    exams.sort(key=lambda exam: exam.ended_at, reverse=True)
    return exams, broken


def delete(storage: StorageBackend, exam_id: UUID | str) -> None:
    storage.delete(_key(exam_id))
