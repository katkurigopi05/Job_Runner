"""Point the process at the disposable database, and prove it before any write."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

DB_NAME = "jobrunner_test_eval"
DB_HOST, DB_PORT = "localhost", 5433
DB_URL = f"postgresql+asyncpg://jobrunner:jobrunner@{DB_HOST}:{DB_PORT}/{DB_NAME}"
LOCK_KEY = 310_310_310

#: Settings the owner's `.env` might change. An empty env file is used, so these
#: are the shipped defaults, plus keys that make an outside call *attempted*
#: (and then blocked and counted) instead of quietly skipped for want of a key.
_ENVIRONMENT = {
    "DATABASE_URL": DB_URL,
    "TEST_DATABASE_URL": DB_URL,
    "SEARCH_US_ONLY": "true",
    "SEARCH_REMOTE_OUTSIDE_CALIFORNIA": "true",
    "SEARCH_UNSTATED_LOCATION": "false",
    "CHAT_RERANK_MODEL": "",
    "TAVILY_API_KEY": "eval-not-a-key",
    "INTERVIEW_BRAVE_API_KEY": "eval-not-a-key",
    "LLM_CALL_INTERVAL_S": "0",
    "HF_HUB_OFFLINE": "1",
}


def prepare_environment(worktree: Path) -> None:
    """Before the first application import. Nothing is written to the worktree."""
    sys.dont_write_bytecode = True
    scratch = Path(tempfile.mkdtemp(prefix="jr-eval-"))
    empty = scratch / "empty.env"
    empty.touch()
    for name in ("storage", "secrets", "controls"):
        (scratch / name).mkdir()
    os.environ.pop("MAINTENANCE_DATABASE_URL", None)
    os.environ.update(
        _ENVIRONMENT
        | {
            "JOBRUNNER_ENV_FILE": str(empty),
            "STORAGE_ROOT": str(scratch / "storage"),
            "VAULT_ROOT": str(scratch / "secrets"),
            "JOBRUNNER_WORKER_CONTROLS_FILE": str(scratch / "controls" / "controls.json"),
        }
    )
    os.chdir(scratch)
    sys.path.insert(0, str(worktree))


def check_code_under_test(worktree: Path) -> None:
    import apps.api.main
    import packages.core.config

    for module in (apps.api.main, packages.core.config):
        if not Path(str(module.__file__)).resolve().is_relative_to(worktree.resolve()):
            raise SystemExit(f"refusing: {module.__name__} was not loaded from {worktree}")


async def claim_database(engine):  # type: ignore[no-untyped-def]
    """The open connection that holds the run's lock. Exits on any other database."""
    from sqlalchemy import text

    connection = await engine.connect()
    name = await connection.scalar(text("SELECT current_database()"))
    if name != DB_NAME:
        await connection.close()
        raise SystemExit(f"refusing: connected to {name!r}, not {DB_NAME!r}")
    if not await connection.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY}):
        await connection.close()
        raise SystemExit("refusing: another evaluation is using the database")
    await connection.commit()
    return connection
