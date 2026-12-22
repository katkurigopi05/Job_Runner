"""The local runner's sampled memory and disk watchdog fails closed."""

import functools
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pytest import MonkeyPatch

from packages.interview.coding import runner
from packages.interview.coding.contracts import CaseSpec

LIMIT = 4 * runner._MIN_ENTRY_BYTES


@pytest.fixture
def kills(monkeypatch: MonkeyPatch) -> list[int]:
    killed: list[int] = []
    monkeypatch.setattr(runner, "_kill", lambda process: killed.append(process.pid))
    monkeypatch.setattr(runner, "_WATCH_INTERVAL_S", 0)
    return killed


@pytest.fixture
def exited(monkeypatch: MonkeyPatch) -> None:
    """Sample only after the run has exited, when its memory reads as gone.

    A busy machine can take over 50 ms to start Python, and a sample taken
    mid-run rightly kills it. Memory is measured on macOS only; elsewhere the
    guard refuses the run before it looks at the disk.
    """
    monkeypatch.setattr(runner, "_WATCH_INTERVAL_S", 1.0)
    monkeypatch.setattr(runner, "_footprint", lambda pid: None)


def _running() -> Any:
    return SimpleNamespace(pid=4242, returncode=None)


def _fail_scan(directory: str, limit: int) -> int:
    raise PermissionError(13, "scan denied", directory)


async def test_disk_scan_error_kills_the_process_group(
    monkeypatch: MonkeyPatch, kills: list[int], tmp_path: Path
) -> None:
    monkeypatch.setattr(runner, "_footprint", lambda pid: 1)
    monkeypatch.setattr(runner, "_disk_usage", _fail_scan)

    note = await runner._guard(str(tmp_path), _running())

    assert kills == [4242]
    assert note == "Disk use could not be measured; the run was stopped."


async def test_memory_error_still_kills_the_process_group(
    monkeypatch: MonkeyPatch, kills: list[int], tmp_path: Path
) -> None:
    def fail(pid: int) -> int:
        raise OSError(1, "denied")

    monkeypatch.setattr(runner, "_footprint", fail)

    note = await runner._guard(str(tmp_path), _running())

    assert kills == [4242]
    assert note.startswith("Memory use could not be measured")


def test_disk_scan_stops_as_soon_as_the_cap_is_crossed(tmp_path: Path) -> None:
    for index in range(20):
        (tmp_path / f"file{index}").touch()

    used = runner._disk_usage(str(tmp_path), LIMIT)

    assert used == LIMIT + runner._MIN_ENTRY_BYTES


def test_disk_scan_counts_everything_within_the_cap(tmp_path: Path) -> None:
    (tmp_path / "folder").mkdir()
    (tmp_path / "folder" / "file").touch()

    # The folder and the file each cost at least one block.
    assert runner._disk_usage(str(tmp_path), 1 << 30) >= 2 * runner._MIN_ENTRY_BYTES


async def _fast_run(tmp_path: Path, tests: list[CaseSpec] | None = None) -> Any:
    command = [sys.executable, "-c", "print('[{\"value\": 1}]')"]
    return await runner._execute(
        command,
        b"",
        "python",
        "local",
        tests,
        guard=functools.partial(runner._guard, str(tmp_path)),
    )


async def test_breach_after_a_fast_exit_fails_the_run(
    monkeypatch: MonkeyPatch, exited: None, tmp_path: Path
) -> None:
    scans: list[str] = []

    def over_cap(directory: str, limit: int) -> int:
        scans.append(directory)
        return limit + 1

    monkeypatch.setattr(runner, "_disk_usage", over_cap)

    result = await _fast_run(tmp_path)

    assert scans, "the final scan must run before the result is reported"
    assert result.exit_code != 0
    assert result.stdout == '[{"value": 1}]\n'
    assert result.stderr.endswith(f"Disk limit exceeded ({runner.MAX_RUN_DIR_BYTES >> 20} MiB).")


async def test_breach_after_a_fast_exit_fails_every_test(
    monkeypatch: MonkeyPatch, exited: None, tmp_path: Path
) -> None:
    monkeypatch.setattr(runner, "_disk_usage", lambda directory, limit: limit + 1)

    result = await _fast_run(tmp_path, [CaseSpec(name="case", args=[], expected=1)])

    assert result.exit_code != 0
    assert result.tests is not None and not result.tests[0].passed


async def test_final_scan_error_after_exit_fails_the_run(
    monkeypatch: MonkeyPatch, exited: None, tmp_path: Path
) -> None:
    monkeypatch.setattr(runner, "_disk_usage", _fail_scan)

    result = await _fast_run(tmp_path)

    assert result.exit_code != 0
    assert "Disk use could not be measured" in result.stderr


async def test_clean_fast_run_still_succeeds(exited: None, tmp_path: Path) -> None:
    result = await _fast_run(tmp_path)

    assert result.exit_code == 0
    assert result.stderr == ""
