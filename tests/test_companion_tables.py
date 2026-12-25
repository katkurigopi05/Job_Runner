"""The companion's tables: what they hold, what goes with a session, and their migration.

The columns are listed whole, so a new one (audio, a rating of the owner) fails
here until someone decides it belongs.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from packages.core.models_interview_companion import (
    InterviewCompanionQuestion,
    InterviewCompanionSession,
)
from tests.test_migration_host_delay_floor import _alembic
from tests.test_migration_posting_dedupe import scratch_database  # noqa: F401

BEFORE = "2e4c6a8b0d12"
UNDER_TEST = "6b8d0f2a4c17"
TABLES = {"interview_companion_sessions", "interview_companion_questions"}


def test_the_columns_are_the_ones_the_contract_lists() -> None:
    assert set(InterviewCompanionSession.__table__.columns.keys()) == {
        "id",
        "application_id",
        "context",
        "notes",
        "created_at",
        "stopped_at",
        "saved_at",
    }
    assert set(InterviewCompanionQuestion.__table__.columns.keys()) == {
        "id",
        "session_id",
        "seq",
        "text",
        "origin",
        "suggestion",
    }


async def _tables(url: str) -> set[str]:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            found = await conn.execute(
                sa.text("SELECT tablename FROM pg_tables WHERE tablename LIKE 'interview_comp%'")
            )
            return {name for (name,) in found}
    finally:
        await engine.dispose()


async def test_the_migration_upgrades_and_downgrades(scratch_database: str) -> None:  # noqa: F811
    _alembic("upgrade", UNDER_TEST, scratch_database)
    assert await _tables(scratch_database) == TABLES

    _alembic("downgrade", BEFORE, scratch_database)
    assert await _tables(scratch_database) == set()

    _alembic("upgrade", "head", scratch_database)
    assert await _tables(scratch_database) == TABLES
