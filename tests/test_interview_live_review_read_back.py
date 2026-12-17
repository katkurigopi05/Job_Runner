"""Review 66, finding 1 (brief 67): a model note is checked when read back, not only when
written.

An older build stored a note as its vetted phrase followed by "Answer excerpt:
“…”". The draft schema gates only new replies, so such a note, in a test,
scratch or restored database, still reached the report, the transcript and a
re-approval's response. Reading back now keeps the phrase and drops the rest
(`vetted.read_back`), and a cached report whose notes change is rebuilt. The
stored turn is not migrated (the lead's decision: live interview data never
reached the owner's database); every read drops the excerpt.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest
import sqlalchemy as sa
from httpx import AsyncClient

from packages.core.models_interview_live import InterviewLiveSession, InterviewLiveTurn
from packages.interview.live import engine, store, vetted
from packages.interview.live.contracts import EvaluationNote
from tests.interview_live_review_support import DEPTH, finished, model_reply, ticked, use_contacts
from tests.interview_live_support import BASE, ScriptedProvider, open_live

PAY = "My target total annual package is negotiable."
EXCERPT = f"{DEPTH['detail']} Answer excerpt: “{PAY}”"
LEGACY = {"source": "model", "category": "depth", "status": "warn", "detail": EXCERPT}


def _note(**fields: str) -> EvaluationNote:
    return EvaluationNote.model_validate({**LEGACY, **fields})


# --------------------------------------------------------------------------
# The rule
# --------------------------------------------------------------------------


def test_an_old_note_keeps_its_vetted_phrase_and_nothing_after_it():
    assert vetted.read_back(_note()) == _note(detail=DEPTH["detail"])


@pytest.mark.parametrize(
    "fields",
    [
        {"detail": f"I hold a Blue Card. {DEPTH['detail']}"},  # the phrase is not first
        {"detail": f"{DEPTH['detail']}Answer excerpt: “{PAY}”"},  # not a whole phrase
        {"detail": PAY},  # no phrase at all
        {"status": "pass"},  # a phrase from another status
        {"category": "salary"},  # a category with no phrases
        {"category": "outline", "status": "pass", "detail": vetted.OUTLINES[0]},  # never pass
    ],
)
def test_a_model_note_with_no_vetted_phrase_first_is_dropped(fields):
    assert vetted.read_back(_note(**fields)) is None


@pytest.mark.parametrize("source", ["measured", "rules"])
def test_this_machine_s_own_notes_pass_unchanged(source):
    note = _note(source=source, category="conciseness", status="warn", detail=f"Note: {PAY}")
    assert vetted.read_back(note) == note


def test_a_reply_must_give_the_phrase_exactly():
    assert vetted.phrase("depth", "warn", f"  {DEPTH['detail']} ") == DEPTH["detail"]
    assert vetted.phrase("depth", "warn", EXCERPT) is None  # reading back is the lenient side


def test_every_turn_read_goes_through_the_rule():
    """`store.notes_of` feeds the transcript, the rebuilt report and the planner's history."""
    measured = {"source": "measured", "category": "pace", "status": "pass", "detail": "Even."}
    stray = {**LEGACY, "detail": "Invented praise."}
    assert store.notes_of([measured, LEGACY, stray]) == (
        EvaluationNote.model_validate(measured),
        _note(detail=DEPTH["detail"]),
    )


# --------------------------------------------------------------------------
# codex-2's repro: an old note seeded on the marked test database
# --------------------------------------------------------------------------


async def _seed(live: Any, session_id: str, answer_id: str, *, cached: bool) -> None:
    """The old build's note on the answer's turn, and in the cached report or none."""
    report = (await live.client.get(f"{BASE}/sessions/{session_id}/report")).json()
    for question in report["questions"]:
        if question["answer"] == PAY:
            question["notes"].append(LEGACY)
    report["used_remote_ai"] = True
    async with live.maker() as db:
        turn = await db.scalar(
            sa.select(InterviewLiveTurn).where(InterviewLiveTurn.answer_id == UUID(answer_id))
        )
        row = await db.get(InterviewLiveSession, UUID(session_id))
        assert turn is not None and row is not None
        turn.notes = [*turn.notes, LEGACY]
        row.report = report if cached else None
        await db.commit()


