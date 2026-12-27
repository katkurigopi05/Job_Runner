"""Behavior of the coding runners at the sandbox boundary."""

import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest
from pytest import MonkeyPatch
from structlog.testing import capture_logs

from packages.interview.coding import runner
from packages.interview.coding.contracts import CaseSpec, Language, RunnerName, RunResult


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


async def test_local_denies_signals_to_other_processes(local: runner.LocalRunner) -> None:
    outside = await asyncio.create_subprocess_exec("/bin/sleep", "10")
    try:
        result = await local.run("python", f"import os; os.kill({outside.pid}, 0)")
        assert outside.returncode is None
        assert result.exit_code != 0
        assert "PermissionError" in result.stderr
    finally:
        outside.terminate()
        await outside.wait()


async def test_local_denies_private_reads_and_runs_both_languages(
    local: runner.LocalRunner, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    ssh = home / ".ssh"
    seeds = repo / "seeds"
    ssh.mkdir(parents=True)
    seeds.mkdir(parents=True)
    env_file = repo / ".env"
    env_file.touch()
    monkeypatch.setenv("HOME", str(home))

    result = await local.run(
        "python",
        "import os\n"
        f"checks = [(os.listdir, {str(ssh)!r}), (os.listdir, {str(seeds)!r}), "
        f"(lambda path: os.close(os.open(path, os.O_RDONLY)), {str(env_file)!r})]\n"
        "for check, path in checks:\n"
        "    try:\n"
        "        check(path)\n"
        "    except PermissionError:\n"
        "        print('denied')\n"
        "print(input())",
        "python ok\n",
    )
    assert result.exit_code == 0, result.stderr
    assert result.stdout == "denied\ndenied\ndenied\npython ok\n"

    result = await local.run("javascript", "process.stdin.pipe(process.stdout)", "node ok\n")
    assert result.exit_code == 0, result.stderr
    assert result.stdout == "node ok\n"


@pytest.mark.parametrize("language", ["python", "javascript"])
async def test_local_reads_only_runtimes_and_its_temp_directory(
    local: runner.LocalRunner, language: Language
) -> None:
    sibling = Path(tempfile.mkdtemp(prefix="jobrunner-coding-"))
    try:
        outside = sibling / "secret.txt"
        outside.write_text("sibling secret")
        targets = [str(sibling), str(outside), str(Path.home()), "/etc/passwd", "/Users"]
        if language == "python":
            code = (
                "import os\n"
                "open('own', 'w').write('own ok')\n"
                "print(open('own').read())\n"
                f"for path in {targets!r}:\n"
                "    try:\n"
                "        os.listdir(path) if os.path.isdir(path) else open(path).read()\n"
                "        print('read', path)\n"
                "    except OSError:\n"
                "        print('denied')\n"
            )
        else:
            code = (
                "const fs = require('node:fs')\n"
                "fs.writeFileSync('own', 'own ok'); console.log(fs.readFileSync('own', 'utf8'))\n"
                f"for (const path of {json.dumps(targets)}) {{\n"
                "  try { fs.readdirSync(path); console.log('read', path) } catch (error) {\n"
                "    try { fs.readFileSync(path); console.log('read', path) }\n"
                "    catch { console.log('denied') } } }\n"
            )
        result = await local.run(language, code)
    finally:
        shutil.rmtree(sibling)
    assert result.exit_code == 0, result.stderr
    assert result.stdout == "own ok\n" + "denied\n" * len(targets)


@pytest.mark.parametrize("language", ["python", "javascript"])
async def test_local_plain_source_stays_out_of_arguments(
    local: runner.LocalRunner, language: Language, monkeypatch: MonkeyPatch
) -> None:
    code = "# plain source marker" if language == "python" else "// plain source marker"
    execute = runner._execute

    async def check_command(command: list[str], *args: Any, **kwargs: Any) -> RunResult:
        assert all(code not in arg for arg in command)
        return await execute(command, *args, **kwargs)

    monkeypatch.setattr(runner, "_execute", check_command)
    result = await local.run(language, code)
    assert result.exit_code == 0, result.stderr


async def test_local_allows_writing_to_dev_null(local: runner.LocalRunner) -> None:
    result = await local.run(
        "python", "with open('/dev/null', 'w') as sink:\n    sink.write('discarded')"
    )
    assert result.exit_code == 0, result.stderr
    assert result.stdout == ""


async def test_local_denies_fork(local: runner.LocalRunner) -> None:
    result = await local.run("python", "import os; os.fork()")
    assert result.exit_code != 0
    assert "PermissionError" in result.stderr


@pytest.mark.parametrize(
    ("language", "code"),
    [
        (
            "python",
            "chunks = []\nfor _ in range(64):\n    chunks.append(b'x' * (1 << 24))\n"
            "print('survived')",
        ),
        (
            "javascript",
            "const chunks = []\n"
            "for (let i = 0; i < 64; i++) chunks.push(Buffer.alloc(1 << 24, 1))\n"
            "console.log('survived')",
        ),
    ],
)
async def test_local_kills_a_run_that_exceeds_its_memory(
    local: runner.LocalRunner, monkeypatch: MonkeyPatch, language: Language, code: str
) -> None:
    # At most 1 GiB is touched even if the cap failed to hold.
    monkeypatch.setattr(runner, "MAX_RUN_MEMORY_BYTES", 128 * 1024 * 1024)
    result = await local.run(language, code)
    assert "survived" not in result.stdout
    assert result.exit_code == -9
    assert not result.timed_out
    assert "Memory limit exceeded" in result.stderr


async def test_local_kills_a_run_that_writes_too_much(
    local: runner.LocalRunner, monkeypatch: MonkeyPatch
) -> None:
    # At most 200 MiB is written even if the cap failed to hold.
    monkeypatch.setattr(runner, "MAX_RUN_DIR_BYTES", 8 * 1024 * 1024)
    result = await local.run(
        "python",
        "import time\nfor index in range(200):\n"
        "    with open(f'file{index}', 'wb') as out:\n        out.write(b'x' * (1 << 20))\n"
        "    time.sleep(0.01)\nprint('survived')",
    )
    assert "survived" not in result.stdout
    assert result.exit_code == -9
    assert not result.timed_out
    assert "Disk limit exceeded" in result.stderr


@pytest.mark.parametrize(
    ("code", "stdin", "entrypoint", "tests"),
    [
        ("é" * 32769, "", None, None),
        ("", "é" * 8193, None, None),
        ("\x00", "", None, None),
        ("", "\ud800", None, None),
        ("", "", "not-valid", []),
    ],
)
async def test_runners_validate_input_before_starting_processes(
    code: str,
    stdin: str,
    entrypoint: str | None,
    tests: list[CaseSpec] | None,
    monkeypatch: MonkeyPatch,
) -> None:
    async def unexpected_process(*args: object, **kwargs: object) -> None:
        pytest.fail("Invalid input started a process")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", unexpected_process)
    for backend in (runner.DockerRunner(), runner.LocalRunner()):
        with pytest.raises(ValueError):
            await backend.run("python", code, stdin, entrypoint, tests)


async def test_runners_share_one_execution_slot(monkeypatch: MonkeyPatch) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def available(*args: object) -> tuple[bool, str]:
        return True, ""

    async def execute(
        command: list[str],
        payload: bytes,
        language: Language,
        name: RunnerName,
        *args: object,
        **kwargs: object,
    ) -> RunResult:
        calls.append(name)
        entered.set()
        await release.wait()
        return RunResult(
            stdout="",
            stderr="",
            exit_code=0,
            timed_out=False,
            truncated=False,
            runner=name,
            duration_ms=0,
        )

    monkeypatch.setattr(runner, "_SLOT", asyncio.Semaphore(1))
    monkeypatch.setattr(runner, "_execute", execute)
    monkeypatch.setattr(runner.DockerRunner, "image_available", available)
    monkeypatch.setattr(runner.LocalRunner, "_available", available)
    monkeypatch.setattr(shutil, "which", lambda program: sys.executable)
    first = asyncio.create_task(runner.DockerRunner().run("python", "pass"))
    await entered.wait()
    second = asyncio.create_task(runner.LocalRunner().run("python", "pass"))
    try:
        await asyncio.sleep(0)
        assert calls == ["docker"]
        assert not second.done()
    finally:
        release.set()
        await asyncio.gather(first, second)
    assert calls == ["docker", "local"]


def test_case_results_require_a_completed_run_and_a_return_value() -> None:
    cases = [CaseSpec(name="case", args=[], expected=1)]
    assert not runner._case_results('[{"value":1}]', cases, completed=False)[0].passed
    assert not runner._case_results("[{}]", cases, completed=True)[0].passed


def test_docker_uses_pinned_image_and_sandbox_flags() -> None:
    command = runner.DockerRunner().command("python", "wave4-test")
    assert command[:4] == ["docker", "run", "--rm", "--interactive"]
    for option, value in {
        "--name": "wave4-test",
        "--pull": "never",
        "--network": "none",
        "--log-driver": "none",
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


@pytest.mark.parametrize(
    ("removal", "attempts", "confirmed"),
    [
        ("slow", 1, True),
        ("retry", 2, True),
        ("stuck", 2, False),
    ],
)
async def test_docker_confirms_timeout_cleanup(
    removal: str, attempts: int, confirmed: bool, tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    docker = tmp_path / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        "    run) printf 'program stderr\\n' >&2; exec /bin/sleep 30 ;;\n"
        "    rm)\n"
        '        echo attempt >> "$RM_ATTEMPTS"\n'
        '        case "$RM_BEHAVIOR" in\n'
        "            slow) /bin/sleep 3.2 ;;\n"
        '            retry) [ "$(wc -l < "$RM_ATTEMPTS")" -eq 2 ] || exit 1 ;;\n'
        "            stuck) exec /bin/sleep 30 ;;\n"
        "        esac\n"
        '        touch "$RM_FINISHED" ;;\n'
        "esac\n"
    )
    docker.chmod(0o700)
    attempts_file = tmp_path / "attempts"
    finished_file = tmp_path / "finished"
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setenv("RM_ATTEMPTS", str(attempts_file))
    monkeypatch.setenv("RM_FINISHED", str(finished_file))
    monkeypatch.setenv("RM_BEHAVIOR", removal)
    monkeypatch.setattr(runner, "WALL_TIMEOUT_S", 0.5)
    if removal == "stuck":
        monkeypatch.setattr(runner, "_DOCKER_REMOVE_TIMEOUT_S", 0.25)

    with capture_logs() as logs:
        result = await runner.DockerRunner().run("python", "print('private submission')")

    assert result.timed_out
    assert attempts_file.read_text().splitlines() == ["attempt"] * attempts
    assert finished_file.exists() == confirmed
    assert result.stderr.startswith("program stderr\n")
    errors = [log for log in logs if log["log_level"] == "error"]
    if confirmed:
        assert result.stderr == "program stderr\n"
        assert errors == []
    else:
        assert "Docker container removal could not be confirmed." in result.stderr
        assert len(errors) == 1
        assert "private submission" not in str(errors)
        assert "program stderr" not in str(errors)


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


async def test_local_denies_a_symlink_to_a_sibling_temp_file(local: runner.LocalRunner) -> None:
    sibling = Path(tempfile.mkdtemp(prefix="jobrunner-coding-"))
    try:
        outside = sibling / "secret.txt"
        outside.write_text("sibling secret")
        result = await local.run(
            "python",
            f"import os\nos.symlink({str(outside)!r}, 'link')\n"
            "try:\n    print(open('link').read())\nexcept PermissionError:\n    print('denied')",
        )
    finally:
        shutil.rmtree(sibling)
    assert result.exit_code == 0, result.stderr
    assert result.stdout == "denied\n"


@pytest.mark.parametrize("language", ["python", "javascript"])
async def test_local_cannot_list_any_ancestor(
    local: runner.LocalRunner, language: Language
) -> None:
    # "/" is the one exception: macOS will not start a process without reading it.
    if language == "python":
        code = (
            "import os, sys\nfrom pathlib import Path\n"
            "roots = [Path.cwd(), Path(os.__file__).parent, Path(sys.executable)]\n"
            "folders = sorted({str(p) for root in roots for p in root.parents} - {'/'})\n"
            "listed = []\nfor folder in folders:\n"
            "    try:\n        os.listdir(folder)\n        listed.append(folder)\n"
            "    except PermissionError:\n        pass\n"
            "print(len(folders) > 3, listed)"
        )
        expected = "True []\n"
    else:
        code = (
            "const fs = require('node:fs'), path = require('node:path')\n"
            "const folders = new Set()\n"
            "for (let p of [process.cwd(), process.execPath]) {\n"
            "  while (path.dirname(p) !== '/') { p = path.dirname(p); folders.add(p) } }\n"
            "const listed = [...folders].filter(f => { try { fs.readdirSync(f); return true }"
            " catch { return false } })\n"
            "console.log(folders.size > 3, JSON.stringify(listed))"
        )
        expected = "true []\n"
    result = await local.run(language, code)
    assert result.exit_code == 0, result.stderr
    assert result.stdout == expected


async def test_local_denies_reads_through_dev_fd(local: runner.LocalRunner) -> None:
    result = await local.run(
        "python",
        "import os\nopen('own', 'w').write('own')\nheld = os.open('own', os.O_RDONLY)\n"
        "for fd in range(3, 10):\n"
        "    try:\n        open(f'/dev/fd/{fd}').read()\n        print('read', fd)\n"
        "    except OSError:\n        pass\n"
        "print('held', held)",
    )
    assert result.exit_code == 0, result.stderr
    assert result.stdout == "held 3\n"


def _trusted_install(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A fake Homebrew prefix: a runtime, a keg dylib behind an `opt` symlink."""
    prefix = tmp_path / "brew"
    runtime = prefix / "Cellar" / "node" / "1" / "bin" / "node"
    keg = prefix / "Cellar" / "libuv" / "1" / "lib"
    runtime.parent.mkdir(parents=True)
    keg.mkdir(parents=True)
    runtime.touch()
    (keg / "libuv.1.0.dylib").touch()
    (keg / "libuv.1.dylib").symlink_to("libuv.1.0.dylib")
    (prefix / "opt").mkdir()
    (prefix / "opt" / "libuv").symlink_to(keg.parent)
    return runtime.resolve(), keg.resolve(), (prefix / "opt" / "libuv").absolute()


def test_library_grants_keep_only_trusted_files(tmp_path: Path) -> None:
    runtime, keg, opt_link = _trusted_install(tmp_path)
    outside = tmp_path / "elsewhere" / "libevil.dylib"
    outside.parent.mkdir()
    outside.touch()
    found = [str(opt_link / "lib" / "libuv.1.dylib"), str(outside), str(tmp_path), "/usr/lib/x"]

    reads, metadata = runner._library_grants(runtime, found)

    assert all(path.is_file() for path in reads)
    assert keg / "libuv.1.0.dylib" in reads
    assert opt_link / "lib" / "libuv.1.dylib" in reads
    assert not any(path.is_relative_to(outside.parent) for path in reads)
    assert opt_link in metadata and opt_link not in reads


async def test_sandbox_grants_reads_only_to_files(monkeypatch: MonkeyPatch, tmp_path: Path) -> None:
    runtime, keg, opt_link = _trusted_install(tmp_path)

    async def fake_libraries(executable: Path, language: Language) -> Any:
        return runner._library_grants(executable, [str(opt_link / "lib" / "libuv.1.dylib")])

    monkeypatch.setattr(runner, "_loaded_libraries", fake_libraries)
    command = await runner.LocalRunner._sandbox(str(tmp_path / "run"), {"javascript": runtime})

    parameters = dict(arg.split("=", 1) for arg in command if arg.startswith("PATH_"))
    profile = command[-1]
    reads = re.findall(r'\(allow file-read\* \(literal \(param "(PATH_\d+)"\)\)\)', profile)
    metadata = re.findall(
        r'\(allow file-read-metadata \(literal \(param "(PATH_\d+)"\)\)\)', profile
    )
    assert reads and all(Path(parameters[name]).is_file() for name in reads)
    assert str(opt_link) in {parameters[name] for name in metadata}
    assert '(allow file-read* (literal "/")' not in profile
    assert '(allow file-read-metadata file-read-data (literal "/"))' in profile


def test_the_disk_scan_refuses_a_folder_swapped_for_a_symlink(tmp_path, monkeypatch) -> None:
    """Review 201: a swap between the stat and the open must not leave the run folder."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "big").write_bytes(b"x" * 100_000)
    run = tmp_path / "run"
    (run / "child").mkdir(parents=True)
    real_open = os.open

    def swap_then_open(path, flags, *args, **kwargs):
        if str(path).endswith("/run/child"):
            (run / "child").rmdir()
            (run / "child").symlink_to(outside)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(runner.os, "open", swap_then_open)
    with pytest.raises(OSError):
        runner._disk_usage(str(run), 1 << 30)


def test_the_disk_scan_fails_on_a_missing_run_folder(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        runner._disk_usage(str(tmp_path / "gone"), 1 << 30)


@pytest.mark.parametrize("empty", [True, False])
def test_the_disk_scan_stops_at_its_deadline(tmp_path, monkeypatch, empty: bool) -> None:
    if not empty:
        (tmp_path / "a").write_text("x")
    monkeypatch.setattr(runner, "_SCAN_DEADLINE_S", -1.0)
    with pytest.raises(OSError):
        runner._disk_usage(str(tmp_path), 1 << 30)


async def test_runner_status_cache_serves_fresh_answer_without_reprobing() -> None:
    now = 100.0
    calls = 0

    async def probe() -> dict[runner.RunnerName, tuple[bool, str]]:
        nonlocal calls
        calls += 1
        return {"docker": (True, ""), "local": (True, "")}

    cache = runner.RunnerStatusCache(probe, ttl_s=60.0, clock=lambda: now)
    first = await cache.get()
    now = 159.0
    second = await cache.get()
    assert first == second == {"docker": (True, ""), "local": (True, "")}
    assert calls == 1


async def test_runner_status_cache_refreshes_old_answer_in_background() -> None:
    now = 100.0
    calls = 0
    release = asyncio.Event()

    async def probe() -> dict[runner.RunnerName, tuple[bool, str]]:
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"docker": (True, ""), "local": (True, "")}
        await release.wait()
        return {"docker": (False, "Docker stopped"), "local": (True, "")}

    cache = runner.RunnerStatusCache(probe, ttl_s=60.0, clock=lambda: now)
    first = await cache.get()
    assert first["docker"] == (True, "")

    now = 161.0
    stale = await cache.get()
    assert stale == first

    release.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    refreshed = await cache.get()
    assert refreshed["docker"] == (False, "Docker stopped")
    assert calls == 2


async def test_runner_status_cache_handles_failed_looks() -> None:
    now = 100.0
    calls = 0
    should_fail = True

    async def probe() -> dict[runner.RunnerName, tuple[bool, str]]:
        nonlocal calls
        calls += 1
        if should_fail:
            raise RuntimeError("probe failed")
        return {"docker": (calls == 2, f"call-{calls}"), "local": (True, "")}

    cache = runner.RunnerStatusCache(probe, ttl_s=60.0, clock=lambda: now)
    with pytest.raises(RuntimeError, match="probe failed"):
        await cache.get()

    should_fail = False
    first = await cache.get()
    assert first["docker"] == (True, "call-2")

    # A failing background refresh keeps the last good answer and allows retry.
    should_fail = True
    now = 161.0
    kept = await cache.get()
    assert kept == first
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    should_fail = False
    now = 162.0
    still_kept = await cache.get()
    assert still_kept == first
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    updated = await cache.get()
    assert updated["docker"] == (False, "call-4")
    assert calls == 4


async def test_runner_status_cache_coalesces_concurrent_callers() -> None:
    now = 100.0
    calls = 0
    release = asyncio.Event()

    async def probe() -> dict[runner.RunnerName, tuple[bool, str]]:
        nonlocal calls
        calls += 1
        await release.wait()
        return {"docker": (True, f"v{calls}"), "local": (True, "")}

    cache = runner.RunnerStatusCache(probe, ttl_s=60.0, clock=lambda: now)
    t1 = asyncio.create_task(cache.get())
    t2 = asyncio.create_task(cache.get())
    await asyncio.sleep(0)
    release.set()
    r1, r2 = await asyncio.gather(t1, t2)
    assert r1 == r2 == {"docker": (True, "v1"), "local": (True, "")}
    assert calls == 1

    # Two concurrent callers on a stale cache also trigger only one background refresh.
    release.clear()
    now = 161.0
    s1, s2 = await asyncio.gather(cache.get(), cache.get())
    assert s1 == s2 == r1
    release.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert (await cache.get())["docker"] == (True, "v2")
    assert calls == 2
