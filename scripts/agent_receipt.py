"""Run a coding agent's tests for it, and say what really happened.

An agent's report is its own words. On 2026-12-22 Qwen4 wrote "All checks passed"
when its sandbox had refused to run any. This program is the one that runs them:
on a clean copy of the project holding only the files the brief allowed, behind
a fence with no network, and it writes the result where the agent cannot.

    python -m scripts.agent_receipt check --worktree W --base SHA --file F --test T \
        --report R --out DIR --name NAME
    python -m scripts.agent_receipt show --worktree W --out DIR --name NAME

Both exit 0 only for `Passed`. `show` compares the files again first, so a result
is never read as passed after the work has changed. Tests that need the database
cannot reach it from here; they are skipped, and the receipt says Not verified.
It catches mistakes, not a test written to forge its own result, so the change is
still read before it is used.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from enum import StrEnum
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree

from pydantic import BaseModel, ConfigDict

from scripts.kaggle_agent import _GIT

PROFILE = Path(__file__).with_suffix(".sb")
VENV = Path(sys.prefix).resolve()
TIMEOUT_S = 600.0
MAX_RESULT_BYTES = 20 * 1024 * 1024
OUTPUT_LINES = 40
OUTPUT_CHARS = 6000

Fence = Callable[[Path, Path], list[str]]
Contents = Mapping[str, bytes | None]


class Verdict(StrEnum):
    """Worst first: a receipt is as good as its worst check."""

    STALE = "Stale"
    FAILED = "Failed"
    INTERRUPTED = "Interrupted"
    NOT_RUN = "Not run"
    NOT_VERIFIED = "Not verified"
    PASSED = "Passed"


class Check(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    verdict: Verdict
    detail: str
    seconds: float = 0.0
    output: str = ""


class Receipt(BaseModel):
    model_config = ConfigDict(frozen=True)

    verdict: Verdict
    base: str
    digest: str
    files: tuple[str, ...]
    changed: tuple[str, ...]
    outside: tuple[str, ...]
    only_own_tests: bool
    checks: tuple[Check, ...]


# --- what the agent changed --------------------------------------------------


def _git(worktree: Path, *args: str) -> bytes:
    return subprocess.run(
        [*_GIT, *args], cwd=worktree, capture_output=True, check=True, stdin=subprocess.DEVNULL
    ).stdout


def _names(output: bytes) -> set[str]:
    return {name for name in output.decode().split("\0") if name}


def _content(worktree: Path, name: str) -> bytes | None:
    """The file's bytes, None when it is gone; never through a link."""
    relative = PurePosixPath(name)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError(f"{name} must be inside the worktree.")
    path = worktree.resolve() / relative
    if path.resolve() != path or (path.exists() and not path.is_file()):
        raise ValueError(f"{name} is not a plain file.")
    return path.read_bytes() if path.exists() else None


def _original(worktree: Path, base: str, name: str) -> bytes | None:
    if not _git(worktree, "ls-tree", "--name-only", base, "--", name):
        return None
    return _git(worktree, "show", f"{base}:{name}")


def _outside(worktree: Path, base: str, files: Iterable[str]) -> tuple[str, ...]:
    """Changed files the brief did not allow. They are named, and never used."""
    diff = _git(
        worktree,
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--name-only",
        "-z",
        base,
    )
    new = _git(worktree, "ls-files", "--others", "--exclude-standard", "-z")
    return tuple(sorted((_names(diff) | _names(new)) - set(files)))


def _digest(base: str, contents: Contents, outside: tuple[str, ...]) -> str:
    hashes = {n: None if c is None else hashlib.sha256(c).hexdigest() for n, c in contents.items()}
    return hashlib.sha256(json.dumps([base, hashes, outside], sort_keys=True).encode()).hexdigest()


def _state(worktree: Path, base: str, files: Iterable[str]) -> tuple[dict[str, bytes | None], str]:
    contents = {name: _content(worktree, name) for name in sorted(files)}
    return contents, _digest(base, contents, _outside(worktree, base, contents))


