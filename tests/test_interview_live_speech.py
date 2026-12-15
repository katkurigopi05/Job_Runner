"""Exercise the live audio boundary and local PCM transcription."""

from __future__ import annotations

import builtins
import logging
import shutil
import subprocess
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest
import structlog
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from apps.api.errors import ApiError, register_error_handlers
from apps.api.routers.interview_live_audio import router
from apps.api.routers.interview_live_guard import require_active_session
from packages.core.enums import ErrorCode
from packages.interview import coach_media
from packages.interview.live import speech
from packages.interview.live.contracts import (
    MAX_ANSWER_SECONDS,
    MAX_CHUNK_BYTES,
    SAMPLE_RATE,
    get_transcriber,
)

BYTES_PER_SECOND = 2 * SAMPLE_RATE
PRIVATE_TEXT = "Um, you know, fix the queue, fix the queue, fix the queue."


def _tone(seconds: int) -> bytes:
    t = np.arange(seconds * SAMPLE_RATE) / SAMPLE_RATE
    return (np.sin(2 * np.pi * 440 * t) * 8_000).astype("<i2").tobytes()


def _segments(text: str, *, step: float = 0.25) -> list[SimpleNamespace]:
    return [
        SimpleNamespace(
            text=text,
            words=[
                SimpleNamespace(word=token, start=i * step, end=(i + 1) * step, probability=0.9)
                for i, token in enumerate(text.split())
            ],
        )
    ]


@pytest.fixture
def local_model(monkeypatch):
    """Inject a decoder with deterministic words and keep its call dimensions."""
    calls = []

    class Decoder:
        def transcribe(self, samples, **options):
            assert isinstance(samples, np.ndarray) and samples.dtype == np.float32
            calls.append((len(samples), options))
            return iter(_segments(PRIVATE_TEXT)), None

    monkeypatch.setattr(coach_media, "_whisper_model", lru_cache(maxsize=1)(Decoder))
    return calls


@pytest.fixture
def transcriber():
    instance = speech.LocalStreamingTranscriber()
    yield instance
    for answer_id in list(instance._answers):
        instance.discard(answer_id)


def test_readiness_and_dependency_share_the_coach_model(local_model, transcriber):
    assert speech.get_transcriber() is get_transcriber()
    assert transcriber.ready() == ("base.en", False)
    transcriber.append(uuid4(), 0, _tone(1))
    assert transcriber.ready() == ("base.en", True)


def test_partials_confirm_prefix_and_stop_rescanning_it(monkeypatch, transcriber):
    durations = []
    labels = [f"word{i}" for i in range(24)]
    # Encode the original second so the fake can recognize it in a tail.
    samples = np.zeros(24 * SAMPLE_RATE, dtype="<i2")
    samples[::SAMPLE_RATE] = np.arange(1, 25)

    class Decoder:
        def transcribe(self, audio, **options):
            durations.append(len(audio) / SAMPLE_RATE)
            words = []
            for index in np.flatnonzero(audio):
                value = round(float(audio[index]) * 32768)
                start = index / SAMPLE_RATE
                words.append(
                    SimpleNamespace(
                        word=labels[value - 1], start=start, end=start + 0.2, probability=0.9
                    )
                )
            return iter([SimpleNamespace(text="", words=words)]), None

    monkeypatch.setattr(coach_media, "_whisper_model", Decoder)
    key = uuid4()
    previous = None
    for seq in range(24):
        chunk = samples[seq * SAMPLE_RATE : (seq + 1) * SAMPLE_RATE].tobytes()
        partial = transcriber.append(key, seq, chunk)
        assert partial.text.split() == labels[: seq + 1]
        if previous:
            assert partial.stable_text.startswith(previous.stable_text)
        if seq < 10:
            assert partial.stable_text == ""
        previous = partial
    assert partial.stable_text.split() == labels[:14]
    assert max(durations[-5:]) <= 12


def test_old_words_stay_tentative_until_two_passes_agree(monkeypatch, transcriber):
    guesses = iter(("first guess", "new guess", "new guess"))

    class Decoder:
        def transcribe(self, audio, **options):
            return iter(_segments(next(guesses))), None

    monkeypatch.setattr(coach_media, "_whisper_model", Decoder)
    key = uuid4()
    assert transcriber.append(key, 0, _tone(12)).stable_text == ""
    assert transcriber.append(key, 1, _tone(1)).stable_text == ""
    confirmed = transcriber.append(key, 2, _tone(1))
    assert confirmed.text == confirmed.stable_text == "new guess"


