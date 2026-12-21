"""Behavior of the coding runners at the sandbox boundary."""

import json
import sys
from pathlib import Path

import pytest
from pytest import MonkeyPatch

from packages.interview.coding import runner
from packages.interview.coding.contracts import CaseSpec, Language


@pytest.fixture
def local() -> runner.LocalRunner:
    if sys.platform != "darwin":
        pytest.skip("sandbox-exec requires macOS")
    return runner.LocalRunner()


async def test_local_python_stdin_and_environment(local: runner.LocalRunner) -> None:
    result = await local.run(
        "python",
        "import json, os, sys; print(json.dumps([input(), list(os.environ), "
        "sys.flags.isolated, sys.flags.no_site]))",
        "input\n",
    )
    assert result.exit_code == 0
    assert json.loads(result.stdout) == ["input", ["PATH"], 1, 1]
    assert result.runner == "local"


async def test_local_javascript_stdin(local: runner.LocalRunner) -> None:
    result = await local.run("javascript", "process.stdin.pipe(process.stdout)", "hello\n")
    assert result.exit_code == 0
    assert result.stdout == "hello\n"


@pytest.mark.parametrize(
    ("language", "code"),
    [
        ("python", "def double(x): return x * 2"),
        ("javascript", "const double = (x) => 2 * x"),
    ],
)
async def test_local_harness(local: runner.LocalRunner, language: Language, code: str) -> None:
    result = await local.run(
        language,
        code,
        entrypoint="double",
        tests=[
            CaseSpec(name="correct", args=[4], expected=8),
            CaseSpec(name="incorrect", args=[4], expected=9),
        ],
    )
    assert result.exit_code == 0
    assert result.tests is not None
    assert [(case.name, case.passed) for case in result.tests] == [
        ("correct", True),
        ("incorrect", False),
    ]


async def test_local_timeout_kills_process_group(
    local: runner.LocalRunner, monkeypatch: MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "WALL_TIMEOUT_S", 0.5)
    result = await local.run("python", "import time; print('running', flush=True); time.sleep(60)")
    assert result.timed_out
    assert result.exit_code is not None
    assert "running" in result.stdout
    assert result.duration_ms < 3000


async def test_local_caps_both_streams(local: runner.LocalRunner) -> None:
    result = await local.run(
        "python",
        "import sys; print('a'*100000); print('b'*100000, file=sys.stderr)",
    )
    assert result.exit_code == 0
    assert result.truncated
    for output in (result.stdout, result.stderr):
        assert len(output.encode()) == 64 * 1024
        assert output.endswith("[truncated]\n")


async def test_local_denies_network(local: runner.LocalRunner) -> None:
    result = await local.run(
        "python",
        "import socket; socket.socket().bind(('127.0.0.1', 0))",
    )
    assert result.exit_code != 0
    assert "PermissionError" in result.stderr


async def test_local_only_writes_inside_its_temp_directory(
    local: runner.LocalRunner, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    result = await local.run(
        "python",
        "from pathlib import Path; Path('inside').write_text('ok'); "
        f"print(Path('inside').read_text()); Path({str(outside)!r}).write_text('denied')",
    )
    assert result.stdout == "ok\n"
    assert result.exit_code != 0
    assert "PermissionError" in result.stderr
    assert not outside.exists()


def test_docker_uses_pinned_image_and_sandbox_flags() -> None:
    command = runner.DockerRunner().command("python", "wave4-test")
    assert command[:4] == ["docker", "run", "--rm", "--interactive"]
    for option, value in {
        "--name": "wave4-test",
        "--pull": "never",
        "--network": "none",
        "--tmpfs": "/tmp:rw,size=64m",
        "--memory": "256m",
        "--memory-swap": "256m",
        "--cpus": "1",
        "--pids-limit": "64",
        "--cap-drop": "ALL",
        "--security-opt": "no-new-privileges",
        "--user": "65534:65534",
    }.items():
        assert command[command.index(option) + 1] == value
    assert "--read-only" in command
    assert "--mount" not in command and "--volume" not in command
    assert command[command.index(runner.IMAGES["python"]) + 1 :][:4] == [
        "python3",
        "-I",
        "-S",
        "-c",
    ]
    assert all("@sha256:" in image for image in runner.IMAGES.values())


async def test_docker_real_run() -> None:
    docker = runner.DockerRunner()
    available, reason = await docker.image_available("python")
    if not available:
        pytest.skip(reason)
    result = await docker.run("python", "print(input().upper())", "docker\n")
    assert result.exit_code == 0
    assert result.stdout == "DOCKER\n"
    assert result.runner == "docker"


def test_runner_selection_has_no_fallback(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.delenv("CODING_RUNNER", raising=False)
    assert runner.get_runner().name == "docker"
    monkeypatch.setenv("CODING_RUNNER", "local")
    assert runner.get_runner().name == "local"
    assert runner.get_runner("docker").name == "docker"
    monkeypatch.setenv("CODING_RUNNER", "invalid")
    with pytest.raises(ValueError, match="CODING_RUNNER"):
        runner.get_runner()
