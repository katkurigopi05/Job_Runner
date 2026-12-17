"""Exercise the live audio boundary and local PCM transcription."""

from __future__ import annotations

import builtins
import logging
import os
import re
import shutil
import subprocess
import wave
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from threading import Event
from time import perf_counter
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
from packages.interview import coach_metrics
from packages.interview.live import delivery, speech
from packages.interview.live.contracts import (
    MAX_ANSWER_SECONDS,
    MAX_CHUNK_BYTES,
    SAMPLE_RATE,
    AnswerClosed,
    Word,
    get_transcriber,
)

BYTES_PER_SECOND = 2 * SAMPLE_RATE
SESSION_ID = uuid4()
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

    monkeypatch.setattr(speech, "_whisper_model", lru_cache(maxsize=1)(Decoder))
    return calls


@pytest.fixture
def transcriber():
    instance = speech.LocalStreamingTranscriber()
    yield instance
    for key in list(instance._answers):
        instance.discard(*key)


def test_readiness_and_dependency_share_the_coach_model(local_model, transcriber):
    assert speech.get_transcriber() is get_transcriber()
    assert transcriber.ready() == ("base.en", False)
    transcriber.append(SESSION_ID, uuid4(), 0, _tone(1))
    assert transcriber.ready() == ("base.en", True)


def test_partial_coaching_uses_the_coach_counts_and_fifteen_word_boundary(monkeypatch, transcriber):
    samples = [
        "Um, we tested the queue and, you know, found the delayed retry was wrong",
        "Um, we tested the queue and, you know, found the delayed retry was entirely wrong",
    ]
    answers = iter(samples)

    def decode(_samples, **_options):
        text = next(answers)
        return text, tuple(
            Word(word=word, start=i * 0.2, end=(i + 1) * 0.2) for i, word in enumerate(text.split())
        )

    monkeypatch.setattr(speech, "_decode", decode)
    short = transcriber.append(SESSION_ID, uuid4(), 0, _tone(6))
    assert len(coach_metrics._WORD_RE.findall(short.text)) == 14
    assert short.model_dump()["live"] is None
    measured = transcriber.append(SESSION_ID, uuid4(), 0, _tone(6))
    tokens = coach_metrics._WORD_RE.findall(measured.text.lower())
    fillers = coach_metrics._extract_fillers(measured.text, tokens)
    ums = sum(token in coach_metrics.UM_TOKENS for token in tokens)
    assert len(tokens) == 15 and measured.live is not None
    reading = measured.live
    assert reading.words == 15
    assert reading.words_per_minute == 60 * len(tokens) / measured.audio_s
    assert coach_metrics.pace_status(reading.words_per_minute) == "pass"
    assert reading.pace == "good"
    assert reading.filler_count == len(fillers) + ums
    assert reading.fillers_per_100_words == round((len(fillers) + ums) * 100 / len(tokens), 2)
    assert reading.hint == delivery.HINTS["fillers"]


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

    monkeypatch.setattr(speech, "_whisper_model", Decoder)
    key = uuid4()
    previous = None
    for seq in range(24):
        chunk = samples[seq * SAMPLE_RATE : (seq + 1) * SAMPLE_RATE].tobytes()
        partial = transcriber.append(SESSION_ID, key, seq, chunk)
        assert partial.text.split() == labels[: seq + 1]
        if previous:
            assert partial.stable_text.startswith(previous.stable_text)
        if seq < 10:
            assert partial.stable_text == ""
        previous = partial
    assert partial.stable_text.split() == labels[:14]
    assert max(durations[-5:]) <= 12

    final = transcriber.finalize(SESSION_ID, key)
    assert final is not None
    assert final.text.split() == labels
    assert [word.start for word in final.words] == pytest.approx(range(24))
    assert [word.end for word in final.words] == pytest.approx([i + 0.2 for i in range(24)])
    assert final.metrics.duration_s == 24
    assert final.metrics.words == 24
    assert durations[-1] <= 12


def test_old_words_stay_tentative_until_two_passes_agree(monkeypatch, transcriber):
    guesses = iter(("first guess", "new guess", "new guess"))

    class Decoder:
        def transcribe(self, audio, **options):
            return iter(_segments(next(guesses))), None

    monkeypatch.setattr(speech, "_whisper_model", Decoder)
    key = uuid4()
    assert transcriber.append(SESSION_ID, key, 0, _tone(12)).stable_text == ""
    assert transcriber.append(SESSION_ID, key, 1, _tone(1)).stable_text == ""
    confirmed = transcriber.append(SESSION_ID, key, 2, _tone(1))
    assert confirmed.text == confirmed.stable_text == "new guess"


