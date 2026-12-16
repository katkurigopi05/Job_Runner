"""The live interview's routes and tables, through the real app and the test database.

The transcriber and the clock are dependencies, replaced here: a fake that
returns a fixed `FinalTranscript` (or None, for a typed answer) and a clock
the test moves instead of sleeping. No test reaches a model: the remote
follow-up runs against a scripted provider, or one that fails if called.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
import pytest_asyncio
import structlog
from httpx import AsyncClient

from packages.interview.live import engine
from packages.interview.live.contracts import DeliveryMetrics, FinalTranscript, Word
from packages.llm.provider import LLMError
from tests.interview_live_support import (
    BASE,
    SECRET_RESUME_LINE,
    Live,
    ScriptedProvider,
    count_turns,
    create,
    error_code,
    finalize,
    next_turn,
    open_live,
    owner_material,
    session_view,
    started,
    strong,
)


@pytest_asyncio.fixture
async def live(client: AsyncClient, committing_sessionmaker: Any):
    async with open_live(client, committing_sessionmaker) as opened:
        yield opened


# --------------------------------------------------------------------------
# State edges, idempotent actions, the clock
# --------------------------------------------------------------------------


async def test_a_session_runs_through_every_good_edge(live: Live) -> None:
    created = await create(live, duration_minutes=15, interviewer="friendly")
    assert created["state"] == "created"
    assert created["remaining_s"] == 900
    assert created["current_difficulty"] == "medium"
    session_id = created["id"]

    for action, state in [("start", "active"), ("pause", "paused"), ("resume", "active")]:
        response = await live.client.post(f"{BASE}/sessions/{session_id}/{action}")
        assert response.status_code == 200, response.text
        assert response.json()["state"] == state

    finished = await live.client.post(f"{BASE}/sessions/{session_id}/finish")
    assert finished.json()["state"] == "completed"
    assert finished.json()["finished_at"] is not None


@pytest.mark.parametrize(
    ("setup", "action"),
    [
        ((), "pause"),
        ((), "resume"),
        ((), "finish"),
        (("start", "pause"), "start"),
        (("start", "finish"), "start"),
        (("start", "finish"), "pause"),
        (("start", "finish"), "resume"),
    ],
)
async def test_a_bad_edge_is_invalid_state(live: Live, setup: tuple[str, ...], action: str) -> None:
    session_id = (await create(live))["id"]
    for step in setup:
        await live.client.post(f"{BASE}/sessions/{session_id}/{step}")

    response = await live.client.post(f"{BASE}/sessions/{session_id}/{action}")

    assert response.status_code == 409
    assert error_code(response) == "invalid_state"


@pytest.mark.parametrize(
    ("setup", "action"),
    [
        (("start",), "start"),
        (("start",), "resume"),
        (("start", "pause"), "pause"),
        (("start", "finish"), "finish"),
    ],
)
async def test_an_action_on_the_same_state_returns_the_session_unchanged(
    live: Live, setup: tuple[str, ...], action: str
) -> None:
    session_id = (await create(live))["id"]
    for step in setup:
        await live.client.post(f"{BASE}/sessions/{session_id}/{step}")
    before = await session_view(live, session_id)

    response = await live.client.post(f"{BASE}/sessions/{session_id}/{action}")

    assert response.status_code == 200
    assert response.json() == before


async def test_an_unknown_action_is_refused(live: Live) -> None:
    session_id = (await create(live))["id"]

    response = await live.client.post(f"{BASE}/sessions/{session_id}/explode")

    assert response.status_code == 400
    assert error_code(response) == "invalid_request"


async def test_paused_time_is_not_counted(live: Live) -> None:
    session_id = await started(live, duration_minutes=30)
    live.clock.advance(120)
    assert (await session_view(live, session_id))["elapsed_s"] == 120

    await live.client.post(f"{BASE}/sessions/{session_id}/pause")
    live.clock.advance(600)
    paused = await session_view(live, session_id)
    assert paused["elapsed_s"] == 120
    assert paused["remaining_s"] == 30 * 60 - 120

    await live.client.post(f"{BASE}/sessions/{session_id}/resume")
    live.clock.advance(30)
    assert (await session_view(live, session_id))["elapsed_s"] == 150


async def test_time_running_out_finishes_the_session_on_the_next_request(live: Live) -> None:
    session_id = await started(live, duration_minutes=5)
    live.clock.advance(301)

    refused = await live.client.post(f"{BASE}/sessions/{session_id}/next")
    view = await session_view(live, session_id)
    report = await live.client.get(f"{BASE}/sessions/{session_id}/report")

    assert refused.status_code == 409 and error_code(refused) == "invalid_state"
    assert view["state"] == "completed"
    assert view["elapsed_s"] == 300 and view["remaining_s"] == 0
    assert report.status_code == 200


async def test_under_ninety_seconds_next_is_the_closing_and_its_answer_finishes(
    live: Live,
) -> None:
    session_id = await started(live, duration_minutes=5)
    live.clock.advance(211)

    closing = await next_turn(live, session_id)
    answered = await finalize(live, session_id, closing["seq"], "Thank you, no questions.")
    view = await session_view(live, session_id)

    assert closing["kind"] == "closing" and closing["question_key"] == "closing"
    assert answered.status_code == 200
    assert view["state"] == "completed"


async def test_an_answer_finished_as_time_runs_out_is_kept(live: Live) -> None:
    session_id = await started(live, duration_minutes=5)
    question = await next_turn(live, session_id)
    live.clock.advance(400)

    answered = await finalize(live, session_id, question["seq"], "I would start with a cache.")
    view = await session_view(live, session_id)

    assert answered.status_code == 200
    assert view["state"] == "completed"
    assert [t.get("answer_id") is not None for t in view["turns"]] == [False, True]


# --------------------------------------------------------------------------
# next
# --------------------------------------------------------------------------


async def test_next_returns_the_unanswered_turn_again(live: Live) -> None:
    session_id = await started(live)

    first = await next_turn(live, session_id)
    again = await next_turn(live, session_id)

    assert again == first
    assert await count_turns(live, session_id) == 1


async def test_next_needs_an_active_session(live: Live) -> None:
    session_id = (await create(live))["id"]

    refused = await live.client.post(f"{BASE}/sessions/{session_id}/next")
    unknown = await live.client.post(f"{BASE}/sessions/{uuid.uuid4()}/next")

    assert refused.status_code == 409 and error_code(refused) == "invalid_state"
    assert unknown.status_code == 404 and error_code(unknown) == "not_found"


async def test_a_short_answer_gets_one_followup_then_a_new_question(live: Live) -> None:
    session_id = await started(live)
    first = await next_turn(live, session_id)
    await finalize(live, session_id, first["seq"], "I like building things.")

    followup = await next_turn(live, session_id)
    await finalize(live, session_id, followup["seq"], "Mostly backend work.")
    after = await next_turn(live, session_id)

    assert followup["kind"] == "followup"
    assert followup["question_key"] == f"{first['question_key']}:followup"
    assert followup["source"] == "bank"
    assert after["kind"] == "question" and after["question_key"] != first["question_key"]


async def test_questions_are_not_repeated_in_a_session(live: Live) -> None:
    session_id = await started(live, duration_minutes=60)
    keys = []
    for _ in range(6):
        turn = await next_turn(live, session_id)
        keys.append(turn["question_key"])
        response = await finalize(live, session_id, turn["seq"], strong(turn["text"]))
        assert response.status_code == 200, response.text

    assert len(keys) == len(set(keys))


async def test_the_last_sessions_questions_are_kept_out_of_the_next(live: Live) -> None:
    first_session = await started(live)
    second_session = await started(live)
    other_type = await started(live, interview_type="technical")

    first = await next_turn(live, first_session)
    live.clock.advance(1)
    second = await next_turn(live, second_session)
    technical = await next_turn(live, other_type)

    assert first["question_key"] == "beh-intro-01"
    assert second["question_key"] != first["question_key"]
    assert technical["question_key"] == "tech-intro-01", "only the same type is kept out"


async def test_two_strong_answers_step_up_and_two_weak_ones_step_down(live: Live) -> None:
    rising = await started(live)
    for _ in range(2):
        turn = await next_turn(live, rising)
        await finalize(live, rising, turn["seq"], strong(turn["text"]))
    weak = await started(live)
    for _ in range(2):
        turn = await next_turn(live, weak)
        await finalize(live, weak, turn["seq"], "No idea.")
    fixed = await started(live, difficulty="easy")
    for _ in range(2):
        turn = await next_turn(live, fixed)
        await finalize(live, fixed, turn["seq"], strong(turn["text"]))

    assert (await session_view(live, rising))["current_difficulty"] == "hard"
    assert (await session_view(live, weak))["current_difficulty"] == "easy"
    assert (await session_view(live, fixed))["current_difficulty"] == "easy"


# --------------------------------------------------------------------------
# finalize
# --------------------------------------------------------------------------


async def test_a_typed_answer_is_kept_without_delivery_metrics(live: Live) -> None:
    session_id = await started(live)
    question = await next_turn(live, session_id)

    response = await finalize(live, session_id, question["seq"], "  I build data tools.  ")

    body = response.json()
    assert response.status_code == 200, response.text
    assert body["text"] == "I build data tools."
    assert body["metrics"]["duration_s"] == 0 and body["metrics"]["words"] == 4
    assert body["corrected"] is False
    assert {(n["source"], n["category"], n["status"]) for n in body["notes"]} >= {
        ("measured", "delivery", "not_measured"),
        ("rules", "conciseness", "flag"),
    }


async def test_a_spoken_answer_keeps_its_words_and_measured_notes(live: Live) -> None:
    session_id = await started(live)
    question = await next_turn(live, session_id)
    answer_id = uuid.uuid4()
    live.transcriber.finals[answer_id] = FinalTranscript(
        text="I started at a small agency and moved into platform work.",
        words=(Word(word="I", start=0.0, end=0.2),),
        metrics=DeliveryMetrics(duration_s=80, words=270, words_per_minute=202.5, volume="ok"),
    )

    body = (await finalize(live, session_id, question["seq"], answer_id=answer_id)).json()

    assert body["words"] == [{"word": "I", "start": 0.0, "end": 0.2, "probability": None}]
    assert body["metrics"]["words_per_minute"] == 202.5
    assert {n["category"]: n["status"] for n in body["notes"]}["pace"] == "flag"


async def test_typed_text_over_audio_keeps_the_audio_metrics(live: Live) -> None:
    session_id = await started(live)
    question = await next_turn(live, session_id)
    answer_id = uuid.uuid4()
    metrics = DeliveryMetrics(duration_s=70, words=160, words_per_minute=137.0)
    live.transcriber.finals[answer_id] = FinalTranscript(
        text="I start it a agency", metrics=metrics
    )

    body = (
        await finalize(live, session_id, question["seq"], "I started at an agency.", answer_id)
    ).json()

    assert body["text"] == "I started at an agency."
    assert body["corrected"] is True
    assert body["metrics"]["duration_s"] == 70


@pytest.mark.parametrize("heard", [None, ""])
async def test_an_answer_with_nothing_heard_or_typed_is_refused(
    live: Live, heard: str | None
) -> None:
    session_id = await started(live)
    question = await next_turn(live, session_id)
    answer_id = uuid.uuid4()
    if heard is not None:
        live.transcriber.finals[answer_id] = FinalTranscript(
            text=heard, metrics=DeliveryMetrics(duration_s=3, words=0)
        )

    response = await finalize(live, session_id, question["seq"], answer_id=answer_id)

    assert response.status_code == 400 and error_code(response) == "invalid_request"


async def test_finalize_twice_returns_the_stored_turn(live: Live) -> None:
    session_id = await started(live)
    question = await next_turn(live, session_id)
    answer_id = uuid.uuid4()

    first = await finalize(live, session_id, question["seq"], "I build things.", answer_id)
    second = await finalize(live, session_id, question["seq"], "Something else.", answer_id)

    assert second.status_code == 200
    assert second.json() == first.json()
    assert live.transcriber.finalized == [(uuid.UUID(session_id), answer_id)]
    assert await count_turns(live, session_id) == 2


async def test_a_failed_transcription_saves_no_turn_and_can_be_retried(live: Live) -> None:
    session_id = await started(live)
    question = await next_turn(live, session_id)
    answer_id = uuid.uuid4()
    live.transcriber.finals[answer_id] = FinalTranscript(
        text="I build data tools for analysts.", metrics=DeliveryMetrics(duration_s=4, words=6)
    )
    live.transcriber.failures = 1

    with structlog.testing.capture_logs() as logged:
        failed = await finalize(live, session_id, question["seq"], answer_id=answer_id)
    turns_after_failure = await count_turns(live, session_id)
    retried = await finalize(live, session_id, question["seq"], answer_id=answer_id)

    assert failed.status_code == 500 and error_code(failed) == "internal_error"
    assert "zebracornflakes" not in failed.text and "zebracornflakes" not in repr(logged)
    assert turns_after_failure == 1
    assert retried.status_code == 200
    assert retried.json()["text"] == "I build data tools for analysts."


async def test_a_duplicate_answer_id_is_refused(live: Live) -> None:
    session_id = await started(live)
    first = await next_turn(live, session_id)
    answer_id = uuid.uuid4()
    await finalize(live, session_id, first["seq"], strong(first["text"]), answer_id)
    second = await next_turn(live, session_id)

    reused = await finalize(live, session_id, second["seq"], "Again.", answer_id)
    twice = await finalize(live, session_id, first["seq"], "Another take.")
    unknown = await finalize(live, session_id, 77, "Nothing asked.")

    assert reused.status_code == 409 and error_code(reused) == "invalid_state"
    assert twice.status_code == 409 and error_code(twice) == "invalid_state"
    assert unknown.status_code == 400 and error_code(unknown) == "invalid_request"
    assert await count_turns(live, session_id) == 3


async def test_finalize_needs_an_active_session(live: Live) -> None:
    session_id = await started(live)
    question = await next_turn(live, session_id)
    await live.client.post(f"{BASE}/sessions/{session_id}/pause")

    response = await finalize(live, session_id, question["seq"], "Paused answer.")

    assert response.status_code == 409 and error_code(response) == "invalid_state"


# --------------------------------------------------------------------------
# Corrections, the report, checkpoints, deletion, pagination
# --------------------------------------------------------------------------


async def test_a_correction_keeps_measured_notes_and_rereads_the_rules(live: Live) -> None:
    session_id = await started(live)
    question = await next_turn(live, session_id)
    answer = (await finalize(live, session_id, question["seq"], "Short.")).json()

    response = await live.client.patch(
        f"{BASE}/sessions/{session_id}/turns/{answer['seq']}",
        json={"text": strong(question["text"])},
    )
    interviewer = await live.client.patch(
        f"{BASE}/sessions/{session_id}/turns/{question['seq']}", json={"text": "x"}
    )
    missing = await live.client.patch(f"{BASE}/sessions/{session_id}/turns/99", json={"text": "x"})

    body = response.json()
    statuses = {n["category"]: n["status"] for n in body["notes"]}
    assert response.status_code == 200
    assert body["corrected"] is True
    assert body["metrics"] == answer["metrics"]
    assert statuses["conciseness"] == "pass" and statuses["delivery"] == "not_measured"
    assert interviewer.status_code == 400 and error_code(interviewer) == "invalid_request"
    assert missing.status_code == 404 and error_code(missing) == "not_found"


async def test_the_report_waits_for_the_finish_and_follows_a_correction(live: Live) -> None:
    session_id = await started(live)
    question = await next_turn(live, session_id)
    answer = (await finalize(live, session_id, question["seq"], "Short answer here.")).json()

    early = await live.client.get(f"{BASE}/sessions/{session_id}/report")
    await live.client.post(f"{BASE}/sessions/{session_id}/finish")
    report = (await live.client.get(f"{BASE}/sessions/{session_id}/report")).json()
    await live.client.patch(
        f"{BASE}/sessions/{session_id}/turns/{answer['seq']}", json={"text": "Corrected."}
    )
    corrected = (await live.client.get(f"{BASE}/sessions/{session_id}/report")).json()

    assert early.status_code == 409 and error_code(early) == "invalid_state"
    assert report["questions"][0]["question"] == question["text"]
    assert report["questions"][0]["answer"] == "Short answer here."
    assert report["totals"]["words"] == 3
    assert report["used_remote_ai"] is False
    assert corrected["questions"][0]["answer"] == "Corrected."


async def test_a_checkpoint_is_saved_for_recovery(live: Live) -> None:
    session_id = await started(live)
    answer_id = str(uuid.uuid4())

    saved = await live.client.put(
        f"{BASE}/sessions/{session_id}/checkpoint",
        json={"phase": "LISTENING", "open_answer_id": answer_id},
    )

    assert saved.status_code == 200
    assert (await session_view(live, session_id))["checkpoint"] == {
        "phase": "LISTENING",
        "open_answer_id": answer_id,
    }


async def test_delete_removes_the_turns_and_drops_buffered_audio(live: Live) -> None:
    session_id = await started(live)
    question = await next_turn(live, session_id)
    await finalize(live, session_id, question["seq"], "An answer.")
    open_answer = uuid.uuid4()
    await live.client.put(
        f"{BASE}/sessions/{session_id}/checkpoint",
        json={"phase": "LISTENING", "open_answer_id": str(open_answer)},
    )

    deleted = await live.client.delete(f"{BASE}/sessions/{session_id}")
    gone = await live.client.get(f"{BASE}/sessions/{session_id}")

    assert deleted.status_code == 204
    assert gone.status_code == 404
    assert await count_turns(live, session_id) == 0
    assert live.transcriber.discarded == [(uuid.UUID(session_id), open_answer)]


async def test_sessions_page_newest_first_by_cursor(live: Live) -> None:
    created = []
    for _ in range(5):
        live.clock.advance(60)
        created.append((await create(live))["id"])
    seen: list[str] = []
    cursor = None
    pages = 0
    while True:
        params = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        page = (await live.client.get(f"{BASE}/sessions", params=params)).json()
        seen.extend(item["id"] for item in page["items"])
        pages += 1
        cursor = page["next_cursor"]
        if cursor is None:
            break

    assert seen == list(reversed(created))
    assert pages == 3
    for bad in ({"cursor": "not-a-cursor"}, {"limit": 0}, {"limit": 101}):
        response = await live.client.get(f"{BASE}/sessions", params=bad)
        assert response.status_code == 400 and error_code(response) == "invalid_request"


async def test_a_summary_counts_questions_and_answers(live: Live) -> None:
    session_id = await started(live)
    question = await next_turn(live, session_id)
    await finalize(live, session_id, question["seq"], "An answer.")

    item = (await live.client.get(f"{BASE}/sessions")).json()["items"][0]

    assert item["id"] == session_id
    assert (item["questions"], item["answers"], item["duration_minutes"]) == (1, 1, 30)


async def test_an_unknown_session_is_not_found_everywhere(live: Live) -> None:
    unknown = uuid.uuid4()
    calls = [
        live.client.get(f"{BASE}/sessions/{unknown}"),
        live.client.delete(f"{BASE}/sessions/{unknown}"),
        live.client.get(f"{BASE}/sessions/{unknown}/report"),
        live.client.post(f"{BASE}/sessions/{unknown}/start"),
        live.client.put(f"{BASE}/sessions/{unknown}/checkpoint", json={"phase": "IDLE"}),
        live.client.patch(f"{BASE}/sessions/{unknown}/turns/0", json={"text": "x"}),
        finalize(live, str(unknown), 0, "x"),
    ]
    for call in calls:
        response = await call
        assert response.status_code == 404, response.text
        assert error_code(response) == "not_found"


async def test_a_reference_that_does_not_exist_is_refused(live: Live) -> None:
    missing = await live.client.post(
        f"{BASE}/sessions", json={"interview_type": "hr", "application_id": str(uuid.uuid4())}
    )
    short = await live.client.post(
        f"{BASE}/sessions", json={"interview_type": "hr", "duration_minutes": 3}
    )

    assert missing.status_code == 400 and "application" in missing.json()["error"]["message"]
    assert short.status_code == 400 and error_code(short) == "invalid_request"


async def test_readiness_reports_whisper_kaggle_and_the_disclosure(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def unconfigured() -> str:
        return "unconfigured"

    monkeypatch.setattr(engine, "kaggle_state", unconfigured)

    body = (await live.client.get(f"{BASE}/readiness")).json()

    assert body["whisper_model"] == "base.en" and body["whisper_loaded"] is False
    assert body["kaggle_state"] == "unconfigured" and body["remote_available"] is False
    assert any("résumé" in line for line in body["disclosure"]["never_sends"])


# --------------------------------------------------------------------------
# Personal sources: names and headings only
# --------------------------------------------------------------------------
async def test_plan_resume_and_project_questions_name_only_what_exists(live: Live) -> None:
    ids = await owner_material(live)
    deep_dive = await started(
        live, interview_type="project_deep_dive", resume_id=str(ids["resume"])
    )
    behavioral = await started(live, plan_id=str(ids["plan"]), resume_id=str(ids["resume"]))

    project = await next_turn(live, deep_dive)
    await finalize(live, behavioral, (await next_turn(live, behavioral))["seq"], strong("Path."))
    plan = await next_turn(live, behavioral)
    view = await session_view(live, deep_dive)

    assert project["source"] == "project" and "ledger-lens" in project["text"]
    assert plan["source"] == "plan" and "Postgres for the queue" in plan["text"]
    every_text = json.dumps([project, plan, view])
    assert SECRET_RESUME_LINE not in every_text
    assert "hidden-repo" not in every_text and "Quillfeather" not in every_text


async def test_salary_practice_reads_none_of_the_owners_material(live: Live) -> None:
    ids = await owner_material(live)
    session_id = await started(
        live,
        interview_type="salary_negotiation",
        application_id=str(ids["application"]),
        plan_id=str(ids["plan"]),
        resume_id=str(ids["resume"]),
    )

    sources = set()
    for _ in range(4):
        turn = await next_turn(live, session_id)
        sources.add(turn["source"])
        await finalize(live, session_id, turn["seq"], strong(turn["text"]))

    assert sources == {"bank"}


# --------------------------------------------------------------------------
# Remote AI: only with the owner's consent for the session
# --------------------------------------------------------------------------
async def _short_answer_then_next(live: Live, **config: Any) -> tuple[str, dict[str, Any]]:
    session_id = await started(live, **config)
    first = await next_turn(live, session_id)
    await finalize(live, session_id, first["seq"], "I enjoy puzzles and quiet focus.")
    return session_id, await next_turn(live, session_id)


async def test_without_consent_no_remote_provider_is_reached(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def refuse() -> Any:
        calls.append("called")
        raise AssertionError("a remote provider was reached without consent")

    monkeypatch.setattr(engine, "kaggle_provider", refuse)

    _, followup = await _short_answer_then_next(live, remote_ai=False)

    assert followup["kind"] == "followup" and followup["source"] == "bank"
    assert calls == []


async def test_with_consent_the_scripted_followup_is_used_and_only_text_is_sent(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = await owner_material(live)
    provider = ScriptedProvider('{"question": "Which puzzle did you solve most recently?"}')
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    session_id, followup = await _short_answer_then_next(
        live, remote_ai=True, resume_id=str(ids["resume"])
    )
    await live.client.post(f"{BASE}/sessions/{session_id}/finish")
    report = (await live.client.get(f"{BASE}/sessions/{session_id}/report")).json()

    assert followup["source"] == "model"
    assert followup["text"].endswith("Which puzzle did you solve most recently?")
    assert len(provider.prompts) == 1
    system, user = provider.prompts[0]
    sent = json.loads(user)
    assert set(sent) == {"interviewer_style", "focus", "question", "answer"}
    assert sent["answer"] == "I enjoy puzzles and quiet focus."
    assert SECRET_RESUME_LINE not in system + user
    assert report["used_remote_ai"] is True


async def test_a_pause_during_a_remote_followup_keeps_it_as_the_pending_turn(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    session_id = await started(live, remote_ai=True)
    first = await next_turn(live, session_id)
    await finalize(live, session_id, first["seq"], "I enjoy puzzles and quiet focus.")

    class PausingProvider(ScriptedProvider):
        async def complete(self, system: str, user: str, **kwargs: Any) -> str:
            paused = await live.client.post(f"{BASE}/sessions/{session_id}/pause")
            assert paused.json()["state"] == "paused"
            return await super().complete(system, user, **kwargs)

    provider = PausingProvider('{"question": "Which puzzle did you solve most recently?"}')
    monkeypatch.setattr(engine, "kaggle_provider", lambda: provider)

    followup = await next_turn(live, session_id)
    await live.client.post(f"{BASE}/sessions/{session_id}/resume")
    again = await next_turn(live, session_id)

    assert followup["source"] == "model"
    assert again == followup
    assert len(provider.prompts) == 1


async def test_a_remote_failure_falls_back_to_the_template_and_says_so(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engine, "kaggle_provider", lambda: ScriptedProvider(LLMError("down")))

    session_id, followup = await _short_answer_then_next(live, remote_ai=True)
    await live.client.post(f"{BASE}/sessions/{session_id}/finish")
    report = (await live.client.get(f"{BASE}/sessions/{session_id}/report")).json()

    assert followup["source"] == "bank"
    notes = report["questions"][1]["notes"]
    assert [n["category"] for n in notes] == ["remote_followup"]
    assert "LLMError" in notes[0]["detail"]
    assert report["used_remote_ai"] is False


# --------------------------------------------------------------------------
# Privacy: no audio column, no transcript in the logs
# --------------------------------------------------------------------------


async def test_logs_carry_lengths_never_the_transcript(live: Live) -> None:
    session_id = await started(live)
    question = await next_turn(live, session_id)
    answer_id = uuid.uuid4()
    live.transcriber.finals[answer_id] = FinalTranscript(
        text="zebracornflakes heard aloud", metrics=DeliveryMetrics(duration_s=5, words=3)
    )

    with structlog.testing.capture_logs() as logged:
        answer = (await finalize(live, session_id, question["seq"], answer_id=answer_id)).json()
        await live.client.patch(
            f"{BASE}/sessions/{session_id}/turns/{answer['seq']}",
            json={"text": "quokkamarmalade typed fix"},
        )

    rendered = repr(logged)
    assert "zebracornflakes" not in rendered and "quokkamarmalade" not in rendered
    answered = next(e for e in logged if e["event"] == "interview_live_answer")
    assert answered["chars"] == len("zebracornflakes heard aloud")
