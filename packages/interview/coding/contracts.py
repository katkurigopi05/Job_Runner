"""Shared contract for Wave 4: the coding workspace and the whiteboard.

The lead owns this file (docs/implementation/WAVE4_CONTRACT.md). Agents build
against it and do not change it; a change they need goes to the lead. The API
shapes are mirrored by hand in `apps/web/src/lib/interview-coding.ts`.

Privacy, by construction: every model here is text. Code, output and scenes
are stored; audio, video and images are not (owner, 2026-12-15).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

Language = Literal["python", "javascript"]
RunnerName = Literal["docker", "local"]
Difficulty = Literal["easy", "medium", "hard"]

MAX_CODE_BYTES = 64 * 1024
MAX_STREAM_BYTES = 64 * 1024
MAX_STDIN_BYTES = 16 * 1024
WALL_TIMEOUT_S = 10.0
MAX_SCENE_BYTES = 2 * 1024 * 1024
MAX_NOTES_CHARS = 20_000


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- runner ----------------------------------------------------------------


class CaseSpec(_Strict):
    name: str = Field(min_length=1, max_length=120)
    args: list[Any]
    expected: Any


class CaseResult(_Strict):
    name: str
    passed: bool
    message: str = Field(default="", max_length=2000)


class RunResult(_Strict):
    stdout: str
    stderr: str
    exit_code: int | None
    timed_out: bool
    truncated: bool
    runner: RunnerName
    duration_ms: int = Field(ge=0)
    tests: list[CaseResult] | None = None


class RunnerUnavailable(Exception):
    """The chosen runner cannot run now (Docker stopped, image missing...).

    The API answers the envelope code `runner_unavailable` with `reason`.
    There is no fallback to the other runner.
    """

    def __init__(self, runner: RunnerName, reason: str) -> None:
        super().__init__(f"{runner}: {reason}")
        self.runner = runner
        self.reason = reason


class CodeRunner(Protocol):
    name: RunnerName

    async def available(self) -> tuple[bool, str]:
        """(True, "") or (False, the reason shown on the page)."""
        ...

    async def run(
        self,
        language: Language,
        code: str,
        stdin: str = "",
        entrypoint: str | None = None,
        tests: list[CaseSpec] | None = None,
    ) -> RunResult:
        """Run once inside the sandbox. Raises RunnerUnavailable."""
        ...


# --- problems --------------------------------------------------------------


class ProblemSummary(_Strict):
    id: str = Field(pattern=r"^[a-z0-9-]{3,60}$")
    title: str
    difficulty: Difficulty
    topics: list[str]
    category: str | None = None


class ProblemOut(ProblemSummary):
    statement: str
    entrypoint: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    signatures: dict[Language, str]
    visible_tests: list[CaseSpec]


class Problem(ProblemOut):
    """Server-side only. Hidden tests and reference solutions never leave it."""

    hidden_tests: list[CaseSpec] = Field(min_length=5)
    reference: dict[Language, str]


# --- API -------------------------------------------------------------------


class RunRequest(_Strict):
    language: Language
    code: str = Field(min_length=1, max_length=MAX_CODE_BYTES)
    stdin: str = Field(default="", max_length=MAX_STDIN_BYTES)
    problem_id: str | None = None
    mode: Literal["run", "submit"] = "run"  # submit adds the hidden tests
    runner: RunnerName | None = None  # None means CODING_RUNNER


class RunnerStatus(_Strict):
    name: RunnerName
    available: bool
    reason: str = ""
    default: bool


class RunnersOut(_Strict):
    runners: list[RunnerStatus]


class AttemptOut(_Strict):
    id: uuid.UUID
    problem_id: str | None
    language: Language
    mode: Literal["run", "submit"]
    runner: RunnerName
    passed: int | None
    total: int | None
    created_at: datetime


# --- whiteboard ------------------------------------------------------------


class DesignPrompt(_Strict):
    id: str = Field(pattern=r"^[a-z0-9-]{3,60}$")
    title: str
    prompt: str
    focus: list[str]


class DesignSessionIn(_Strict):
    prompt_id: str | None = None
    scene: dict[str, Any] = Field(default_factory=dict)  # Excalidraw JSON
    notes: str = Field(default="", max_length=MAX_NOTES_CHARS)


class DesignSessionPatch(_Strict):
    scene: dict[str, Any] | None = None
    notes: str | None = Field(default=None, max_length=MAX_NOTES_CHARS)


class DesignSessionOut(_Strict):
    id: uuid.UUID
    prompt_id: str | None
    scene: dict[str, Any]
    notes: str
    created_at: datetime
    updated_at: datetime
