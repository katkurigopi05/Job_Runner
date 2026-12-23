"""`setup` and `settings`: the first-run steps, and what the env file says.

Both read this computer directly, so they work with the API down. Neither
changes anything, and neither prints a setting's value.
"""

from __future__ import annotations

import argparse
import os
from dataclasses import asdict

from apps.cli.output import CommandError, ExitCode, Result
from packages.core.config import get_settings, settings_env_file
from packages.core.first_run import Step, read_steps
from packages.core.settings_check import changed_settings, check_settings, read_entries


async def setup(_args: argparse.Namespace) -> Result:
    steps = await read_steps()
    following = next((step for step in steps if not step.done), None)
    return Result(
        {
            "done": following is None,
            "steps": [asdict(step) for step in steps],
            "next": asdict(following) if following else None,
        },
        _render(steps, following),
        ExitCode.WAITING if following else ExitCode.DONE,
    )


def _render(steps: list[Step], following: Step | None) -> str:
    lines = [f"  [{'done ' if s.done else 'to do'}] {s.name:<13} {s.detail}" for s in steps]
    if following is None:
        return "\n".join([*lines, "", "Everything is set up. `jobrunner shortlist` is next."])
    note = [f"  {following.note}"] if following.note else []
    return "\n".join([*lines, "", f"Next, {following.name}: {following.command}", *note])


async def settings(args: argparse.Namespace) -> Result:
    return _check() if args.check else _changed()


def _changed() -> Result:
    changed = changed_settings(get_settings(), tuple(os.environ))
    if not changed:
        return Result({"changed": []}, "Every setting has its shipped default.")
    width = max(len(item.name) for item in changed)
    lines = [
        f"  {item.name:<{width}}  default at {item.default_at}"
        + ("  (set in the shell)" if item.source == "shell" else "")
        for item in changed
    ]
    title = f"Settings that differ from their shipped default: {len(changed)}"
    return Result({"changed": [asdict(item) for item in changed]}, "\n".join([title, *lines]))


def _check() -> Result:
    path = settings_env_file()
    try:
        text = path.read_text(encoding="utf-8") if path.is_file() else None
    except OSError as exc:
        raise CommandError(f"{path} could not be read ({type(exc).__name__}).") from None
    findings = check_settings(read_entries(text or ""), os.environ)
    title = f"{path}:" if text is not None else "There is no .env file: the defaults are in use."
    lines = [f"  {finding.text()}" for finding in findings] or ["  Nothing wrong found."]
    return Result(
        {
            "file": str(path) if text is not None else None,
            "findings": [asdict(finding) for finding in findings],
        },
        "\n".join([title, *lines]),
        ExitCode.FAILED if findings else ExitCode.DONE,
    )
