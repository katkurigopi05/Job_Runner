"""The first-run steps, in order: which are done, and the command for the next one.

Reads this computer through the doctor's checks and changes nothing. The
doctor's text about the database is not repeated: it quotes `DATABASE_URL`, and
a malformed one can hold the password where no redaction finds it.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.config import get_settings, settings_env_file
from packages.core.doctor import (
    CHECK_TIMEOUT_S,
    Check,
    check_database,
    check_migrations,
    check_playwright_browser,
    check_vault_key,
    stored_credentials,
)

BROWSER_COMMAND = ".venv/bin/playwright install chromium"
GUIDE = "docs/SETUP.md"


@dataclass(frozen=True)
class Step:
    name: str
    done: bool
    detail: str
    #: The one command to run when this is the next step.
    command: str = ""
    #: What the command alone does not say.
    note: str = ""


@dataclass(frozen=True)
class Progress:
    """What the database holds. Counts only."""

    profiles: int
    profiles_with_resume: int
    finished_searches: int
    running_searches: int


async def read_progress(session: AsyncSession) -> Progress:
    from packages.core.models import CrawlRun, Profile

    async def count(*conditions: object, of: type) -> int:
        statement = select(func.count()).select_from(of).where(*conditions)  # type: ignore[arg-type]
        return int(await session.scalar(statement) or 0)

    return Progress(
        profiles=await count(of=Profile),
        profiles_with_resume=await count(Profile.base_resume_id.is_not(None), of=Profile),
        finished_searches=await count(CrawlRun.status == "completed", of=CrawlRun),
        running_searches=await count(CrawlRun.status == "running", of=CrawlRun),
    )


async def _progress() -> Progress | None:
    from packages.core.db import get_sessionmaker

    async def read() -> Progress:
        async with get_sessionmaker()() as session:
            return await read_progress(session)

    try:
        return await asyncio.wait_for(read(), timeout=CHECK_TIMEOUT_S)
    except Exception:  # noqa: BLE001 - shown as "could not be read"; the error can quote the URL
        return None


async def read_steps() -> list[Step]:
    """Every step, read from this computer."""
    database = await check_database()
    migrations = await check_migrations() if database.ok else None
    progress = await _progress() if migrations and migrations.ok else None
    return [
        _database(database),
        _migrations(migrations),
        _vault(
            check_vault_key(),
            stored=len(stored_credentials(get_settings().vault_root)),
            has_env_file=settings_env_file().is_file(),
        ),
        _browser(await check_playwright_browser()),
        *_owner_steps(progress, blocked=_blocked(database, migrations)),
    ]


def _blocked(database: Check, migrations: Check | None) -> str:
    if not database.ok:
        return "not checked: the database does not answer"
    if migrations and not migrations.ok:
        return "not checked: the migrations come first"
    return "could not be read from the database"


def _database(check: Check) -> Step:
    if check.ok:
        return Step("database", True, "it answers")
    return Step(
        "database",
        False,
        "it does not answer at DATABASE_URL",
        "make up",
        "If it is already running, the port in DATABASE_URL is not the one Docker publishes.",
    )


def _migrations(check: Check | None) -> Step:
    if check is None:
        return Step(
            "migrations", False, "not checked: the database does not answer", "make migrate"
        )
    return Step("migrations", check.ok, check.detail, "" if check.ok else check.fix)


def _vault(check: Check, *, stored: int, has_env_file: bool) -> Step:
    if check.ok:
        return Step("vault key", True, check.detail)
    if stored:  # a new key would strand them, so never suggest one
        return Step("vault key", False, check.detail, "jobrunner doctor", check.fix)
    if not has_env_file:
        return Step(
            "vault key",
            False,
            "there is no .env file to keep it in",
            "cp .env.example .env",
            "Then run `jobrunner setup` again.",
        )
    return Step(
        "vault key",
        False,
        check.detail,
        "make vault-key",
        "Put what it prints after VAULT_KEY= in .env, on that one line. Keep a copy elsewhere: "
        "backups never hold it.",
    )


def _browser(check: Check) -> Step:
    if check.ok:
        return Step("browser", True, check.detail)
    command = "make install" if check.fix == "make install" else BROWSER_COMMAND
    return Step("browser", False, check.detail, command)


def _owner_steps(progress: Progress | None, *, blocked: str) -> list[Step]:
    if progress is None:
        return [
            Step(name, False, blocked, "jobrunner doctor")
            for name in ("profile", "résumé", "first search")
        ]
    return [_profile(progress), _resume(progress), _search(progress)]


def _profile(progress: Progress) -> Step:
    if progress.profiles:
        return Step("profile", True, f"{progress.profiles} saved")
    return Step(
        "profile",
        False,
        "none yet",
        "make api",
        f"With it running, send the two requests under 'Your profile' in {GUIDE}.",
    )


def _resume(progress: Progress) -> Step:
    if progress.profiles_with_resume:
        return Step("résumé", True, f"{progress.profiles_with_resume} profile(s) have one")
    return Step(
        "résumé",
        False,
        "no profile has one",
        "make web",
        "With `make api` running too, upload it at http://localhost:3001/resumes.",
    )


def _search(progress: Progress) -> Step:
    if progress.finished_searches:
        return Step("first search", True, f"{progress.finished_searches} finished")
    if progress.running_searches:
        return Step(
            "first search",
            False,
            "started, and not finished",
            "jobrunner status",
            "`make worker` has to be running: it does the work.",
        )
    return Step(
        "first search",
        False,
        "none has finished",
        "make crawl",
        "Keep `make worker` running in another terminal: it does the work.",
    )
