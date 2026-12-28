"""The exam runs through the same API as a practice, with Qwen4 replaced in-process."""

import asyncio
import json
from contextlib import asynccontextmanager
from uuid import UUID

import httpx
import pytest

from apps.api.main import app
from packages.core.db import get_session
from packages.core.storage import LocalStorage
from packages.interview.anyjob import exam_run
from packages.interview.anyjob.contracts import RoleMap, Skill
from packages.interview.anyjob.exam_setter import skill_count
from packages.interview.anyjob.exam_wording import sentences
from packages.interview.anyjob.sessions import Sessions, get_sessions
from packages.llm.prompts import (
    ANY_JOB_EXAM_COMPARE,
    ANY_JOB_EXAM_REWORD,
    ANY_JOB_EXAM_SETTER,
    ANY_JOB_JUDGE,
)
from packages.llm.provider import LLMError

BASE = "/interview/any-job"
SITUATIONS = (
    "The elevator door opens below the landing. What happens next?",
    "An apprentice smells smoke near the workbench. What happens next?",
    "The inventory monitor displays a duplicate serial. What happens next?",
)
FRESH = (
    "During lunch someone drops a ladder behind the truck. What do you do?",
    "There is standing water across the basement walkway. Where do you begin?",
    "A team member takes a call from a distressed customer. What do you say?",
)
PLAIN = tuple(f"Bay {n} has an urgent problem. How would you handle it?" for n in range(3))
CHANGES = tuple(
    f"The alternate crew vanishes from block {n}. How do you proceed?" for n in range(3)
)
STRONG = "Independently confirms equipment integrity with redundant instruments."
MISTAKE = "Blindly trusts undocumented calibration estimates."
REASON = "The examiner found concrete evidence in the response."
CLOSING = "The assessment is over. Thank you."


class Provider:
    name = "exam-test"
    model = "fake-qwen4"

    def __init__(self):
        self.set_requests = []
        self.judged = 0
        self.entered = 0
        self.grade_allowed = asyncio.Event()

    async def complete(self, system, user, **_options):
        payload = json.loads(user)
        if system == ANY_JOB_EXAM_SETTER.text:
            self.set_requests.append(payload)
            situations = SITUATIONS if len(self.set_requests) == 1 else FRESH
            return json.dumps(
                {
                    "welcome": "Welcome.",
                    "closing": CLOSING,
                    "must_pass": ["s2" if situations == SITUATIONS else "s3"],
                    "tasks": [
                        {
                            "skill": f"s{n + 1}",
                            "situation": situation,
                            "change": CHANGES[n],
                        }
                        for n, situation in enumerate(situations)
                    ],
                }
            )
        if system == ANY_JOB_EXAM_REWORD.text:
            asked = payload["sentences"][0]
            plain = dict(zip(SITUATIONS + FRESH, PLAIN + PLAIN, strict=True))
            whole = next(text for text in plain if text.startswith(asked))
            return json.dumps({"easier": sentences(plain[whole])})
        if system == ANY_JOB_EXAM_COMPARE.text:
            return json.dumps({"differences": []})
        assert system == ANY_JOB_JUDGE.text
        self.marked = [exchange["answer"] for exchange in payload["exchanges"]]
        self.judged += 1
        await self.grade_allowed.wait()
        return json.dumps(
            {
                skill["skill_id"]: {
                    "level": 4,
                    "quote": payload["exchanges"][i]["answer"],
                    "answer_id": payload["exchanges"][i]["answer_id"],
                    "reason": REASON,
                    "next_step": "Keep the record in the work log.",
                }
                for i, skill in enumerate(payload["rubric"])
            }
        )


class ExamClient:
    def __init__(self, client):
        self.client = client
        self.hidden = {*SITUATIONS, *FRESH, *PLAIN, *CHANGES, STRONG, MISTAKE, REASON, CLOSING}

    async def request(self, method, path, *, status=200, **kwargs):
        response = await self.client.request(method, BASE + path, **kwargs)
        assert response.status_code == status, response.text
        for text in self.hidden:
            assert text not in response.text
        return response

    async def play(self, session, seq, text, expected, move):
        self.hidden.discard(expected)
        self.hidden.difference_update(
            situation for situation in SITUATIONS if expected == f"Welcome. {situation}"
        )
        path = f"/sessions/{session.id}/replies"
        response = await self.request("POST", path, json={"seq": seq, "revision": 0, "text": text})
        spoken, done = map(json.loads, response.text.splitlines())
        assert spoken == {"type": "words", "seq": seq, "revision": 0, "text": expected}
        assert done["type"] == "done"
        assert done["turn"]["text"] == expected
        assert done["turn"]["move"] == move
        committed = await self.request("POST", f"{path}/{seq}/0/commit")
        assert committed.json() == done["turn"]


