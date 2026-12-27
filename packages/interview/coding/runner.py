"""Bounded Docker and macOS subprocesses for the interview workspace."""

from __future__ import annotations

import asyncio
import ctypes
import errno
import functools
import json
import os
import re
import shutil
import signal
import sys
import tempfile
import uuid
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic
from typing import Any

import structlog

from packages.interview.coding import _harness
from packages.interview.coding.contracts import (
    MAX_CODE_BYTES,
    MAX_STDIN_BYTES,
    MAX_STREAM_BYTES,
    WALL_TIMEOUT_S,
    CaseResult,
    CaseSpec,
    CodeRunner,
    Language,
    RunnerName,
    RunnerUnavailable,
    RunResult,
)

IMAGES: dict[Language, str] = {
    "python": (
        "python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14"
    ),
    "javascript": (
        "node:22-alpine@sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400"
    ),
}
_RUNTIMES: dict[Language, tuple[str, ...]] = {
    "python": ("python3", "-I", "-S", "-c"),
    "javascript": ("node", "-e"),
}
_HARNESSES = {"python": _harness.PYTHON, "javascript": _harness.JAVASCRIPT}
_SANDBOX = "/usr/bin/sandbox-exec"
# Reads are denied unless listed: system libraries, three devices, the run's own
# directory, and each runtime's executable, standard library and loaded dylibs.
# Other ancestor folders may be stat'ed but never listed. "/" alone also keeps
# read-data: without it macOS aborts every process at startup, even /usr/bin/true.
_PROFILE = """
(version 1)
(allow default)
(deny network*)
(deny process-fork)
(deny signal)
(allow signal (target self))
(deny file-write*)
(allow file-write* (subpath (param "RUN_DIR")) (literal "/dev/null"))
(deny file-read*)
(allow file-read-metadata file-read-data (literal "/"))
(allow file-read* (subpath "/usr/lib") (subpath "/System/Library"))
(allow file-read* (subpath "/System/Cryptexes"))
(allow file-read* (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random"))
(allow file-read* (subpath (param "RUN_DIR")))
"""
_SYSTEM_LIBRARIES = (Path("/usr/lib"), Path("/System"))
_RUNTIME_PROBES: dict[Language, tuple[str, ...]] = {
    "python": ("-I", "-S", "-c", "pass"),
    "javascript": ("--openssl-config=/dev/null", "-e", "0"),
}
# Homebrew's Node reads an OpenSSL config outside its prefix when it starts.
_LOCAL_FLAGS: dict[Language, tuple[str, ...]] = {"javascript": ("--openssl-config=/dev/null",)}
_DYLD_FOUND = re.compile(r'found: dylib-from-disk: "(/[^"]+)"')
# Readable dylib files, and symlinked folders on their paths (metadata only).
_Grants = tuple[tuple[Path, ...], tuple[Path, ...]]
_LIBRARIES: dict[Path, _Grants] = {}
_LIMITS = """
import os
import resource
import sys

resource.setrlimit(resource.RLIMIT_CPU, (10, 11))
resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
resource.setrlimit(resource.RLIMIT_FSIZE, (FILE_LIMIT, FILE_LIMIT))
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
os.execve(sys.argv[1], sys.argv[1:], {"PATH": os.environ["PATH"]})
"""
_PYTHON_ENV = """
import os
import sys

# CPython may populate LC_CTYPE while starting on macOS.
for key in list(os.environ):
    if key != "PATH":
        del os.environ[key]
"""
_PYTHON_SOURCE = (
    _PYTHON_ENV
    + """
with open(sys.argv[1], encoding="utf-8") as submission:
    source = submission.read()
sys.argv[:] = ["-c"]
exec(compile(source, "<submission>", "exec"), {"__name__": "__main__"})
"""
)
_LOCAL_SOURCES = {
    "python": _PYTHON_SOURCE,
    "javascript": """
require("node:vm").runInThisContext(
    require("node:fs").readFileSync(process.argv.pop(), "utf8"), { filename: "[eval]" }
)
""",
}
_DOCKER_REMOVE_TIMEOUT_S = 10.0
_SLOT = asyncio.Semaphore(1)
_MARKER = b"\n[truncated]\n"
# Aggregate local limits, matching the Docker runner. macOS refuses to lower
# RLIMIT_AS, so a watchdog samples the process footprint and the run folder.
MAX_RUN_MEMORY_BYTES = 256 * 1024 * 1024
MAX_RUN_DIR_BYTES = 64 * 1024 * 1024
_WATCH_INTERVAL_S = 0.05
# How long a finished run waits for the watchdog's final disk scan.
_GUARD_FINISH_S = 5.0
#: Under _GUARD_FINISH_S, so a scan thread always ends before the guard gives up on it.
_SCAN_DEADLINE_S = 2.0
_SCAN_FLAGS = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW_ANY", os.O_NOFOLLOW)
# A run the watchdog failed reports this code when the process itself exited 0.
_GUARD_FAILED_EXIT = 1
_MIN_ENTRY_BYTES = 4096  # An empty file or folder still costs a block.
_RUSAGE_INFO_V0 = 0
_LOG = structlog.get_logger(__name__)


