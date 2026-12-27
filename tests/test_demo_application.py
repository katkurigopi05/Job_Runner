"""`make demo-story`: the made-up application runs through, and only on a test database."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from playwright.async_api import async_playwright
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from scripts import demo_world
from scripts.demo_story import Check, Told, finish, tell
from tests import conftest
from tests.test_migration_posting_dedupe import REPO_ROOT
from tests.test_migration_posting_dedupe import scratch_database as scratch_database

TIME_LIMIT_S = 240


def _demo(url: str, *options: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "scripts.demo_application", *options],
        cwd=REPO_ROOT,
        env={**os.environ, "TEST_DATABASE_URL": url},
        capture_output=True,
        text=True,
        timeout=TIME_LIMIT_S,
    )


def _passes(url: str, *, with_browser: bool) -> None:
    ran = _demo(url, *([] if with_browser else ["--without-browser"]))

    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert "FAILED" not in ran.stdout
    steps = ["1", "2", "3", *(["4", "5"] if with_browser else ["4-5"]), "6", "7", "8"]
    lines = ran.stdout.splitlines()
    assert [line.split(". ")[0] for line in lines[: len(steps)]] == steps
    assert [line.split(":")[0] for line in lines[len(steps) : -1]] == ["Real", "Made up"]


async def _ask(url: str, statement: str) -> object:
    """The first value of the answer, or None for a statement that has none."""
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            result = await conn.execute(text(statement))
            return result.scalar() if result.returns_rows else None
    finally:
        await engine.dispose()


async def test_it_refuses_an_unmarked_database_and_passes_on_a_marked_one(
    scratch_database: str,
) -> None:
    """One database for both halves: each one made and dropped costs a checkpoint."""
    refused = _demo(scratch_database)

    assert refused.returncode == 1
    assert "is not marked as a test database" in refused.stderr
    tables = "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"
    assert await _ask(scratch_database, tables) == 0

    name, mark = make_url(scratch_database).database, conftest.TEST_DATABASE_MARKER
    await _ask(scratch_database, f"COMMENT ON DATABASE \"{name}\" IS '{mark}'")
    async with async_playwright() as playwright:
        has_browser = Path(playwright.chromium.executable_path).exists()

    _passes(scratch_database, with_browser=False)
    if has_browser:
        _passes(scratch_database, with_browser=True)
    assert await _ask(scratch_database, "SELECT count(*) FROM applications") == 0


def test_the_suite_and_the_demo_hold_one_lock_and_read_one_mark() -> None:
    assert demo_world.SCHEMA_LOCK_KEY == conftest.SCHEMA_LOCK_KEY
    assert demo_world.TEST_DATABASE_MARKER == conftest.TEST_DATABASE_MARKER


def test_a_failed_check_is_named_and_the_demo_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    failed = tell("4", Told("Filled the form.", (Check("it waits", True), Check("unsent", False))))

    assert failed == ["unsent"]
    assert finish(failed, []) == 1
    out = capsys.readouterr().out
    assert "4. Filled the form. Checked: it waits. FAILED: unsent." in out
    assert "1 check(s) failed: unsent." in out


def test_an_outside_address_is_a_failure(capsys: pytest.CaptureFixture[str]) -> None:
    assert finish([], []) == 0
    assert finish([], ["example.com"]) == 1
    assert "an outside address was tried: example.com" in capsys.readouterr().out
