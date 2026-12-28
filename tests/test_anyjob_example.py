"""An invented practice can be loaded and served without starting a session."""

import json

import httpx
import pytest
from fastapi import FastAPI

from apps.api.main import app
from apps.api.routers import interview_anyjob
from packages.interview.anyjob.contracts import CandidateTurn, InterviewerTurn, JobChoice
from packages.interview.anyjob.example import Example, ExampleLoadError, load
from packages.interview.anyjob.judge import Report, ReportCriterion
from packages.interview.anyjob.sessions import get_sessions
from packages.interview.anyjob.snapshot import freeze


@pytest.fixture
def example_data():
    choice = JobChoice(title="Trail Steward", description="Clear storm debris from hiking trails.")
    job = freeze(choice, basis="pasted", description=choice.description)
    opening = InterviewerTurn(
        snapshot_id=job.id, seq=0, move="open", text="How did you handle a blocked trail?"
    )
    answer = CandidateTurn(seq=1, text="I closed the trail and reported the fallen tree.")
    followup = InterviewerTurn(
        snapshot_id=job.id,
        seq=1,
        move="probe",
        text="How did you mark the closure?",
        because="I closed the trail",
    )
    report = Report(
        state="ready",
        score=75,
        passed=True,
        criteria=(
            ReportCriterion(
                skill="Trail safety",
                level=3,
                quote="reported the fallen tree",
                why="You alerted the maintenance crew.",
                next_step="Explain how you marked the closure.",
            ),
        ),
    )
    return {
        "version": 1,
        "is_invented": True,
        "job": job.model_dump(mode="json"),
        "turns": [
            {"speaker": "interviewer", "turn": opening.model_dump(mode="json")},
            {"speaker": "candidate", "turn": answer.model_dump(mode="json")},
            {"speaker": "interviewer", "turn": followup.model_dump(mode="json")},
        ],
        "report": report.model_dump(mode="json"),
    }


def test_load_example(tmp_path, example_data):
    path = tmp_path / "practice.json"
    example = Example.model_validate(example_data)
    path.write_text(example.model_dump_json(), encoding="utf-8")

    assert load(path) == example
    with pytest.raises(ValueError, match="frozen"):
        example.version = 1


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("report", "Report quote"),
        ("because", "because"),
        ("order", "turn order"),
        ("invented", "is_invented"),
        ("version", "version"),
        ("json", "JSON"),
    ],
)
def test_load_rejects_invalid_example(tmp_path, example_data, case, message):
    if case == "report":
        example_data["report"]["criteria"][0]["quote"] = "mark the closure"
    elif case == "because":
        example_data["turns"][2]["turn"]["because"] = "blocked trail"
    elif case == "order":
        example_data["turns"].reverse()
    elif case == "invented":
        example_data["is_invented"] = False
    elif case == "version":
        example_data["version"] = 2
    path = tmp_path / "practice.json"
    path.write_text("{" if case == "json" else json.dumps(example_data), encoding="utf-8")

    with pytest.raises(ExampleLoadError, match=message) as error:
        load(path)
    assert str(path) in str(error.value)


@pytest.mark.asyncio
async def test_example_route_without_sessions(tmp_path, example_data, monkeypatch):
    path = tmp_path / "practice.json"
    example = Example.model_validate(example_data)
    path.write_text(example.model_dump_json(), encoding="utf-8")
    monkeypatch.setattr(interview_anyjob, "EXAMPLE_PATH", path)

    def unexpected_sessions():
        pytest.fail("The example route reached the live session dependency.")

    server = FastAPI(exception_handlers=app.exception_handlers)
    server.include_router(interview_anyjob.router)
    server.dependency_overrides[get_sessions] = unexpected_sessions
    transport = httpx.ASGITransport(app=server)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/interview/any-job/example")
        assert response.status_code == 200
        assert response.json() == example_data

        path.unlink()
        response = await client.get("/interview/any-job/example")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"
