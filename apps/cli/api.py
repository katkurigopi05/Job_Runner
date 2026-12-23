"""The only way out of a command: the MCP tools' client, held to a fixed list.

`Route` is every request `jobrunner` can make. None of them approves, submits,
starts a crawl or saves a résumé, and `tests/test_cli.py` keeps it that way.
"""

from __future__ import annotations

import uuid
from enum import Enum
from typing import Any

from apps.cli.output import CommandError, ExitCode
from apps.mcp.client import JobrunnerClient

READ_TIMEOUT_S = 30.0


class Route(Enum):
    PROFILES = ("GET", "/profiles")
    CRAWL_STATUS = ("GET", "/crawl/status")
    DISCOVERY_STATUS = ("GET", "/companies/status")
    MATCHES = ("GET", "/matches")
    DESCRIPTION = ("GET", "/postings/{posting_id}/description")
    TAILORING_PROVIDER = ("GET", "/llm/tailoring")
    APPLICATIONS = ("GET", "/applications")
    #: POST because each carries a posting's text. Neither writes anything.
    PREVIEW_DRAFT = ("POST", "/resumes/synthesize")
    PROPOSE_LINE = ("POST", "/resumes/synthesize/line")

    @property
    def method(self) -> str:
        return self.value[0]

    @property
    def path(self) -> str:
        return self.value[1]


def open_client(timeout: float) -> JobrunnerClient:
    return JobrunnerClient(timeout=timeout)


async def call(
    route: Route,
    *,
    posting_id: uuid.UUID | None = None,
    params: dict[str, Any] | None = None,
    json: Any = None,
    timeout: float = READ_TIMEOUT_S,
) -> Any:
    """Make one listed request. An id is a UUID, so it stays one part of the path."""
    path = route.path.format(posting_id=posting_id)
    return await open_client(timeout).request(route.method, path, params=params, json=json)


async def profile(wanted: str | None) -> dict[str, Any]:
    """The profile named by id or label, or the only one there is."""
    found: list[dict[str, Any]] = await call(Route.PROFILES)
    chosen = [p for p in found if wanted is None or wanted in (p["id"], p["label"])]
    if len(chosen) == 1:
        return chosen[0]
    if not found:
        raise CommandError("There is no profile yet. Make one on the dashboard's profile page.")
    names = ", ".join(f"{p['label']} ({p['id']})" for p in found)
    raise CommandError(f"Say which profile with --profile: {names}.", ExitCode.WRONG_USE)