# --- the copy, and one command in it -----------------------------------------


def _member(member: tarfile.TarInfo, path: str) -> tarfile.TarInfo | None:
    try:
        return tarfile.data_filter(member, path)
    except tarfile.FilterError:
        return None  # a link out of the project


def _copy(worktree: Path, base: str, contents: Contents, target: Path) -> None:
    """The project at `base` with the allowed files as the agent left them."""
    with tarfile.open(fileobj=io.BytesIO(_git(worktree, "archive", base))) as archive:
        archive.extractall(target, filter=_member)
    for name, content in contents.items():
        path = target / name
        if content is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)


def mac_fence(copy: Path, scratch: Path) -> list[str]:
    if sys.platform != "darwin":
        raise ValueError("An agent's tests are only run behind the macOS fence.")
    folders = {"COPY": copy, "SCRATCH": scratch, "VENV": VENV}
    options = [part for key, value in folders.items() for part in ("-D", f"{key}={value}")]
    return ["/usr/bin/sandbox-exec", "-f", str(PROFILE), *options]


def _environment(copy: Path, scratch: Path) -> dict[str, str]:
    settings = scratch / "empty.env"
    settings.touch()
    return {
        "PATH": f"{VENV / 'bin'}:/usr/bin:/bin",
        "HOME": str(scratch),
        "TMPDIR": str(scratch),
        "LANG": "en_US.UTF-8",
        "PYTHONPATH": str(copy),
        "PYTHONDONTWRITEBYTECODE": "1",
        "JOBRUNNER_ENV_FILE": str(settings),
        "STORAGE_ROOT": str(scratch / "storage"),
        "VAULT_ROOT": str(scratch / "vault"),
    }


def _readable(raw: bytes, copy: Path) -> str:
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", raw.decode(errors="replace"))
    text = "".join(c for c in text if c in "\n\t" or c.isprintable())
    text = text.replace(f"{copy}/", "").replace(str(Path.home()), "~")
    return "\n".join(text.strip().splitlines()[-OUTPUT_LINES:])[-OUTPUT_CHARS:]


