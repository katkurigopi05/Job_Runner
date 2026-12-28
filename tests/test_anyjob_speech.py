"""The Any Job speech API, without loading Kokoro or downloading its assets."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import urllib.request
import wave
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Lock
from time import sleep
from typing import BinaryIO

import httpx
import numpy as np
import pytest
from fastapi import Request
from numpy.typing import NDArray

from apps.api.main import app
from apps.api.routers import interview_anyjob
from packages.interview.anyjob import speech

VOICE_PATH = "/interview/any-job/voices"
SPEECH_PATH = "/interview/any-job/speech"


class FakeEngine:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, float, str]] = []
        self.load_count = 0
        self.fail = False
        self.busy = Lock()

    def create(
        self, text: str, *, voice: str, speed: float, lang: str
    ) -> tuple[NDArray[np.float32], int]:
        if self.fail:
            raise RuntimeError(f"Could not pronounce {text}")
        assert self.busy.acquire(blocking=False), "Engine calls overlapped"
        try:
            self.calls.append((text, voice, speed, lang))
            sleep(0.02)  # Let the other caller try to enter the engine.
            return np.array([-1, 0, 1], dtype=np.float32), 24_000
        finally:
            self.busy.release()


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeEngine:
    fake = FakeEngine()

    def load() -> FakeEngine:
        fake.load_count += 1
        return fake

    monkeypatch.setattr(speech, "_model_dir", lambda: tmp_path)
    monkeypatch.setattr(speech, "find_spec", lambda _: object())
    monkeypatch.setattr(speech, "_engine", None)
    monkeypatch.setattr(speech, "_load_engine", load)
    (tmp_path / "model_q8.onnx").touch()
    (tmp_path / "voices.bin").touch()
    return fake


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 1))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as api:
        yield api


@pytest.mark.asyncio
async def test_voices_warms_once_and_speech_returns_a_wav(
    client: httpx.AsyncClient, engine: FakeEngine
) -> None:
    voices = await client.get(VOICE_PATH)
    assert voices.status_code == 200
    data = voices.json()
    assert data["is_ready"] is True
    assert data["detail"] is None
    assert data["default"] == "af_heart"
    assert [row["id"][:3] for row in data["voices"]] == ["af_"] * 5 + ["am_"] * 5
    assert {"id": "am_liam", "name": "Liam", "about": "man"} in data["voices"]
    assert engine.load_count == 1
    response = await client.post(SPEECH_PATH, json={"text": "Hello there.", "voice": "am_liam"})
    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/wav"
    assert response.headers["cache-control"] == "no-store"
    assert response.content[:4] == b"RIFF"
    assert response.content[8:12] == b"WAVE"
    with wave.open(io.BytesIO(response.content), "rb") as wav:
        assert wav.getframerate() == 24_000
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.readframes(3) == b"\x00\x80\x00\x00\xff\x7f"
    assert engine.calls == [("Hello there.", "am_liam", 0.92, "en-us")]
    assert engine.load_count == 1


def test_leading_silence_is_trimmed() -> None:
    rate = 24_000
    samples = np.zeros(rate // 10, dtype=np.float32)
    samples[1200:1440] = -0.25

    np.testing.assert_array_equal(speech._from_first_sound(samples, rate), samples[960:])


def test_all_silent_audio_is_left_alone() -> None:
    samples = np.zeros(2400, dtype=np.float32)

    np.testing.assert_array_equal(speech._from_first_sound(samples, 24_000), samples)


def test_soft_onset_before_louder_audio_is_kept() -> None:
    samples = np.zeros(2400, dtype=np.float32)
    samples[960:1200] = 0.001
    samples[1200:1440] = 0.25

    np.testing.assert_array_equal(speech._from_first_sound(samples, 24_000), samples[960:])


def test_two_clauses_never_overlap(engine: FakeEngine) -> None:
    start = Barrier(2, timeout=5)

    def render(text: str) -> bytes:
        start.wait()
        return speech.render(text, "af_heart")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(render, "First.")
        second = pool.submit(render, "Second.")
        assert first.result(timeout=5) == second.result(timeout=5)
    assert sorted(engine.calls) == [
        ("First.", "af_heart", 0.92, "en-us"),
        ("Second.", "af_heart", 0.92, "en-us"),
    ]
    assert engine.load_count == 1


async def test_clauses_are_made_in_order_and_dropped_ones_are_not(
    engine: FakeEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(speech, "_in_turn", asyncio.Lock())
    gone: set[str] = set()

    async def ask(text: str) -> bytes | None:
        return await speech.render_in_turn(text, "af_heart", lambda: text in gone)

    asked = [asyncio.create_task(ask(text)) for text in ("One.", "Dropped.", "Two.", "Three.")]
    await asyncio.sleep(0)
    gone.add("Dropped.")  # Talked over while it waited.
    made = await asyncio.gather(*asked)

    assert [text for text, *_ in engine.calls] == ["One.", "Two.", "Three."]
    assert [wav is None for wav in made] == [False, True, False, False]


async def test_a_clause_whose_request_was_dropped_is_never_made(
    engine: FakeEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through the whole app: its middleware hides a dropped request from `is_disconnected`."""
    busy = asyncio.Lock()
    monkeypatch.setattr(speech, "_in_turn", busy)
    body = json.dumps({"text": "Never heard.", "voice": "af_heart"}).encode()
    messages = [
        {"type": "http.request", "body": body, "more_body": False},
        {"type": "http.disconnect"},
    ]

    async def receive() -> dict[str, object]:
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    async def send(_message: object) -> None:
        pass

    noticed = asyncio.Event()
    page_left = interview_anyjob._page_left

    async def watched(request: Request) -> None:
        await page_left(request)
        noticed.set()

    monkeypatch.setattr(interview_anyjob, "_page_left", watched)
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": SPEECH_PATH,
        "raw_path": SPEECH_PATH.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"127.0.0.1:8000"), (b"content-type", b"application/json")],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8000),
    }

    await busy.acquire()
    request = asyncio.create_task(app(scope, receive, send))
    async with asyncio.timeout(5):
        await noticed.wait()
        busy.release()
        await asyncio.gather(request, return_exceptions=True)

    assert engine.calls == []


