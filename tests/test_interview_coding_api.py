"""Coding and design routes use the guarded app and real test database."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from httpx import AsyncClient
from pytest import MonkeyPatch
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.api.routers import interview_coding
from packages.core.models_interview_coding import InterviewCodingAttempt
from packages.interview.coding import problems
from packages.interview.coding.contracts import (
    AttemptOut,
    CaseResult,
    CaseSpec,
    Language,
    RunnerName,
    RunnerUnavailable,
    RunResult,
)


@pytest.fixture(autouse=True)
def problem_bank(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(
        problems, "PROBLEM_PATH", Path(__file__).parent / "fixtures/coding_problems.json"
    )


async def test_problem_routes_serialize_visible_tests_only(client: AsyncClient) -> None:
    listing = await client.get("/interview/coding/problems")
    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()] == ["double-number", "square-number"]
    detail = await client.get("/interview/coding/problems/double-number")
    assert detail.status_code == 200
    assert detail.json()["visible_tests"] == [{"name": "sample", "args": [3], "expected": 6}]
    for response in (listing, detail):
        assert "hidden_tests" not in response.text
        assert "reference" not in response.text
        assert "private-" not in response.text
    missing = await client.get("/interview/coding/problems/missing")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"


async def test_run_and_submit_persist_results_without_hidden_content(
    client: AsyncClient,
    committing_sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: MonkeyPatch,
) -> None:
    selections: list[RunnerName | None] = []
    case_names: list[list[str]] = []

    class FakeRunner:
        async def run(
            self,
            language: Language,
            code: str,
            stdin: str,
            entrypoint: str | None,
            tests: list[CaseSpec] | None,
        ) -> RunResult:
            assert tests is not None
            assert (language, code, stdin, entrypoint) == ("python", "code", "input", "double")
            case_names.append([case.name for case in tests])
            has_hidden = len(tests) > 1
            return RunResult(
                stdout="private-diagnostic" if has_hidden else "output",
                stderr="private-diagnostic" if has_hidden else "",
                exit_code=0,
                timed_out=False,
                truncated=False,
                runner="local",
                duration_ms=5,
                tests=[
                    CaseResult(
                        name=case.name,
                        passed=index == 0,
                        message="private-diagnostic" if index else "",
                    )
                    for index, case in enumerate(tests)
                ],
            )

    def pick_runner(name: RunnerName | None) -> FakeRunner:
        selections.append(name)
        return FakeRunner()

    monkeypatch.setattr(interview_coding, "get_runner", pick_runner)
    payload = dict(
        language="python", code="code", stdin="input", problem_id="double-number", runner="local"
    )
    visible = await client.post("/interview/coding/run", json=payload)
    assert visible.status_code == 200
    assert visible.json()["stdout"] == "output"
    assert visible.json()["tests"] == [{"name": "sample", "passed": True, "message": ""}]
    submitted = await client.post("/interview/coding/run", json={**payload, "mode": "submit"})
    assert submitted.status_code == 200
    assert "private-" not in submitted.text
    assert len(submitted.json()["tests"]) == 6
    assert selections == ["local", "local"]
    assert [len(cases) for cases in case_names] == [1, 6]
    async with committing_sessionmaker() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT code, result_json FROM interview_coding_attempts WHERE problem_id = :id"
                ),
                {"id": "double-number"},
            )
        ).all()
    assert len(rows) == 2
    assert all(code == "code" and "private-" not in result for code, result in rows)


async def test_coding_attempts_report_only_metadata_from_runs_and_submissions(
    client: AsyncClient, monkeypatch: MonkeyPatch
) -> None:
    result = RunResult(
        stdout="output",
        stderr="diagnostic",
        exit_code=0,
        timed_out=False,
        truncated=False,
        runner="local",
        duration_ms=5,
    )
    runner = SimpleNamespace(
        run=AsyncMock(
            side_effect=[
                result,
                result.model_copy(
                    update={
                        "tests": [
                            CaseResult(name="sample", passed=True),
                            CaseResult(
                                name="private-case", passed=False, message="private-diagnostic"
                            ),
                        ]
                    }
                ),
            ]
        ),
    )
    monkeypatch.setattr(interview_coding, "get_runner", lambda _: runner)
    payload = {"language": "python", "code": "source code"}
    plain = await client.post("/interview/coding/run", json=payload)
    submitted = await client.post(
        "/interview/coding/run", json={**payload, "problem_id": "double-number", "mode": "submit"}
    )
    assert plain.status_code == submitted.status_code == 200

    response = await client.get("/interview/coding/attempts")
    assert response.status_code == 200
    attempts = [AttemptOut.model_validate(item) for item in response.json()[:2]]
    assert [
        (attempt.mode, attempt.problem_id, attempt.passed, attempt.total) for attempt in attempts
    ] == [("submit", "double-number", 1, 2), ("run", None, None, None)]
    assert all((attempt.language, attempt.runner) == ("python", "local") for attempt in attempts)


async def test_coding_attempts_limit_applies_after_problem_filter(
    client: AsyncClient, committing_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    result = RunResult(
        stdout="output",
        stderr="",
        exit_code=0,
        timed_out=False,
        truncated=False,
        runner="docker",
        duration_ms=5,
    )
    start = datetime.now(UTC) + timedelta(days=1)
    async with committing_sessionmaker() as session:
        session.add_all(
            [
                InterviewCodingAttempt(
                    id=UUID(int=index),
                    problem_id="history-first" if index <= 51 else "history-second",
                    language="python",
                    code="source code",
                    result_json=result.model_dump_json(),
                    runner="docker",
                    created_at=start + timedelta(seconds=index),
                )
                for index in range(1, 53)
            ]
        )
        await session.commit()

    for params, newest in (({}, 52), ({"problem_id": "history-first"}, 51)):
        response = await client.get("/interview/coding/attempts", params=params)
        assert response.status_code == 200
        attempts = [AttemptOut.model_validate(item) for item in response.json()]
        assert [attempt.id for attempt in attempts] == [
            UUID(int=index) for index in range(newest, newest - 50, -1)
        ]
        assert all(attempt.mode == "run" for attempt in attempts)


async def test_unavailable_runner_returns_503_without_fallback(
    client: AsyncClient, monkeypatch: MonkeyPatch
) -> None:
    selections: list[RunnerName | None] = []

    class Unavailable:
        async def run(self, *args: object) -> RunResult:
            raise RunnerUnavailable("docker", "Docker daemon is unavailable.")

    def pick_runner(name: RunnerName | None) -> Unavailable:
        selections.append(name)
        return Unavailable()

    monkeypatch.setattr(interview_coding, "get_runner", pick_runner)
    response = await client.post(
        "/interview/coding/run", json={"language": "python", "code": "pass"}
    )
    assert response.status_code == 503
    assert response.json()["error"] == {
        "code": "runner_unavailable",
        "message": "Docker daemon is unavailable.",
    }
    assert selections == [None]


async def test_run_checks_language_and_utf8_byte_size(client: AsyncClient) -> None:
    for payload in [
        {"language": "ruby", "code": "pass"},
        {"language": "python", "code": "é" * (32 * 1024 + 1)},
        {"language": "python", "code": "pass", "stdin": "é" * (8 * 1024 + 1)},
        {"language": "python", "code": "pass", "mode": "submit"},
    ]:
        response = await client.post("/interview/coding/run", json=payload)
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "invalid_request"


async def test_runner_status_shows_default_and_reason(
    client: AsyncClient, monkeypatch: MonkeyPatch
) -> None:
    interview_coding._RUNNER_STATUS_CACHE.clear()
    monkeypatch.setenv("CODING_RUNNER", "local")

    class StatusRunner:
        def __init__(self, name: RunnerName) -> None:
            self.name = name

        async def available(self) -> tuple[bool, str]:
            return (True, "") if self.name == "local" else (False, "Docker missing")

    monkeypatch.setattr(
        interview_coding, "get_runner", lambda name=None: StatusRunner(name or "local")
    )
    response = await client.get("/interview/coding/runners")
    assert response.status_code == 200
    assert response.json() == {
        "runners": [
            {"name": "docker", "available": False, "reason": "Docker missing", "default": False},
            {"name": "local", "available": True, "reason": "", "default": True},
        ]
    }
    interview_coding._RUNNER_STATUS_CACHE.clear()


async def test_run_checks_runner_live_even_when_status_cache_is_warm(
    client: AsyncClient, monkeypatch: MonkeyPatch
) -> None:
    interview_coding._RUNNER_STATUS_CACHE.clear()
    monkeypatch.setenv("CODING_RUNNER", "docker")
    docker_up = True

    class FlakyRunner:
        def __init__(self, name: RunnerName) -> None:
            self.name = name

        async def available(self) -> tuple[bool, str]:
            if self.name == "docker" and not docker_up:
                return False, "Docker stopped"
            return True, ""

        async def run(self, *_args: object, **_kwargs: object) -> RunResult:
            raise RunnerUnavailable("docker", "Docker stopped")

    monkeypatch.setattr(
        interview_coding, "get_runner", lambda name=None: FlakyRunner(name or "docker")
    )
    warm = await client.get("/interview/coding/runners")
    assert warm.status_code == 200
    assert warm.json()["runners"][0]["available"] is True

    docker_up = False
    run = await client.post(
        "/interview/coding/run",
        json={"language": "python", "code": "print(1)", "runner": "docker"},
    )
    assert run.status_code == 503
    assert run.json()["error"]["message"] == "Docker stopped"

    after = await client.get("/interview/coding/runners")
    assert after.status_code == 200
    assert after.json()["runners"][0]["available"] is False
    interview_coding._RUNNER_STATUS_CACHE.clear()


async def test_design_prompts_use_seed_order(client: AsyncClient, monkeypatch: MonkeyPatch) -> None:
    from packages.interview.coding import design_prompts

    fixture = Path(__file__).parent / "fixtures/design_prompts.json"
    monkeypatch.setattr(design_prompts, "DESIGN_PROMPTS_PATH", fixture)
    response = await client.get("/interview/design/prompts")
    assert response.status_code == 200
    assert response.json() == [
        {
            "id": "design-cache",
            "title": "Design a cache",
            "prompt": "Design a shared cache for a read-heavy service.",
            "focus": ["eviction", "consistency"],
        },
        {
            "id": "design-queue",
            "title": "Design a queue",
            "prompt": "Design a durable queue for background jobs.",
            "focus": ["delivery", "retries"],
        },
    ]


async def test_design_session_round_trip_and_scene_limit(client: AsyncClient) -> None:
    base = "/interview/design/sessions"
    created = await client.post(
        base,
        json={
            "prompt_id": "design-cache",
            "scene": {"elements": [{"id": "a"}]},
            "notes": "draft",
        },
    )
    assert created.status_code == 201
    item = created.json()
    path = f"{base}/{item['id']}"
    assert item["prompt_id"] == "design-cache"
    assert (await client.get(path)).json() == item
    assert item in (await client.get(base)).json()

    patched = await client.patch(path, json={"notes": "revised"})
    assert patched.status_code == 200
    assert patched.json()["notes"] == "revised"
    assert patched.json()["scene"] == item["scene"]
    assert patched.json()["updated_at"] >= item["updated_at"]

    oversized = {"scene": {"data": "é" * (1024 * 1024)}}
    for response in (
        await client.post(base, json=oversized),
        await client.patch(path, json=oversized),
    ):
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "invalid_request"
    assert (await client.get(path)).json() == patched.json()


async def test_coding_routes_are_under_localhost_guard(client: AsyncClient) -> None:
    response = await client.get("/interview/coding/problems", headers={"host": "example.com"})
    assert response.status_code >= 400
