"""A database question asked in the real dashboard, on this machine.

    TEST_DATABASE_URL=<a database marked jobrunner:test> make demo-question

Starts this checkout's API and dashboard on free ports, asks in `/chat` with
Chromium, and stops both. Every number the page shows is held to a count written
in plain SQL. Each step prints one line; exit 1 if any check failed.
`scripts/demo_question_story.py` is the story.

It runs in a process of its own with a clean environment, so no key, model choice
or path of the owner's reaches it. The database is a new one beside the marked
test database, dropped at the end; the marked one itself is only read.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from dotenv import dotenv_values

REPO = Path(__file__).resolve().parent.parent
KEPT = ("PATH", "HOME", "LANG", "LC_ALL", "PLAYWRIGHT_BROWSERS_PATH")
#: No model: the chat's provider is the shipped one, at a port nothing answers on.
SETTINGS = {
    "AUTO_SUBMIT": "false",
    "ALLOW_NON_LOCAL": "false",
    "LLM_PROVIDER": "stub",
    "EMBEDDING_BACKEND": "lexical",
    "QWEN_VECTOR_BACKEND": "pgvector",
    "OLLAMA_BASE_URL": "http://127.0.0.1:9",
    "NEXT_TELEMETRY_DISABLED": "1",
}


def database_url() -> str:
    """`TEST_DATABASE_URL`, from the environment or the settings file."""
    settings_file = os.environ.get("JOBRUNNER_ENV_FILE") or REPO / ".env"
    url = os.environ.get("TEST_DATABASE_URL") or dotenv_values(settings_file).get(
        "TEST_DATABASE_URL"
    )
    if not url:
        raise SystemExit("Set TEST_DATABASE_URL to a database marked as a test one.")
    return url


def environment(folder: Path, url: str) -> dict[str, str]:
    """Everything the story's process is told. The settings file is empty on purpose."""
    settings_file = folder / "demo.env"
    settings_file.touch()
    return {
        **{name: os.environ[name] for name in KEPT if name in os.environ},
        **SETTINGS,
        "PYTHONPATH": str(REPO),
        # The dashboard's copy of its files goes here too, and is removed with it.
        "TMPDIR": str(folder),
        "TEST_DATABASE_URL": url,
        "JOBRUNNER_ENV_FILE": str(settings_file),
        "JOBRUNNER_WORKER_CONTROLS_FILE": str(folder / "worker-controls.json"),
        "STORAGE_ROOT": str(folder / "storage"),
        "VAULT_ROOT": str(folder / "secrets"),
        "BACKUP_ROOT": str(folder / "backups"),
        "KAGGLE_CONNECTION_FILE": str(folder / "kaggle-connection.json"),
    }


def main() -> int:
    url = database_url()
    if not (REPO / "apps/web/node_modules/next").exists():
        raise SystemExit("The dashboard is not installed. Run `make web-install` first.")
    with tempfile.TemporaryDirectory(prefix="jobrunner-question-") as folder:
        return subprocess.run(
            [sys.executable, "-m", "scripts.demo_question_story"],
            cwd=REPO,
            env=environment(Path(folder), url),
            check=False,
        ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
