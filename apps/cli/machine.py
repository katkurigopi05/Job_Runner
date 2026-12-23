"""`doctor`: this machine, read directly, so it works with the API down."""

from __future__ import annotations

import argparse

from apps.cli.output import ExitCode, Result
from packages.core.doctor import Health, Report
from packages.core.doctor import run as run_checks

_MARK = {Health.OK: "ok  ", Health.FAIL: "FAIL", Health.SKIPPED: "skip"}


def render(report: Report) -> str:
    lines = []
    for check in report.checks:
        mark = _MARK[check.health]
        suffix = "" if check.required else "  (optional)"
        lines.append(f"  [{mark}] {check.name:<12} {check.detail}{suffix}")
        if check.fix and not check.ok:
            lines.append(f"         fix: {check.fix}")
    lines.append("")
    lines.append(f"  {report.summary()}")
    return "\n".join(lines)


async def doctor(_args: argparse.Namespace) -> Result:
    report = await run_checks()
    checks = [
        {
            "name": check.name,
            "health": check.health.value,
            "detail": check.detail,
            "fix": check.fix,
            "required": check.required,
        }
        for check in report.checks
    ]
    return Result(
        {"healthy": report.healthy, "checks": checks},
        render(report),
        ExitCode.DONE if report.healthy else ExitCode.FAILED,
    )