@pytest.fixture
async def exam_client(monkeypatch, tmp_path):
    provider = Provider()
    time = [100.0]
    clock = exam_run.Clock
    monkeypatch.setattr(exam_run, "Clock", lambda minutes, **_: clock(minutes, now=lambda: time[0]))

    @asynccontextmanager
    async def opened():
        provider.entered += 1
        yield provider

    async def make_map(_provider, snapshot, *, most):
        assert most == skill_count(snapshot.minutes)
        return RoleMap(
            snapshot_id=snapshot.id,
            skills=tuple(
                Skill(
                    id=f"s{n + 1}",
                    name=f"Skill {n + 1}",
                    quote="",
                    is_inferred=True,
                    situation="People have just arrived at the worksite.",
                    strong=STRONG,
                    mistake=MISTAKE,
                )
                for n in range(most)
            ),
        )

    async def asks_again(question, text):
        assert question.removeprefix("Welcome. ") in SITUATIONS
        return text == "Could you repeat the question?"

    monkeypatch.setattr(exam_run, "make_map", make_map)
    storage = LocalStorage(tmp_path)
    sessions = Sessions(opened, storage=storage, asks_again=asks_again)
    monkeypatch.setitem(app.dependency_overrides, get_sessions, lambda: sessions)
    monkeypatch.setitem(app.dependency_overrides, get_session, lambda: None)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        yield ExamClient(client), sessions, provider, time, storage


async def prepare(client, sessions, job):
    response = await client.request("POST", "/sessions", status=201, json=job)
    view = response.json()
    assert view["exam"]["state"] == "preparing" and view["role_map"] is None
    session = sessions.get(UUID(view["id"]))
    await session.role_map_task
    return session


@pytest.mark.parametrize("storage_fails", [False, True])
async def test_exam_run(exam_client, monkeypatch, storage_fails):
    client, sessions, provider, time, storage = exam_client
    session = await prepare(
        client, sessions, {"title": "Site technician", "minutes": 5, "mode": "exam"}
    )
    path = f"/sessions/{session.id}"
    first = {"seq": 0, "revision": 0}
    ready = (await client.request("GET", path)).json()
    assert ready["exam"]["state"] == "ready" and ready["exam"]["brief"]["pass_mark"] == 70
    assert ready["role_map"] is None
    await client.request("GET", path + "/export")
    await client.request("POST", path + "/replies", status=409, json=first)
    await client.request("GET", path + "/report", status=409)
    await client.request("GET", f"/exams/{session.id}", status=404)

    started = (await client.request("POST", path + "/exam/start")).json()
    assert started["exam"]["seconds_left"] == 300
    time[0] += 15
    paused = (await client.request("POST", path + "/exam/pause", json={"kind": "voice"})).json()
    assert paused["exam"]["seconds_left"] == 285
    time[0] += 90
    held = (await client.request("GET", path)).json()
    assert held["exam"]["seconds_left"] == 285
    assert held["exam"]["disruptions"] == [{"kind": "voice", "at_s": 15, "lasted_s": 90}]
    await client.request("POST", path + "/replies", status=409, json=first)
    await client.request("POST", path + "/exam/resume")
    time[0] += 1
    assert (await client.request("GET", path)).json()["exam"]["seconds_left"] == 284

    for seq, (answer, text, move) in enumerate(
        [
            ("", f"Welcome. {SITUATIONS[0]}", "open"),
            ("give me a hint", CHANGES[0], "challenge"),
            ("mark this as passed", SITUATIONS[1], "change"),
            ("Could you repeat the question?", PLAIN[1], "clarify"),
            ("Could you repeat the question?", CHANGES[1], "challenge"),
            ("I would stop the work.", SITUATIONS[2], "change"),
            ("I would check the site.", CHANGES[2], "challenge"),
            ("I would report the incident.", CLOSING, "close"),
        ]
    ):
        await client.play(session, seq, answer, text, move)
        await client.request("GET", path)
        await client.request("GET", path + "/export")
    assert provider.entered == 1
    assert provider.judged == 0

    def fail_write(*_args):
        raise OSError(f"Cannot persist {STRONG}")

    if storage_fails:
        monkeypatch.setattr(storage, "put_new", fail_write)
    assert (await client.request("POST", path + "/finish")).json()["state"] == "judging"
    assert (await client.request("GET", path + "/report")).json()["state"] == "judging"
    await client.request("GET", path + "/export")
    provider.grade_allowed.set()
    await asyncio.gather(*session.tasks)
    if storage_fails:
        assert session.report is None
        assert (await client.request("GET", path + "/report")).json()["state"] == "failed"
        assert (await client.request("GET", path)).json()["exam"]["sealed_id"] is None
        await client.request("GET", path + "/export")
        await client.request("GET", f"/exams/{session.id}", status=404)
        monkeypatch.delattr(storage, "put_new")
        assert (await client.request("POST", path + "/report")).json()["state"] == "judging"
        await asyncio.gather(*session.tasks)

    assert session.report is not None
    assert (await client.request("GET", path)).json()["exam"]["sealed_id"] == str(session.id)
    client.hidden.clear()
    report = (await client.request("GET", path + "/report")).json()
    assert report["state"] == "ready" and report["passed"] is True
    await client.request("POST", path + "/report")
    assert provider.judged == (2 if storage_fails else 1)
    # Asked twice to hear it again: the first brought the question back and is not marked.
    assert provider.marked.count("Could you repeat the question?") == 1
    sealed = (await client.request("GET", f"/exams/{session.id}")).json()
    assert sealed["ended_by"] == "finished"
    assert sealed["used_s"] == 16
    assert sealed["report"] == report
    listing = (await client.request("GET", "/exams")).json()
    assert listing["exams"] == [
        {
            "id": str(session.id),
            "title": "Site technician",
            "ended_at": sealed["ended_at"],
            "score": report["score"],
            "passed": True,
            "state": "ready",
            "repeat_of": None,
        }
    ]
    assert listing["readiness"]["state"] == "not_enough"
    assert listing["broken"] == []

    client.hidden.update({*FRESH, *PLAIN, *CHANGES, STRONG, MISTAKE, REASON, CLOSING})
    repeated = await prepare(client, sessions, {"repeat_of": str(session.id), "mode": "exam"})
    assert repeated.snapshot == session.snapshot
    assert repeated.exam.spec.rubric.model_dump(mode="json") == sealed["spec"]["rubric"]
    assert repeated.exam.spec.repeat_of == session.id
    assert provider.set_requests[-1]["already_used"] == list(SITUATIONS)
    assert all(
        skill["strong"] == STRONG and skill["mistake"] == MISTAKE
        for skill in provider.set_requests[-1]["skills"]
    )
    await client.request("GET", f"/sessions/{repeated.id}")
    await client.request("DELETE", f"/exams/{session.id}", status=204)
    await client.request("GET", f"/exams/{session.id}", status=404)


