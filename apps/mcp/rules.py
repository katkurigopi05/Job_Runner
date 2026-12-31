"""The rules every tool call passes, in one table.

What a gateway in front of an MCP server does, without one: this server runs on
the owner's machine for one caller, so the check sits inside it. A tool with no
rule does not start, one called too often is refused, and every call leaves a
line saying what was decided.
"""

from __future__ import annotations

import json
import logging
import time
from collections import deque
from collections.abc import Callable, Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Any, NamedTuple

from mcp.server import MethodHandler, MethodMiddleware, ServerRequestContext
from mcp.types import CallToolRequestParams, CallToolResult, Result, TextContent, ToolAnnotations

LOGGER = "jobrunner.mcp.calls"
_log = logging.getLogger(LOGGER)

_WINDOW_SECONDS = 60.0

#: How long a client may keep the list of tools. It changes only when this
#: server is restarted with new code. It holds nothing personal, and is marked
#: private all the same: there is one caller.
TOOLS_LIST_TTL_MS = 5 * 60 * 1000


class Effect(StrEnum):
    READ = "read"
    CHANGE = "change"
    #: Changes something, and the owner is asked on every call (§2.3).
    OWNER = "owner"


class Rule(NamedTuple):
    effect: Effect
    per_minute: int

    @property
    def annotations(self) -> ToolAnnotations | None:
        """Said only where it is true: a client may repeat a read-only call."""
        return ToolAnnotations(read_only_hint=True) if self.effect is Effect.READ else None


_READ = Rule(Effect.READ, 60)
_CHANGE = Rule(Effect.CHANGE, 20)
#: Forms opened. The owner's answer to one is a second call on the 2026-07-28
#: protocol and is not counted: they were asked, and refusing it would lose it.
_OWNER = Rule(Effect.OWNER, 20)

RULES: Mapping[str, Rule] = MappingProxyType(
    {
        "detect_ats": _READ,
        "supported_ats": _READ,
        "search_postings": _READ,
        "posting_stats": _READ,
        "my_matches": _READ,
        "application_status": _READ,
        "application_history": _READ,
        "list_applications": _READ,
        "review_queue": _READ,
        "inspect_application_resume": _READ,
        "follow_ups": _READ,
        "application_tracking": _READ,
        "audit_trail": _READ,
        "setup_health": _READ,
        "weekly_digest": _READ,
        "crawl_status": _READ,
        "grading_progress": _READ,
        "list_candidates": _READ,
        "list_profiles": _READ,
        "list_resumes": _READ,
        "inspect_resume": _READ,
        "preview_resume": _READ,
        "list_projects": _READ,
        "preview_projects": _READ,
        "project_matches": _READ,
        "github_project_evidence": _READ,
        "apply_to_url": _CHANGE,
        "reject_application": _CHANGE,
        "select_tailoring": _CHANGE,
        "edit_application_resume": _CHANGE,
        "curate_project": _CHANGE,
        "sync_github_projects": _CHANGE,
        # Records what it offered, so that only an offered posting can be graded.
        "next_to_grade": _CHANGE,
        "grade_posting": _CHANGE,
        # Each remote side is an upload of the résumé.
        "compare_tailoring": Rule(Effect.CHANGE, 4),
        "make_resume": Rule(Effect.CHANGE, 4),
        "approve_application": _OWNER,
        "submit_otp": _OWNER,
        "start_crawl": Rule(Effect.OWNER, 4),
    }
)


class Gate(MethodMiddleware):
    """Refuses what the table does not allow, and logs every decision."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._calls: dict[str, deque[float]] = {}

    def reset(self) -> None:
        self._calls = {}

    def allows(self, tool: str) -> bool:
        """Whether this call fits in the tool's last minute. Counts it if so."""
        now = self._clock()
        calls = self._calls.setdefault(tool, deque())
        while calls and now - calls[0] >= _WINDOW_SECONDS:
            calls.popleft()
        if len(calls) >= RULES[tool].per_minute:
            return False
        calls.append(now)
        return True

    async def on_call_tool(
        self,
        ctx: ServerRequestContext[Any],
        params: CallToolRequestParams,
        call_next: MethodHandler[CallToolRequestParams, Result],
    ) -> Result:
        tool = params.name
        if tool not in RULES:
            # The name is not logged or repeated: it may be text the caller read.
            _record("unknown", "refused")
            return _refusal("That is not a Jobrunner tool. Nothing was done.")
        # What a client sends back with a form it was shown. It opens nothing new:
        # the SDK asks again unless it answers the question this server asked.
        is_an_answer = RULES[tool].effect is Effect.OWNER and params.request_state is not None
        if not is_an_answer and not self.allows(tool):
            _record(tool, "refused")
            return _refusal(
                f"too_often: `{tool}` may be called {RULES[tool].per_minute} times a minute. "
                "Nothing was done. Use what the earlier calls returned, or wait a minute."
            )
        started = time.perf_counter()
        result = await call_next(ctx, params)
        _record(tool, "allowed", _size(result), round((time.perf_counter() - started) * 1000))
        return result


def _refusal(words: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=words)], is_error=True)


def _size(result: Result) -> int:
    """Characters the model reads. Zero for a form that is still to be answered."""
    if not isinstance(result, CallToolResult):
        return 0
    return sum(len(part.text) for part in result.content if isinstance(part, TextContent))


def _record(tool: str, decision: str, chars: int = 0, ms: int = 0) -> None:
    """One line on stderr. Never an argument or a result: both can be private."""
    _log.info(json.dumps({"tool": tool, "decision": decision, "chars": chars, "ms": ms}))
