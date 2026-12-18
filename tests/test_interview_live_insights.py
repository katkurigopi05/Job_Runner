"""Wave 2 insights from completed live interviews, through the local API."""

from __future__ import annotations

import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.main import app
from apps.api.routers import interview_live
from packages.core.models_interview_live import InterviewLiveSession, InterviewLiveTurn
from packages.interview.live import engine, insights, posting, store
from packages.interview.live.contracts import (
    DeliveryMetrics,
    InterviewType,
    SessionCreate,
    SessionView,
)
from packages.interview.live.insight_contracts import InterviewAnalytics, LearningPlan
from packages.interview.live.questions import BANK, BANK_BY_KEY, Question
from tests.interview_live_support import (
    BASE,
    T0,
    Live,
    create,
    error_code,
    finalize,
    next_turn,
    open_live,
    strong,
)

_STORY = next(q for q in BANK["behavioral"] if q.style == "story")
_STAR = (
    "Last year the queue stalled. My task was to restore it. I built a fix. Latency improved 30%."
)
_FAST = DeliveryMetrics(
    duration_s=60, words=220, words_per_minute=220, filler_count=10, fillers={"um": 10}
)
_GOOD = DeliveryMetrics(duration_s=60, words=150, words_per_minute=150)
_SILENT = DeliveryMetrics(duration_s=0, words=12)


@pytest_asyncio.fixture
async def live(client: AsyncClient, committing_sessionmaker: Any) -> AsyncIterator[Live]:
    async with open_live(client, committing_sessionmaker) as opened:
        yield opened


def _session(
    db: AsyncSession, minute: int, *, kind: InterviewType = "behavioral", state: str = "completed"
) -> InterviewLiveSession:
    now = T0 + timedelta(minutes=minute)
    row = store.new_session(SessionCreate(interview_type=kind), "medium", now)
    row.state = state
    row.finished_at = now if state == "completed" else None
    db.add(row)
    return row


def _turn(
    db: AsyncSession,
    session: InterviewLiveSession,
    seq: int,
    question: Question = _STORY,
    *,
    text: str | None = None,
    metrics: DeliveryMetrics = _SILENT,
    kind: str = "question",
    source: str = "bank",
) -> None:
    now = session.created_at
    session.memory = engine.remember_question(session.memory, seq, question, question.style)
    db.add(
        InterviewLiveTurn(
            session_id=session.id,
            seq=seq,
            role="interviewer",
            kind=kind,
            question_key=question.key,
            text=question.text,
            topic=question.topic,
            difficulty=question.difficulty,
            source=source,
            created_at=now,
        )
    )
    if text is not None:
        db.add(
            InterviewLiveTurn(
                session_id=session.id,
                seq=seq + 1,
                role="candidate",
                kind="answer",
                question_seq=seq,
                text=text,
                metrics=metrics.model_dump(mode="json"),
                created_at=now,
            )
        )


async def _analytics(live: Live) -> InterviewAnalytics:
    response = await live.client.get("/interview/analytics")
    assert response.status_code == 200, response.text
    return InterviewAnalytics.model_validate(response.json())


async def _learning(live: Live) -> LearningPlan:
    response = await live.client.get("/interview/learning")
    assert response.status_code == 200, response.text
    return LearningPlan.model_validate(response.json())


