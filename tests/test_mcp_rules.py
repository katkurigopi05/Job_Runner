"""The rules every tool call passes: which tools there are, how often, and the log.

One table (`apps/mcp/rules.py`) instead of a gateway in front of the server. The
caller is a model, and one that loops should stop at the server, not at a job
board or after three hundred edits.
"""

from __future__ import annotations

import json
import logging
import sys
from typing import Any

import pytest

from apps.mcp import rules
from apps.mcp import server as mcp_server
from apps.mcp.rules import RULES, Effect, Gate


class _Client:
    def __init__(self) -> None:
        self.asked = 0

    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
        self.asked += 1
        return []


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(mcp_server.gate, "_clock", fake)
    mcp_server.gate.reset()
    return fake


@pytest.fixture
def backend(monkeypatch) -> _Client:
    fake = _Client()
    monkeypatch.setattr(mcp_server, "_client", fake)
    return fake


async def test_every_tool_has_a_rule_and_every_rule_a_tool() -> None:
    names = {tool.name for tool in await mcp_server.server.list_tools()}

    assert names == set(RULES)


def test_a_tool_written_without_a_rule_does_not_start() -> None:
    async def a_new_tool() -> None:
        """Nobody has said what this may do."""

    with pytest.raises(KeyError, match="a_new_tool"):
        mcp_server._tool()(a_new_tool)


async def test_the_tools_that_ask_the_owner_are_the_ones_the_table_says() -> None:
    assert {name for name, rule in RULES.items() if rule.effect is Effect.OWNER} == set(
        mcp_server.ASKS_THE_OWNER
    )


async def test_only_a_tool_that_changes_nothing_is_marked_read_only() -> None:
    """Claude Code runs read-only calls side by side and may repeat one."""
    marked = {
        tool.name
        for tool in await mcp_server.server.list_tools()
        if tool.annotations and tool.annotations.read_only_hint
    }

    assert marked == {name for name, rule in RULES.items() if rule.effect is Effect.READ}
    changes = {
        "apply_to_url", "approve_application", "reject_application", "submit_otp",
        "compare_tailoring", "select_tailoring", "edit_application_resume", "start_crawl",
        "next_to_grade", "grade_posting", "sync_github_projects", "curate_project", "make_resume",
    }  # fmt: skip
    assert not marked & changes
    assert marked | changes == set(RULES)


async def test_a_tool_called_too_often_is_refused_and_works_again_later(clock, backend) -> None:
    from mcp.client import Client

    limit = RULES["list_candidates"].per_minute
    async with Client(mcp_server.server) as client:
        for _ in range(limit):
            assert not (await client.call_tool("list_candidates", {})).is_error
        refused = await client.call_tool("list_candidates", {})
        other = await client.call_tool("list_profiles", {})
        clock.now += 61
        later = await client.call_tool("list_candidates", {})

    assert refused.is_error
    assert "too_often" in refused.content[0].text and str(limit) in refused.content[0].text
    assert not other.is_error, "one tool's limit is not another's"
    assert not later.is_error
    assert backend.asked == limit + 2, "the refused call never reached the API"


async def test_every_call_is_logged_with_its_decision_and_not_its_words(
    clock, backend, caplog
) -> None:
    from mcp.client import Client

    caplog.set_level(logging.INFO, logger=rules.LOGGER)
    async with Client(mcp_server.server) as client:
        await client.call_tool("list_resumes", {"candidate_id": "a-private-argument"})
        await client.call_tool("no_such_tool", {})

    lines = [json.loads(r.getMessage()) for r in caplog.records if r.name == rules.LOGGER]
    assert [(line["tool"], line["decision"]) for line in lines] == [
        ("list_resumes", "allowed"),
        ("unknown", "refused"),
    ]
    assert lines[0]["chars"] > 0 and lines[0]["ms"] >= 0
    assert "a-private-argument" not in caplog.text
    assert "no_such_tool" not in json.dumps(lines), "a made-up name is a model's words too"


async def test_a_name_that_is_not_a_tool_is_answered_so_a_model_can_read_it(clock) -> None:
    from mcp.client import Client

    async with Client(mcp_server.server) as client:
        result = await client.call_tool("send_application_now", {})

    assert result.is_error and "not a Jobrunner tool" in result.content[0].text


def test_a_gate_counts_a_sliding_minute() -> None:
    clock = _Clock()
    gate = Gate(clock=clock)
    limit = RULES["start_crawl"].per_minute
    for _ in range(limit):
        assert gate.allows("start_crawl")
        clock.now += 1

    assert not gate.allows("start_crawl")
    clock.now = 1000.0 + 60.5
    assert gate.allows("start_crawl"), "the first call is a minute old"
    assert not gate.allows("start_crawl")


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_the_list_of_tools_is_the_same_every_time_and_may_be_kept(mode: str) -> None:
    """A changed order throws away the model's cached prompt."""
    from mcp.client import Client
    from mcp.client.stdio import StdioServerParameters, stdio_client

    seen = []
    for _ in range(2):
        started = StdioServerParameters(command=sys.executable, args=["-m", "apps.mcp.server"])
        async with Client(stdio_client(started), mode=mode) as client:
            seen.append(await client.list_tools())

    first, second = seen
    assert [t.model_dump() for t in first.tools] == [t.model_dump() for t in second.tools]
    assert [t.name for t in first.tools] == [t.name for t in await mcp_server.server.list_tools()]
    if mode == "auto":
        assert first.ttl_ms == rules.TOOLS_LIST_TTL_MS and first.cache_scope == "private"