@dataclass
class _Capture:
    data: bytearray = field(default_factory=bytearray)
    truncated: bool = False

    async def drain(self, stream: asyncio.StreamReader) -> None:
        while chunk := await stream.read(8192):
            remaining = MAX_STREAM_BYTES - len(self.data)
            self.data.extend(chunk[:remaining])
            self.truncated |= len(chunk) > remaining

    def output(self, note: str = "") -> str:
        encoded = self.data.decode("utf-8", "replace").encode("utf-8")
        separator = "\n" if note and encoded and not encoded.endswith(b"\n") else ""
        suffix = (separator + note).encode()
        limit = MAX_STREAM_BYTES - len(suffix)
        self.truncated |= len(encoded) > limit
        if self.truncated:
            return (
                encoded[: limit - len(_MARKER)].decode("utf-8", "ignore") + _MARKER.decode() + note
            )
        return (encoded + suffix).decode()


async def _feed(writer: asyncio.StreamWriter, data: bytes) -> None:
    try:
        writer.write(data)
        await writer.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        writer.close()


def _kill(process: asyncio.subprocess.Process) -> None:
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)


class _RusageInfo(ctypes.Structure):
    """`rusage_info_v0` from <sys/resource.h>."""

    _fields_ = [
        ("ri_uuid", ctypes.c_uint8 * 16),
        *(
            (name, ctypes.c_uint64)
            for name in (
                "ri_user_time",
                "ri_system_time",
                "ri_pkg_idle_wkups",
                "ri_interrupt_wkups",
                "ri_pageins",
                "ri_wired_size",
                "ri_resident_size",
                "ri_phys_footprint",
                "ri_proc_start_abstime",
                "ri_proc_exit_abstime",
            )
        ),
    ]


@functools.cache
def _libproc() -> ctypes.CDLL:
    return ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)


def _footprint(pid: int) -> int | None:
    """Physical footprint (resident plus compressed), or None once the process is gone."""
    info = _RusageInfo()
    if _libproc().proc_pid_rusage(pid, _RUSAGE_INFO_V0, ctypes.byref(info)) == 0:
        return int(info.ri_phys_footprint)
    if ctypes.get_errno() == errno.ESRCH:
        return None
    raise OSError(ctypes.get_errno(), "proc_pid_rusage failed")


def _disk_usage(directory: str, limit: int) -> int:
    """Bytes held under a folder, counted until the limit is passed.

    Entries removed mid-scan are skipped; any other OSError propagates, and so
    does a missing root or a scan past its deadline. No path component may be a
    symlink when a folder is opened: the run could swap one in between the stat
    and the open and send the scan across the whole disk.
    """
    deadline = monotonic() + _SCAN_DEADLINE_S
    root = os.path.realpath(directory)
    total, pending = 0, [root]
    while pending:
        if monotonic() > deadline:
            raise TimeoutError("disk scan passed its deadline")
        path = pending.pop()
        try:
            folder = os.open(path, _SCAN_FLAGS)
        except FileNotFoundError:
            if path == root:
                raise
            continue
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if monotonic() > deadline:
                        raise TimeoutError("disk scan passed its deadline")
                    with suppress(FileNotFoundError):
                        stat = entry.stat(follow_symlinks=False)
                        total += max(stat.st_size, stat.st_blocks * 512, _MIN_ENTRY_BYTES)
                        if total > limit:
                            return total
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(os.path.join(path, entry.name))
        finally:
            os.close(folder)
    return total