async def test_empty_insights(live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden() -> None:
        pytest.fail("An insights read tried to construct a provider")

    monkeypatch.setattr(engine, "kaggle_provider", forbidden)
    assert await _analytics(live) == InterviewAnalytics(sessions=0, answers=0)
    assert await _learning(live) == LearningPlan(note=insights.TOO_LITTLE_HISTORY)
    assert (await live.client.get("/interview/questions")).status_code == 200


async def test_completed_totals_cover_old_history_but_trend_is_newest_thirty(live: Live) -> None:
    async with live.maker() as db:
        oldest = _session(db, 0, kind="technical")
        _turn(db, oldest, 0, BANK["technical"][0], text="Typed response")
        for minute in range(1, 204):
            _session(db, minute)
        newest = _session(db, 204)
        _turn(db, newest, 0, text=_STAR, metrics=_FAST)
        _turn(db, newest, 2, text="I improved the pipeline.", metrics=_SILENT)
        _turn(db, newest, 4)
        _turn(db, newest, 5, text="Thank you", kind="closing")
        active = _session(db, 205, state="active")
        _turn(db, active, 0, text=_STAR, metrics=_GOOD)
        _session(db, 206, state="paused")
        await db.commit()

    data = await _analytics(live)
    assert (data.sessions, data.answers) == (205, 3)
    assert len(data.trend) == 30
    assert [point.finished_at for point in data.trend] == [
        T0 + timedelta(minutes=minute) for minute in range(175, 205)
    ]
    point = data.trend[-1]
    assert point.session_id == newest.id
    assert point.answers == 2
    assert point.words_per_minute == 220 and point.fillers_per_100_words == 4.5
    assert point.star_complete_share == 0.5
    assert point.answered_share == 0.667
    behavioral, technical = data.by_type
    assert (behavioral.interview_type, behavioral.sessions, behavioral.answers) == (
        "behavioral",
        204,
        2,
    )
    assert behavioral.answered_share == point.answered_share
    assert (technical.interview_type, technical.sessions, technical.answers) == ("technical", 1, 1)
    assert technical.words_per_minute is None and technical.fillers_per_100_words is None


async def test_weakness_threshold_units_and_learning_match(live: Live) -> None:
    async with live.maker() as db:
        row = _session(db, 0)
        for index in range(4):
            _turn(db, row, 2 * index, text="I improved it.", metrics=_FAST)
        _turn(db, row, 8, kind="closing", text="No further questions")
        await db.commit()
    assert (await _analytics(live)).weakest == ()
    assert await _learning(live) == LearningPlan(note=insights.TOO_LITTLE_HISTORY)

    async with live.maker() as db:
        additional = _session(db, 1)
        _turn(db, additional, 0, text=_STAR, metrics=_FAST)
        await db.commit()
    weakest = (await _analytics(live)).weakest
    assert [(w.category, w.value, w.over_answers) for w in weakest] == [
        ("pace", 220, 5),
        ("fillers", 4.5, 5),
        ("star", 0.2, 5),
    ]
    plan = await _learning(live)
    assert tuple(area.weakness for area in plan.focus) == weakest
    assert plan.note is None
    assert all(1 <= len(area.practice) <= 5 and area.guidance for area in plan.focus)


async def test_clean_history_has_no_insufficient_history_note(live: Live) -> None:
    async with live.maker() as db:
        row = _session(db, 0)
        for index in range(5):
            _turn(db, row, 2 * index, text=_STAR, metrics=_GOOD)
        await db.commit()
    assert (await _analytics(live)).weakest == ()
    assert await _learning(live) == LearningPlan()


async def test_bank_filters_pages_and_counts_only_answered_bank_questions(live: Live) -> None:
    async with live.maker() as db:
        _turn(db, _session(db, 0), 0, text="Answered once")
        _turn(db, _session(db, 1), 0, text="Answered twice")
        _turn(db, _session(db, 2), 0)
        _turn(db, _session(db, 3), 0, source="plan", text="Private fixture")
        await db.commit()

    bank = "/interview/questions"
    filter_params = {
        "type": "behavioral",
        "topic": _STORY.topic.upper(),
        "difficulty": _STORY.difficulty,
        "q": _STORY.text,
    }
    response = await live.client.get(bank, params=filter_params)
    assert response.status_code == 200
    page = response.json()
    assert page["total"] == 1
    question = page["items"][0]
    assert (question["key"], question["times_answered"]) == (_STORY.key, 2)
    assert datetime.fromisoformat(question["last_answered_at"]) == T0 + timedelta(minutes=1)
    assert "Private fixture" not in response.text
    first = (await live.client.get(bank, params={"type": "behavioral", "limit": 1})).json()
    second = (
        await live.client.get(bank, params={"type": "behavioral", "limit": 1, "offset": 1})
    ).json()
    assert first["total"] == second["total"] == len(BANK["behavioral"])
    assert first["items"][0]["key"] == BANK["behavioral"][0].key
    assert second["items"][0]["key"] == BANK["behavioral"][1].key
    invalid = await live.client.get(bank, params={"limit": 101})
    assert invalid.status_code == 400 and error_code(invalid) == "invalid_request"


def test_practice_suggestions_put_never_answered_before_oldest_answers() -> None:
    stories = [question for _, question in BANK_BY_KEY.values() if question.style == "story"]
    answered = {
        question.key: (1, T0 + timedelta(minutes=index))
        for index, question in enumerate(reversed(stories[2:]))
    }
    practice = insights._practice_for("star", answered)
    assert [question.key for question in practice] == [
        question.key for question in [*stories[:2], *reversed(stories[-3:])]
    ]
    assert [question.last_answered_at for question in practice] == [
        None,
        None,
        T0,
        T0 + timedelta(minutes=1),
        T0 + timedelta(minutes=2),
    ]


async def test_mock_personalization_starts_at_five_answers_and_keeps_bank_keys(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden() -> None:
        pytest.fail("Personalization tried to construct a provider")

    monkeypatch.setattr(engine, "kaggle_provider", forbidden)

    async def memory_of(session_id: str) -> dict[str, Any]:
        async with live.maker() as db:
            row = await store.get_session(db, uuid.UUID(session_id))
            assert row is not None
            return row.memory

    async with live.maker() as db:
        history = _session(db, -2)
        for i in range(4):
            _turn(db, history, i * 2, text=_STAR, metrics=_FAST)
        await db.commit()
    before = await create(live)
    assert insights.PERSONALIZED_KEY not in await memory_of(before["id"])

    async with live.maker() as db:
        history = _session(db, -1)
        _turn(db, history, 0, text=_STAR, metrics=_FAST)
        await db.commit()
    after = await create(live)
    keys = (await memory_of(after["id"]))[insights.PERSONALIZED_KEY]
    assert len(keys) == len(set(keys)) == 3
    assert all(BANK_BY_KEY[key][0] == "behavioral" for key in keys)
    assert _STORY.key not in keys
    assert insights.PERSONALIZED_KEY not in await memory_of(before["id"])
    guided = await create(live, mode="guided")
    assert insights.PERSONALIZED_KEY not in await memory_of(guided["id"])
    salary = await create(live, interview_type="salary_negotiation")
    assert insights.PERSONALIZED_KEY not in await memory_of(salary["id"])

    started = await live.client.post(f"{BASE}/sessions/{after['id']}/start")
    assert started.status_code == 200, started.text
    first = await next_turn(live, after["id"])
    saved = await finalize(live, after["id"], first["seq"], strong(first["text"]))
    assert saved.status_code == 200, saved.text
    second = await next_turn(live, after["id"])
    assert second["question_key"] in keys and second["source"] == "bank"

    practice = await live.client.post(f"{BASE}/practice", json={"question_keys": [_STORY.key]})
    assert practice.status_code == 201, practice.text
    practice_id = practice.json()["id"]
    assert await memory_of(practice_id) == {"practice": [_STORY.key]}
    assert (await next_turn(live, practice_id))["question_key"] == _STORY.key


async def test_practice_starts_active_and_uses_exact_order_and_local_followups(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Practice tried to resolve a personal question or provider")

    monkeypatch.setattr(engine, "kaggle_provider", forbidden)
    monkeypatch.setattr(posting, "prepare", forbidden)
    monkeypatch.setattr(interview_live, "_personal_questions", forbidden)
    keys = [_STORY.key, BANK["technical"][0].key, _STORY.key]
    response = await live.client.post(
        f"{BASE}/practice",
        json={"question_keys": keys, "difficulty": "hard", "duration_minutes": 10},
    )
    assert response.status_code == 201, response.text
    session = SessionView.model_validate(response.json())
    assert session.state == "active" and session.started_at == T0
    assert session.config.remote_ai is False and session.current_difficulty == "hard"
    assert session.remaining_s == 600
    assert session.config.interview_type == "behavioral"

    session_id = str(session.id)
    for index, key in enumerate(keys):
        question = await next_turn(live, session_id)
        assert question["question_key"] == key and question["kind"] == "question"
        text = "It worked." if index == 0 else _STAR
        assert (await finalize(live, session_id, question["seq"], text)).status_code == 200
        following = await next_turn(live, session_id)
        if index == 0:
            assert following["kind"] == "followup"
        if following["kind"] == "followup":
            assert following["question_key"] == f"{key}:followup"
            assert following["source"] == "bank"
            assert (await finalize(live, session_id, following["seq"], _STAR)).status_code == 200
    assert (await next_turn(live, session_id))["kind"] == "closing"


@pytest.mark.parametrize(
    "body",
    [
        {"question_keys": [_STORY.key, "missing"]},
        {"question_keys": []},
        {"question_keys": [_STORY.key] * 11},
        {"question_keys": [_STORY.key], "remote_ai": True},
    ],
)
async def test_practice_refuses_invalid_requests(live: Live, body: dict[str, Any]) -> None:
    response = await live.client.post(f"{BASE}/practice", json=body)
    assert response.status_code == 400 and error_code(response) == "invalid_request"
    assert "missing" not in response.text


async def test_insights_are_behind_the_app_local_guard() -> None:
    async with AsyncClient(
        transport=ASGITransport(app=app, client=("192.0.2.20", 12345)),
        base_url="http://127.0.0.1:8000",
    ) as client:
        for path in ("analytics", "questions", "learning"):
            assert (await client.get(f"/interview/{path}")).status_code == 401
        assert (
            await client.post(f"{BASE}/practice", json={"question_keys": [_STORY.key]})
        ).status_code == 401


def test_importing_insights_personalization_and_company_loads_no_provider() -> None:
    child = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import apps.api.routers.interview_insights; "
            "from packages.interview.live import company, insights, posting; "
            "assert not any(name == 'packages.llm' or name.startswith('packages.llm.') "
            "for name in sys.modules), [name for name in sys.modules if 'llm' in name]",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert child.returncode == 0, child.stderr
