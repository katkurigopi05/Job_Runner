"""Qwen4's words arrive as they are written, on one kept connection.

The kernel here is a fake socket in front of the real notebook helper, so both
sides of the poll are the shipped code.
"""

from __future__ import annotations

import asyncio
import json
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from packages.llm import kaggle, timing
from packages.llm.provider import AnswerCutOff, LLMError, stream_text
from scripts import kaggle_qwen4_helper as helper
from tests.test_kaggle_provider import KERNEL, SERVER
from tests.test_kaggle_qwen4_helper import IDENTITY, FakeServer

HELPER = kaggle.HELPERS[kaggle.QWEN4_MODEL]


class Writer(FakeServer):
    """Writes one piece for each `write()`, so a test decides what was written when."""

    def __init__(self, *pieces: str, stop_type: str = "eos") -> None:
        super().__init__(stop_type=stop_type)
        self.pieces = pieces
        self.allowed = threading.Semaphore(0)
        self.was_cancelled = threading.Event()

    def write(self, count: int = 1) -> None:
        for _ in range(count):
            self.allowed.release()

    def stream(self, path, body, cancelled):
        self.completions.append(body)
        for piece in self.pieces:
            while not self.allowed.acquire(timeout=0.02):
                if cancelled.is_set():
                    self.was_cancelled.set()
                    return
            yield {"content": piece, "stop": False}
        yield {
            "content": "",
            "stop": True,
            "stop_type": self.stop_type,
            "tokens_predicted": len(self.pieces),
            "truncated": False,
        }


class Notebook:
    """Evaluates what the provider sends, as Kaggle's kernel does. One socket per connection."""

    def __init__(self, server: FakeServer) -> None:
        self.names = {HELPER: helper.install(IDENTITY, server)}
        self.asked: list[str] = []
        self.opened = self.closed = 0
        self.drop_next = 0
        self.is_silent = False

    @asynccontextmanager
    async def connect(self, _url, **_kwargs):
        self.opened += 1
        replies: asyncio.Queue[str] = asyncio.Queue()
        notebook = self

        class Socket:
            async def send(self, value: str) -> None:
                request = json.loads(value)
                expression = request["content"]["user_expressions"]["jobrunner"]
                is_look = ".poll(" in expression
                if is_look and notebook.drop_next:
                    notebook.drop_next -= 1
                    raise OSError("closed")
                notebook.asked.append(expression)
                await asyncio.sleep(0)  # A real socket lets others run here.
                result = eval(expression, notebook.names)  # noqa: S307
                reply = {"status": "ok", "data": {"text/plain": repr(result)}}
                if notebook.is_silent:
                    return
                await replies.put(
                    json.dumps(
                        {
                            "msg_type": "execute_reply",
                            "parent_header": {"msg_id": request["header"]["msg_id"]},
                            "content": {"user_expressions": {"jobrunner": reply}},
                        }
                    )
                )

            async def recv(self) -> str:
                return await replies.get()

        try:
            yield Socket()
        finally:
            self.closed += 1

    def count(self, part: str) -> int:
        return sum(part in expression for expression in self.asked)


@pytest.fixture
def provider(tmp_path: Path, monkeypatch) -> kaggle.KaggleProvider:
    path = tmp_path / "connection.json"
    path.write_text(
        json.dumps(
            {
                "server_url": SERVER,
                "kernel_id": KERNEL,
            }
        )
    )
    path.chmod(0o600)
    monkeypatch.setattr(kaggle.KaggleProvider, "FIRST_POLL_S", 0.005)
    return kaggle.KaggleProvider(connection_file=path, model=kaggle.QWEN4_MODEL)


def notebook(monkeypatch, server: FakeServer) -> Notebook:
    kernel = Notebook(server)
    monkeypatch.setattr(kaggle, "SessionConnection", kernel.connect)
    return kernel


async def test_words_arrive_before_the_answer_is_finished(provider, monkeypatch):
    server = Writer("Good question. ", "What broke first?")
    notebook(monkeypatch, server)
    pieces = provider.stream("system", "user")
    server.write()

    first = await asyncio.wait_for(anext(pieces), 5)
    assert first == "Good question."
    assert provider.last_usage == {}

    server.write()
    assert first + "".join([piece async for piece in pieces]) == "Good question. What broke first?"
    assert provider.last_usage["completion_tokens"] == 2


