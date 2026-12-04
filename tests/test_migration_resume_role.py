"""`e5a7c9b1d3f2` adds `resumes.role` empty, and its downgrade takes only that column.

Every existing résumé is a general base or a tailored one, so NULL is the true
value for all of them: a backfill would be a guess about which role each was
written for. Run through Alembic on a throwaway database, as
`test_migration_drop_bge_chunk_vectors` does.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from tests.test_migration_host_delay_floor import _alembic
from tests.test_migration_posting_dedupe import scratch_database  # noqa: F401

BEFORE = "c8e1f3a5b7d9"
UNDER_TEST = "e5a7c9b1d3f2"


async def _query(url: str, query: str) -> list[tuple]:
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            return [tuple(row) for row in await conn.execute(sa.text(query))]
    finally:
        await engine.dispose()


async def _has_role_column(url: str) -> bool:
    rows = await _query(
        url,
        "SELECT 1 FROM information_schema.columns "
        "WHERE table_name = 'resumes' AND column_name = 'role'",
    )
    return bool(rows)


async def test_existing_resumes_get_no_role_and_the_downgrade_drops_it(scratch_database):  # noqa: F811
    _alembic("upgrade", BEFORE, scratch_database)
    await _query(
        scratch_database,
        "WITH u AS (INSERT INTO users(email) VALUES ('o@example.com') RETURNING id), "
        "c AS (INSERT INTO candidates(user_id, name, email, email_mode) "
        "SELECT id, 'O', 'c@example.com', 'self' FROM u RETURNING id) "
        "INSERT INTO resumes(candidate_id, version, storage_ref) "
        "SELECT id, 1, 'resumes/x/v1/resume.pdf' FROM c RETURNING id",
    )

    _alembic("upgrade", UNDER_TEST, scratch_database)
    assert await _query(scratch_database, "SELECT role FROM resumes") == [(None,)]

    _alembic("downgrade", BEFORE, scratch_database)
    assert not await _has_role_column(scratch_database)
    assert await _query(scratch_database, "SELECT version FROM resumes") == [(1,)]

    _alembic("upgrade", "head", scratch_database)
    assert await _has_role_column(scratch_database)