@pytest.mark.asyncio
async def test_unknown_voice_is_rejected(client: httpx.AsyncClient, engine: FakeEngine) -> None:
    response = await client.post(SPEECH_PATH, json={"voice": "unknown", "text": "Hello."})
    assert response.status_code == 400
    assert engine.load_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["package", "model_q8.onnx", "voices.bin"])
async def test_missing_assets_report_setup(
    client: httpx.AsyncClient,
    engine: FakeEngine,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    missing: str,
) -> None:
    if missing == "package":
        monkeypatch.setattr(speech, "find_spec", lambda _: None)
    else:
        (tmp_path / missing).unlink()

    def unexpected_download(*_args: object, **_kwargs: object) -> BinaryIO:
        pytest.fail("Server requests must not download files")

    monkeypatch.setattr(urllib.request, "urlopen", unexpected_download)
    voices = await client.get(VOICE_PATH)
    response = await client.post(SPEECH_PATH, json={"voice": "af_heart", "text": "Hello."})
    assert voices.status_code == 200
    assert voices.json()["is_ready"] is False
    assert "make interview-voices" in voices.json()["detail"]
    assert response.status_code < 500
    assert "INVALID_STATE" in response.text.upper()
    assert engine.load_count == 0


def test_wrong_hash_leaves_no_asset_or_temp_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model_dir = tmp_path / "kokoro"
    monkeypatch.setattr(speech, "_model_dir", lambda: model_dir)
    monkeypatch.setattr(urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(b"wrong"))
    assert speech.main() == 1
    assert list(model_dir.iterdir()) == []


@pytest.mark.asyncio
async def test_speech_text_stays_out_of_logs(
    client: httpx.AsyncClient,
    engine: FakeEngine,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    clause = "A private practice clause."
    caplog.set_level(logging.DEBUG)
    request = {"voice": "af_heart", "text": clause}
    assert (await client.post(SPEECH_PATH, json=request)).status_code == 200
    engine.fail = True
    response = await client.post(SPEECH_PATH, json=request)
    assert "INVALID_STATE" in response.text.upper()
    output = capsys.readouterr()
    assert clause not in caplog.text + output.out + output.err + response.text