def test_repeated_seq_and_gap(local_model, transcriber):
    key = uuid4()
    pcm = _tone(1)
    first = transcriber.append(key, 0, pcm)
    assert transcriber.append(key, 0, pcm) == first
    after_gap = transcriber.append(key, 3, pcm)
    assert (after_gap.seq, after_gap.audio_s) == (3, 2)
    assert transcriber.append(key, 0, pcm) == after_gap
    assert transcriber.append(key, 3, pcm) == after_gap
    assert len(local_model) == 2


def test_final_metrics_and_release(local_model, transcriber):
    key = uuid4()
    signal = np.frombuffer(_tone(2), dtype="<i2").copy()
    signal[1] = -32768
    pcm = signal.tobytes() + bytes(4 * BYTES_PER_SECOND) + _tone(2)
    transcriber.append(key, 0, pcm)

    final = transcriber.finalize(key)
    assert final is not None
    assert final.text == PRIVATE_TEXT
    assert final.words[0].start == 0
    assert final.words[0].start < final.words[0].end
    assert final.words[0].probability == 0.9
    assert local_model[-1][0] == 8 * SAMPLE_RATE
    assert local_model[-1][1]["vad_filter"] is True
    assert local_model[-1][1]["word_timestamps"] is True

    metrics = final.metrics
    assert metrics.duration_s == 8
    assert metrics.words == 12
    assert metrics.words_per_minute == 90
    assert metrics.fillers == {"um": 1, "you know": 1}
    assert metrics.filler_count == 2
    assert metrics.long_pauses == 1
    assert metrics.longest_pause_s == 4
    assert metrics.repeated_phrases == ["fix the queue"]
    assert metrics.volume == "ok"
    assert metrics.clipping_ratio == pytest.approx(1 / (8 * SAMPLE_RATE))
    assert transcriber.finalize(key) is None
    assert transcriber._buffered_bytes == 0
    assert key not in transcriber._answers


def test_empty_chunk_is_acknowledged_without_decoding(monkeypatch, local_model, transcriber):
    first, second = uuid4(), uuid4()
    monkeypatch.setattr(speech, "_MAX_TRACKED_ANSWERS", 1)
    empty = transcriber.append(first, 0, b"")
    assert empty.audio_s == 0
    assert transcriber.append(first, 0, _tone(1)) == empty
    assert not local_model
    with pytest.raises(speech.AudioBufferError):
        transcriber.append(second, 0, b"")
    assert transcriber.finalize(first) is None
    assert transcriber.append(second, 0, _tone(1)).audio_s == 1


def test_discard_and_process_cap(monkeypatch, local_model, transcriber):
    monkeypatch.setattr(speech, "MAX_BUFFERED_BYTES", 2 * BYTES_PER_SECOND)
    first, second = uuid4(), uuid4()
    pcm = _tone(1)
    assert transcriber.append(first, 0, pcm * 2).audio_s == 2
    with pytest.raises(speech.AudioBufferError):
        transcriber.append(second, 0, pcm)
    assert transcriber._buffered_bytes == 2 * len(pcm)

    transcriber.discard(first)
    transcriber.discard(first)
    assert transcriber.finalize(first) is None
    assert transcriber._buffered_bytes == 0
    assert transcriber.append(second, 0, pcm).audio_s == 1


def test_answer_cap_is_enforced_without_advancing_seq(local_model, transcriber):
    key = uuid4()
    chunk = bytes(MAX_CHUNK_BYTES)
    full_chunks, remainder = divmod(MAX_ANSWER_SECONDS * BYTES_PER_SECOND, len(chunk))
    for seq in range(full_chunks):
        transcriber.append(key, seq, chunk)
    seq = full_chunks
    with pytest.raises(speech.AudioBufferError):
        transcriber.append(key, seq, bytes(remainder + 2))
    full = transcriber.append(key, seq, bytes(remainder))
    assert full.audio_s == MAX_ANSWER_SECONDS
    with pytest.raises(speech.AudioBufferError):
        transcriber.append(key, seq + 1, b"\x00\x00")
    assert transcriber.append(key, seq, b"\x00\x00") == full