async def _disk_note(directory: str, *, running: bool) -> str:
    """A disk note, or "" within the limit. A failed scan fails the run."""
    ending = "; the run was stopped." if running else "."
    try:
        used = await asyncio.to_thread(_disk_usage, directory, MAX_RUN_DIR_BYTES)
    except OSError:
        _LOG.exception("interview_coding_disk_unmeasured")
        return "Disk use could not be measured" + ending
    if used > MAX_RUN_DIR_BYTES:
        return f"Disk limit exceeded ({MAX_RUN_DIR_BYTES >> 20} MiB)" + ending
    return ""


async def _breach(pid: int, directory: str) -> str | None:
    """A limit note, "" when within limits, or None once the process is gone."""
    try:
        footprint = _footprint(pid)
    except OSError:
        _LOG.error("interview_coding_memory_unmeasured")
        return "Memory use could not be measured; the run was stopped."
    if footprint is None:
        return None
    if footprint > MAX_RUN_MEMORY_BYTES:
        return f"Memory limit exceeded ({MAX_RUN_MEMORY_BYTES >> 20} MiB); the run was stopped."
    return await _disk_note(directory, running=True)


async def _guard(directory: str, process: asyncio.subprocess.Process) -> str:
    """Kill the process group once a sample passes a limit or cannot be taken."""
    while process.returncode is None:
        await asyncio.sleep(_WATCH_INTERVAL_S)
        note = await _breach(process.pid, directory)
        if note is None:
            break
        if note:
            _kill(process)
            return note
    # A run that wrote past the cap between two samples, or exited fast, still fails.
    return await _disk_note(directory, running=False)


async def _guard_note(watch: asyncio.Task[str] | None) -> str:
    """Wait for the watchdog's final scan; a watchdog that cannot finish fails the run."""
    if watch is None:
        return ""
    try:
        return await asyncio.wait_for(watch, _GUARD_FINISH_S)
    except Exception:
        _LOG.exception("interview_coding_guard_failed")
        return "Resource use could not be confirmed; the run failed."


async def _kill_and_reap(process: asyncio.subprocess.Process) -> None:
    """Kill a probe and wait briefly; wait() can hang while a pipe stays open."""
    _kill(process)
    with suppress(TimeoutError):
        await asyncio.wait_for(process.wait(), 3)


async def _probe(*command: str, timeout: float = 3) -> bool:
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return False
    try:
        return await asyncio.wait_for(process.wait(), timeout) == 0
    except TimeoutError:
        return False
    finally:
        if process.returncode is None:
            await _kill_and_reap(process)


def _trusted_roots(executable: Path) -> tuple[Path, ...]:
    """System libraries plus the runtime's own install prefix (Homebrew's, or above bin/)."""
    parts = executable.parts
    prefix = (
        Path(*parts[: parts.index("Cellar")]) if "Cellar" in parts else executable.parent.parent
    )
    return _SYSTEM_LIBRARIES if prefix == Path("/") else (*_SYSTEM_LIBRARIES, prefix)


def _is_system(path: Path) -> bool:
    return any(path.is_relative_to(root) for root in _SYSTEM_LIBRARIES)


