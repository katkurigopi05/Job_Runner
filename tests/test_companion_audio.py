"""The Companion's audio routes: who may send sound, how much, and what is left of it.

The decoder is a fake with fixed words, so nothing here says how well speech is
understood. What is held: the session and localhost checks, the live interview's
size and sequence limits, the `base` model from local files alone, and no trace
of the sound in a file, a row or a log line.
"""

from __future__ import annotations

import asyncio
import builtins
import logging
import uuid
from collections.abc import AsyncIterator, Iterator
from functools import lru_cache
from threading import Event
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient, Response
from structlog.testing import capture_logs

from apps.api.main import app
from apps.api.routers.interview_companion_audio import get_hearing
from packages.interview.companion import hearing as hearing_module
from packages.interview.companion import registry as registry_module
from packages.interview.companion.hearing import Hearing
from packages.interview.companion.registry import Registry
from packages.interview.live import speech
from packages.interview.live.contracts import MAX_CHUNK_BYTES, SAMPLE_RATE
from tests.companion_support import BASE, Desk, act, code, owner, rows, start

WORDS = "How have you used Quillfeather queues?"
SOUND = (np.sin(np.arange(SAMPLE_RATE // 2) / 6) * 8000).astype("<i2").tobytes()


class Decoder:
    """Says the same sentence whatever it is given, and counts what it was given."""

    heard: list[int]

    def transcribe(self, samples: Any, **_options: Any) -> tuple[Iterator[Any], None]:
        type(self).heard.append(len(samples))
        words = [
            SimpleNamespace(word=word, start=i * 0.05, end=(i + 1) * 0.05, probability=0.9)
            for i, word in enumerate(WORDS.split())
        ]
        return iter([SimpleNamespace(text=WORDS, words=words)]), None


@pytest.fixture
def decoder(monkeypatch: pytest.MonkeyPatch) -> type[Decoder]:
    fake = type("Fake", (Decoder,), {"heard": []})
    monkeypatch.setattr(hearing_module, "_base_model", lru_cache(maxsize=1)(fake))
    monkeypatch.setattr(
        speech, "_whisper_model", lambda: pytest.fail("the Companion used the mock's model")
    )
    return fake


@pytest_asyncio.fixture
async def desk(
    client: AsyncClient, committing_sessionmaker: Any, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Desk]:
    monkeypatch.setattr(registry_module, "_REGISTRY", Registry())
    yield Desk(client, committing_sessionmaker)


@pytest_asyncio.fixture
async def session(desk: Desk) -> str:
    return str((await start(desk, (await owner(desk)).application))["id"])


def held() -> Hearing:
    return get_hearing(registry_module.get_registry())


def buffered() -> int:
    transcriber = held().transcriber
    return transcriber._buffered_bytes + len(transcriber._answers)


async def send(
    desk: Desk, session_id: str, utterance: uuid.UUID, seq: int = 0, pcm: Any = SOUND
) -> Response:
    return await desk.client.put(
        f"{BASE}/sessions/{session_id}/audio/{utterance}", params={"seq": seq}, content=pcm
    )


# --------------------------------------------------------------------------
# Who may send sound, and how much
# --------------------------------------------------------------------------


async def test_a_chunk_comes_back_as_words_and_nothing_else(
    desk: Desk, session: str, decoder: type[Decoder]
) -> None:
    """No delivery score, no question asked: the words, and which chunk they cover."""
    response = await send(desk, session, uuid.uuid4())

    assert response.status_code == 200
    assert response.json() == {"seq": 0, "text": WORDS}
    view = (await desk.client.get(f"{BASE}/sessions/{session}")).json()
    assert view["questions"] == []


async def test_a_repeated_chunk_is_not_heard_twice(
    desk: Desk, session: str, decoder: type[Decoder]
) -> None:
    utterance = uuid.uuid4()
    await send(desk, session, utterance, 0)
    again = await send(desk, session, utterance, 0)

    assert again.json()["seq"] == 0
    assert decoder.heard == [len(SOUND) // 2]


@pytest.mark.parametrize("pcm", [b"\0" * 3, b"\0" * (MAX_CHUNK_BYTES + 2)])
async def test_half_a_sample_and_an_oversized_chunk_are_refused(
    desk: Desk, session: str, decoder: type[Decoder], pcm: bytes
) -> None:
    response = await send(desk, session, uuid.uuid4(), pcm=pcm)

    assert (response.status_code, code(response)) == (400, "invalid_request")
    assert decoder.heard == []
    assert buffered() == 0


async def test_a_negative_sequence_number_is_refused(
    desk: Desk, session: str, decoder: type[Decoder]
) -> None:
    assert code(await send(desk, session, uuid.uuid4(), -1)) == "invalid_request"


async def test_an_unknown_session_is_refused(desk: Desk, decoder: type[Decoder]) -> None:
    assert code(await send(desk, str(uuid.uuid4()), uuid.uuid4())) == "not_found"
    assert decoder.heard == []


@pytest.mark.parametrize("action", ["pause", "stop"])
async def test_a_session_that_is_not_active_is_refused(
    desk: Desk, session: str, decoder: type[Decoder], action: str
) -> None:
    await act(desk, session, action)

    assert code(await send(desk, session, uuid.uuid4())) == "invalid_state"
    assert decoder.heard == []


async def test_another_computer_is_refused(
    desk: Desk, session: str, decoder: type[Decoder]
) -> None:
    path = f"{BASE}/sessions/{session}/audio"
    transport = ASGITransport(app=app, client=("192.168.1.20", 5000))
    async with AsyncClient(transport=transport, base_url="http://localhost") as elsewhere:
        answers = [
            await elsewhere.put(f"{path}/{uuid.uuid4()}?seq=0", content=SOUND),
            await elsewhere.post(f"{path}/load"),
            await elsewhere.get(path),
        ]

    assert [answer.status_code for answer in answers] == [401, 401, 401]
    assert decoder.heard == []


# --------------------------------------------------------------------------
# The model: `base`, from this Mac's files
# --------------------------------------------------------------------------


@pytest.mark.parametrize("complete", [True, False])
async def test_the_model_is_base_and_is_never_downloaded(
    desk: Desk, session: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Any, complete: bool
) -> None:
    pytest.importorskip("faster_whisper")
    asked: list[tuple[str, bool]] = []
    opened: list[tuple[str, bool]] = []

    def find(name: str, *, local_files_only: bool = False) -> str:
        asked.append((name, local_files_only))
        return str(tmp_path)

    def build(path: str, *, local_files_only: bool = False, **_options: Any) -> Any:
        opened.append((path, local_files_only))
        return SimpleNamespace()

    if complete:
        (tmp_path / "tokenizer.json").write_text("{}")
    monkeypatch.setattr("faster_whisper.utils.download_model", find)
    monkeypatch.setattr("faster_whisper.WhisperModel", build)
    hearing_module._base_model.cache_clear()
    try:
        status = (await desk.client.get(f"{BASE}/sessions/{session}/audio")).json()
        assert opened == [], "asking whether the model is here loaded it"
        loaded = await desk.client.post(f"{BASE}/sessions/{session}/audio/load")
    finally:
        hearing_module._base_model.cache_clear()

    assert status == {"model": "base", "installed": complete}
    assert set(asked) == {("base", True)}
    if complete:
        assert loaded.status_code == 204
        assert opened == [(str(tmp_path), True)]
    else:
        assert code(loaded) == "internal_error"
        assert "base speech model" in loaded.json()["error"]["message"]
        assert opened == []


async def test_typing_works_when_the_model_is_missing(
    desk: Desk, session: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing() -> Any:
        raise speech.SpeechDecodeError("The local base speech model is unavailable.")

    monkeypatch.setattr(hearing_module, "_base_model", missing)
    refused = await send(desk, session, uuid.uuid4())
    typed = await desk.client.put(
        f"{BASE}/sessions/{session}/questions/1", json={"text": "How have you used Kafka?"}
    )

    assert code(refused) == "internal_error"
    assert "unavailable" in refused.json()["error"]["message"]
    assert buffered() == 0
    assert typed.status_code == 200


# --------------------------------------------------------------------------
# What is left of the sound
# --------------------------------------------------------------------------


@pytest.mark.parametrize("end", ["pause", "stop", "delete", "discard"])
async def test_every_way_to_end_drops_the_sound_and_refuses_a_late_chunk(
    desk: Desk, session: str, decoder: type[Decoder], end: str
) -> None:
    utterance = uuid.uuid4()
    await send(desk, session, utterance)
    assert buffered() > 0

    if end == "discard":
        await desk.client.delete(f"{BASE}/sessions/{session}/audio/{utterance}")
    elif end == "delete":
        await desk.client.delete(f"{BASE}/sessions/{session}")
    else:
        await act(desk, session, end)

    assert buffered() == 0
    late = await send(desk, session, utterance, 1)
    assert code(late) in {"invalid_state", "not_found"}
    assert buffered() == 0


async def test_a_chunk_still_arriving_when_the_session_stops_is_not_kept(
    desk: Desk, session: str, decoder: type[Decoder]
) -> None:
    async def slow() -> AsyncIterator[bytes]:
        yield SOUND[:1000]
        await act(desk, session, "stop")
        yield SOUND[1000:]

    assert code(await send(desk, session, uuid.uuid4(), pcm=slow())) == "invalid_state"
    assert decoder.heard == []
    assert buffered() == 0


async def test_a_chunk_being_decoded_when_the_session_stops_is_not_kept(
    desk: Desk, session: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, leave = Event(), Event()

    class Slow(Decoder):
        heard: list[int] = []

        def transcribe(self, samples: Any, **options: Any) -> tuple[Iterator[Any], None]:
            entered.set()
            assert leave.wait(5)
            return super().transcribe(samples, **options)

    monkeypatch.setattr(hearing_module, "_base_model", Slow)
    upload = asyncio.create_task(send(desk, session, uuid.uuid4()))
    assert await asyncio.to_thread(entered.wait, 5)
    stopping = asyncio.create_task(act(desk, session, "stop"))
    await asyncio.sleep(0.05)
    leave.set()
    await asyncio.gather(upload, stopping)

    assert buffered() == 0


async def test_sound_from_a_page_that_went_away_is_dropped_within_seconds(
    desk: Desk, session: str, decoder: type[Decoder], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lost connection sends no goodbye. An utterance that stops arriving is dropped."""
    assert held().transcriber._idle_seconds == hearing_module.IDLE_SECONDS <= 30
    monkeypatch.setattr(held().transcriber, "_idle_seconds", 0.05)
    await send(desk, session, uuid.uuid4())

    for _ in range(100):
        if buffered() == 0:
            break
        await asyncio.sleep(0.02)
    assert buffered() == 0


async def test_one_session_ending_leaves_another_listening(
    desk: Desk, session: str, decoder: type[Decoder]
) -> None:
    other = str((await start(desk, (await owner(desk)).application))["id"])
    await send(desk, session, uuid.uuid4())
    kept = uuid.uuid4()
    await send(desk, other, kept)

    await act(desk, session, "stop")

    assert list(held().transcriber._answers) == [(uuid.UUID(other), kept)]


async def test_sound_and_words_reach_no_file_row_or_log(
    desk: Desk,
    session: str,
    decoder: type[Decoder],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    real_open = builtins.open

    def no_writes(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        assert not set(mode) & set("wax+"), f"a file was opened for writing: {file}"
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", no_writes)
    with capture_logs() as events, caplog.at_level(logging.DEBUG):
        utterance = uuid.uuid4()
        await send(desk, session, utterance)
        await send(desk, session, utterance, 1)
        await act(desk, session, "stop")

    assert await rows(desk) == (0, 0)
    assert "Quillfeather" not in str(events) + caplog.text


async def test_a_decoder_failure_says_so_without_its_text(
    desk: Desk, session: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class Broken:
        def transcribe(self, *_args: Any, **_options: Any) -> Any:
            raise RuntimeError(WORDS)

    monkeypatch.setattr(hearing_module, "_base_model", Broken)
    with capture_logs() as events, caplog.at_level(logging.DEBUG):
        response = await send(desk, session, uuid.uuid4())

    assert code(response) == "internal_error"
    assert "Quillfeather" not in response.text + str(events) + caplog.text
    assert buffered() == 0
