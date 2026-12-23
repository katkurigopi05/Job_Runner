"""`review`: what waits for the owner, and where to decide. It decides nothing."""

from __future__ import annotations

import argparse
from typing import Any

from apps.cli import api
from apps.cli.output import ExitCode, Result

#: Both wait on a person: one for a decision, one for the code a site sent.
_WAITING = ("needs_review", "needs_otp")


def _row(application: dict[str, Any]) -> dict[str, Any]:
    parked = application.get("review") or {}
    return {
        "application_id": application["id"],
        "status": application["status"],
        "url": application["url"],
        "questions": [asked["question"] for asked in parked.get("unanswered", [])],
    }


async def review(_args: argparse.Namespace) -> Result:
    from packages.core.config import get_settings

    found = [
        application
        for status in _WAITING
        for application in await api.call(api.Route.APPLICATIONS, params={"status": status})
    ]
    # Waiting longest first, as the review page lists them.
    waiting = [_row(row) for row in sorted(found, key=lambda row: row["updated_at"])]
    page = f"{get_settings().dashboard_url.rstrip('/')}/review"
    data = {"waiting": waiting, "count": len(waiting), "decide_at": page}
    if not waiting:
        return Result(data, "Nothing is waiting for you.")
    lines = [f"{len(waiting)} waiting for you. Decide at {page}"]
    for row in waiting:
        lines += ["", f"{row['url']}  ({row['status']})"]
        lines += [f"  asks: {question}" for question in row["questions"]]
    return Result(data, "\n".join(lines), ExitCode.WAITING)