def _library_grants(executable: Path, found: list[str]) -> _Grants:
    """Keep the dylib files dyld opened under trusted roots; their symlinked folders get stat only.

    The sandbox checks the path dyld opens, its symlinked folders and the real file.
    """
    roots = _trusted_roots(executable)
    reads: set[Path] = set()
    links: set[Path] = set()
    for raw in found:
        opened = Path(os.path.normpath(raw))
        real = opened.resolve()
        names = {opened, opened.parent.resolve() / opened.name, real}
        if not real.is_file() or not all(
            any(name.is_relative_to(root) for root in roots) for name in names
        ):
            continue
        reads |= names
        links |= {parent for parent in opened.parents if parent.is_symlink()}
    return (
        tuple(sorted(path for path in reads if path != executable and not _is_system(path))),
        tuple(sorted(path for path in links if not _is_system(path))),
    )


async def _loaded_libraries(executable: Path, language: Language) -> _Grants:
    """Return the trusted non-system dylibs a runtime opens, as dyld reports them."""
    if executable in _LIBRARIES:
        return _LIBRARIES[executable]
    environment = {"PATH": os.environ.get("PATH", os.defpath), "DYLD_PRINT_SEARCHING": "1"}
    try:
        process = await asyncio.create_subprocess_exec(
            str(executable),
            *_RUNTIME_PROBES[language],
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            env=environment,
            start_new_session=True,
        )
    except OSError:
        return (), ()
    try:
        _, report = await asyncio.wait_for(process.communicate(), 5)
    except TimeoutError:
        await _kill_and_reap(process)
        return (), ()
    found = _DYLD_FOUND.findall(report.decode("utf-8", "replace"))
    grants = _library_grants(executable, found)
    _LIBRARIES[executable] = grants
    return grants


def _validate(
    language: Language, code: str, stdin: str, entrypoint: str | None, tests: list[CaseSpec] | None
) -> None:
    if language not in _RUNTIMES:
        raise ValueError("Unsupported coding language.")
    if "\x00" in code:
        raise ValueError("Code cannot contain NUL characters.")
    if len(code.encode("utf-8")) > MAX_CODE_BYTES:
        raise ValueError("Code exceeds 64 KiB.")
    if len(stdin.encode("utf-8")) > MAX_STDIN_BYTES:
        raise ValueError("Standard input exceeds 16 KiB.")
    if tests is not None and (
        entrypoint is None or not entrypoint.isascii() or not entrypoint.isidentifier()
    ):
        raise ValueError("Tests require a valid entrypoint.")


def _payload(code: str, stdin: str, entrypoint: str | None, tests: list[CaseSpec] | None) -> bytes:
    data: dict[str, Any] = {"code": code, "stdin": stdin}
    if tests is not None:
        # The expected values and case names stay outside the submitted program.
        data.update(entrypoint=entrypoint, cases=[case.args for case in tests])
    return json.dumps(data, allow_nan=False).encode("utf-8")


def _json_equal(actual: Any, expected: Any) -> bool:
    if isinstance(actual, bool) or isinstance(expected, bool):
        return actual is expected
    if isinstance(actual, dict) and isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            _json_equal(value, expected[key]) for key, value in actual.items()
        )
    if isinstance(actual, list) and isinstance(expected, list):
        return len(actual) == len(expected) and all(
            _json_equal(left, right) for left, right in zip(actual, expected, strict=True)
        )
    return bool(actual == expected)


def _case_results(output: str, tests: list[CaseSpec], completed: bool) -> list[CaseResult]:
    actual: list[Any] = []
    if completed:
        with suppress(ValueError, RecursionError):
            parsed = json.loads(output)
            if isinstance(parsed, list) and len(parsed) == len(tests):
                actual = parsed

    results = []
    for index, case in enumerate(tests):
        result = actual[index] if actual else None
        if isinstance(result, dict) and "value" in result:
            passed = _json_equal(result["value"], case.expected)
            message = "" if passed else "Unexpected result."
        else:
            passed = False
            message = "The function did not return a test result."
        results.append(CaseResult(name=case.name, passed=passed, message=message))
    return results


