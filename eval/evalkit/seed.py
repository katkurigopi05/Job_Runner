"""Turn a dataset file into rows, reading locations the way the crawler does."""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from packages.matching.embed import LexicalEmbedder

Row = dict[str, Any]
_SPACE = uuid.UUID("310a0000-0000-4000-8000-000000000310")
_SATURDAY = 5
#: Neutral on purpose: no role, place, skill or remote evidence.
PLAIN = "Join a small group that ships useful things. Benefits are listed on the careers page."


#: One direction for every row: no ranking to learn from, but a stored vector in
#: the space production uses, so search does try to encode the question.
_VECTOR_STAMP = LexicalEmbedder().name


def row_id(key: str) -> uuid.UUID:
    return uuid.uuid5(_SPACE, key)


def moment(value: Any, now: datetime) -> datetime | None:
    """`null`, a number of days ago, or `last_saturday`.

    Last Saturday is inside both readings of "last week" (the calendar week
    before this one, and the seven days before now) on every day but Saturday.
    """
    if value is None:
        return None
    if value == "last_saturday":
        back = (now.weekday() - _SATURDAY) % 7 or 7
        return (now - timedelta(days=back)).replace(hour=12, minute=0, second=0, microsecond=0)
    return now - timedelta(days=float(value))


def changed(rows: list[Row], ops: list[dict[str, Any]]) -> list[Row]:
    """A new list with the variant's operations applied; the input is untouched."""
    result = [dict(row) for row in rows]
    for op in ops:
        if op["op"] == "set":
            if op["key"] not in {row["key"] for row in result}:
                raise ValueError(f"no row {op['key']!r} to change")
            result = [
                {**row, **op["fields"]} if row["key"] == op["key"] else row for row in result
            ]
        elif op["op"] == "add":
            result = [*result, *(dict(row) for row in op["rows"])]
        elif op["op"] == "reverse":
            result = result[::-1]
        else:
            raise ValueError(f"unknown operation {op['op']!r}")
    return result


async def reset_schema(engine: Any) -> None:
    """Drop whatever tables an earlier revision left, then create this one's."""
    from packages.core.models import Base
    from sqlalchemy import text

    async with engine.begin() as connection:
        await connection.execute(text("SET lock_timeout = '10s'"))
        await connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        names = (
            await connection.scalars(
                text("SELECT quote_ident(tablename) FROM pg_tables WHERE schemaname = 'public'")
            )
        ).all()
        for name in names:
            await connection.execute(text(f"DROP TABLE public.{name} CASCADE"))
        await connection.run_sync(Base.metadata.create_all)


def _posting(row: Row, now: datetime, company_id: uuid.UUID) -> Any:
    from packages.core.models import EMBEDDING_DIM, Posting
    from packages.matching.location_fields import normalize

    description = row.get("description") or PLAIN
    location = row.get("location")
    return Posting(
        id=row_id(row["key"]),
        company_id=company_id,
        ats_type="greenhouse",
        external_id=row["key"],
        url=f"https://jobs.example.test/{row['key']}",
        title=row["title"],
        location=location,
        listed_location=location,
        description_raw=description,
        description_embedding=[1.0] + [0.0] * (EMBEDDING_DIM - 1),
        embedding_model=_VECTOR_STAMP,
        published_at=moment(row.get("published", 20), now),
        first_seen_at=moment(row.get("added", 20), now),
        last_seen_at=now,
        closed_at=now - timedelta(days=1) if row.get("state") == "closed" else None,
        **normalize(location, title=row["title"], description=description),
    )


async def seed(engine: Any, rows: list[Row], applications: list[dict[str, str]]) -> None:
    from packages.core.models import Base
    from packages.core.models import Application, Candidate, Company, Profile, User
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import AsyncSession

    now = datetime.now(UTC)
    names = sorted({row["company"] for row in rows})
    companies = {name: uuid.uuid5(_SPACE, f"company:{name}") for name in names}
    user, candidate, profile = (uuid.uuid5(_SPACE, kind) for kind in ("u", "c", "p"))
    tables = ", ".join(f'"{table.name}"' for table in Base.metadata.sorted_tables)
    async with AsyncSession(engine) as session:
        await session.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        session.add_all(
            Company(id=companies[name], name=name, slug=name.lower().replace(" ", "-"),
                    ats_type="greenhouse")
            for name in names
        )
        session.add(User(id=user, email="eval@example.test"))
        await session.flush()
        session.add(Candidate(id=candidate, user_id=user, name="Eval Person",
                              email="eval@example.test"))
        await session.flush()
        session.add(Profile(id=profile, candidate_id=candidate, label="Eval"))
        # Inserted in list order, so `reverse` means something.
        session.add_all(_posting(row, now, companies[row["company"]]) for row in rows)
        await session.flush()
        session.add_all(
            Application(
                id=row_id(f"application:{item['key']}"), candidate_id=candidate,
                profile_id=profile, posting_id=row_id(item["key"]), status=item["status"],
                url=f"https://jobs.example.test/{item['key']}", ats="greenhouse",
            )
            for item in applications
        )
        await session.commit()
