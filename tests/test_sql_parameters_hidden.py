"""Every engine hides bound values from its errors, and the dashboard sends no telemetry.

A failed INSERT's error message carried its bound values into the API server's
traceback: an interview answer's transcript in the live-interview audit of
2026-12-16, and in principle résumé text or a profile answer. CLAUDE.md §10
says none of these are ever logged. SQLAlchemy's `hide_parameters=True` drops
them from the message, so each engine sets it.

The same audit found that Next.js records framework telemetry from `next dev`,
`next build` and `next start` unless told not to. The dashboard runs on this
machine only, so each script turns it off.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCES = [
    p
    for top in ("packages", "apps", "scripts")
    for p in sorted((ROOT / top).rglob("*.py"))
    if "node_modules" not in p.parts and not p.name.endswith(" 2.py")
]


def _engine_calls(path: Path) -> list[ast.Call]:
    """Calls to create_async_engine, under its own name or any alias it was imported as."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = {"create_async_engine"} | {
        alias.asname
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.name == "create_async_engine" and alias.asname
    }
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and getattr(node.func, "id", getattr(node.func, "attr", None)) in names
    ]


def _hides(call: ast.Call) -> bool:
    return any(
        kw.arg == "hide_parameters"
        and isinstance(kw.value, ast.Constant)
        and kw.value.value is True
        for kw in call.keywords
    )


def test_every_engine_hides_bound_parameters() -> None:
    calls = [(p, c) for p in SOURCES for c in _engine_calls(p)]
    assert calls, "no create_async_engine call found: the scan is broken"
    missing = [f"{p.relative_to(ROOT)}:{c.lineno}" for p, c in calls if not _hides(c)]
    assert not missing, f"create_async_engine without hide_parameters=True: {missing}"


def test_the_app_engine_hides_bound_parameters() -> None:
    from packages.core.db import get_engine

    assert get_engine().sync_engine.hide_parameters is True


@pytest.mark.parametrize("script", ["dev", "build", "start"])
def test_the_dashboard_scripts_turn_next_telemetry_off(script: str) -> None:
    scripts = json.loads((ROOT / "apps/web/package.json").read_text(encoding="utf-8"))["scripts"]
    assert scripts[script].startswith("NEXT_TELEMETRY_DISABLED=1 "), scripts[script]
