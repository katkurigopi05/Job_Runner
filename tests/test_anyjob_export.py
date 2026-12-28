import uuid
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.api.routers.interview_anyjob import router
from packages.interview.anyjob.contracts import CandidateTurn, Fact, InterviewerTurn, JobSnapshot
from packages.interview.anyjob.export import Grading, export_practice, load_export
from packages.interview.anyjob.judge import Criterion, Report, ReportCriterion, Rubric
from packages.interview.anyjob.sessions import Draft, Session, get_sessions
from packages.interview.anyjob.tutor import LessonSummary

START = datetime(2026, 12, 27, 23, tzinfo=UTC)
END = datetime(2026, 12, 28, tzinfo=UTC)


@pytest.fixture
def session():
    job = JobSnapshot(
        basis="title_only",
        title="Dispatcher",
        level="",
        employer="",
        location="",
        language="English",
        round="first interview",
        minutes=15,
        passages=(),
        facts=(Fact(id="r1", text="Coordinated weekend shifts."),),
    )
    return Session(uuid.uuid4(), job, Mock(), Mock(), started_on=START)


def interviewer(job, seq, text):
    return InterviewerTurn(snapshot_id=job.id, seq=seq, move="probe", text=text)


def test_round_trip_and_exact_quote_positions(session):
    session.turns.extend(
        (
            interviewer(session.snapshot, 0, "What happened?"),
            CandidateTurn(seq=1, revision=2, text="I called the lead."),
            interviewer(session.snapshot, 1, "What did you do next?"),
        )
    )
    answer = CandidateTurn(seq=2, revision=3, text="🛠️ First, I called the lead. Then I logged it.")
    session.draft = Draft(answer)
    session.finished_on = END
    session.rubric = Rubric(
        snapshot_id=session.snapshot.id,
        criteria=(
            Criterion(
                skill_id="s1",
                name="Coordination",
                weight=100,
                levels=("Absent", "Low", "Some", "Good", "Strong"),
            ),
        ),
    )
    session.report = Report(
        state="ready",
        criteria=(
            ReportCriterion(
                skill="Coordination",
                quote="called the lead",
                answer_id="2",
                level=3,
                why="You escalated.",
                next_step="Explain when.",
            ),
        ),
    )
    session.grading = Grading(model="test-model", prompt="any_job_judge", prompt_version=2)

    saved = export_practice(session)
    restored = load_export(saved.model_dump_json())
    assert restored == saved
    assert (saved.format, saved.version) == ("jobrunner.practice", 1)
    assert (saved.started_at, saved.ended_at) == (START, END)
    assert saved.job == session.snapshot
    assert saved.rubric == session.rubric
    assert saved.grading == session.grading
    assert [turn.speaker for turn in saved.turns] == [
        "interviewer",
        "candidate",
        "interviewer",
        "candidate",
    ]
    assert [turn.revision for turn in saved.turns] == [0, 2, 2, 3]
    (position,) = saved.quote_positions
    assert (position.criterion_index, position.answer_number) == (0, 2)
    assert answer.text[position.start : position.end] == session.report.criteria[0].quote
    assert saved.contains.resume_lines
    assert saved.contains.audio is False


def test_unknown_version_is_refused():
    with pytest.raises(ValueError, match="Unsupported practice export version 2"):
        load_export(b'{"format":"jobrunner.practice","version":2}')


def test_lesson(session):
    session.snapshot = session.snapshot.model_copy(update={"mode": "learn", "facts": ()})
    session.finished_on = END
    session.report = LessonSummary(try_first="Coordination")

    saved = load_export(export_practice(session).model_dump_json())
    assert saved.job.mode == "learn"
    assert saved.report == session.report
    assert saved.grading is None
    assert saved.rubric is None
    assert saved.contains.resume_lines is None


def test_download_without_report(session):
    sessions = Mock()
    sessions.get.return_value = session
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_sessions] = lambda: sessions

    with TestClient(app) as client:
        response = client.get(f"/interview/any-job/sessions/{session.id}/export")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert (
        response.headers["content-disposition"] == 'attachment; filename="practice-2026-12-27.json"'
    )
    assert response.headers["cache-control"] == "no-store"
    sessions.get.assert_called_once_with(session.id)

    saved = load_export(response.content)
    assert saved.report is None
    assert saved.grading is None
    assert saved.ended_at is None
    assert saved.quote_positions == ()