async def _execute(
    command: list[str],
    input_data: bytes,
    language: Language,
    name: RunnerName,
    tests: list[CaseSpec] | None,
    *,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    cleanup: Callable[[], Awaitable[str]] | None = None,
    guard: Callable[[asyncio.subprocess.Process], Coroutine[Any, Any, str]] | None = None,
) -> RunResult:
    started = monotonic()
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            env=env,
            start_new_session=True,
        )
    except OSError as exc:
        raise RunnerUnavailable(name, "The runner process could not start.") from exc

    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    stdout, stderr = _Capture(), _Capture()
    watch = asyncio.create_task(guard(process)) if guard is not None else None
    io = asyncio.gather(
        _feed(process.stdin, input_data),
        stdout.drain(process.stdout),
        stderr.drain(process.stderr),
        process.wait(),
    )
    timed_out = False
    cleanup_note = ""
    try:
        remaining = max(0, WALL_TIMEOUT_S - (monotonic() - started))
        await asyncio.wait_for(asyncio.shield(io), remaining)
    except TimeoutError:
        timed_out = True
    finally:
        needs_cleanup = timed_out or not io.done()
        if not io.done():
            _kill(process)
        if needs_cleanup and cleanup is not None:
            cleanup_note = await cleanup()
        if not io.done():
            with suppress(TimeoutError):
                await asyncio.wait_for(io, 3)

    duration_ms = int((monotonic() - started) * 1000)
    guard_note = await _guard_note(watch)
    notes = (guard_note, cleanup_note)
    out, err = stdout.output(), stderr.output("\n".join(note for note in notes if note))
    truncated = stdout.truncated or stderr.truncated
    timed_out |= process.returncode == -signal.SIGXCPU
    exit_code = process.returncode
    if guard_note and exit_code == 0:
        exit_code = _GUARD_FAILED_EXIT
    results = None
    if tests is not None:
        results = _case_results(out, tests, exit_code == 0 and not timed_out and not truncated)
        out = ""

    _LOG.info(
        "interview_coding_run",
        language=language,
        runner=name,
        duration_ms=duration_ms,
        exit_code=exit_code,
    )
    result = RunResult(
        stdout=out,
        stderr=err,
        exit_code=exit_code,
        timed_out=timed_out,
        truncated=truncated,
        runner=name,
        duration_ms=duration_ms,
    )
    return result if results is None else result.model_copy(update={"tests": results})


class DockerRunner:
    name: RunnerName = "docker"

    async def _daemon_available(self) -> bool:
        return await _probe("docker", "info", "--format", "{{.ServerVersion}}")

    async def _inspect_image(self, language: Language) -> tuple[bool, str]:
        if not await _probe("docker", "image", "inspect", IMAGES[language]):
            return False, f"{IMAGES[language]} is unavailable locally. Run make coding-images."
        return True, ""

    async def image_available(self, language: Language) -> tuple[bool, str]:
        if not await self._daemon_available():
            return False, "Docker is unavailable. Check that Docker is installed and running."
        return await self._inspect_image(language)

    async def available(self) -> tuple[bool, str]:
        if not await self._daemon_available():
            return False, "Docker is unavailable. Check that Docker is installed and running."
        python_status, js_status = await asyncio.gather(
            self._inspect_image("python"),
            self._inspect_image("javascript"),
        )
        if not python_status[0]:
            return python_status
        return js_status

    def command(self, language: Language, container: str) -> list[str]:
        return [
            "docker",
            "run",
            "--rm",
            "--interactive",
            "--name",
            container,
            "--pull",
            "never",
            "--network",
            "none",
            "--log-driver",
            "none",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,size=64m",
            "--workdir",
            "/tmp",
            "--memory",
            "256m",
            "--memory-swap",
            "256m",
            "--cpus",
            "1",
            "--pids-limit",
            "64",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            "65534:65534",
            IMAGES[language],
            *_RUNTIMES[language],
            _HARNESSES[language],
        ]

    async def run(
        self,
        language: Language,
        code: str,
        stdin: str = "",
        entrypoint: str | None = None,
        tests: list[CaseSpec] | None = None,
    ) -> RunResult:
        _validate(language, code, stdin, entrypoint, tests)
        payload = _payload(code, stdin, entrypoint, tests)
        async with _SLOT:
            available, reason = await self.image_available(language)
            if not available:
                raise RunnerUnavailable(self.name, reason)

            container = f"jobrunner-coding-{uuid.uuid4().hex}"

            async def remove_container() -> str:
                for _ in range(2):
                    if await _probe(
                        "docker", "rm", "--force", container, timeout=_DOCKER_REMOVE_TIMEOUT_S
                    ):
                        return ""
                _LOG.error("interview_coding_container_cleanup_failed", container=container)
                return "Docker container removal could not be confirmed."

            result = await _execute(
                self.command(language, container),
                payload,
                language,
                self.name,
                tests,
                cleanup=remove_container,
            )
            if result.exit_code == 125 and result.stderr.startswith("docker:"):
                available, reason = await self.image_available(language)
                raise RunnerUnavailable(
                    self.name, reason or "Docker could not start the selected image."
                )
            return result


