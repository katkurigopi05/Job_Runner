"""Every command in docs/SETUP.md exists, and its versions are the project's."""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from apps.cli.main import build_parser
from packages.core import first_run
from packages.core.config import Settings
from packages.core.first_run import GUIDE

ROOT = Path(__file__).resolve().parent.parent
TEXT = (ROOT / GUIDE).read_text(encoding="utf-8")
MAKEFILE = (ROOT / "Makefile").read_text(encoding="utf-8")

TARGETS = set(re.findall(r"^([a-z][a-z0-9-]*):", MAKEFILE, re.MULTILINE))
#: Programs that are not this project's. Each is in "What you need" or comes with the system.
SYSTEM = {"brew", "sudo", "cp", "mkdir", "curl", "docker", "git", "source"}


#: A script in brackets, run as one: a line of it is not a command by itself.
SCRIPT_RE = re.compile(r"^\(\n(.*?)^\)$", re.S | re.M)
SCRIPTS = SCRIPT_RE.findall(TEXT)


def _commands(text: str) -> list[list[str]]:
    """Each command line in the fenced blocks, and each inline span that starts one of ours."""
    blocks = "\n".join(re.findall(r"```bash\n(.*?)```", text, re.S)).replace("\\\n", " ")
    spans = [
        span
        for span in re.findall(r"`([^`\n]+)`", re.sub(r"```.*?```", "", text, flags=re.S))
        if re.match(r"(make|source|\.venv/bin/\S+|jobrunner) ", span)
    ]
    return [shlex.split(line) for line in [*blocks.splitlines(), *spans] if line.strip()]


COMMANDS = _commands(SCRIPT_RE.sub("", TEXT))


def test_there_are_commands_to_check() -> None:
    programs = {command[0] for command in COMMANDS}
    assert {"make", "jobrunner", ".venv/bin/jobrunner"} <= programs
    assert any("docker exec" in script for script in SCRIPTS)


@pytest.mark.parametrize("shell", ["bash", "zsh"])
@pytest.mark.parametrize("script", SCRIPTS, ids=lambda script: script.split("\n")[0].strip())
def test_a_script_reads_as_shell_and_its_make_commands_exist(script: str, shell: str) -> None:
    if shutil.which(shell) is None:
        pytest.skip(f"{shell} is not installed")
    checked = subprocess.run([shell, "-n"], input=script, capture_output=True, text=True)
    assert checked.returncode == 0, checked.stderr
    targets = re.findall(r"^\s*make (\S+)", script, re.M)
    assert targets and set(targets) <= TARGETS


@pytest.mark.parametrize("command", COMMANDS, ids=" ".join)
def test_every_command_exists(command: list[str]) -> None:
    program, *rest = command
    if program == "make":
        assert rest[0] in TARGETS
        body = MAKEFILE.split(f"\n{rest[0]}:", 1)[1].split("\n\n", 1)[0]
        for variable in rest[1:]:
            assert f"$({variable.split('=')[0]})" in body or f"$(if $({variable}" in body
    elif program in ("jobrunner", ".venv/bin/jobrunner"):
        build_parser().parse_args(rest)
    elif program.startswith(".venv/bin/"):
        assert (ROOT / program).exists()
    else:
        assert program in SYSTEM or re.fullmatch(r"[A-Z]+=.*", program)


def test_the_commands_setup_gives_exist() -> None:
    source = Path(first_run.__file__).read_text(encoding="utf-8")
    targets = set(re.findall(r"\bmake ([a-z-]+)", source))
    assert targets and targets <= TARGETS
    for name in set(re.findall(r"\bjobrunner ([a-z]+)", source)):
        build_parser().parse_args([name])
    assert first_run.BROWSER_COMMAND in TEXT
    assert "### Your profile\n" in TEXT  # the heading `setup` sends the reader to


def test_every_setting_the_guide_names_is_one() -> None:
    names = set(re.findall(r"\b[A-Z]+(?:_[A-Z]+)+\b", TEXT)) - {"CANDIDATE_ID"}
    assert names and names <= {name.upper() for name in Settings.model_fields}


def test_the_versions_are_the_ones_the_project_declares() -> None:
    python = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["requires-python"]
    web = json.loads((ROOT / "apps/web/package.json").read_text())["dependencies"]["next"]
    (postgres,) = re.findall(
        r"image: pgvector/pgvector:pg(\d+)", (ROOT / "docker-compose.yml").read_text()
    )
    (node,) = set(
        re.findall(r'node-version: "(\d+)"', (ROOT / ".github/workflows/ci.yml").read_text())
    )
    assert f"| Python | {python.removeprefix('>=')} |" in TEXT
    assert f"| PostgreSQL with pgvector | {postgres}, " in TEXT
    assert f"| Node.js and npm | {node}, " in TEXT and f"Next.js here is {web} " in TEXT


def test_the_restore_uses_the_names_a_backup_writes() -> None:
    from packages.backup import manifest

    assert f"$B/{manifest.DATABASE_FILE}" in TEXT
    assert f"$B/{manifest.ARTIFACTS_DIR}/." in TEXT and f"$B/{manifest.VAULT_DIR}/." in TEXT