async def test_a_streamed_answer_is_the_whole_answer_and_says_when_it_began(provider, monkeypatch):
    kept = []
    monkeypatch.setattr(timing, "note_kaggle", lambda *_args, **fields: kept.append(fields))
    server = Writer("\n", " Tell me", " more", " \n", "about it. ", "\n")
    server.write(2)
    notebook(monkeypatch, server)
    pieces = stream_text(provider, "system", "user")

    streamed = [await asyncio.wait_for(anext(pieces), 5)]
    server.write(4)
    streamed += [piece async for piece in pieces]

    assert "".join(streamed) == "Tell me more \nabout it."
    assert kept[0]["started"] <= kept[0]["first_token_at"] <= kept[0]["finished"]


async def test_one_request_opens_one_connection_and_checks_the_model_once(provider, monkeypatch):
    server = Writer("Yes.")
    server.write()
    kernel = notebook(monkeypatch, server)

    assert await provider.complete("system", "user") == "Yes."

    assert (kernel.opened, kernel.closed) == (1, 1)
    assert kernel.count("jobrunner_health") == 1


async def test_a_conversation_keeps_its_connection_and_checks_again_when_the_check_is_old(
    provider, monkeypatch
):
    server = Writer("Yes.")
    server.write(3)
    kernel = notebook(monkeypatch, server)

    async with provider.connected() as qwen:
        await qwen.complete("system", "one")
        await qwen.complete("system", "two")
        assert (kernel.opened, kernel.count("jobrunner_health")) == (1, 1)
        monkeypatch.setattr(kaggle.KaggleProvider, "READY_FOR_S", 0.0)
        await qwen.complete("system", "three")

    assert (kernel.opened, kernel.closed) == (1, 1)
    assert kernel.count("jobrunner_health") == 2


async def test_no_prompt_is_sent_to_a_model_that_is_not_ready(provider, monkeypatch):
    server = Writer("Yes.")
    server.healthy = False
    kernel = notebook(monkeypatch, server)

    with pytest.raises(LLMError):
        [piece async for piece in provider.stream("system", "PRIVATE")]

    assert not any("PRIVATE" in expression for expression in kernel.asked)


async def test_a_dropped_connection_is_opened_again_once_and_the_answer_is_not_asked_twice(
    provider, monkeypatch
):
    server = Writer("Yes.")
    kernel = notebook(monkeypatch, server)
    kernel.drop_next = 1
    asyncio.get_running_loop().call_later(0.1, server.write)

    assert "".join([piece async for piece in provider.stream("system", "user")]) == "Yes."

    assert kernel.opened == 2
    assert len(server.completions) == 1


async def test_a_conversation_does_not_reuse_a_connection_that_stopped_answering(
    provider, monkeypatch
):
    server = Writer("Yes.")
    server.write(2)
    kernel = notebook(monkeypatch, server)

    async with provider.connected() as qwen:
        await qwen.complete("system", "one")
        kernel.is_silent = True
        with pytest.raises(LLMError):
            await qwen._exchange("'{}'", timeout=0.05)
        kernel.is_silent = False
        assert await qwen.complete("system", "two") == "Yes."

    assert (kernel.opened, kernel.closed) == (2, 2)


async def test_a_connection_that_stays_down_is_an_error(provider, monkeypatch):
    kernel = notebook(monkeypatch, Writer("Yes."))
    kernel.drop_next = 9

    with pytest.raises(kaggle.ConnectionFailure):
        await provider.complete("system", "user")


async def test_leaving_part_way_stops_the_model(provider, monkeypatch):
    server = Writer("One. ", "Two. ", "Three.")
    kernel = notebook(monkeypatch, server)
    server.write()
    pieces = provider.stream("system", "user")
    await asyncio.wait_for(anext(pieces), 5)

    await pieces.aclose()

    assert await asyncio.to_thread(server.was_cancelled.wait, 5)
    assert (kernel.opened, kernel.closed) == (1, 1)


