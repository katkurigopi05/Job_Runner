"""The live interview's tables: what they hold, what they refuse, and their migration.

No column holds audio or video (CLAUDE.md §2.8): the columns are listed whole,
so a new one fails here until someone decides it belongs.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
import pytest_asyncio
import sqlalchemy as sa
from httpx import AsyncClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from packages.core.models_interview_live import InterviewLiveTurn
from tests.interview_live_support import Live, open_live, started
from tests.test_migration_host_delay_floor import _alembic
from tests.test_migration_posting_dedupe import scratch_database  # noqa: F401

BEFORE = "d4f6a8c0e2b1"
UNDER_TEST = "e5c7a9b1d3f6"

SESSION_COLUMNS = {
    "id",
    "config",
    "interview_type",
    "state",
    "current_difficulty",
    "elapsed_s",
    "active_since",
    "checkpoint",
    "memory",
    "report",
    "application_id",
    "plan_id",
    "created_at",
    "started_at",
    "finished_at",
}
TURN_COLUMNS = {
    "id",
    "session_id",
    "seq",
    "role",
    "kind",
    "question_key",
    "question_seq",
    "answer_id",
    "text",
    "corrected",
    "words",
    "metrics",
    "notes",
    "topic",
    "difficulty",
    "source",
    "created_at",
}


@pytest_asyncio.fixture
async def live(client: AsyncClient, committing_sessionmaker: Any):
    async with open_live(client, committing_sessionmaker) as opened:
        yield opened


async def test_no_column_holds_audio_or_video(live: Live) -> None:
    async with live.maker() as session:
        rows = (
            await session.execute(
                sa.text(
                    "SELECT table_name, column_name, data_type FROM information_schema.columns "
                    "WHERE table_name IN ('interview_live_sessions', 'interview_live_turns')"
                )
            )
        ).all()
    columns = {(table, column) for table, column, _ in rows}

    assert {c for t, c in columns if t == "interview_live_sessions"} == SESSION_COLUMNS
    assert {c for t, c in columns if t == "interview_live_turns"} == TURN_COLUMNS
    assert not any(data_type == "bytea" for _, _, data_type in rows)


async def test_the_table_refuses_a_second_turn_for_one_answer_id(live: Live) -> None:
    session_id = uuid.UUID(await started(live))
    answer_id = uuid.uuid4()

    def turn(seq: int) -> InterviewLiveTurn:
        return InterviewLiveTurn(
            session_id=session_id,
            seq=seq,
            role="candidate",
            kind="answer",
            answer_id=answer_id,
            question_seq=0,
            text="x",
        )

    async with live.maker() as session:
        session.add(turn(1))
        await session.commit()
        session.add(turn(2))
        with pytest.raises(IntegrityError):
            await session.commit()


async def _tables(url: str) -> set[str]:
    engine_ = create_async_engine(url)
    try:
        async with engine_.connect() as conn:
            rows = await conn.execute(
                sa.text("SELECT tablename FROM pg_tables WHERE tablename LIKE 'interview_live%'")
            )
            return {name for (name,) in rows}
    finally:
        await engine_.dispose()


async def test_the_migration_upgrades_and_downgrades(scratch_database: str) -> None:  # noqa: F811
    _alembic("upgrade", UNDER_TEST, scratch_database)
    assert await _tables(scratch_database) == {"interview_live_sessions", "interview_live_turns"}

    _alembic("downgrade", BEFORE, scratch_database)
    assert await _tables(scratch_database) == set()

    _alembic("upgrade", UNDER_TEST, scratch_database)
    assert len(await _tables(scratch_database)) == 2
