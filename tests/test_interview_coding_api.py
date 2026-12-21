"""Coding and design routes use the guarded app and real test database."""

from pathlib import Path

import pytest
from httpx import AsyncClient
from pytest import MonkeyPatch
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.api.routers import interview_coding
from packages.interview.coding import problems
from packages.interview.coding.contracts import (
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