async def _stored(live: Any, session_id: str) -> tuple[str, str]:
    async with live.maker() as db:
        report = await db.scalar(
            sa.text("SELECT report::text FROM interview_live_sessions WHERE id = :id"),
            {"id": session_id},
        )
        notes = await db.scalar(
            sa.text(
                "SELECT notes::text FROM interview_live_turns "
                "WHERE session_id = :id AND role = 'candidate'"
            ),
            {"id": session_id},
        )
    return report or "", notes


def _model_notes(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [n for q in report["questions"] for n in q["notes"] if n["source"] == "model"]


@pytest.mark.parametrize("cached", [True, False])
async def test_postgres_an_old_excerpt_appears_nowhere(
    client: AsyncClient, committing_sessionmaker: Any, monkeypatch, cached
):
    use_contacts(monkeypatch)
    provider = ScriptedProvider(model_reply(DEPTH))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    async with open_live(client, committing_sessionmaker) as live:
        session_id, (answer_id,) = await finished(live, PAY)
        await _seed(live, session_id, answer_id, cached=cached)
        session = f"{BASE}/sessions/{session_id}"

        report = await client.get(f"{session}/report")
        transcript = await client.get(session)
        path = f"{session}/review"
        [item] = (await client.get(f"{path}/preview")).json()["items"]
        again = await client.post(path, json=ticked((answer_id, item["revision"])))

        for response in (report, transcript, again):
            assert response.status_code == 200, response.text
            assert "Answer excerpt" not in response.text
        reduced = {**LEGACY, "detail": DEPTH["detail"]}
        assert _model_notes(report.json()) == [reduced]
        assert _model_notes(again.json()["report"]) == [reduced]
        [answer] = [t for t in transcript.json()["turns"] if t.get("answer_id") == answer_id]
        assert [n for n in answer["notes"] if n["source"] == "model"] == [reduced]
        assert answer["text"] == PAY  # the owner's own words are kept
        assert again.json()["skipped"] == [{"answer_id": answer_id, "reason": "already_reviewed"}]
        assert provider.prompts == []
        stored_report, stored_notes = await _stored(live, session_id)
        assert "Answer excerpt" not in stored_report  # rebuilt, and stored
        assert "Answer excerpt" in stored_notes  # not migrated; never read back


async def test_postgres_a_review_that_sends_nothing_stores_the_rebuilt_report(
    client: AsyncClient, committing_sessionmaker: Any, monkeypatch
):
    """Review 72, note 2 (brief 75): a re-approval with every answer skipped rebuilds a
    stale cached report, and stores it, so the next read does not rebuild it again."""
    use_contacts(monkeypatch)
    provider = ScriptedProvider(model_reply(DEPTH))
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)
    async with open_live(client, committing_sessionmaker) as live:
        session_id, (answer_id,) = await finished(live, PAY)
        await _seed(live, session_id, answer_id, cached=True)
        path = f"{BASE}/sessions/{session_id}/review"
        [item] = (await client.get(f"{path}/preview")).json()["items"]
        before, _ = await _stored(live, session_id)

        again = await client.post(path, json=ticked((answer_id, item["revision"])))

        assert again.status_code == 200, again.text
        assert again.json()["skipped"] == [{"answer_id": answer_id, "reason": "already_reviewed"}]
        assert provider.prompts == []
        assert "Answer excerpt" in before  # the preview stores nothing
        stored, _ = await _stored(live, session_id)
        assert "Answer excerpt" not in stored
        assert json.loads(stored) == again.json()["report"]


async def test_postgres_a_clean_cached_report_is_not_rebuilt(
    client: AsyncClient, committing_sessionmaker: Any
):
    async with open_live(client, committing_sessionmaker) as live:
        session_id, _ = await finished(live, "I compared two queue designs.")
        session = f"{BASE}/sessions/{session_id}"
        first = (await client.get(f"{session}/report")).json()
        marked = {**first, "next_steps": [*first["next_steps"]]}
        marked["next_steps"].append(
            {"source": "rules", "category": "pace", "status": "warn", "detail": "Kept as stored."}
        )
        async with live.maker() as db:
            row = await db.get(InterviewLiveSession, UUID(session_id))
            assert row is not None
            row.report = marked
            await db.commit()

        again = await client.get(f"{session}/report")

        assert again.json() == json.loads(json.dumps(marked))  # served as stored