def test_repeated_seq_and_gap(local_model, transcriber):
    key = uuid4()
    pcm = _tone(1)
    first = transcriber.append(SESSION_ID, key, 0, pcm)
    assert transcriber.append(SESSION_ID, key, 0, pcm) == first
    after_gap = transcriber.append(SESSION_ID, key, 3, pcm)
    assert (after_gap.seq, after_gap.audio_s) == (3, 2)
    assert transcriber.append(SESSION_ID, key, 0, pcm) == after_gap
    assert transcriber.append(SESSION_ID, key, 3, pcm) == after_gap
    assert len(local_model) == 2
    assert all(options["beam_size"] == 1 for _, options in local_model)
    assert all(options["condition_on_previous_text"] is False for _, options in local_model)
    assert all(options["repetition_penalty"] > 1 for _, options in local_model)
    assert all(options["temperature"] == 0.0 for _, options in local_model)
    assert all(options["max_new_tokens"] == 48 for _, options in local_model)


def test_final_metrics_and_release(local_model, transcriber):
    key = uuid4()
    signal = np.frombuffer(_tone(2), dtype="<i2").copy()
    signal[1] = -32768
    pcm = signal.tobytes() + bytes(4 * BYTES_PER_SECOND) + _tone(2)
    transcriber.append(SESSION_ID, key, 0, pcm)

    final = transcriber.finalize(SESSION_ID, key)
    assert final is not None
    assert final.text == PRIVATE_TEXT
    assert final.words[0].start == 0
    assert final.words[0].start < final.words[0].end
    assert final.words[0].probability == 0.9
    assert local_model[-1][0] == 8 * SAMPLE_RATE
    assert local_model[-1][1]["vad_filter"] is True
    assert local_model[-1][1]["word_timestamps"] is True
    assert local_model[-1][1]["condition_on_previous_text"] is False
    assert local_model[-1][1]["temperature"] == (0.0, 0.2)
    assert local_model[-1][1]["compression_ratio_threshold"] == 2.4
    assert local_model[-1][1]["log_prob_threshold"] == -1.0
    assert local_model[-1][1]["max_new_tokens"] is None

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
    assert transcriber.finalize(SESSION_ID, key) is None
    assert transcriber._buffered_bytes == 0
    assert (SESSION_ID, key) not in transcriber._answers


def test_empty_chunk_is_acknowledged_without_decoding(monkeypatch, local_model, transcriber):
    first, second = uuid4(), uuid4()
    monkeypatch.setattr(speech, "_MAX_TRACKED_ANSWERS", 1)
    empty = transcriber.append(SESSION_ID, first, 0, b"")
    assert empty.audio_s == 0
    assert transcriber.append(SESSION_ID, first, 0, _tone(1)) == empty
    assert not local_model
    with pytest.raises(speech.AudioBufferError):
        transcriber.append(SESSION_ID, second, 0, b"")
    assert transcriber.finalize(SESSION_ID, first) is None
    assert transcriber.append(SESSION_ID, second, 0, _tone(1)).audio_s == 1


def test_discard_and_process_cap(monkeypatch, local_model, transcriber):
    monkeypatch.setattr(speech, "MAX_BUFFERED_BYTES", 2 * BYTES_PER_SECOND)
    first, second = uuid4(), uuid4()
    pcm = _tone(1)
    assert transcriber.append(SESSION_ID, first, 0, pcm * 2).audio_s == 2
    with pytest.raises(speech.AudioBufferError):
        transcriber.append(SESSION_ID, second, 0, pcm)
    assert transcriber._buffered_bytes == 2 * len(pcm)

    transcriber.discard(SESSION_ID, first)
    transcriber.discard(SESSION_ID, first)
    assert transcriber.finalize(SESSION_ID, first) is None
    assert transcriber._buffered_bytes == 0
    assert transcriber.append(SESSION_ID, second, 0, pcm).audio_s == 1


