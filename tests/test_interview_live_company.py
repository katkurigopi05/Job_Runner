"""Local company question selection, from stored posting text to a live turn."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from hashlib import sha256
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient

from apps.api.routers import interview_live
from packages.core.models import Application, Company, Posting
from packages.interview.live import company, engine, posting, protected, review, store
from packages.interview.live.contracts import InterviewerTurn
from tests.interview_live_support import (
    T0,
    Live,
    finalize,
    next_turn,
    open_live,
    owner_material_with_posting,
    started,
    strong,
)

PROTECTED_TEXT = (
    "Work authorization, visa sponsorship, security clearance and salary are required. "
    "Please list employers, employment dates and earlier salaries."
)


@pytest_asyncio.fixture
async def live(client: AsyncClient, committing_sessionmaker: Any) -> AsyncIterator[Live]:
    async with open_live(client, committing_sessionmaker) as opened:
        yield opened


def test_protected_posting_text_never_enters_company_questions() -> None:
    protected_only = [(PROTECTED_TEXT, PROTECTED_TEXT)] * 3
    assert company.select_texts(protected_only, ()) == ()
    mixed = [("Postgres", PROTECTED_TEXT), ("Platform", f"PostgreSQL. {PROTECTED_TEXT}")]
    [text] = company.select_texts(mixed, ())
    assert text == posting.TEMPLATES[0].format(skill="PostgreSQL")
    assert protected.doubtful_reason(text) is None


def test_company_skips_the_skill_from_any_of_the_posting_templates() -> None:
    texts = company.select_texts(
        [("Kafka", "Redis") for _ in range(2)], (posting.TEMPLATES[5].format(skill="Kafka"),)
    )
    assert texts == (posting.TEMPLATES[0].format(skill="Redis"),)


async def test_company_questions_use_the_bounded_corpus_and_existing_wire_source(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden() -> None:
        pytest.fail("Company question selection tried to construct a provider")

    monkeypatch.setattr(engine, "kaggle_provider", forbidden)
    ids = await owner_material_with_posting(live, title="Platform developer", description="Kafka")
    newest = [
        ("Kafka Postgres", "Python Redis Kubernetes " + "Terraform " * 25),
        ("Kafka Postgres", "Python Redis Kubernetes"),
        ("Kafka Postgres", "Python Redis"),
        ("Kafka Postgres", "Python"),
        ("Kafka Postgres", ""),
        ("Kafka", ""),
    ] + [("Unspecified role", "")] * 44
    async with live.maker() as db:
        own = Company(name="Company in test")
        foreign = Company(name="Other company in test")
        db.add_all([own, foreign])
        await db.flush()
        application = await db.get(Application, ids["application"])
        assert application is not None and application.posting_id is not None
        linked = await db.get(Posting, application.posting_id)
        assert linked is not None
        linked.company_id = own.id
        linked.first_seen_at = T0 - timedelta(days=2)
        for company_id, entries in (
            (own.id, [*newest, *(("Java", "") for _ in range(10))]),
            (foreign.id, [("Rust", "")] * 10),
        ):
            db.add_all(
                Posting(
                    company_id=company_id,
                    url=f"https://example.com/{company_id}/{i}",
                    title=title,
                    description_raw=description,
                    first_seen_at=T0 - timedelta(minutes=i),
                )
                for i, (title, description) in enumerate(entries)
            )
        await db.commit()
        assert await store.company_postings(db, ids["application"]) == newest

    session_id = await started(
        live, application_id=str(ids["application"]), interview_type="project_deep_dive"
    )
    async with live.maker() as db:
        row = await store.get_session(db, uuid.UUID(session_id))
        assert row is not None
        pool = await interview_live._personal_questions(db, row)
    assert [q.source for q in pool[:4]] == ["posting", "company", "company", "company"]
    assert pool[4:]
    assert all(q.source in {"plan", "resume", "project"} for q in pool[4:])
    for i, (question, skill) in enumerate(
        zip(pool[1:4], ("PostgreSQL", "Python", "Redis"), strict=True)
    ):
        assert question.text == posting.TEMPLATES[i].format(skill=skill)
        assert question.text in posting._RENDERED_QUESTIONS
        assert question.key == "company:" + sha256(question.text.encode()).hexdigest()[:16]
        assert not engine.shareable_question(question.key)

    first = await next_turn(live, session_id)
    assert first["source"] == "posting"
    saved = await finalize(live, session_id, first["seq"], strong(first["text"]))
    assert saved.status_code == 200, saved.text
    turn = InterviewerTurn.model_validate(await next_turn(live, session_id))
    assert turn.source == "company" and turn.question_key == pool[1].key
    assert review._shared_question(turn) is None


@pytest.mark.parametrize("interview_type", ["technical", "salary_negotiation"])
async def test_company_corpus_is_not_read_without_posting_eligibility(
    live: Live, monkeypatch: pytest.MonkeyPatch, interview_type: str
) -> None:
    async def forbidden(*args: object) -> None:
        pytest.fail("An ineligible session read company postings")

    monkeypatch.setattr(store, "company_postings", forbidden)
    config: dict[str, object] = {"interview_type": interview_type}
    if interview_type == "salary_negotiation":
        monkeypatch.setattr(store, "insight_sessions", forbidden)
        ids = await owner_material_with_posting(live)
        config["application_id"] = str(ids["application"])
    session_id = await started(live, **config)
    async with live.maker() as db:
        row = await store.get_session(db, uuid.UUID(session_id))
        assert row is not None
        assert company.MEMORY_KEY not in row.memory
