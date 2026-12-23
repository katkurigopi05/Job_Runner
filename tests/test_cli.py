"""The `jobrunner` command: exit codes, clean JSON, and what it can never reach.

Two ways of driving it. A recorded API answers where the point is what was
asked of it, and the real app on Postgres where the point is the answer.
"""

from __future__ import annotations

import ast
import json
import re
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport
from structlog.testing import capture_logs

from apps.cli import api, machine, tailoring
from apps.cli.main import build_parser, run
from apps.mcp.client import JobrunnerClient
from packages.core.doctor import Check, Health, Report
from packages.core.models import Application, Match, Posting

CLI = Path(__file__).parents[1] / "apps" / "cli"
POSTING_ID = str(uuid.uuid4())
PROFILE = {"id": str(uuid.uuid4()), "candidate_id": str(uuid.uuid4()), "label": "backend"}
LINE = "Built a telemetry pipeline that cut report time by 40%."
BETTER = "Built a telemetry pipeline that reduced report time by 40%."
JOB = "Requirements:\nPython, FastAPI and Docker for platform services.\n"
PREVIEW = {
    "base_resume_id": str(uuid.uuid4()),
    "base_version": 3,
    "html": "<p>never shown</p>",
    "lines": {
        "experience": [
            {"text": "Acme Robotics", "line_id": None},
            {"text": LINE, "line_id": "experience:1"},
        ]
    },
    "plan": {
        "track": "swe",
        "role": None,
        "top_needs": [{"term": "Python", "required": True, "status": "supported", "or_any": []}],
        "projects": [{"name": "Parcel Stream", "serves": ["Python"]}],
        "lead_with": [{"line_id": "experience:1", "text": LINE, "serves": ["Python"]}],
        "concerns": [],
        "gaps": ["Terraform"],
        "unknowns": [],
    },
}
PROPOSAL = {
    "line_id": "experience:1",
    "original": LINE,
    "current": LINE,
    "proposed": BETTER,
    "reason": "Clearer verb.",
    "sent_to": ["gemini"],
    "guard": "on",
}
REMOTE = {"provider": "gemini", "model": None, "local": False, "fallback": "ollama"}
LOCAL = {"provider": "ollama", "model": "qwen3", "local": True, "fallback": None}
#: One valid call of each command that talks to the API.
API_COMMANDS = {
    "status": ["status"],
    "discover": ["discover", "--preview"],
    "shortlist": ["shortlist"],
    "explain": ["explain", POSTING_ID],
    "plan": ["plan", POSTING_ID],
    "propose": ["propose", POSTING_ID, "experience:1", "shorter", "--yes"],
    "review": ["review"],
    "export": ["export", POSTING_ID, "never-made-by-a-test"],
    "render": ["render", POSTING_ID, "--format", "pdf", "--out", "never-made-by-a-test"],
}
COMMANDS = {"doctor", "settings", "setup", *API_COMMANDS}


def _use(monkeypatch: pytest.MonkeyPatch, transport: httpx.AsyncBaseTransport) -> None:
    monkeypatch.setattr(
        api,
        "open_client",
        lambda timeout: JobrunnerClient("http://localhost", transport=transport, timeout=timeout),
    )


@pytest.fixture
def recorded(monkeypatch) -> Callable[..., list[httpx.Request]]:
    """Answer from a table of paths, and keep every request."""

    def install(**changed: Any) -> list[httpx.Request]:
        answers: dict[str, Any] = {
            "/profiles": [PROFILE],
            "/llm/tailoring": REMOTE,
            f"/postings/{POSTING_ID}/description": {"title": "Engineer", "description": JOB},
            "/resumes/synthesize": PREVIEW,
            "/resumes/synthesize/line": PROPOSAL,
            "/applications": [],
            "/matches": [],
            **changed.get("answers", {}),
        }
        asked: list[httpx.Request] = []

        def answer(request: httpx.Request) -> httpx.Response:
            asked.append(request)
            if request.url.path not in answers:
                error = {"code": "not_found", "message": "no such thing"}
                return httpx.Response(404, json={"error": error})
            return httpx.Response(200, json=answers[request.url.path])

        _use(monkeypatch, httpx.MockTransport(answer))
        return asked

    return install


