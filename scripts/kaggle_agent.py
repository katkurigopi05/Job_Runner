"""Launch Qwen in a macOS fence and expose a shell-free command allowlist."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TOOLS_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
SCRIPTS = Path(__file__).resolve().parent
BASE_URL = "http://127.0.0.1:8790/v1"
MODEL = "qwen4-35b-a3b-ud-iq4-xs"
_GIT = [
    shutil.which("git", path=TOOLS_PATH) or "/usr/bin/git",
    "--no-pager",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "gc.auto=0",
    "-c",
    "maintenance.auto=false",
]
_GIT_OPTIONS = {
    "status": {"--short", "-s", "--branch", "-b", "--porcelain"},
    "diff": {"--stat", "--cached", "--staged", "--name-only", "--name-status", "--check"},
    "log": {"--oneline", "--stat", "--all", "--decorate", "-n"},
    "add": {"-A", "--all"},
}
_OUTPUT_BYTES = 48 * 1024


def _git(*args: str) -> str:
    return subprocess.check_output([*_GIT, *args], text=True, stderr=subprocess.DEVNULL).strip()


def _allowed(argv: list[str], worktree: Path) -> list[str]:
    """Map only the listed argv prefixes to executables. No shell is involved."""
    if argv[:3] == [".venv/bin/python", "-m", "pytest"] or argv[:1] in (
        [".venv/bin/ruff"],
        [".venv/bin/mypy"],
    ):
        return [str(worktree / argv[0]), *argv[1:]]
    if argv in (["npx", "tsc"], ["npx", "tsc", "--noEmit"], ["npm", "test"]):
        program = shutil.which(argv[0], path=TOOLS_PATH)
        if program is not None:
            return [program, *argv[1:]]
    if argv[:2] == ["git", "commit"] and len(argv) == 4 and argv[2] == "-m":
        return [*_GIT, *argv[1:]]
    if len(argv) >= 2 and argv[0] == "git" and (options := _GIT_OPTIONS.get(argv[1])) is not None:
        args = argv[2:]
        if all(a in options or a == "--" or not a.startswith("-") for a in args):
            extra = ["--no-ext-diff", "--no-textconv"] if argv[1] == "diff" else []
            return [*_GIT, argv[1], *extra, *args]
    raise ValueError("Command is outside the worktree allowlist.")


def _tool_server() -> None:
    from mcp.server import MCPServer

    mcp = MCPServer("Jobrunner worktree commands")

    @mcp.tool()
    def run_allowed_command(argv: list[str], directory: str = ".") -> str:
        """Run an argv array in this worktree: pytest, Ruff, mypy, tsc, npm test, or local Git.

        Use .venv/bin/python -m pytest, .venv/bin/ruff, .venv/bin/mypy,
        npx tsc, npm test, git status, git diff, git log, git add, or git commit -m.
        For npm test or tsc, set directory to apps/web. Shell syntax is unavailable.
        """
        worktree = Path(os.environ["JOBRUNNER_AGENT_WORKTREE"])
        cwd = (worktree / directory).resolve()
        if not cwd.is_relative_to(worktree) or not cwd.is_dir():
            return "Command directory must be inside the worktree."
        try:
            command = _allowed(argv, worktree)
        except ValueError as exc:
            return str(exc)

        # Subprocesses don't need the bridge credential to run local checks.
        env = {k: v for k, v in os.environ.items() if k != "OPENAI_API_KEY"}
        with tempfile.TemporaryFile() as output:
            try:
                result = subprocess.run(
                    command,
                    cwd=cwd,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    timeout=600,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                return "The command could not finish within the worktree runner's limits."
            output.seek(max(0, output.tell() - _OUTPUT_BYTES))
            text = output.read().decode(errors="replace")
        return f"Exit {result.returncode}\n{text}"

    mcp.run()


_PLAIN_PATH = re.compile(r"/[A-Za-z0-9/_.-]+")


def _assigned_paths() -> tuple[list[str], str]:
    """Extra paths the lead assigns at launch: read-only trees and a report-file prefix.

    `JOBRUNNER_AGENT_READ` is a colon-separated list of folders the agent may read
    (task briefs, reports, worktrees it reviews). `JOBRUNNER_AGENT_WRITE_PREFIX`
    is an absolute path prefix for the only files outside its worktree it may write
    (its own reports). `.env`, `.secrets` and `storage` stay unreadable in each.
    """
    read = [path for path in os.environ.get("JOBRUNNER_AGENT_READ", "").split(":") if path]
    prefix = os.environ.get("JOBRUNNER_AGENT_WRITE_PREFIX", "")
    for path in [*read, *([prefix] if prefix else [])]:
        if not _PLAIN_PATH.fullmatch(path) or "/../" in f"{path}/" or path.rstrip("/") == "":
            raise ValueError("Assigned agent paths must be plain absolute paths.")
    return [path.rstrip("/") for path in read], prefix


def _assigned_rules(read: list[str], prefix: str) -> str:
    rules = []
    if read:
        allowed = "".join(f'  (subpath "{path}")\n' for path in read)
        rules.append(f"(allow file-read-data file-read-xattr\n{allowed})")
    if prefix:
        rules.append(f'(allow file-write* (regex #"^{re.escape(prefix)}[^/]*$"))')
    if read:
        hidden = "".join(
            f'  (literal "{path}/.env")\n  (subpath "{path}/.secrets")\n'
            f'  (subpath "{path}/storage")\n'
            for path in read
        )
        rules.append(f"(deny file-read-data file-read-xattr file-write*\n{hidden})")
    return "\n".join(rules) + ("\n" if rules else "")


def _launch(arguments: list[str]) -> None:
    worktree = Path.cwd().resolve()
    if (
        worktree.parent != Path("/private/tmp")
        or not re.fullmatch(r"jr-qwen-[a-zA-Z0-9_-]+", worktree.name)
        or not (worktree / ".git").is_file()
    ):
        raise ValueError("Launch from an assigned /private/tmp/jr-qwen-* Git worktree.")
    qwen = shutil.which("qwen", path=TOOLS_PATH)
    if qwen is None:
        raise ValueError("Install Qwen Code 0.30.x before launching the agent.")
    package = Path(qwen).resolve().parent / "package.json"
    if not str(json.loads(package.read_text())["version"]).startswith("0.30."):
        raise ValueError("This worktree fence is configured for Qwen Code 0.30.x.")
    token = os.environ.get("OPENAI_API_KEY", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise ValueError("Start the Kaggle bridge and source the agent environment first.")

    git_common = _git("rev-parse", "--path-format=absolute", "--git-common-dir")
    git_metadata = _git("rev-parse", "--absolute-git-dir")
    branch = _git("symbolic-ref", "HEAD")
    if git_metadata == git_common or not branch.startswith("refs/heads/"):
        raise ValueError("The assigned Git worktree must have its own checked-out branch.")

    state = Path(tempfile.mkdtemp(prefix="jr-kaggle-agent-", dir="/private/tmp"))
    params = {
        "WORKTREE": str(worktree),
        "AGENT_STATE": str(state),
        "SCRIPTS": str(SCRIPTS),
        "VENV": str((worktree / ".venv").resolve()),
        "GIT_METADATA": git_metadata,
        "GIT_COMMON": git_common,
        "GIT_BRANCH": branch,
    }
    python = str(SCRIPTS.parent / ".venv/bin/python")
    env = {
        "PATH": TOOLS_PATH,
        "HOME": str(state),
        "TMPDIR": str(state),
        "TERM": os.environ.get("TERM", "xterm-256color"),
        "LANG": "en_US.UTF-8",
        "NO_PROXY": "127.0.0.1",
        "PYTHONPATH": str(worktree),
        "PYTHONDONTWRITEBYTECODE": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
        "OPENAI_BASE_URL": BASE_URL,
        "OPENAI_MODEL": MODEL,
        "OPENAI_API_KEY": token,
        "QWEN_CODE_SYSTEM_SETTINGS_PATH": str(SCRIPTS / "kaggle_agent_settings.json"),
        "JOBRUNNER_AGENT_WORKTREE": str(worktree),
        "JOBRUNNER_AGENT_PYTHON": python,
        "JOBRUNNER_AGENT_TOOL_SCRIPT": str(Path(__file__).resolve()),
    }
    for git_key, field in (("user.name", "NAME"), ("user.email", "EMAIL")):
        with subprocess.Popen(
            [*_GIT, "config", "--get", git_key], stdout=subprocess.PIPE, text=True
        ) as proc:
            value, _ = proc.communicate()
            if proc.returncode == 0 and value.strip():
                env[f"GIT_AUTHOR_{field}"] = env[f"GIT_COMMITTER_{field}"] = value.strip()

    read, prefix = _assigned_paths()
    profile = SCRIPTS / "kaggle_agent.sb"
    if extra := _assigned_rules(read, prefix):
        # Outside the agent's writable state, so it cannot edit its own fence.
        handle, generated = tempfile.mkstemp(prefix="jr-kaggle-fence-", suffix=".sb")
        with os.fdopen(handle, "w") as fence:
            fence.write(profile.read_text() + extra)
        profile = Path(generated)
    if read:
        arguments = [*arguments, "--include-directories", ",".join(read)]

    mac_sandbox = "/usr/bin/sandbox-exec"
    command = [mac_sandbox, "-f", str(profile)]
    for key, value in params.items():
        command.extend(("-D", f"{key}={value}"))
    os.execve(mac_sandbox, [*command, qwen, "--approval-mode", "auto-edit", *arguments], env)


if __name__ == "__main__":
    if sys.argv[1:] == ["--tool-server"]:
        _tool_server()
    else:
        try:
            _launch(sys.argv[1:])
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            # Initial filesystem failures can include paths but never need their raw payload.
            message = (
                str(exc) if isinstance(exc, ValueError) else "Could not start the fenced agent."
            )
            sys.exit(message)