async def test_an_answer_cut_at_its_limit_is_an_error_after_the_words_it_did_write(
    provider, monkeypatch
):
    server = Writer("Half an", stop_type="limit")
    server.write()
    notebook(monkeypatch, server)

    with pytest.raises(AnswerCutOff):
        [piece async for piece in provider.stream("system", "user")]


async def test_a_reply_that_takes_too_long_is_stopped(provider, monkeypatch):
    server = Writer("never written")
    notebook(monkeypatch, server)
    monkeypatch.setattr(kaggle.KaggleProvider, "REQUEST_TIMEOUT_S", 0.1)

    with pytest.raises(kaggle.RequestTimeout):
        await provider.complete("system", "user")

    assert await asyncio.to_thread(server.was_cancelled.wait, 5)


async def test_an_older_helper_answers_whole_and_the_call_is_recorded_once(provider, monkeypatch):
    server = Writer("One. ", "Two.")
    server.write(2)
    kernel = notebook(monkeypatch, server)
    monkeypatch.setattr(helper, "HELPER_REVISION", kaggle.STREAM_REVISION - 1)
    recorded = []
    monkeypatch.setattr(kaggle, "record", lambda *args, **_: recorded.append(args))

    assert [piece async for piece in provider.stream("system", "user")] == ["One. Two."]

    assert len(recorded) == 1
    assert all(expression.count(",") == 0 for expression in kernel.asked if ".poll(" in expression)


async def test_a_dropped_answer_keeps_the_connection_for_the_next_one(provider, monkeypatch):
    server = Writer("One ", "two.")
    kernel = notebook(monkeypatch, server)

    async with provider.connected() as qwen:
        server.write()
        dropped = qwen.stream("system", "a first try", turns=[])
        assert await anext(dropped) == "One"
        waiting = asyncio.ensure_future(anext(dropped))
        await asyncio.sleep(0.05)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert await asyncio.to_thread(server.was_cancelled.wait, 2)
        server.write(2)
        whole = [piece async for piece in qwen.stream("system", "the whole answer", turns=[])]

    assert "".join(whole) == "One two."
    assert (kernel.opened, kernel.count("jobrunner_health")) == (1, 1)
    assert [body["id_slot"] for body in server.completions] == [helper.TALK_SLOT] * 2


@pytest.mark.parametrize("revision", [kaggle.READ_AHEAD_REVISION - 1, kaggle.READ_AHEAD_REVISION])
async def test_read_ahead_requires_a_compatible_notebook(provider, monkeypatch, revision):
    kernel = notebook(monkeypatch, FakeServer())
    monkeypatch.setattr(helper, "HELPER_REVISION", revision)

    await provider.read_ahead("system", "user", ["Question?", "Notes"])

    calls = [expression for expression in kernel.asked if ".read_ahead(" in expression]
    assert len(calls) == int(revision >= kaggle.READ_AHEAD_REVISION)
    if calls:
        assert '"turns": ["Question?", "Notes"]' in calls[0]
    assert kernel.count(".submit(") == 0


@pytest.mark.parametrize(
    ("turns", "revision", "waits"),
    [
        (None, kaggle.READ_AHEAD_REVISION, False),
        ([], kaggle.READ_AHEAD_REVISION, True),
        (["Question?", "Answer"], kaggle.READ_AHEAD_REVISION, True),
        ([], kaggle.READ_AHEAD_REVISION - 1, False),
    ],
)
async def test_only_a_conversation_on_a_compatible_notebook_waits(
    provider, monkeypatch, turns, revision, waits
):
    server = Writer("One ", "two.")
    server.write(2)
    kernel = notebook(monkeypatch, server)
    monkeypatch.setattr(helper, "HELPER_REVISION", revision)

    assert "".join([word async for word in provider.stream("system", "user", turns=turns)]) == (
        "One two."
    )
    # The first request already waits, so the first word needs no second trip.
    looks = [asked for asked in kernel.asked if ".poll(" in asked or ".submit(" in asked]
    assert looks
    assert {asked.endswith(f", {provider.LOOK_WAIT_S})") for asked in looks} == {waits}