@pytest.fixture
def live(client, monkeypatch) -> None:
    """The real app, as `tests/test_mcp.py` binds it."""
    from apps.api.main import app

    _use(monkeypatch, ASGITransport(app=app, client=("127.0.0.1", 1)))


def _paths(asked: list[httpx.Request]) -> list[str]:
    return [request.url.path for request in asked]


# --------------------------------------------------------------------------
# What it can reach
# --------------------------------------------------------------------------


def test_the_only_writes_by_method_are_the_two_that_save_nothing() -> None:
    posts = {route.path for route in api.Route if route.method != "GET"}
    assert posts == {"/resumes/synthesize", "/resumes/synthesize/line"}


def test_no_route_approves_submits_crawls_or_saves() -> None:
    forbidden = ("review", "submit", "approve", "save", "otp", "edit", "decision", "select")
    for route in api.Route:
        assert not any(word in route.path for word in forbidden), route
        assert route.path != "/crawl"


def test_the_routes_that_carry_private_files_are_these() -> None:
    files = {route.path for route in api.Route if "resume_id" in route.path}
    assert files == {f"/resumes/{{resume_id}}/{name}" for name in ("file", "docx", "latex")}
    exports = [route for route in api.Route if "application_id" in route.path]
    assert exports == [api.Route.EXPORT] and api.Route.EXPORT.method == "GET"


def test_every_route_is_one_the_api_serves() -> None:
    from apps.api.main import app

    served = app.openapi()["paths"]
    for route in api.Route:
        assert route.method.lower() in served[route.path], route


def test_requests_leave_through_one_function_and_never_the_database() -> None:
    """A command that built its own request would not be held to `Route`."""
    for source in CLI.glob("*.py"):
        tree = ast.parse(source.read_text())
        imported = {
            name
            for node in ast.walk(tree)
            for name in (
                [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else [alias.name for alias in node.names]
                if isinstance(node, ast.Import)
                else []
            )
        }
        assert not any("sqlalchemy" in n or n.startswith("packages.core.db") for n in imported)
        if source.name != "api.py":
            assert "httpx" not in imported, source.name
            assert "JobrunnerClient" not in source.read_text(), source.name


@pytest.mark.parametrize("name", sorted(API_COMMANDS))
async def test_each_command_asks_only_for_listed_routes(name, recorded, capsys) -> None:
    crawl = {"running": False, "pending": 0, "stalled": False, "paused": False, "backlog": []}
    asked = recorded(answers={"/crawl/status": crawl, "/companies/status": {}})
    await run(API_COMMANDS[name])
    listed = {(route.method, re.sub(r"{\w+}", POSTING_ID, route.path)) for route in api.Route}
    assert asked and {(r.method, r.url.path) for r in asked} <= listed


# --------------------------------------------------------------------------
# Exit codes and streams
# --------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(COMMANDS))
async def test_help_shows_an_example(name, capsys) -> None:
    assert await run([name, "--help"]) == 0
    assert f"example:\n  jobrunner {name}" in capsys.readouterr().out


def test_these_are_all_the_commands() -> None:
    (commands,) = [a.choices for a in build_parser()._actions if a.dest == "command"]
    assert set(commands or ()) == COMMANDS


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["approve"],
        ["discover"],
        ["plan", "../applications"],
        ["propose", POSTING_ID, "experience:1", " "],
        ["propose", POSTING_ID, "experience:1", "x" * 301],
        ["shortlist", "--limit", "0"],
    ],
)
async def test_wrong_use_is_2_and_asks_nothing(argv, recorded, capsys) -> None:
    asked = recorded()
    assert await run(argv) == 2
    out, err = capsys.readouterr()
    assert out == "" and err and asked == []


@pytest.mark.parametrize("name", sorted(API_COMMANDS))
async def test_no_api_is_3_and_a_plain_sentence(name, monkeypatch, capsys) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    _use(monkeypatch, httpx.MockTransport(refuse))
    assert await run([*API_COMMANDS[name], "--json"]) == 3
    out, err = capsys.readouterr()
    assert out == ""
    assert "make api" in err and "Traceback" not in err


