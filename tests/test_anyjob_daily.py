"""A daily practice: three cold questions, help once, and a date to come back."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import date, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest

from apps.api.main import app
from packages.core.config import get_settings
from packages.core.storage import LocalStorage
from packages.interview.anyjob import practice_records
from packages.interview.anyjob import sessions as rules
from packages.interview.anyjob.contracts import JobChoice
from packages.interview.anyjob.daily import DailyProgress, daily_snapshot, next_practice
from packages.interview.anyjob.export import InterviewerExportTurn
from packages.interview.anyjob.memory import job_key, remember
from tests.test_anyjob_memory import SKILLS, job, lesson, skill
from tests.test_anyjob_tutor import Tutor, said, verdict

MEMORY = "/interview/any-job/memory"
START = DailyProgress(("s1", "s2", "s3"))


def walk(*shown: str) -> DailyProgress:
    progress = START
    for one in shown:
        progress = progress.after(one)
    return progress


@pytest.mark.parametrize(
    ("shown", "step", "skill_id"),
    [
        ((), "transfer", "s1"),
        (("yes",), "transfer", "s2"),
        (("partly",), "hint", "s1"),
        (("no",), "example", "s1"),
        (("partly", "no"), "transfer", "s2"),
        (("no", "yes"), "transfer", "s2"),
        (("yes", "yes", "yes"), "close", None),
        (("no", "no", "no", "no", "no", "no"), "close", None),
    ],
)
def test_each_question_is_cold_and_helped_once(shown, step, skill_id):
    progress = walk(*shown)
    assert (progress.step, progress.skill_id) == (step, skill_id)


@pytest.mark.parametrize(
    ("shown", "result"),
    [(("yes",), "without_help"), (("no", "yes"), "with_help"), (("partly", "partly"), "not_yet")],
)
def test_help_is_never_counted_as_doing_it_alone(shown, result):
    assert [one.result for one in walk(*shown).outcomes] == [result]


def test_the_time_running_out_closes_the_practice():
    assert START.after("no", is_time_up=True).step == "close"


@pytest.fixture
def storage(tmp_path) -> LocalStorage:
    return LocalStorage(tmp_path)


@pytest.fixture
def tutor() -> Tutor:
    return Tutor()


@pytest.fixture
def sessions(tutor, storage) -> rules.Sessions:
    @asynccontextmanager
    async def opened():
        yield tutor

    return rules.Sessions(opened, storage=storage)


@pytest.fixture
async def client(sessions):
    app.dependency_overrides[rules.get_sessions] = lambda: sessions
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as opened:
        yield opened
    app.dependency_overrides.pop(rules.get_sessions)


def key_of(storage: LocalStorage) -> str:
    return remember(practice_records.newest_first(storage)[0])[0].key


async def start(client: httpx.AsyncClient, storage: LocalStorage) -> dict[str, Any]:
    answer = await client.post(f"{MEMORY}/daily", json={"job_key": key_of(storage)})
    assert answer.status_code == 201, answer.text
    return answer.json()


async def test_a_daily_practice_from_the_plan_to_the_next_date(client, sessions, storage, tutor):
    earlier = lesson(
        8, alone=("Safe isolation", "Keeping customers told"), missed=("Finding a fault",)
    )
    practice_records.keep(storage, earlier)
    tutor.replies = [
        "A new shop. What do you do?",
        verdict("yes") + "Good order. A new house now. What do you do?",
        verdict("no") + "Ana tested first. Try again. What do you do?",
        verdict("yes") + "Better. A new flat. What do you do?",
        verdict("yes") + "That is all for today.",
    ]
    view = await start(client, storage)
    session = sessions.get(UUID(view["id"]))

    assert view["snapshot"]["mode"] == "daily"
    assert view["snapshot"]["facts"] == []
    opening = await said(session, 0)
    assert opening.startswith("This is today's practice for Electrician.")
    for seq in range(1, 5):
        await said(session, seq, "I count again, then I lock it off.")

    summary = (await client.post(f"/interview/any-job/sessions/{view['id']}/finish")).json()
    assert [one["skill"] for one in summary["without_help"]] == [
        "Safe isolation",
        "Keeping customers told",
    ]
    assert [one["skill"] for one in summary["with_help"]] == ["Finding a fault"]
    assert summary["next"]["skill"] == "Finding a fault"
    assert summary["next"]["action"] == (
        "Before then, say aloud what you would do. "
        "What a good answer needs: They do Finding a fault in the right order."
    )

    records, broken = practice_records.newest_first(storage)
    assert (len(records), broken) == (2, [])
    memory = remember(records)[0]
    last = records[0].practice.ended_at.astimezone().date()
    due = {one.skill.name: one.due_on for one in memory.skills}
    assert due["Safe isolation"] == last + timedelta(days=7)
    assert due["Finding a fault"] == last + timedelta(days=2)
    assert summary["next"]["on"] == due["Finding a fault"].isoformat()


async def test_the_tutor_is_told_the_used_moments_and_the_next_skill(
    client, sessions, storage, tutor
):
    asked = InterviewerExportTurn(
        snapshot_id="x",
        revision=0,
        seq=0,
        move="open",
        text="The old boiler room.",
        skill_id="s1",
        step="try",
    )
    practice_records.keep(storage, lesson(8, alone=("Safe isolation",), turns=(asked,)))
    tutor.replies = ["A new shop. What do you do?", verdict("yes") + "Now a flat. What do you do?"]
    view = await start(client, storage)
    session = sessions.get(UUID(view["id"]))
    await said(session, 0)
    await said(session, 1, "I count again first.")

    first, notes = tutor.sent[1][0], tutor.sent[1][-1]
    assert "The old boiler room." in first
    assert "never a moment like one already used" in first
    assert SKILLS[0].situation not in first
    plan = session.daily.items
    following = plan[1].skill.skill
    assert f"if yes, transfer for s2 {following.name}" in notes
    assert following.strong in notes
    assert following.situation not in notes


async def test_a_practice_with_no_answer_is_not_saved(client, storage, tutor):
    practice_records.keep(storage, lesson(3, alone=("Safe isolation",)))
    view = await start(client, storage)
    await client.post(f"/interview/any-job/sessions/{view['id']}/finish")
    assert len(practice_records.newest_first(storage)[0]) == 1


async def test_a_practice_that_could_not_be_saved_can_be_saved_again(
    client, sessions, storage, tutor, monkeypatch
):
    practice_records.keep(storage, lesson(3, alone=("Safe isolation",)))
    tutor.replies = ["A shop. What do you do?", verdict("yes") + "A flat. What do you do?"]
    view = await start(client, storage)
    session = sessions.get(UUID(view["id"]))
    await said(session, 0)
    await said(session, 1, "I count again first.")
    finish = f"/interview/any-job/sessions/{view['id']}/finish"

    def full(*_args):
        raise OSError("no space left")

    with monkeypatch.context() as patched:
        patched.setattr(practice_records, "keep", full)
        failed = await client.post(finish)
    assert failed.status_code == 409
    assert "could not be saved" in failed.json()["error"]["message"]
    assert (await client.post(finish)).json()["state"] == "taught"
    assert len(practice_records.newest_first(storage)[0]) == 2


async def test_the_memory_says_what_is_known_and_what_is_for_today(client, storage):
    practice_records.keep(
        storage, lesson(8, alone=("Safe isolation",), missed=("Finding a fault",))
    )
    view = (await client.get(MEMORY)).json()

    (found,) = view["jobs"]
    assert found["title"] == "Electrician"
    assert [item["kind"] for item in found["today"]] == ["recall", "weak", "weak"]
    assert found["skills"][0]["standing"] == "alone"
    assert found["skills"][0]["times"] == 1
    assert [one["mode"] for one in view["practices"]] == ["learn"]


async def test_an_empty_memory_is_no_error(client):
    assert (await client.get(MEMORY)).json() == {"jobs": [], "practices": [], "broken": []}


async def test_deleting_a_practice_takes_back_what_it_said(client, storage):
    keep, gone = lesson(8, alone=("Safe isolation",)), lesson(1, missed=("Safe isolation",))
    for record in (keep, gone):
        practice_records.keep(storage, record)
    assert (await client.delete(f"{MEMORY}/practices/{gone.id}")).status_code == 204

    (found,) = (await client.get(MEMORY)).json()["jobs"]
    assert found["skills"][0]["standing"] == "alone"


async def test_everything_can_be_taken_away_as_one_file(client, storage):
    record = lesson(8, alone=("Safe isolation",))
    practice_records.keep(storage, record)
    answer = await client.get(f"{MEMORY}/export")

    assert answer.headers["content-disposition"].startswith('attachment; filename="practices-')
    saved = json.loads(answer.text)
    assert saved["format"] == "jobrunner.practice-records"
    assert [one["id"] for one in saved["records"]] == [str(record.id)]


async def test_a_job_that_is_not_remembered_cannot_be_practised(client, storage):
    answer = await client.post(f"{MEMORY}/daily", json={"job_key": "0" * 16})
    assert answer.status_code == 404


def test_the_ordinary_form_cannot_ask_for_a_daily_practice():
    with pytest.raises(ValueError, match="mode"):
        JobChoice(title="Clerk", mode="daily")


def test_a_daily_job_is_the_job_it_came_from():
    assert job_key(daily_snapshot(job())) == job_key(job())


async def test_an_interview_date_moves_the_reviews_and_can_be_taken_away(client, storage):
    practice_records.keep(storage, lesson(0, alone=("Safe isolation",)))
    path = f"{MEMORY}/jobs/{key_of(storage)}/interview-date"

    async def seen() -> dict[str, Any]:
        return (await client.get(MEMORY)).json()["jobs"][0]

    before = await seen()
    due = date.fromisoformat(before["skills"][0]["due_on"])
    assert (await client.put(path, json={"on": due.isoformat()})).status_code == 204
    moved = await seen()
    assert moved["interview_on"] == due.isoformat()
    assert moved["skills"][0]["due_on"] == (due - timedelta(days=1)).isoformat()
    await client.put(path, json={"on": None})
    assert await seen() == before
    assert (
        await client.put(path.replace(key_of(storage), "none"), json={"on": None})
    ).status_code == 404


async def test_one_job_can_be_forgotten_and_the_others_stay(client, storage):
    for snapshot in (job(mode="learn"), job("Cook", mode="learn")):
        practice_records.keep(storage, lesson(1, alone=("Safe isolation",), snapshot=snapshot))
    assert (await client.delete(f"{MEMORY}/jobs/{job_key(job('Cook'))}")).status_code == 204
    view = (await client.get(MEMORY)).json()
    assert [one["title"] for one in view["jobs"]] == ["Electrician"]
    assert [one["title"] for one in view["practices"]] == ["Electrician"]


async def test_nothing_is_saved_once_the_owner_switched_it_off(
    client, sessions, storage, tutor, monkeypatch
):
    practice_records.keep(storage, lesson(3, alone=("Safe isolation",)))
    monkeypatch.setattr(get_settings(), "interview_keep_practices", False)
    tutor.replies = ["A shop. What do you do?", verdict("yes") + "A flat. What do you do?"]
    view = await start(client, storage)
    session = sessions.get(UUID(view["id"]))
    await said(session, 0)
    await said(session, 1, "I count again first.")
    summary = (await client.post(f"/interview/any-job/sessions/{view['id']}/finish")).json()
    assert summary["state"] == "taught"
    assert len(practice_records.newest_first(storage)[0]) == 1


async def test_a_job_whose_skills_were_never_read_has_no_daily_practice(client, storage):
    practice_records.keep(storage, lesson(1, skills=()))
    answer = await client.post(f"{MEMORY}/daily", json={"job_key": key_of(storage)})
    assert answer.status_code == 409
    assert "Practise this job once" in answer.json()["error"]["message"]
    assert (await client.get(MEMORY)).json()["jobs"] == []


def test_the_next_day_is_found_even_if_the_job_now_names_the_skill_differently():
    quoted = {"quote": "isolate all circuits", "passage_id": "d1", "is_inferred": False}
    first = lesson(9, alone=("Safe isolation",), skills=(skill(1, "Safe isolation", **quoted),))
    again = lesson(1, missed=("Isolating first",), skills=(skill(1, "Isolating first", **quoted),))
    (memory,) = remember([first, again])
    comes_back = next_practice(memory, again.id)
    assert comes_back is not None
    assert (comes_back.skill, comes_back.on) == (
        "Safe isolation",
        memory.last_on + timedelta(days=1),
    )
    assert next_practice(memory, first.id) is None
