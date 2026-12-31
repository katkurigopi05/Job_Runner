"""`make worktree` says where the settings file is, and nothing that is in it.

It printed the `DATABASE_URL`, `TEST_DATABASE_URL` and `VAULT_KEY` lines of
`.env` to be exported by hand. The ones who run it are agents, so the key that
opens the vault (§2.7) was in their transcripts, and those are sent to a model.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

MAKEFILE = Path(__file__).resolve().parent.parent / "Makefile"

SECRETS = {
    "DATABASE_URL": "postgresql+asyncpg://owner:db-secret@localhost:5433/live",
    "TEST_DATABASE_URL": "postgresql+asyncpg://owner:test-secret@localhost:5433/test",
    "VAULT_KEY": "vault-secret",
    "OPENROUTER_API_KEY": "api-secret",
}


def _git(where: Path, *arguments: str) -> None:
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.test")
    subprocess.run(["git", *identity, *arguments], cwd=where, check=True, capture_output=True)


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A repository with this Makefile, a remote to fetch and an `.env` with secrets."""
    root = tmp_path / "main checkout"
    root.mkdir()
    (root / "Makefile").write_text(MAKEFILE.read_text())
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "Makefile")
    _git(root, "commit", "-q", "-m", "start")
    _git(tmp_path, "clone", "-q", "--bare", str(root), "remote.git")
    _git(root, "remote", "add", "origin", str(tmp_path / "remote.git"))
    (root / ".env").write_text("".join(f"{name}={value}\n" for name, value in SECRETS.items()))
    return root


def _make_worktree(checkout: Path, name: str, **environment: str) -> str:
    inherited = {k: v for k, v in os.environ.items() if k != "JOBRUNNER_ENV_FILE"}
    done = subprocess.run(
        [
            "make", "--no-print-directory", "worktree",
            f"NAME={name}", f"BRANCH=try/{name}", f"WORKTREES={checkout.parent}",
        ],
        cwd=checkout,
        env={**inherited, **environment},
        capture_output=True,
        text=True,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    return done.stdout + done.stderr


def _exported(printed: str) -> str:
    """What the printed line sets, read by a shell as the one who copies it would."""
    [line] = [line for line in printed.splitlines() if line.strip().startswith("export ")]
    read = ["sh", "-c", f'{line}\nprintf %s "$JOBRUNNER_ENV_FILE"']
    return subprocess.run(read, check=True, capture_output=True, text=True).stdout


def test_it_names_the_settings_file_and_prints_nothing_from_it(checkout: Path) -> None:
    printed = _make_worktree(checkout, "one")

    assert not [name for name, value in SECRETS.items() if value in printed]
    assert "secret" not in printed
    assert Path(_exported(printed)).samefile(checkout / ".env")
    assert (checkout.parent / "Job_Runner_one" / "Makefile").is_file()


def test_from_a_worktree_it_still_names_the_main_checkouts_file(checkout: Path) -> None:
    """A worktree has no `.env`, and naming the one it lacks would name nothing."""
    _make_worktree(checkout, "one")

    printed = _make_worktree(checkout.parent / "Job_Runner_one", "two")

    assert Path(_exported(printed)).samefile(checkout / ".env")


def test_a_settings_file_kept_elsewhere_is_the_one_named(checkout: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "private" / "jobrunner.env"
    elsewhere.parent.mkdir()
    elsewhere.write_text("VAULT_KEY=vault-secret\n")

    printed = _make_worktree(checkout, "one", JOBRUNNER_ENV_FILE=str(elsewhere))

    assert _exported(printed) == str(elsewhere)
    assert "secret" not in printed


def test_a_missing_settings_file_is_said(checkout: Path) -> None:
    (checkout / ".env").unlink()

    printed = _make_worktree(checkout, "one")

    assert "no settings file" in printed and "export " not in printed


def test_no_command_prints_a_line_of_the_settings_file() -> None:
    """The one that did used `grep`. A new one would be as easy to write."""
    readers = ("grep", "cat", "sed", "awk", "head", "tail", "echo", "source")
    commands = [line.strip() for line in MAKEFILE.read_text().splitlines() if line[:1] == "\t"]

    assert not [
        command
        for command in commands
        if any(f"{reader} " in command for reader in readers)
        and (" .env" in command or "VAULT_KEY" in command)
        and ".env.example" not in command
    ]
