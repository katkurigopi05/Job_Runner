"""`f2b4d6e8a1c3` adds `posting_copies`, and taking it back removes only that.

A copy is a pointer to the one stored row, so deleting the posting has to take
its copies with it (`ON DELETE CASCADE`), and a listing is held once per posting
(`uq_posting_copies_posting_external`). Run through Alembic on a throwaway
database, as `test_migration_posting_dedupe` does, because the suite's schema
never runs a migration.
"""

from __future__ import annotations

import os
import subprocess

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from tests.test_migration_posting_dedupe import REPO_ROOT, scratch_database  # noqa: F401

BEFORE = "e5a7c9b1d3f2"
UNDER_TEST = "f2b4d6e8a1c3"


def _alembic(command: str, target: str, database_url: str) -> None:
    result = subprocess.run(
        [str(REPO_ROOT / ".venv" / "bin" / "alembic"), command, target],
        cwd=REPO_ROOT,
        env={**os.environ, "DATABASE_URL": database_url},
        capture_output=True,
        text=True,
        timeout=300,
    )
    if result.returncode != 0:
        pytest.fail(f"alembic {command} {target} failed:\n{result.stdout}\n{result.stderr}")


async def _shape(url: str) -> tuple[bool, set[str], set[str]]:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            exists = await conn.scalar(sa.text("SELECT to_regclass('posting_copies') IS NOT NULL"))
            if not exists:
                return False, set(), set()
            rules = await conn.execute(
                sa.text(
                    "SELECT rc.delete_rule FROM information_schema.referential_constraints rc "
                    "JOIN information_schema.table_constraints tc "
                    "ON tc.constraint_name = rc.constraint_name "
                    "WHERE tc.table_name = 'posting_copies'"
                )
            )
            uniques = await conn.execute(
                sa.text(
                    "SELECT constraint_name FROM information_schema.table_constraints "
                    "WHERE table_name = 'posting_copies' AND constraint_type = 'UNIQUE'"
                )
            )
            return True, {r for (r,) in rules}, {u for (u,) in uniques}
    finally:
        await engine.dispose()


async def test_the_copies_table_cascades_with_its_posting_and_goes_back(scratch_database):  # noqa: F811
    _alembic("upgrade", BEFORE, scratch_database)
    assert (await _shape(scratch_database))[0] is False

    _alembic("upgrade", UNDER_TEST, scratch_database)
    assert await _shape(scratch_database) == (
        True,
        {"CASCADE"},
        {"uq_posting_copies_posting_external"},
    )

    _alembic("downgrade", BEFORE, scratch_database)
    assert (await _shape(scratch_database))[0] is False
