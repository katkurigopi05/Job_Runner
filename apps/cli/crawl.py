"""`status` and `discover --preview`: what the crawler has done and has left."""

from __future__ import annotations

import argparse
from typing import Any

from apps.cli import api
from apps.cli.output import Result

#: `/companies/status` fields, in the order printed.
_COUNTS = (
    ("companies_total", "companies known"),
    ("verified", "with a job board found"),
    ("pending", "waiting to be looked up"),
    ("unverified", "with a board not yet confirmed"),
    ("retrying", "failed, to be tried again"),
    ("needs_review", "without a website"),
    ("discovery_queue", "lookups queued"),
    ("fetch_queue", "board fetches queued"),
    ("postings_open", "open postings"),
)


def _state(found: dict[str, Any]) -> str:
    if found["paused"]:
        return "paused"
    if found["stalled"]:
        return "stalled: work is waiting and no worker is running (make worker)"
    return "running" if found["running"] else "idle"


async def status(_args: argparse.Namespace) -> Result:
    found = await api.call(api.Route.CRAWL_STATUS)
    lines = [
        f"Crawl: {_state(found)}",
        f"Waiting tasks: {found['pending']}",
        f"Last finished: {found.get('last_finished_at') or 'never'}",
        f"Newest posting: {found.get('newest_posting_at') or 'none'}",
        *(
            f"  {stage['stage']}: {stage['waiting']} waiting, {stage['running']} running"
            for stage in found["backlog"]
        ),
    ]
    return Result(found, "\n".join(lines))


async def discover(_args: argparse.Namespace) -> Result:
    found = await api.call(api.Route.DISCOVERY_STATUS)
    lines = [f"{found[key]:>8}  {label}" for key, label in _COUNTS if key in found]
    return Result(found, "\n".join([*lines, "", "Preview only: nothing was looked up or queued."]))