def test_stale_buffer_expires_without_a_new_upload(monkeypatch, local_model, transcriber):
    now = 1000.0
    scheduled = []

    class ClockTimer:
        def __init__(self, delay, callback):
            self.delay = delay
            self.callback = callback

        def start(self):
            scheduled.append(self)

        def cancel(self):
            pass

    monkeypatch.setattr(speech, "monotonic", lambda: now)
    monkeypatch.setattr(speech, "Timer", ClockTimer)
    first, second = uuid4(), uuid4()
    transcriber.append(first, 0, _tone(1))
    now += 60
    transcriber.append(second, 0, _tone(1))
    timer = scheduled.pop(0)
    assert timer.delay == 15 * 60
    now += 14 * 60
    timer.callback()
    assert first not in transcriber._answers
    assert second in transcriber._answers
    assert transcriber._buffered_bytes == BYTES_PER_SECOND
    assert scheduled[0].delay == 60


def test_decoder_failure_can_retry_same_seq(monkeypatch, transcriber):
    fail = True

    class Decoder:
        def transcribe(self, audio, **options):
            if fail:
                raise RuntimeError("decoder failure")
            return iter(_segments(PRIVATE_TEXT)), None

    monkeypatch.setattr(coach_media, "_whisper_model", Decoder)
    key = uuid4()
    pcm = _tone(1)
    with pytest.raises(RuntimeError, match="decoder failure"):
        transcriber.append(key, 0, pcm)
    assert transcriber._buffered_bytes == 0
    fail = False
    assert transcriber.append(key, 0, pcm).audio_s == 1
    fail = True
    with pytest.raises(RuntimeError, match="decoder failure"):
        transcriber.finalize(key)
    assert transcriber.finalize(key) is None
    assert transcriber._buffered_bytes == 0


def test_whisper_inference_is_serialized_until_generator_finishes(monkeypatch, transcriber):
    first_started, second_attempted, release = Event(), Event(), Event()
    calls = []

    class Decoder:
        def transcribe(self, audio, **options):
            return self.generate(), None

        def generate(self) -> Iterator[SimpleNamespace]:
            calls.append(None)
            if len(calls) == 1:
                first_started.set()
                assert release.wait(5)
            yield from _segments(PRIVATE_TEXT)

    monkeypatch.setattr(coach_media, "_whisper_model", Decoder)
    pcm = _tone(1)

    def append_second():
        second_attempted.set()
        return transcriber.append(uuid4(), 0, pcm)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(transcriber.append, uuid4(), 0, pcm)
        try:
            assert first_started.wait(5)
            second = executor.submit(append_second)
            assert second_attempted.wait(5)
            assert len(calls) == 1
        finally:
            release.set()
        assert first.result().audio_s == second.result().audio_s == 1
    assert len(calls) == 2


def test_audio_and_transcript_stay_out_of_files_and_logs(
    local_model, transcriber, monkeypatch, tmp_path, caplog
):
    audio_dir = tmp_path / "audio"
    audio_dir.mkdir()
    monkeypatch.chdir(audio_dir)
    pcm = _tone(1)
    key = uuid4()

    def refuse_open(*args, **kwargs):
        pytest.fail("transcription opened a file")

    with monkeypatch.context() as no_file_io:
        no_file_io.setattr(builtins, "open", refuse_open)
        no_file_io.setattr(Path, "open", refuse_open)
        with structlog.testing.capture_logs() as events, caplog.at_level(logging.DEBUG):
            assert transcriber.append(key, 0, pcm).text == PRIVATE_TEXT
            assert transcriber.finalize(key)
            transcriber.append(key, 0, pcm)
            transcriber.discard(key)
    assert list(audio_dir.iterdir()) == []
    assert events
    for entry in events:
        assert entry.keys() <= {
            "event",
            "log_level",
            "answer_id",
            "seq",
            "chunk_bytes",
            "audio_s",
            "elapsed_ms",
        }
    assert "fix the queue" not in str(events) + caplog.text


