import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from packages.core.storage import LocalStorage
from packages.interview.anyjob.contracts import JobSnapshot
from packages.interview.anyjob.exam_contracts import ExamSpec, ExamTask, SealedExam
from packages.interview.anyjob.exam_records import delete, newest_first, read, seal
from packages.interview.anyjob.judge import Criterion, Report, Rubric


@pytest.fixture
def teacher_exam() -> SealedExam:
    job = JobSnapshot(
        basis="title_only",
        title="Teacher",
        level="",
        employer="",
        location="",
        language="English",
        round="Practice",
        minutes=10,
        passages=(),
        facts=(),
    )
    spec = ExamSpec(
        job=job,
        rubric=Rubric(
            snapshot_id=job.id,
            criteria=(
                Criterion(
                    skill_id="instruction",
                    name="Instruction",
                    weight=100,
                    levels=("Missed", "Started", "Partial", "Clear", "Adapted"),
                ),
            ),
            critical_skills=frozenset({"instruction"}),
        ),
        welcome="Hello.",
        closing="That is all.",
        tasks=(
            ExamTask(
                skill_id="instruction",
                situation="A class is starting a new topic.",
                plain="A class is starting a new topic.",
                change="A student arrives after the explanation.",
            ),
        ),
    )
    return SealedExam(
        id=uuid4(),
        spec=spec,
        started_at=datetime(2026, 12, 28, 10, tzinfo=UTC),
        ended_at=datetime(2026, 12, 28, 10, 5, tzinfo=UTC),
        ended_by="finished",
        used_s=300,
        turns=(),
        report=Report(state="ready", passed=True, score=90),
        graded_by="test",
    )


def test_seal_is_write_once_and_delete_removes_record(
    tmp_path: Path, teacher_exam: SealedExam
) -> None:
    storage = LocalStorage(tmp_path)
    key = seal(storage, teacher_exam)

    assert key == f"interview-exams/{teacher_exam.id}.json"
    assert json.loads(storage.get(key))["digest"] == teacher_exam.digest
    assert read(storage, teacher_exam.id) == teacher_exam
    with pytest.raises(FileExistsError):
        seal(storage, teacher_exam.model_copy(update={"used_s": 200}))
    assert newest_first(storage) == ([teacher_exam], [])
    delete(storage, teacher_exam.id)
    assert newest_first(storage) == ([], [])
    with pytest.raises(FileNotFoundError):
        read(storage, teacher_exam.id)


def test_listing_isolates_corrupt_files_and_sorts_by_end_time(
    tmp_path: Path, teacher_exam: SealedExam
) -> None:
    storage = LocalStorage(tmp_path)
    latest = teacher_exam.model_copy(
        update={"id": uuid4(), "ended_at": teacher_exam.ended_at + timedelta(minutes=1)}
    )
    tampered = teacher_exam.model_copy(update={"id": uuid4()})
    seal(storage, latest)
    bad_key = seal(storage, tampered)
    seal(storage, teacher_exam)
    changed = json.loads(storage.get(bad_key))
    changed["exam"]["used_s"] = 0
    storage.put(bad_key, json.dumps(changed).encode())
    broken_id = uuid4()
    storage.put(f"interview-exams/{broken_id}.json", b'{"exam":')

    with pytest.raises(ValueError, match="digest differs"):
        read(storage, tampered.id)
    exams, broken = newest_first(storage)
    assert exams == [latest, teacher_exam]
    assert set(broken) == {str(tampered.id), str(broken_id)}


def test_seal_cleans_up_alternate_key_if_another_write_wins(
    tmp_path: Path, teacher_exam: SealedExam, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorage(tmp_path)
    put_new = storage.put_new

    def write_after_winner(key: str, data: bytes) -> str:
        put_new(key, data)
        return put_new(key, data)

    monkeypatch.setattr(storage, "put_new", write_after_winner)

    with pytest.raises(FileExistsError):
        seal(storage, teacher_exam)
    assert newest_first(storage) == ([teacher_exam], [])