class LocalRunner:
    name: RunnerName = "local"

    @staticmethod
    async def _sandbox(directory: str, runtimes: dict[Language, Path]) -> list[str]:
        command = [_SANDBOX, "-D", f"RUN_DIR={directory}"]
        rules: list[str] = []
        folders: set[Path] = set(Path(directory).parents)

        def rule(action: str, operation: str, scope: str, path: Path) -> None:
            # Paths go in as parameters so no path text is parsed as profile syntax.
            parameter = f"PATH_{len(command)}"
            command.extend(["-D", f"{parameter}={path}"])
            rules.append(f'({action} {operation} ({scope} (param "{parameter}")))')

        def allow(scope: str, path: Path) -> None:
            rule("allow", "file-read*", scope, path)
            folders.update(path.parents)

        executables: dict[Path, Language] = {Path(sys.executable).resolve(): "python"}
        executables.update({path: language for language, path in runtimes.items()})
        for executable, language in executables.items():
            allow("literal", executable)
            libraries, links = await _loaded_libraries(executable, language)
            for library in libraries:
                allow("literal", library)
            folders.update(link for path in links for link in (path, *path.parents))
            if language == "python":
                roots = _trusted_roots(executable)
                for found in executable.parent.parent.glob("lib/python3.*"):
                    stdlib = found.resolve()
                    if stdlib.is_dir() and any(stdlib.is_relative_to(root) for root in roots):
                        allow("subpath", stdlib)
                        rule("deny", "file-read*", "subpath", stdlib / "site-packages")
        # Runtimes resolve their own paths: stat their folders, never list them.
        for folder in sorted(folders - {Path("/")}):
            rule("allow", "file-read-metadata", "literal", folder)
        return [*command, "-p", _PROFILE + "\n".join(rules) + "\n"]

    async def available(self) -> tuple[bool, str]:
        return await self._available(*_RUNTIMES)

    async def _available(self, *languages: Language) -> tuple[bool, str]:
        if sys.platform != "darwin" or not Path(_SANDBOX).is_file():
            return False, "The local runner requires macOS sandbox-exec."
        runtimes: dict[Language, Path] = {}
        for language in languages:
            program = _RUNTIMES[language][0]
            executable = shutil.which(program)
            if not executable:
                return False, f"The local runner could not find {program} on PATH."
            runtimes[language] = Path(executable).resolve()
        probes = [(Path(sys.executable).resolve(), _RUNTIME_PROBES["python"])]
        probes += [(runtimes[language], _RUNTIME_PROBES[language]) for language in languages]
        with tempfile.TemporaryDirectory(prefix="jobrunner-coding-") as directory:
            command = await self._sandbox(os.path.realpath(directory), runtimes)
            for runtime, arguments in probes:
                if not await _probe(*command, str(runtime), *arguments):
                    return False, f"{runtime.name} cannot start inside the macOS read-only sandbox."
        return True, ""

    async def run(
        self,
        language: Language,
        code: str,
        stdin: str = "",
        entrypoint: str | None = None,
        tests: list[CaseSpec] | None = None,
    ) -> RunResult:
        _validate(language, code, stdin, entrypoint, tests)
        async with _SLOT:
            available, reason = await self._available(language)
            if not available:
                raise RunnerUnavailable(self.name, reason)

            runtime, *flags = _RUNTIMES[language]
            executable = shutil.which(runtime)
            if executable is None:
                raise RunnerUnavailable(self.name, f"{runtime} is unavailable on PATH.")

            with tempfile.TemporaryDirectory(prefix="jobrunner-coding-") as temp:
                directory = os.path.realpath(temp)
                executable = os.path.realpath(executable)
                command = [
                    *await self._sandbox(directory, {language: Path(executable)}),
                    os.path.realpath(sys.executable),
                    "-I",
                    "-S",
                    "-c",
                    _LIMITS.replace("FILE_LIMIT", str(MAX_RUN_DIR_BYTES)),
                    executable,
                    *_LOCAL_FLAGS.get(language, ()),
                    *flags,
                ]
                if tests is None:
                    # Read raw stdin normally in both runtimes.
                    source = Path(directory, "submission")
                    source.write_text(code, encoding="utf-8")
                    command += [_LOCAL_SOURCES[language], str(source)]
                    input_data = stdin.encode()
                else:
                    harness = _HARNESSES[language]
                    command += [_PYTHON_ENV + harness if language == "python" else harness]
                    input_data = _payload(code, stdin, entrypoint, tests)

                result = await _execute(
                    command,
                    input_data,
                    language,
                    self.name,
                    tests,
                    cwd=directory,
                    env={"PATH": os.environ.get("PATH", os.defpath)},
                    guard=functools.partial(_guard, directory),
                )
                if result.exit_code == 71 and result.stderr.startswith("sandbox-exec:"):
                    raise RunnerUnavailable(self.name, "macOS sandbox-exec could not start.")
                return result


