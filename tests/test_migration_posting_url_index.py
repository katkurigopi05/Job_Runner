"""`7c9e1a3b5d28` indexes a posting's address, whatever its length."""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from tests.test_migration_host_delay_floor import _alembic
from tests.test_migration_posting_dedupe import scratch_database  # noqa: F401

BEFORE = "6b8d0f2a4c17"
UNDER_TEST = "7c9e1a3b5d28"
#: Random, so it cannot compress below a btree entry's limit of about 2,700 bytes.
LONG_URL = "https://example.com/" + "".join(uuid.uuid4().hex for _ in range(200))


async def _run(database: str, sql: str, **params: object) -> object:
    engine = create_async_engine(database)
    try:
        async with engine.begin() as conn:
            executed = await conn.execute(sa.text(sql), params)
            return executed.scalar() if executed.returns_rows else None
    finally:
        await engine.dispose()


async def _index(database: str) -> object:
    return await _run(
        database, "SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_postings_url'"
    )


async def test_the_address_index_takes_a_long_address_and_goes_back(scratch_database):  # noqa: F811
    _alembic("upgrade", BEFORE, scratch_database)
    _alembic("upgrade", UNDER_TEST, scratch_database)

    assert "USING hash (url)" in str(await _index(scratch_database))
    await _run(
        scratch_database,
        "INSERT INTO postings (id, url, first_seen_at) VALUES (gen_random_uuid(), :url, now())",
        url=LONG_URL,
    )

    _alembic("downgrade", BEFORE, scratch_database)
    assert await _index(scratch_database) is None