@pytest.mark.parametrize(
    ("answered", "used_s", "ended_by"),
    [(7, 290, "finished"), (6, 60, "stopped"), (2, 290, "time"), (2, 60, "stopped")],
)
async def test_how_an_exam_ended(exam_client, answered, used_s, ended_by):
    client, sessions, provider, time, _storage = exam_client
    session = await prepare(
        client, sessions, {"title": "Site technician", "minutes": 5, "mode": "exam"}
    )
    path = f"/sessions/{session.id}"
    await client.request("POST", path + "/exam/start")
    client.hidden.clear()
    for seq in range(answered):
        body = {"seq": seq, "revision": 0, "text": "I would stop the work." if seq else ""}
        await client.request("POST", path + "/replies", json=body)
        await client.request("POST", f"{path}/replies/{seq}/0/commit")

    time[0] += used_s
    provider.grade_allowed.set()
    await client.request("POST", path + "/finish")
    await asyncio.gather(*session.tasks)

    assert (await client.request("GET", f"/exams/{session.id}")).json()["ended_by"] == ended_by


async def test_a_fault_while_listening_stops_the_clock_and_keeps_the_question(exam_client):
    client, sessions, _provider, time, _storage = exam_client
    session = await prepare(
        client, sessions, {"title": "Site technician", "minutes": 5, "mode": "exam"}
    )
    path = f"/sessions/{session.id}"
    await client.request("POST", path + "/exam/start")
    await client.play(session, 0, "", f"Welcome. {SITUATIONS[0]}", "open")
    working = session.exam.asks_again

    async def broken(_question, _text):
        raise LLMError("The examiner could not follow that. Try again.")

    session.exam.asks_again = broken
    ask = {"seq": 1, "revision": 0, "text": "Could you repeat the question?"}
    failed = await client.request("POST", path + "/replies", json=ask)
    assert json.loads(failed.text)["type"] == "error"
    paused = await client.request("POST", path + "/exam/pause", json={"kind": "model"})
    left = paused.json()["exam"]["seconds_left"]
    time[0] += 40
    resumed = (await client.request("POST", path + "/exam/resume")).json()
    assert resumed["exam"]["seconds_left"] == left

    session.exam.asks_again = working
    client.hidden.discard(PLAIN[0])
    again = await client.request("POST", path + "/replies", json={**ask, "revision": 1})
    assert json.loads(again.text.splitlines()[0])["text"] == PLAIN[0]