@pytest.mark.parametrize("close", ["finalize", "discard"])
def test_late_chunk_is_rejected_after_closure(local_model, transcriber, close):
    key = uuid4()
    pcm = _tone(1)
    transcriber.append(SESSION_ID, key, 0, pcm)
    getattr(transcriber, close)(SESSION_ID, key)

    for seq in (0, 1):
        with pytest.raises(AnswerClosed):
            transcriber.append(SESSION_ID, key, seq, pcm)
    assert transcriber.finalize(SESSION_ID, key) is None
    assert transcriber._buffered_bytes == 0


def test_empty_answer_closure_is_remembered_and_bounded(monkeypatch, local_model, transcriber):
    monkeypatch.setattr(speech, "_MAX_CLOSED_ANSWERS", 2)
    first, second, third = uuid4(), uuid4(), uuid4()
    transcriber.discard(SESSION_ID, first)
    assert transcriber.finalize(SESSION_ID, second) is None
    transcriber.discard(SESSION_ID, third)
    assert list(transcriber._closed_answers) == [(SESSION_ID, second), (SESSION_ID, third)]
    for key in (second, third):
        with pytest.raises(AnswerClosed):
            transcriber.append(SESSION_ID, key, 0, _tone(1))
    assert not local_model


def test_answer_cap_is_enforced_without_advancing_seq(local_model, transcriber):
    key = uuid4()
    chunk = bytes(MAX_CHUNK_BYTES)
    full_chunks, remainder = divmod(MAX_ANSWER_SECONDS * BYTES_PER_SECOND, len(chunk))
    for seq in range(full_chunks):
        transcriber.append(SESSION_ID, key, seq, chunk)
    seq = full_chunks
    with pytest.raises(speech.AudioBufferError):
        transcriber.append(SESSION_ID, key, seq, bytes(remainder + 2))
    full = transcriber.append(SESSION_ID, key, seq, bytes(remainder))
    assert full.audio_s == MAX_ANSWER_SECONDS
    with pytest.raises(speech.AudioBufferError):
        transcriber.append(SESSION_ID, key, seq + 1, b"\x00\x00")
    assert transcriber.append(SESSION_ID, key, seq, b"\x00\x00") == full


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
    transcriber.append(SESSION_ID, first, 0, _tone(1))
    now += 60
    transcriber.append(SESSION_ID, second, 0, _tone(1))
    timer = scheduled.pop(0)
    assert timer.delay == 15 * 60
    now += 14 * 60
    timer.callback()
    assert (SESSION_ID, first) not in transcriber._answers
    assert (SESSION_ID, second) in transcriber._answers
    assert transcriber._buffered_bytes == BYTES_PER_SECOND
    assert scheduled[0].delay == 60


def test_decoder_failure_can_retry_same_seq(monkeypatch, transcriber):
    fail = True

    class Decoder:
        def transcribe(self, audio, **options):
            if fail:
                raise RuntimeError(PRIVATE_TEXT)
            return iter(_segments(PRIVATE_TEXT)), None

    monkeypatch.setattr(speech, "_whisper_model", Decoder)
    key = uuid4()
    pcm = _tone(1)
    with pytest.raises(speech.SpeechDecodeError, match="Local speech transcription failed"):
        transcriber.append(SESSION_ID, key, 0, pcm)
    assert transcriber._buffered_bytes == 0
    fail = False
    assert transcriber.append(SESSION_ID, key, 0, pcm).audio_s == 1


def test_final_decoder_failure_keeps_audio_for_retry(monkeypatch, transcriber):
    final_inputs = []

    class Decoder:
        def transcribe(self, audio, **options):
            return self.generate(audio, final=bool(options["initial_prompt"])), None

        def generate(self, audio, *, final):
            if final:
                final_inputs.append(audio.copy())
                if len(final_inputs) == 1:
                    raise RuntimeError(PRIVATE_TEXT)
            yield from _segments(PRIVATE_TEXT)

    monkeypatch.setattr(speech, "_whisper_model", Decoder)
    key = uuid4()
    pcm = _tone(1)
    transcriber.append(SESSION_ID, key, 0, pcm)
    with pytest.raises(speech.SpeechDecodeError, match="Local speech transcription failed"):
        transcriber.finalize(SESSION_ID, key)
    assert transcriber._buffered_bytes == len(pcm)
    result = transcriber.finalize(SESSION_ID, key)
    assert result is not None
    assert result.text == PRIVATE_TEXT
    np.testing.assert_array_equal(final_inputs[0], final_inputs[1])
    assert transcriber.finalize(SESSION_ID, key) is None
    assert transcriber._buffered_bytes == 0


