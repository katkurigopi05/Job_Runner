"""`jobrunner setup`: the steps in order, and only the next command."""

from __future__ import annotations

import json

import pytest

from apps.cli.main import run
from packages.core import doctor, first_run
from packages.core.config import get_settings
from packages.core.doctor import Check, Health
from packages.core.first_run import Progress, read_progress
from packages.core.models import CrawlRun

SECRET = "planted-database-password"
STEPS = ["database", "migrations", "vault key", "browser", "profile", "résumé", "first search"]
NOTHING = Progress(0, 0, 0, 0)
EVERYTHING = Progress(1, 1, 1, 0)


def _ok(name: str) -> Check:
    return Check(name, Health.OK, "fine")


@pytest.fixture
def computer(monkeypatch, tmp_path):
    """A computer in a chosen state. Everything is done unless a check says otherwise."""

    def arrange(progress: Progress | None = EVERYTHING, *, stored=0, env=True, **checks: Check):
        def answers(name: str):
            async def check() -> Check:
                return checks.get(name, _ok(name))

            return check

        async def read() -> Progress | None:
            return progress

        monkeypatch.setattr(first_run, "check_database", answers("database"))
        monkeypatch.setattr(first_run, "check_migrations", answers("migrations"))
        monkeypatch.setattr(first_run, "check_playwright_browser", answers("browser"))
        monkeypatch.setattr(first_run, "check_vault_key", lambda: checks.get("vault", _ok("vault")))
        monkeypatch.setattr(first_run, "stored_credentials", lambda root: [tmp_path] * stored)
        monkeypatch.setattr(first_run, "_progress", read)
        env_file = tmp_path / ".env"
        if env:
            env_file.touch()
        monkeypatch.setattr(first_run, "settings_env_file", lambda: env_file)

    return arrange


async def _setup(capsys) -> tuple[int, dict]:
    code = await run(["setup", "--json"])
    return code, json.loads(capsys.readouterr().out)


async def test_with_nothing_done_the_database_is_next(computer, capsys) -> None:
    failed = {
        "database": Check("postgres", Health.FAIL, f"connecting to {SECRET}", fix="make up"),
        "vault": Check("vault", Health.FAIL, "VAULT_KEY is not set"),
        "browser": Check("playwright", Health.FAIL, "Chromium is not installed", fix="x"),
    }
    computer(None, env=False, **failed)
    code, answer = await _setup(capsys)
    assert code == 4 and not answer["done"]
    assert [step["name"] for step in answer["steps"]] == STEPS
    assert not any(step["done"] for step in answer["steps"])
    assert all(step["command"] for step in answer["steps"])
    assert answer["next"]["command"] == "make up"
    assert SECRET not in json.dumps(answer)


async def test_with_everything_done_nothing_is_next(computer, capsys) -> None:
    computer()
    code, answer = await _setup(capsys)
    assert code == 0 and answer["done"] and answer["next"] is None
    assert [step["name"] for step in answer["steps"] if step["done"]] == STEPS
    assert await run(["setup"]) == 0
    assert "Everything is set up" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("progress", "name", "command"),
    [
        (NOTHING, "profile", "make api"),
        (Progress(1, 0, 0, 0), "résumé", "make web"),
        (Progress(1, 1, 0, 0), "first search", "make crawl"),
        (Progress(1, 1, 0, 1), "first search", "jobrunner status"),
    ],
)
async def test_the_next_step_follows_what_is_saved(
    progress, name, command, computer, capsys
) -> None:
    computer(progress)
    assert await run(["setup"]) == 4
    assert f"Next, {name}: {command}\n" in capsys.readouterr().out


async def test_a_new_key_is_never_suggested_over_stored_passwords(computer, capsys) -> None:
    broken = Check("vault", Health.FAIL, "VAULT_KEY is not set", fix="restore the original")
    computer(stored=2, vault=broken)
    _, answer = await _setup(capsys)
    assert answer["next"]["name"] == "vault key"
    assert "vault-key" not in json.dumps(answer) and "original" in answer["next"]["note"]
    computer(vault=broken)
    _, answer = await _setup(capsys)
    assert answer["next"]["command"] == "make vault-key"


async def test_no_env_file_is_made_before_a_key(computer, capsys) -> None:
    computer(env=False, vault=Check("vault", Health.FAIL, "VAULT_KEY is not set"))
    _, answer = await _setup(capsys)
    assert answer["next"]["command"] == "cp .env.example .env"


async def test_a_real_unreachable_database_never_shows_its_password(monkeypatch, capsys) -> None:
    """Through the doctor's own checks. The query string is where its redaction does not look."""
    settings = get_settings().model_copy(
        update={
            "database_url": f"postgresql://u@127.0.0.1:1/x?password={SECRET}",
            "vault_key": SECRET,
        }
    )
    monkeypatch.setattr(doctor, "get_settings", lambda: settings)
    monkeypatch.setattr(first_run, "get_settings", lambda: settings)
    for argv in (["setup"], ["setup", "--json"]):
        assert await run(argv) == 4
        out, err = capsys.readouterr()
        assert "make up" in out and SECRET not in out + err


async def test_progress_counts_what_is_saved(worker_session, complete_candidate) -> None:
    before = await read_progress(worker_session)
    assert before == Progress(1, 1, 0, 0)
    worker_session.add_all(
        [CrawlRun(trigger="manual", status=status) for status in ("completed", "running")]
    )
    await worker_session.commit()
    assert await read_progress(worker_session) == Progress(1, 1, 1, 1)


async def test_an_empty_database_counts_nothing(worker_session) -> None:
    assert await read_progress(worker_session) == NOTHING