def _run(
    module: list[str], copy: Path, scratch: Path, fence: Fence, timeout: float
) -> tuple[int | None, str, float]:
    """Exit code (None when it ran out of time), the end of its output, and seconds."""
    command = [*fence(copy, scratch), str(VENV / "bin" / "python"), "-m", *module]
    started = time.monotonic()
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(
            command,
            cwd=copy,
            env=_environment(copy, scratch),
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            code: int | None = process.wait(timeout)
        except subprocess.TimeoutExpired:
            code = None
        finally:
            # Whatever the tests started goes with them.
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        output.seek(max(0, output.seek(0, os.SEEK_END) - 64 * 1024))
        text = _readable(output.read(), copy)
    return code, text, round(time.monotonic() - started, 1)


# --- the checks --------------------------------------------------------------


def _counts(results: Path) -> dict[str, dict[str, int]] | None:
    """Passed, failed and skipped per test file, from pytest's own result file."""
    if not results.is_file() or results.stat().st_size > MAX_RESULT_BYTES:
        return None
    data = results.read_bytes()
    if b"<!DOCTYPE" in data:
        return None
    try:
        cases = list(ElementTree.fromstring(data).iter("testcase"))
    except ElementTree.ParseError:
        return None
    counts: dict[str, dict[str, int]] = {}
    for case in cases:
        name = case.get("file") or ""
        failed = case.find("failure") is not None or case.find("error") is not None
        outcome = (
            "failed" if failed else "skipped" if case.find("skipped") is not None else "passed"
        )
        before = counts.get(name, {})
        counts = {**counts, name: {**before, outcome: before.get(outcome, 0) + 1}}
    return counts


def _judge(
    code: int | None, counts: dict[str, dict[str, int]] | None, tests: list[str]
) -> tuple[Verdict, str]:
    if code is None:
        return Verdict.INTERRUPTED, "ran out of time"
    if counts is None:
        if code == 0:
            return Verdict.NOT_VERIFIED, "ended without an error, but left no result"
        return Verdict.NOT_RUN, f"stopped before pytest could report (exit {code})"
    total = {k: sum(c.get(k, 0) for c in counts.values()) for k in ("failed", "skipped", "passed")}
    said = ", ".join(f"{number} {name}" for name, number in total.items() if number)
    if total["failed"]:
        return Verdict.FAILED, said
    silent = [name for name in tests if not counts.get(name, {}).get("passed")]
    if silent and not total["skipped"]:
        return Verdict.NOT_VERIFIED, f"no test ran in {', '.join(silent)}"
    if total["skipped"]:
        return Verdict.NOT_VERIFIED, said
    if code != 0:
        return Verdict.FAILED, f"{said}, but pytest ended with exit {code}"
    return Verdict.PASSED, said


def _tests(tests: list[str], copy: Path, scratch: Path, fence: Fence, timeout: float) -> Check:
    missing = [name for name in tests if not (copy / name).is_file()]
    if missing:
        return Check(name="Tests", verdict=Verdict.NOT_RUN, detail=f"missing: {', '.join(missing)}")
    results = scratch / "results.xml"
    options = ["-q", "--tb=short", "-p", "no:cacheprovider", "-o", "junit_family=xunit1"]
    code, text, seconds = _run(
        ["pytest", *options, f"--junitxml={results}", *tests], copy, scratch, fence, timeout
    )
    verdict, detail = _judge(code, _counts(results), tests)
    return Check(name="Tests", verdict=verdict, detail=detail, seconds=seconds, output=text)


def _ruff(
    name: str, options: list[str], copy: Path, scratch: Path, fence: Fence, timeout: float
) -> Check:
    code, text, seconds = _run(["ruff", *options, "--no-cache"], copy, scratch, fence, timeout)
    verdict = {0: Verdict.PASSED, 1: Verdict.FAILED, None: Verdict.INTERRUPTED}.get(
        code, Verdict.NOT_RUN
    )
    if "No Python files found" in text:
        verdict = Verdict.NOT_VERIFIED
    detail = "clean" if verdict is Verdict.PASSED else f"exit {code}"
    return Check(name=name, verdict=verdict, detail=detail, seconds=seconds, output=text)


def check(
    worktree: Path,
    base: str,
    files: list[str],
    tests: list[str],
    *,
    fence: Fence | None = None,
    lint: bool = True,
    timeout: float = TIMEOUT_S,
) -> Receipt:
    """Judge `files` as they are now against `tests`, on a copy of `base`."""
    fence = fence or mac_fence
    base = _git(worktree, "rev-parse", "--verify", f"{base}^{{commit}}").decode().strip()
    contents, digest = _state(worktree, base, files)
    for name in tests:
        _content(worktree, name)
    changed = tuple(n for n, c in contents.items() if c != _original(worktree, base, n))
    checks: list[Check] = []
    if not changed:
        checks = [_missing("Change", "no file the brief allows was changed")]
    elif not tests:
        checks = [_missing("Tests", "the brief names no tests")]
    else:
        with tempfile.TemporaryDirectory(prefix="jr-receipt-") as folder:
            copy, scratch = Path(folder).resolve() / "copy", Path(folder).resolve() / "scratch"
            copy.mkdir()
            scratch.mkdir()
            _copy(worktree, base, contents, copy)
            python = [n for n in changed if n.endswith(".py") and contents[n] is not None]
            # Lint first: it reads the copy before any test can write to it.
            linted = [
                _ruff(name, [*options, *python], copy, scratch, fence, timeout)
                for name, options in (("Lint", ["check"]), ("Format", ["format", "--check"]))
                if lint and python
            ]
            checks = [_tests(tests, copy, scratch, fence, timeout), *linted]
    if _state(worktree, base, files)[1] != digest:
        checks = [*checks, Check(name="Files", verdict=Verdict.STALE, detail="changed meanwhile")]
    return Receipt(
        verdict=min((c.verdict for c in checks), key=list(Verdict).index),
        base=base,
        digest=digest,
        files=tuple(contents),
        changed=changed,
        outside=_outside(worktree, base, contents),
        only_own_tests=bool(tests) and set(tests) <= set(changed),
        checks=tuple(checks),
    )


def _missing(name: str, detail: str) -> Check:
    return Check(name=name, verdict=Verdict.NOT_VERIFIED, detail=detail)


def current(result: Receipt, worktree: Path) -> Receipt:
    """The receipt as it stands now: stale once the files are not the ones it judged."""
    try:
        same = _state(worktree, result.base, result.files)[1] == result.digest
    except (ValueError, subprocess.CalledProcessError):
        same = False
    return result if same else result.model_copy(update={"verdict": Verdict.STALE})


# --- the page ----------------------------------------------------------------


def _quoted(text: str, mark: str) -> str:
    return "\n".join(f"{mark}{line}".rstrip() for line in text.splitlines())


def render(result: Receipt, report: str) -> str:
    title = f"# {result.verdict}"
    if result.verdict is Verdict.PASSED and result.only_own_tests:
        title += ", by only tests the agent wrote itself"
    if result.verdict is Verdict.STALE:
        title += ": the files are not the ones that were checked"
    elif result.verdict is not Verdict.PASSED:
        named = [c.name for c in result.checks if c.verdict is result.verdict]
        title += f": {', '.join(named)}"
    lines = [
        title,
        "",
        "Run by the checker, not by the agent.",
        "",
        "| Check | Result | Detail | Seconds |",
    ]
    lines += ["|---|---|---|---:|"]
    lines += [f"| {c.name} | {c.verdict} | {c.detail} | {c.seconds} |" for c in result.checks]
    lines += ["", f"Changed: {', '.join(result.changed) or 'nothing'}"]
    if result.outside:
        lines += [f"Changed outside the brief, and not used: {', '.join(result.outside)}"]
    lines += [f"Compared with {result.base[:12]}. Files checked: {result.digest[:12]}."]
    for each in result.checks:
        if each.output and each.verdict is not Verdict.PASSED:
            lines += ["", f"## {each.name}: end of the output", "", _quoted(each.output, "    ")]
    if report.strip():
        words = _readable(report.encode(), Path("/nonexistent"))
        lines += ["", "## What the agent wrote (not checked)", "", _quoted(words, "> ")]
    return "\n".join(lines) + "\n"


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a coding agent's tests and record the result")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "show"):
        command = commands.add_parser(name)
        command.add_argument("--worktree", type=Path, required=True)
        command.add_argument("--out", type=Path, required=True)
        command.add_argument("--name", required=True)
    command = commands.choices["check"]
    command.add_argument("--base", required=True, help="the commit the agent started from")
    command.add_argument("--file", action="append", required=True, help="a file it may change")
    command.add_argument("--test", action="append", default=[], help="a test file to run")
    command.add_argument("--report", type=Path)
    command.add_argument("--timeout", type=float, default=TIMEOUT_S)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    options = _arguments(argv)
    out, worktree = options.out.resolve(), options.worktree.resolve()
    if out.is_relative_to(worktree) or not re.fullmatch(r"[\w-][\w.-]*", options.name):
        sys.exit("Keep receipts outside the agent's worktree, under a plain name.")
    saved = out / f"{options.name}.json"
    if options.command == "show":
        result = current(Receipt.model_validate_json(saved.read_text()), worktree)
        print(render(result, ""), end="")
        return int(result.verdict is not Verdict.PASSED)
    try:
        result = check(worktree, options.base, options.file, options.test, timeout=options.timeout)
    except ValueError as exc:
        sys.exit(str(exc))
    report = options.report
    words = report.read_text(errors="replace") if report and report.is_file() else ""
    out.mkdir(parents=True, exist_ok=True)
    saved.write_text(result.model_dump_json(indent=1))
    page = render(result, words)
    saved.with_suffix(".md").write_text(page)
    print(page.splitlines()[0].removeprefix("# "))
    return int(result.verdict is not Verdict.PASSED)


if __name__ == "__main__":
    raise SystemExit(main())
