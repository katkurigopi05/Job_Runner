"""Which reply may be spoken and remembered, and what the server says about it."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest

from apps.api.main import app
from packages.core.db import get_session
from packages.interview.anyjob import sessions as rules
from packages.interview.anyjob.contracts import CandidateTurn, JobChoice, RoleMap, Skill
from packages.interview.anyjob.snapshot import freeze
from packages.llm.provider import LLMError

BASE = "/interview/any-job/sessions"


class Speaker:
    """Streams a canned reply and keeps what it was sent."""

    name = "ollama"
    model = "fake"
    base_url = "http://127.0.0.1:1"

    def __init__(self) -> None:
        self.sent: list[tuple[str, ...]] = []
        self.replies = ["What broke first?", "Who signed it off?", "And then?"]

    async def complete(self, system, user, **_kwargs) -> str:
        raise LLMError("no map in this test")

    async def stream(self, system, user, *, turns=(), **_kwargs):
        self.sent.append((user, *turns))
        said = self.replies[len(self.sent) - 1]
        for word in said.split(" "):
            yield word + " "
        last = turns[-1].partition("Their answer:\n")[2] if turns else ""
        yield '\n@@ {"move": "probe", "quote": ' + json.dumps(last[:12]) + ', "skill": null}'


@pytest.fixture
def speaker():
    return Speaker()


@pytest.fixture
def open_sessions(speaker):
    @asynccontextmanager
    async def opened():
        yield speaker

    return rules.Sessions(opened)


async def started(open_sessions):
    choice = JobChoice(title="Tram Driver", description="Drive the night route and log faults.")
    return await open_sessions.start(freeze(choice, basis="pasted", description=choice.description))


def role_map(snapshot):
    moments = {"Fault logging": "The doors stick at the last stop.", "Night driving": "It is dark."}
    return RoleMap(
        snapshot_id=snapshot.id,
        skills=tuple(
            Skill(
                id=f"s{number}",
                name=name,
                quote="",
                is_inferred=True,
                situation=moment,
                strong="Says what was done.",
                mistake="Leaves it for the day shift.",
            )
            for number, (name, moment) in enumerate(moments.items(), 1)
        ),
    )


async def said(session, seq, revision, text=""):
    return "".join([piece async for piece in session.reply(seq, revision, text)])


async def test_a_committed_conversation_goes_back_exactly_as_it_was_written(open_sessions, speaker):
    session = await started(open_sessions)
    await said(session, 0, 0)
    session.commit(0, 0)
    await said(session, 1, 0, "The brakes were soft.")

    first, reply, answer = speaker.sent[1]
    assert first == speaker.sent[0][0]
    assert reply == session.said[0]
    assert answer.startswith("[Round notes, not said by the candidate")
    assert answer.endswith("]\n\nTheir answer:\nThe brakes were soft.")

    session.commit(1, 0)
    await said(session, 2, 0, "I did.")
    assert speaker.sent[2][: len(speaker.sent[1])] == speaker.sent[1]
    assert session.turns[1].text == "The brakes were soft."


async def test_only_the_newest_revision_can_be_committed_and_the_older_is_forgotten(open_sessions):
    session = await started(open_sessions)
    await said(session, 0, 0)
    session.commit(0, 0)
    await said(session, 1, 0, "The brakes were soft.")
    await said(session, 1, 1, "The brakes were soft. No, it was the doors.")

    with pytest.raises(rules.NotCurrent):
        session.commit(1, 0)
    turn = session.commit(1, 1)

    assert turn is not None and turn.because == "The brakes w"
    answers = [turn.text for turn in session.turns if isinstance(turn, CandidateTurn)]
    assert answers == ["The brakes were soft. No, it was the doors."]


async def test_a_newer_revision_stops_the_older_reply_part_way(open_sessions):
    session = await started(open_sessions)
    await said(session, 0, 0)
    session.commit(0, 0)
    older = session.reply(1, 0, "The brakes were soft.")
    await anext(older)

    await said(session, 1, 1, "It was the doors.")

    assert [piece async for piece in older] == []


async def test_the_older_reply_has_stopped_before_the_model_is_asked_again(open_sessions, speaker):
    session = await started(open_sessions)
    await said(session, 0, 0)
    session.commit(0, 0)
    events = []
    stream = speaker.stream

    async def watched(system, user, **kwargs):
        number = len(speaker.sent)
        events.append(f"asked {number}")
        try:
            async for word in stream(system, user, **kwargs):
                yield word
                if number == 1:
                    await asyncio.sleep(5)
        finally:
            events.append(f"stopped {number}")

    speaker.stream = watched
    older = asyncio.create_task(said(session, 1, 0, "The brakes were soft."))
    await asyncio.sleep(0.01)

    await said(session, 1, 1, "It was the doors.")
    await older

    assert events == ["asked 1", "stopped 1", "asked 2", "stopped 2"]


async def test_the_first_message_stays_the_same_once_the_skills_are_known(open_sessions, speaker):
    session = await started(open_sessions)
    await said(session, 0, 0)
    session.commit(0, 0)
    session.role_map = role_map(session.snapshot)

    await said(session, 1, 0, "The brakes were soft.")

    (first, *_), (again, *_, last) = speaker.sent
    assert first == again
    assert "s1 Fault logging; s2 Night driving" in last
    assert "a real moment for s1: The doors stick at the last stop." in last


async def test_a_reply_that_was_talked_over_is_remembered_as_far_as_it_got(open_sessions):
    session = await started(open_sessions)
    opening = session.reply(0, 0, "")
    await anext(opening)
    assert session.commit(0, 0) is None
    await opening.aclose()

    await said(session, 1, 0, "Sorry, can I start?")

    assert session.turns[0].text == "What"
    assert session.said[0] == "What "


async def test_committing_twice_remembers_once(open_sessions):
    session = await started(open_sessions)
    await said(session, 0, 0)

    assert session.commit(0, 0) == session.commit(0, 0)
    assert len(session.turns) == 1


async def test_nothing_is_said_for_a_job_that_was_left(open_sessions):
    session = await started(open_sessions)
    words = session.reply(0, 0, "")
    await anext(words)

    await open_sessions.end(session.id)

    assert [piece async for piece in words] == []
    with pytest.raises(rules.NotCurrent):
        session.commit(0, 0)
    with pytest.raises(rules.NoSuchSession):
        open_sessions.get(session.id)


async def test_an_answer_cannot_skip_ahead(open_sessions):
    session = await started(open_sessions)
    with pytest.raises(rules.NotCurrent):
        await said(session, 2, 0, "Hello")


@pytest.fixture
async def client(open_sessions):
    app.dependency_overrides[rules.get_sessions] = lambda: open_sessions
    app.dependency_overrides[get_session] = lambda: None
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as made:
        yield made
    app.dependency_overrides.clear()


async def test_the_whole_route_from_a_pasted_job_to_a_follow_up(client):
    job = {"title": "Tram Driver", "description": "Drive the night route and log faults."}
    begun = (await client.post(BASE, json=job)).json()
    here = f"{BASE}/{begun['id']}"
    assert begun["snapshot"]["basis"] == "pasted"
    assert begun["snapshot"]["passages"][0]["text"] == job["description"]
    assert "The employer is not named." in begun["snapshot"]["unknowns"]

    raw = await client.post(f"{here}/replies", json={"seq": 0, "revision": 0})
    lines = [json.loads(line) for line in raw.text.splitlines()]
    assert "".join(line["text"] for line in lines[:-1]).strip() == "What broke first?"
    assert lines[-1]["type"] == "done"
    assert lines[-1]["turn"]["snapshot_id"] == begun["snapshot_id"]

    assert (await client.post(f"{here}/replies/0/0/commit")).status_code == 200
    late = await client.post(f"{here}/replies", json={"seq": 0, "revision": 1})
    assert json.loads(late.text)["type"] == "error"
    assert (await client.delete(here)).status_code == 204
    assert (await client.get(here)).status_code == 404


async def test_a_job_with_no_source_or_two_is_refused(client):
    two = {"title": "x", "application_id": str(rules.uuid.uuid4()), "description": "pasted too"}
    assert (await client.post(BASE, json={})).status_code == 400
    assert (await client.post(BASE, json=two)).status_code == 400
