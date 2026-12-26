"""One made-up application, start to finish, on this machine.

    TEST_DATABASE_URL=<a database marked jobrunner:test> make demo-story

A fictional posting goes through the match, the tailored documents, a reviewed
send to a local form, a made-up invitation and a typed Companion session, which
is then deleted. Each step prints what happened and what was checked. Exit 1 if
any check failed. `scripts/demo_story.py` is the story.

The story runs in a process of its own with a clean environment: no key, model
choice or path from the owner's `.env` or shell reaches it, and its files go to
a temporary folder that is removed at the end. It empties the database it is
given, so it takes only one that carries the test suite's mark, and refuses any
other before writing to it (`demo_world.claimed`).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from dotenv import dotenv_values

REPO = Path(__file__).resolve().parent.parent
#: What a process needs to start and to find Chromium, Pango and the tagger data.
KEPT = (
    "PATH",
    "HOME",
    "TMPDIR",
    "LANG",
    "LC_ALL",
    "DYLD_FALLBACK_LIBRARY_PATH",
    "LD_LIBRARY_PATH",
    "NLTK_DATA",
    "PLAYWRIGHT_BROWSERS_PATH",
)
#: The shipped choices, and nothing that leaves this machine.
SETTINGS = {
    "AUTO_SUBMIT": "false",
    "ALLOW_NON_LOCAL": "false",
    "LLM_PROVIDER": "stub",
    "LLM_TASK_TAILOR": "stub",
    "LLM_TASK_COVER_LETTER": "stub",
    "LLM_TASK_OPEN_ENDED": "stub",
    "TAILOR_FABRICATION_GUARD": "true",
    "EMBEDDING_BACKEND": "lexical",
    "QWEN_VECTOR_BACKEND": "pgvector",
    "INTERVIEW_QWEN_EMBEDDINGS": "false",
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
        "DATABASE_URL": url,
        "JOBRUNNER_ENV_FILE": str(settings_file),
        "JOBRUNNER_WORKER_CONTROLS_FILE": str(folder / "worker-controls.json"),
        "STORAGE_ROOT": str(folder / "storage"),
        "VAULT_ROOT": str(folder / "secrets"),
        "BACKUP_ROOT": str(folder / "backups"),
        "KAGGLE_CONNECTION_FILE": str(folder / "kaggle-connection.json"),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="One made-up application, start to finish.")
    parser.add_argument(
        "--without-browser",
        action="store_true",
        help="skip the form (steps 4 and 5) on a machine with no Chromium",
    )
    asked = parser.parse_args()
    url = database_url()
    with tempfile.TemporaryDirectory(prefix="jobrunner-demo-") as folder:
        told = [sys.executable, "-m", "scripts.demo_story"]
        if asked.without_browser:
            told = [*told, "--without-browser"]
        return subprocess.run(
            told, cwd=REPO, env=environment(Path(folder), url), check=False
        ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
