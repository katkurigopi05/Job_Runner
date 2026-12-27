"""`make demo-question`: the real page answers, and every number is plain SQL's."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from playwright.async_api import async_playwright

from scripts.demo_question_story import TEST_DATABASE_MARKER, Check, Told, finish, numbers, tell
from tests import conftest

REPO = Path(__file__).resolve().parent.parent
TIME_LIMIT_S = 240


async def test_every_step_passes_in_the_real_dashboard() -> None:
    """Skipped where the dashboard is not installed, as in CI's Python job."""
    if not (REPO / "apps/web/node_modules/next").exists():
        pytest.skip("the dashboard is not installed: make web-install")
    async with async_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).exists():
            pytest.skip("no Chromium: python -m playwright install chromium")

    ran = subprocess.run(
        [sys.executable, "-m", "scripts.demo_question"],
        cwd=REPO,
        env={**os.environ, "TEST_DATABASE_URL": conftest.TEST_DATABASE_URL},
        capture_output=True,
        text=True,
        timeout=TIME_LIMIT_S,
    )

    assert ran.returncode == 0, ran.stdout + ran.stderr
    lines = ran.stdout.splitlines()
    assert [line[:2] for line in lines[:-1]] == ["1.", "2.", "3.", "4.", "5.", "6."]
    assert "FAILED" not in ran.stdout


def test_a_failed_check_or_an_outside_address_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    failed = tell(2, Told("Asked.", (Check("no model", True), Check("the number", False))))

    assert failed == ["the number"]
    assert finish(failed, []) == 1
    assert finish([], ["example.com"]) == 1
    assert finish([], []) == 0
    out = capsys.readouterr().out
    assert "2. Asked. Checked: no model. FAILED: the number." in out
    assert "an outside address was tried: example.com" in out


def test_numbers_are_read_whole_and_the_mark_is_the_suites() -> None:
    assert numbers("1,204 open postings. 7 more are outside.") == [1204, 7]
    assert TEST_DATABASE_MARKER == conftest.TEST_DATABASE_MARKER