async def test_an_api_that_refuses_is_1_with_its_words_on_stderr(recorded, capsys) -> None:
    recorded()
    assert await run(["status", "--json"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "no such thing" in err


async def test_an_answer_from_another_program_is_1_and_one_sentence(monkeypatch, capsys) -> None:
    """Something else on the port answers 200 with a web page."""
    _use(monkeypatch, httpx.MockTransport(lambda _: httpx.Response(200, text="<html>")))
    assert await run(["status", "--json"]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "not JSON" in err and "<html>" not in err


async def test_a_taken_request_with_no_answer_is_1(monkeypatch, capsys) -> None:
    def hang(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("", request=request)

    _use(monkeypatch, httpx.MockTransport(hang))
    assert await run(["status"]) == 1
    assert "did not answer" in capsys.readouterr().err


# --------------------------------------------------------------------------
# doctor
# --------------------------------------------------------------------------


@pytest.mark.parametrize(("health", "code"), [(Health.OK, 0), (Health.FAIL, 1)])
async def test_doctor_needs_no_api_and_keeps_noise_off_stdout(
    health, code, monkeypatch, capsys
) -> None:
    async def check() -> Report:
        print("a library talking")
        return Report([Check("postgres", health, "detail", fix="make up")])

    monkeypatch.setattr(machine, "run_checks", check)
    monkeypatch.setattr(api, "open_client", lambda timeout: pytest.fail("doctor asked the API"))
    assert await run(["doctor", "--json"]) == code
    out, err = capsys.readouterr()
    assert json.loads(out)["checks"][0]["health"] == health.value
    assert "a library talking" in err


async def test_a_bad_setting_is_named_and_its_value_is_not(monkeypatch, capsys) -> None:
    from packages.core.config import Settings

    async def check() -> Report:
        Settings(_env_file=None, llm_daily_remote_calls="sk-secret")  # type: ignore[arg-type]
        return Report()

    monkeypatch.setattr(machine, "run_checks", check)
    assert await run(["doctor", "--json"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and "llm_daily_remote_calls" in err and "sk-secret" not in err


@pytest.mark.parametrize("output", [[], ["--json"]])
async def test_unexpected_command_failure_only_shows_type_and_origin(
    output: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from apps.cli import setup

    async def fail(*args: object, **kwargs: object) -> Report:
        raise RuntimeError("FAKE_SETUP_SECRET_87")

    monkeypatch.setattr(setup, "setup", fail)
    assert await run(["setup", *output]) == 1
    out, err = capsys.readouterr()

    assert out == ""
    where = f"{Path(__file__).name}:{fail.__code__.co_firstlineno + 1}"
    assert err == f"jobrunner: unexpected error, RuntimeError at {where}.\n"


@pytest.mark.parametrize("stage", ["load", "render"])
async def test_application_export_contains_unexpected_errors(
    stage: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.api.deps import db_session
    from apps.api.errors import register_error_handlers
    from apps.api.routers import application_export

    secret = "FAKE_RENDER_ERROR_21"

    def fail(*args: object, **kwargs: object) -> None:
        raise ValueError(secret)

    session = AsyncMock()
    session.get.return_value = object()
    app = FastAPI()
    app.include_router(application_export.router)
    register_error_handlers(app)
    app.dependency_overrides[db_session] = lambda: session
    monkeypatch.setattr(
        application_export, "load", AsyncMock(side_effect=fail if stage == "load" else None)
    )
    if stage == "render":
        monkeypatch.setattr(application_export, "render", fail)

    with capture_logs() as logs:
        async with httpx.AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as client:
            response = await client.get(f"/applications/{uuid.uuid4()}/export")

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert "ValueError" in response.json()["error"]["message"]
    assert any(entry.get("error_type") == "ValueError" for entry in logs)
    assert secret not in response.text
    assert secret not in str(logs)


# --------------------------------------------------------------------------
# propose
# --------------------------------------------------------------------------


async def test_a_remote_provider_without_yes_sends_nothing(recorded, capsys) -> None:
    asked = recorded()
    assert await run(["propose", POSTING_ID, "experience:1", "shorter", "--json"]) == 4
    out, err = capsys.readouterr()
    assert out == "" and "gemini" in err and "--yes" in err
    assert [r.method for r in asked] == ["GET"] and _paths(asked) == ["/llm/tailoring"]


async def test_a_provider_the_api_cannot_name_sends_nothing(recorded, capsys) -> None:
    asked = recorded(answers={"/llm/tailoring": {}})
    assert await run(["propose", POSTING_ID, "experience:1", "shorter"]) == 4
    assert _paths(asked) == ["/llm/tailoring"]


@pytest.mark.parametrize(("where", "extra"), [(LOCAL, []), (REMOTE, ["--yes"])])
async def test_the_provider_is_named_before_the_text_goes(
    where, extra, recorded, monkeypatch, capsys
) -> None:
    asked = recorded(answers={"/llm/tailoring": where})
    said_before: list[str] = []
    original = api.call

    async def watch(route: api.Route, **kwargs: Any) -> Any:
        if route is api.Route.PROPOSE_LINE:
            said_before.append(capsys.readouterr().err)
        return await original(route, **kwargs)

    monkeypatch.setattr(api, "call", watch)
    argv = ["propose", POSTING_ID, "experience:1", "use a clearer verb", "--json", *extra]
    assert await run(argv) == 0
    assert where["provider"] in said_before[0]
    assert json.loads(capsys.readouterr().out)["proposed"] == BETTER
    sent = json.loads(asked[-1].content)
    assert sent["ask"] == {
        "line_id": "experience:1",
        "current": LINE,
        "instruction": "use a clearer verb",
        "action": "custom",
    }
    assert sent["base_resume_id"] == PREVIEW["base_resume_id"]


async def test_the_preview_before_a_proposal_asks_no_model(recorded, capsys) -> None:
    asked = recorded()
    await run(["propose", POSTING_ID, "experience:1", "shorter", "--yes"])
    (preview,) = [r for r in asked if r.url.path == "/resumes/synthesize"]
    body = json.loads(preview.content)
    for switch in ("use_model", "editorial", "live_projects", "live_code"):
        assert body[switch] is False


async def test_a_line_that_is_not_there_is_1_and_not_sent(recorded, capsys) -> None:
    asked = recorded()
    assert await run(["propose", POSTING_ID, "experience:9", "shorter", "--yes"]) == 1
    assert "jobrunner plan" in capsys.readouterr().err
    assert "/resumes/synthesize/line" not in _paths(asked)


async def test_no_safe_change_is_1_with_the_reason(recorded, capsys) -> None:
    kept = {**PROPOSAL, "proposed": None, "reason": "It dropped a figure."}
    recorded(answers={"/resumes/synthesize/line": kept})
    assert await run(["propose", POSTING_ID, "experience:1", "shorter", "--yes"]) == 1
    assert "It dropped a figure." in capsys.readouterr().out


def test_the_copied_limits_are_the_apis() -> None:
    from packages.core.schemas_studio import StudioRequest
    from packages.tailor.plan_contract import MAX_INSTRUCTION
    from packages.tailor.studio import RoleTrack

    assert tuple(RoleTrack) == tailoring.TRACKS
    assert tailoring.MAX_INSTRUCTION == MAX_INSTRUCTION
    described = StudioRequest.model_json_schema()["properties"]["job_description"]
    assert described["maxLength"] == tailoring.MAX_DESCRIPTION


# --------------------------------------------------------------------------
# plan, profiles, review
# --------------------------------------------------------------------------


async def test_a_plan_names_the_lines_that_can_be_changed(recorded, capsys) -> None:
    recorded()
    assert await run(["plan", POSTING_ID, "--json"]) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["lines"] == [{"line_id": "experience:1", "text": LINE}]
    assert found["plan"]["gaps"] == ["Terraform"] and "html" not in found


async def test_a_posting_with_no_text_is_1_and_plans_nothing(recorded, capsys) -> None:
    empty = {"title": "Engineer", "description": ""}
    asked = recorded(answers={f"/postings/{POSTING_ID}/description": empty})
    assert await run(["plan", POSTING_ID]) == 1
    assert "/resumes/synthesize" not in _paths(asked)


async def test_several_profiles_ask_which_and_a_label_picks_one(recorded, capsys) -> None:
    other = {**PROFILE, "id": str(uuid.uuid4()), "label": "data"}
    asked = recorded(answers={"/profiles": [PROFILE, other]})
    assert await run(["plan", POSTING_ID]) == 2
    err = capsys.readouterr().err
    assert "backend" in err and "data" in err
    assert await run(["plan", POSTING_ID, "--profile", "data"]) == 0
    assert json.loads(asked[-1].content)["profile_id"] == other["id"]


async def test_review_says_where_to_decide_and_changes_nothing(
    live, worker_session, complete_candidate, capsys
) -> None:
    assert await run(["review", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["count"] == 0
    parked = Application(
        candidate_id=uuid.UUID(complete_candidate["candidate_id"]),
        profile_id=uuid.UUID(complete_candidate["profile_id"]),
        url="https://boards.greenhouse.io/acme/jobs/1",
        status="needs_review",
        review_json={"unanswered": [{"key": "why", "question": "Why Acme?", "kind": "text"}]},
    )
    worker_session.add(parked)
    await worker_session.commit()

    assert await run(["review", "--json"]) == 4
    waiting = json.loads(capsys.readouterr().out)
    assert waiting["waiting"][0]["questions"] == ["Why Acme?"]
    assert waiting["decide_at"].endswith("/review")
    await worker_session.refresh(parked)
    assert parked.status == "needs_review"


# --------------------------------------------------------------------------
# Against the real API
# --------------------------------------------------------------------------


@pytest.fixture
async def scored(worker_session, complete_candidate) -> str:
    """A closed posting outside the owner's search area, so the feed hides it."""
    posting = Posting(
        url="https://boards.greenhouse.io/acme/jobs/7",
        title="Platform Engineer",
        location="Berlin, Germany",
        description_raw=JOB,
    )
    worker_session.add(posting)
    await worker_session.flush()
    reasons = {"matched_terms": ["python"], "missing_terms": ["docker"], "excluded_by": []}
    worker_session.add(
        Match(
            profile_id=uuid.UUID(complete_candidate["profile_id"]),
            posting_id=posting.id,
            score=0.08,
            reasons_json=reasons,
        )
    )
    await worker_session.commit()
    return str(posting.id)


async def test_explain_finds_a_posting_the_feed_filters_hide(live, scored, capsys) -> None:
    assert await run(["shortlist", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["matches"] == []
    assert await run(["explain", scored, "--json"]) == 0
    why = json.loads(capsys.readouterr().out)
    assert why["posting_id"] == scored and why["missing_terms"] == ["docker"]
    assert await run(["explain", scored]) == 0
    assert "docker" in capsys.readouterr().out


async def test_an_unscored_posting_is_1(live, complete_candidate, capsys) -> None:
    assert await run(["explain", POSTING_ID]) == 1
    assert "no score" in capsys.readouterr().err.lower()


@pytest.mark.parametrize("argv", [["status"], ["discover", "--preview"], ["shortlist"]])
async def test_the_readings_parse_and_print(argv, live, scored, capsys) -> None:
    assert await run([*argv, "--json"]) == 0
    json.loads(capsys.readouterr().out)
    assert await run(argv) == 0
    assert capsys.readouterr().out.strip()


async def test_plan_reads_a_stored_posting(live, scored, client, capsys) -> None:
    resumes = (await client.get("/resumes")).json()
    assert await run(["plan", scored]) == 0
    assert "Python" in capsys.readouterr().out
    assert (await client.get("/resumes")).json() == resumes


async def test_the_description_route_answers_and_refuses(client, scored) -> None:
    found = (await client.get(f"/postings/{scored}/description")).json()
    assert found["description"] == JOB and found["title"] == "Platform Engineer"
    assert (await client.get(f"/postings/{POSTING_ID}/description")).status_code == 404


@pytest.mark.parametrize(
    ("chosen", "model", "local"),
    [
        ("ollama", "qwen3:4b", True),
        ("ollama", "gpt-oss:120b-cloud", False),
        ("kaggle", "qwen3:4b", False),
        ("openrouter", "qwen3:4b", False),
    ],
)
async def test_the_api_says_where_tailoring_text_goes(
    chosen, model, local, client, monkeypatch
) -> None:
    from packages.core.config import get_settings

    monkeypatch.setattr(get_settings(), "llm_task_tailor", chosen)
    monkeypatch.setattr(get_settings(), "ollama_model", model)
    monkeypatch.setattr(get_settings(), "ollama_base_url", "http://127.0.0.1:11434")
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    where = (await client.get("/llm/tailoring")).json()
    assert (where["provider"], where["local"]) == (chosen, local)