RUNNER_STATUS_TTL_S = 60.0


class RunnerStatusCache:
    """Serve the last runner probe and refresh in the background after ttl_s."""

    def __init__(
        self,
        probe: Callable[[], Awaitable[dict[RunnerName, tuple[bool, str]]]],
        *,
        ttl_s: float = RUNNER_STATUS_TTL_S,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        self._probe = probe
        self._ttl_s = ttl_s
        self._clock = clock
        self._value: dict[RunnerName, tuple[bool, str]] | None = None
        self._checked_at: float | None = None
        self._inflight: asyncio.Task[dict[RunnerName, tuple[bool, str]]] | None = None
        self._generation = 0

    def clear(self) -> None:
        self._generation += 1
        self._value = None
        self._checked_at = None
        if self._inflight is not None and not self._inflight.done():
            self._inflight.cancel()
        self._inflight = None

    def _ensure_inflight(self) -> asyncio.Task[dict[RunnerName, tuple[bool, str]]]:
        if self._inflight is None or self._inflight.done():
            task = asyncio.create_task(self._run_probe(self._generation))
            task.add_done_callback(self._consume_task_result)
            self._inflight = task
        return self._inflight

    @staticmethod
    def _consume_task_result(task: asyncio.Task[dict[RunnerName, tuple[bool, str]]]) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            _LOG.warning("interview_coding_runner_status_probe_failed", error=str(exc))

    async def _run_probe(self, generation: int) -> dict[RunnerName, tuple[bool, str]]:
        try:
            result = await self._probe()
        finally:
            if self._inflight is asyncio.current_task():
                self._inflight = None
        if generation == self._generation:
            self._value = result
            self._checked_at = self._clock()
        return result

    async def get(self) -> dict[RunnerName, tuple[bool, str]]:
        if self._value is None:
            return await asyncio.shield(self._ensure_inflight())
        assert self._checked_at is not None
        if self._clock() - self._checked_at >= self._ttl_s:
            self._ensure_inflight()
        return self._value


def get_runner(name: RunnerName | None = None) -> CodeRunner:
    chosen = name if name is not None else os.environ.get("CODING_RUNNER", "docker")
    if chosen == "docker":
        return DockerRunner()
    if chosen == "local":
        return LocalRunner()
    raise ValueError("CODING_RUNNER must be docker or local.")


if __name__ == "__main__":
    print(*IMAGES.values())