def _tts_pcm(path: Path, text: str) -> bytes:
    if not (shutil.which("say") and shutil.which("ffmpeg")):
        pytest.skip("local speech fixture requires macOS say and ffmpeg")
    aiff = path / "synthetic.aiff"
    try:
        subprocess.run(["say", "-v", "Samantha", "-o", str(aiff), text], check=True, timeout=25)
        pcm = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-i",
                str(aiff),
                "-ac",
                "1",
                "-ar",
                str(SAMPLE_RATE),
                "-f",
                "s16le",
                "pipe:1",
            ],
            capture_output=True,
            check=True,
            timeout=15,
        ).stdout
        assert pcm, "say and ffmpeg produced no synthetic audio"
        return pcm
    finally:
        aiff.unlink(missing_ok=True)


def test_cached_whisper_transcribes_local_synthetic_speech(
    monkeypatch, tmp_path, transcriber, caplog
):
    pytest.importorskip("faster_whisper")
    from faster_whisper.utils import download_model
    from huggingface_hub.errors import LocalEntryNotFoundError

    try:
        download_model("base.en", local_files_only=True)
    except LocalEntryNotFoundError:
        pytest.skip("faster-whisper base.en is not cached locally")
    pcm = _tts_pcm(
        tmp_path, "I built a simple queue. Then I measured latency and improved throughput."
    )
    audio_dir = tmp_path / "audio"
    audio_dir.mkdir()
    monkeypatch.chdir(audio_dir)

    def forbid_network(*args, **kwargs):
        pytest.fail("local Whisper contacted the network")

    monkeypatch.setattr("huggingface_hub.constants.HF_HUB_OFFLINE", True)
    monkeypatch.setattr("socket.socket.connect", forbid_network)
    key = uuid4()
    half = (len(pcm) // 4) * 2
    with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
        first = transcriber.append(key, 0, pcm[:half])
        second = transcriber.append(key, 2, pcm[half:])
        final = transcriber.finalize(key)
    assert second.audio_s > first.audio_s > 0
    assert len(second.text.split()) > len(first.text.split())
    assert "measured latency" not in str(events).lower() + caplog.text.lower()
    assert final is not None
    assert "latency" in final.text.lower()
    assert final.words and all(0 <= word.start <= word.end for word in final.words)
    assert final.metrics.words > 0
    assert list(audio_dir.iterdir()) == []


@pytest.fixture
def audio_app(transcriber):
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    known_session = uuid4()

    async def require_known_session(session_id: str):
        if session_id != str(known_session):
            raise ApiError(ErrorCode.NOT_FOUND, "No such interview session.")

    app.dependency_overrides[require_active_session] = require_known_session
    app.dependency_overrides[get_transcriber] = lambda: transcriber
    return app, known_session


@pytest.mark.parametrize("nbytes", [3, MAX_CHUNK_BYTES + 2])
async def test_rejects_invalid_audio_body(audio_app, nbytes):
    app, session_id = audio_app
    path = f"/interview/live/sessions/{session_id}/answers/{uuid4()}/audio"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        reply = await client.put(path, params={"seq": 0}, content=bytes(nbytes))
    assert reply.status_code == 400
    assert reply.json()["error"]["code"] == "invalid_request"


async def test_audio_routes_use_active_session_guard(audio_app, local_model):
    app, session_id = audio_app
    answer_id = uuid4()
    path = f"/interview/live/sessions/{session_id}/answers/{answer_id}/audio"
    unknown = path.replace(str(session_id), str(uuid4()))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        put_unknown = await client.put(unknown, params={"seq": 0}, content=_tone(1))
        delete_unknown = await client.delete(unknown)
        partial = await client.put(
            path,
            params={"seq": 0},
            content=_tone(1),
            headers={"Content-Type": "application/octet-stream"},
        )
        discarded = await client.delete(path)
    for reply in (put_unknown, delete_unknown):
        assert reply.status_code == 404
        assert reply.json()["error"]["code"] == "not_found"
    assert partial.status_code == 200
    assert partial.json()["answer_id"] == str(answer_id)
    assert partial.json()["audio_s"] == 1
    assert discarded.status_code == 204
    assert discarded.content == b""
    assert len(local_model) == 1
