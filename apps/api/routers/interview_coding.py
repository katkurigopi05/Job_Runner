"""Local coding and system-design workspace routes."""

from __future__ import annotations

import asyncio
import json
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, status
from sqlalchemy import select

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from packages.core.enums import ErrorCode
from packages.core.models_interview_coding import InterviewCodingAttempt, InterviewDesignSession
from packages.interview.coding.contracts import (
    MAX_SCENE_BYTES,
    AttemptOut,
    CaseResult,
    DesignPrompt,
    DesignSessionIn,
    DesignSessionOut,
    DesignSessionPatch,
    Problem,
    ProblemOut,
    ProblemSummary,
    RunnerName,
    RunnersOut,
    RunnerStatus,
    RunnerUnavailable,
    RunRequest,
    RunResult,
)
from packages.interview.coding.design_prompts import load_design_prompts
from packages.interview.coding.problems import load_problems
from packages.interview.coding.runner import RunnerStatusCache, get_runner

router = APIRouter(prefix="/interview", tags=["interview-coding"])
_RUNNERS: tuple[RunnerName, ...] = ("docker", "local")


async def _probe_runners() -> dict[RunnerName, tuple[bool, str]]:
    statuses = await asyncio.gather(*(get_runner(name).available() for name in _RUNNERS))
    return dict(zip(_RUNNERS, statuses, strict=True))


_RUNNER_STATUS_CACHE = RunnerStatusCache(_probe_runners)


class _StoredRunResult(RunResult):
    mode: Literal["run", "submit"] = "run"  # Older attempts have no recorded mode.


def _public_problem(problem: Problem) -> ProblemOut:
    return ProblemOut.model_validate(problem.model_dump(include=set(ProblemOut.model_fields)))


def _problem(problem_id: str) -> Problem:
    problem = load_problems().get(problem_id)
    if problem is None:
        raise ApiError(ErrorCode.NOT_FOUND, "Coding problem not found.")
    return problem


@router.get("/coding/problems")
def coding_problems() -> list[ProblemSummary]:
    fields = set(ProblemSummary.model_fields)
    return [
        ProblemSummary.model_validate(problem.model_dump(include=fields))
        for problem in load_problems().values()
    ]


@router.get("/coding/problems/{problem_id}")
def coding_problem(problem_id: str) -> ProblemOut:
    return _public_problem(_problem(problem_id))


@router.get("/coding/runners")
async def coding_runners() -> RunnersOut:
    try:
        default = get_runner().name
    except ValueError as exc:
        raise ApiError(ErrorCode.RUNNER_UNAVAILABLE, str(exc)) from exc

    statuses = await _RUNNER_STATUS_CACHE.get()
    return RunnersOut(
        runners=[
            RunnerStatus(
                name=name,
                available=statuses[name][0],
                reason=statuses[name][1],
                default=name == default,
            )
            for name in _RUNNERS
        ]
    )


@router.post("/coding/run", response_model_exclude_unset=True)
async def run_code(payload: RunRequest, session: SessionDep) -> RunResult:
    if payload.mode == "submit" and payload.problem_id is None:
        raise ApiError(ErrorCode.INVALID_REQUEST, "Submitting code requires a coding problem.")
    problem = _problem(payload.problem_id) if payload.problem_id is not None else None
    entrypoint = problem.entrypoint if problem else None
    cases = problem.visible_tests if problem else None
    if problem is not None and payload.mode == "submit":
        cases = [*problem.visible_tests, *problem.hidden_tests]

    try:
        runner = get_runner(payload.runner)
    except ValueError as exc:
        raise ApiError(ErrorCode.RUNNER_UNAVAILABLE, str(exc)) from exc
    try:
        result = await runner.run(payload.language, payload.code, payload.stdin, entrypoint, cases)
    except RunnerUnavailable as exc:
        _RUNNER_STATUS_CACHE.clear()
        raise ApiError(ErrorCode.RUNNER_UNAVAILABLE, exc.reason) from exc
    except ValueError as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, str(exc)) from exc

    if problem is not None and payload.mode == "submit":
        # A submission can print its hidden inputs to either stream. Only
        # report the outcome of those cases and use names supplied by the bank
        # for visible cases.
        visible_count = len(problem.visible_tests)
        results = [
            CaseResult(
                name=problem.visible_tests[index].name
                if index < visible_count
                else f"Hidden test {index - visible_count + 1}",
                passed=case.passed,
            )
            for index, case in enumerate((result.tests or [])[: len(cases or [])])
        ]
        result = result.model_copy(update={"stdout": "", "stderr": "", "tests": results})

    session.add(
        InterviewCodingAttempt(
            problem_id=payload.problem_id,
            language=payload.language,
            code=payload.code,
            result_json=_StoredRunResult(
                **result.model_dump(), mode=payload.mode
            ).model_dump_json(),
            runner=result.runner,
        )
    )
    await session.commit()
    return result