def test_upload_already_waiting_when_answer_closes_is_rejected(monkeypatch, transcriber):
    decoding, waiting, release = Event(), Event(), Event()

    class Decoder:
        def transcribe(self, audio, **options):
            if options["initial_prompt"]:
                decoding.set()
                assert release.wait(5)
            return iter(_segments(PRIVATE_TEXT)), None

    monkeypatch.setattr(speech, "_whisper_model", Decoder)
    key = uuid4()
    pcm = _tone(1)
    transcriber.append(SESSION_ID, key, 0, pcm)
    answer = transcriber._answers[SESSION_ID, key]
    lock = answer.lock

    class ObservedLock:
        def __enter__(self):
            if decoding.is_set():
                waiting.set()
            return lock.__enter__()

        def __exit__(self, *exc):
            return lock.__exit__(*exc)

    answer.lock = ObservedLock()
    with ThreadPoolExecutor(max_workers=2) as executor:
        final = executor.submit(transcriber.finalize, SESSION_ID, key)
        try:
            assert decoding.wait(5)
            late = executor.submit(transcriber.append, SESSION_ID, key, 1, pcm)
            assert waiting.wait(5)
        finally:
            release.set()
        assert final.result() is not None
        with pytest.raises(AnswerClosed):
            late.result()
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

    monkeypatch.setattr(speech, "_whisper_model", Decoder)
    pcm = _tone(1)

    def append_second():
        second_attempted.set()
        return transcriber.append(SESSION_ID, uuid4(), 0, pcm)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(transcriber.append, SESSION_ID, uuid4(), 0, pcm)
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
            assert transcriber.append(SESSION_ID, key, 0, pcm).text == PRIVATE_TEXT
            assert transcriber.finalize(SESSION_ID, key)
            retake = uuid4()
            transcriber.append(SESSION_ID, retake, 0, pcm)
            transcriber.discard(SESSION_ID, retake)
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

    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    monkeypatch.setattr("huggingface_hub.constants.HF_HUB_OFFLINE", False)
    monkeypatch.setattr("socket.socket.connect", forbid_network)
    monkeypatch.setattr("socket.socket.connect_ex", forbid_network)
    speech._whisper_model.cache_clear()
    assert transcriber.ready() == ("base.en", False)
    key = uuid4()
    half = (len(pcm) // 4) * 2
    with caplog.at_level(logging.DEBUG), structlog.testing.capture_logs() as events:
        first = transcriber.append(SESSION_ID, key, 0, pcm[:half])
        second = transcriber.append(SESSION_ID, key, 2, pcm[half:])
        final = transcriber.finalize(SESSION_ID, key)
    assert second.audio_s > first.audio_s > 0
    assert len(second.text.split()) > len(first.text.split())
    assert "measured latency" not in str(events).lower() + caplog.text.lower()
    assert final is not None
    assert "latency" in final.text.lower()
    assert final.words and all(0 <= word.start <= word.end for word in final.words)
    assert final.metrics.words > 0
    assert transcriber.ready() == ("base.en", True)
    assert list(audio_dir.iterdir()) == []


def test_e2e_cut_off_answer_finalizes_without_a_repetition_loop(transcriber):
    audio_dir = os.environ.get("INTERVIEW_LIVE_E2E_AUDIO_DIR")
    if not audio_dir:
        pytest.skip("set INTERVIEW_LIVE_E2E_AUDIO_DIR to the synthetic E2E clips")
    with wave.open(str(Path(audio_dir) / "answer3.wav"), "rb") as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (SAMPLE_RATE, 1, 2)
        frames_per_chunk = SAMPLE_RATE * 6 // 10
        key = uuid4()
        for seq in range(4):
            pcm = wav.readframes(frames_per_chunk)
            assert len(pcm) == 2 * frames_per_chunk
            transcriber.append(SESSION_ID, key, seq, pcm)

    started = perf_counter()
    final = transcriber.finalize(SESSION_ID, key)
    elapsed = perf_counter() - started
    assert final is not None and final.metrics.duration_s == 2.4
    words = re.findall(r"[a-z]+", final.text.lower())
    assert "scheduling" in words
    assert max(Counter(words).values()) <= 2
    assert max(Counter(zip(words, words[1:], strict=False)).values(), default=0) <= 2
    assert elapsed < 2, f"the cut-off finalization took {elapsed:.3f} s"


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


async def test_oversized_stream_is_rejected_without_reading_remaining_chunks(audio_app):
    app, session_id = audio_app
    path = f"/interview/live/sessions/{session_id}/answers/{uuid4()}/audio"

    async def chunks():
        yield bytes(MAX_CHUNK_BYTES)
        yield b"\x00\x00"
        pytest.fail("The audio router read beyond the rejected chunk")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.put(path, params={"seq": 0}, content=chunks())
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


async def test_pcm_samples_can_span_transport_chunks(audio_app, local_model):
    app, session_id = audio_app
    path = f"/interview/live/sessions/{session_id}/answers/{uuid4()}/audio"
    pcm = _tone(1)

    async def chunks():
        yield pcm[:1]
        yield pcm[1:]

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.put(path, params={"seq": 0}, content=chunks())
    assert response.status_code == 200
    assert response.json()["audio_s"] == 1
    assert len(local_model) == 1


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


async def test_sessions_with_the_same_answer_id_are_isolated(audio_app, local_model, transcriber):
    app, _ = audio_app
    first_session, second_session, answer = uuid4(), uuid4(), uuid4()
    app.dependency_overrides[require_active_session] = lambda: None
    prefix = "/interview/live/sessions"
    first_path = f"{prefix}/{first_session}/answers/{answer}/audio"
    second_path = f"{prefix}/{second_session}/answers/{answer}/audio"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        first = await client.put(first_path, params={"seq": 0}, content=_tone(1))
        second = await client.put(second_path, params={"seq": 1}, content=_tone(2))
        assert first.json()["audio_s"] == 1
        assert second.json()["audio_s"] == 2
        assert (await client.delete(second_path)).status_code == 204
        late = await client.put(second_path, params={"seq": 1}, content=_tone(1))
        assert late.status_code == 409
        assert late.json()["error"]["code"] == "invalid_state"

    assert transcriber.finalize(second_session, answer) is None
    result = transcriber.finalize(first_session, answer)
    assert result is not None
    assert result.metrics.duration_s == 1
    assert len(local_model) == 3


@pytest.mark.parametrize("missing_snapshot", [True, False])
async def test_missing_local_model_returns_handled_error(
    audio_app, monkeypatch, tmp_path, missing_snapshot
):
    pytest.importorskip("faster_whisper")
    calls = []

    def find_local_model(name, *, local_files_only):
        assert local_files_only is True
        calls.append(name)
        if missing_snapshot:
            raise FileNotFoundError(PRIVATE_TEXT)
        return str(tmp_path)

    def forbid_constructor(*args, **kwargs):
        pytest.fail("An incomplete snapshot reached the Whisper constructor")

    monkeypatch.setattr("faster_whisper.utils.download_model", find_local_model)
    monkeypatch.setattr("faster_whisper.WhisperModel", forbid_constructor)
    speech._whisper_model.cache_clear()
    app, session_id = audio_app
    path = f"/interview/live/sessions/{session_id}/answers/{uuid4()}/audio"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.put(path, params={"seq": 0}, content=_tone(1))
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert "local base.en speech model is unavailable" in response.json()["error"]["message"]
    assert PRIVATE_TEXT not in response.text
    assert calls == ["base.en"]


async def test_decoder_failure_uses_safe_envelope_and_logs(audio_app, monkeypatch, caplog):
    class Decoder:
        def transcribe(self, samples, **options):
            raise RuntimeError(PRIVATE_TEXT)

    monkeypatch.setattr(speech, "_whisper_model", Decoder)
    app, session_id = audio_app
    path = f"/interview/live/sessions/{session_id}/answers/{uuid4()}/audio"
    with structlog.testing.capture_logs() as events, caplog.at_level(logging.DEBUG):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.put(path, params={"seq": 0}, content=_tone(1))
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert PRIVATE_TEXT not in response.text + caplog.text + str(events)


async def test_unexpected_append_failure_is_kept_out_of_server_logs(
    audio_app, transcriber, monkeypatch, caplog
):
    def fail(*args):
        raise RuntimeError(PRIVATE_TEXT)

    monkeypatch.setattr(transcriber, "append", fail)
    app, session_id = audio_app
    path = f"/interview/live/sessions/{session_id}/answers/{uuid4()}/audio"
    with structlog.testing.capture_logs() as events, caplog.at_level(logging.DEBUG):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.put(path, params={"seq": 0}, content=_tone(1))
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert PRIVATE_TEXT not in response.text + caplog.text + str(events)
