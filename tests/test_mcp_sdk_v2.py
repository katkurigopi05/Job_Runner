"""Both MCP servers run on SDK v2 and speak protocol 2026-07-28 and the one before.

SDK v2 reports an empty version for a server that does not state one, and
`mcp>=1.2` let a clean install without the lock file choose v1, which has none
of the names the servers import.
"""

from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path

import pytest
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from packaging.requirements import Requirement

from apps.mcp import github
from apps.mcp import server as jobrunner

ROOT = Path(__file__).resolve().parents[1]
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
ERAS = [("legacy", "2025-11-25"), ("auto", "2026-07-28")]


@pytest.mark.parametrize(("mode", "protocol"), ERAS)
@pytest.mark.parametrize("server", [jobrunner.server, github.server], ids=["jobrunner", "github"])
async def test_a_server_says_its_version_in_both_protocols(server, mode, protocol) -> None:
    async with Client(server, mode=mode) as client:
        assert client.protocol_version == protocol
        assert client.server_info.version == PROJECT["version"]


@pytest.mark.parametrize(("mode", "protocol"), ERAS)
async def test_the_server_answers_over_stdio_as_claude_code_starts_it(mode, protocol) -> None:
    started = StdioServerParameters(
        command=sys.executable,
        args=["-m", "apps.mcp.server"],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": str(ROOT)},
    )

    async with Client(stdio_client(started), mode=mode) as client:
        tools = (await client.list_tools()).tools

        assert client.protocol_version == protocol
        assert {"approve_application", "review_queue"} <= {tool.name for tool in tools}


def test_the_project_asks_for_v2_and_for_what_it_imports_itself() -> None:
    wanted = {r.name: r.specifier for r in map(Requirement, PROJECT["dependencies"])}

    assert "2.4.1" in wanted["mcp"]
    assert "1.30.0" not in wanted["mcp"] and "3.0.0" not in wanted["mcp"]
    assert "httpx2" in wanted  # packages/matching/dice.py