@router.get("/coding/attempts")
async def list_coding_attempts(
    session: SessionDep, problem_id: str | None = None
) -> list[AttemptOut]:
    query = select(InterviewCodingAttempt)
    if problem_id is not None:
        query = query.where(InterviewCodingAttempt.problem_id == problem_id)
    rows = await session.scalars(
        query.order_by(InterviewCodingAttempt.created_at.desc(), InterviewCodingAttempt.id).limit(
            50
        )
    )

    attempts: list[AttemptOut] = []
    for row in rows:
        result = _StoredRunResult.model_validate_json(row.result_json)
        tests = result.tests
        attempts.append(
            AttemptOut.model_validate(
                {
                    "id": row.id,
                    "problem_id": row.problem_id,
                    "language": row.language,
                    "mode": result.mode,
                    "runner": row.runner,
                    "passed": sum(case.passed for case in tests) if tests is not None else None,
                    "total": len(tests) if tests is not None else None,
                    "created_at": row.created_at,
                }
            )
        )
    return attempts


def _scene_json(scene: dict[str, object]) -> str:
    try:
        encoded = json.dumps(scene, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        size = len(encoded.encode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, "Scene must be valid Excalidraw JSON.") from exc
    if size > MAX_SCENE_BYTES:
        raise ApiError(ErrorCode.INVALID_REQUEST, "Scene exceeds 2 MiB.")
    return encoded


def _design_text(text: str) -> str:
    try:
        text.encode("utf-8")
    except UnicodeError as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, "Design text must be valid UTF-8.") from exc
    if "\x00" in text:
        raise ApiError(ErrorCode.INVALID_REQUEST, "Design text cannot contain NUL characters.")
    return text


def _design_out(row: InterviewDesignSession) -> DesignSessionOut:
    return DesignSessionOut(
        id=row.id,
        prompt_id=row.prompt,
        scene=json.loads(row.scene_json),
        notes=row.notes,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _design_session(session: SessionDep, session_id: UUID) -> InterviewDesignSession:
    row = await session.get(InterviewDesignSession, session_id)
    if row is None:
        raise ApiError(ErrorCode.NOT_FOUND, "Design session not found.")
    return row


@router.get("/design/prompts")
def design_prompts() -> list[DesignPrompt]:
    return load_design_prompts()


@router.post("/design/sessions", status_code=status.HTTP_201_CREATED)
async def create_design_session(payload: DesignSessionIn, session: SessionDep) -> DesignSessionOut:
    row = InterviewDesignSession(
        prompt=_design_text(payload.prompt_id) if payload.prompt_id is not None else None,
        scene_json=_scene_json(payload.scene),
        notes=_design_text(payload.notes),
    )
    session.add(row)
    await session.flush()
    response = _design_out(row)
    await session.commit()
    return response


@router.get("/design/sessions")
async def list_design_sessions(session: SessionDep) -> list[DesignSessionOut]:
    rows = await session.scalars(
        select(InterviewDesignSession).order_by(
            InterviewDesignSession.updated_at.desc(), InterviewDesignSession.id
        )
    )
    return [_design_out(row) for row in rows]


@router.get("/design/sessions/{session_id}")
async def get_design_session(session_id: UUID, session: SessionDep) -> DesignSessionOut:
    return _design_out(await _design_session(session, session_id))


@router.patch("/design/sessions/{session_id}")
async def patch_design_session(
    session_id: UUID, payload: DesignSessionPatch, session: SessionDep
) -> DesignSessionOut:
    row = await _design_session(session, session_id)
    if payload.scene is not None:
        row.scene_json = _scene_json(payload.scene)
    if payload.notes is not None:
        row.notes = _design_text(payload.notes)
    await session.flush()
    await session.refresh(row)
    response = _design_out(row)
    await session.commit()
    return response
