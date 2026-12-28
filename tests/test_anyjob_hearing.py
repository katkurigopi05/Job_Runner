from collections.abc import Iterator
from dataclasses import dataclass
from threading import Event
from time import monotonic
from uuid import uuid4

import numpy as np
import pytest

from packages.interview.anyjob import hearing as hearing_module
from packages.interview.anyjob.hearing import Hearing, Words
from packages.interview.live.contracts import SAMPLE_RATE
from packages.interview.live.speech import AudioBufferError


def pcm(value: int, seconds: float = 1) -> bytes:
    return np.full(round(seconds * SAMPLE_RATE), value, dtype="<i2").tobytes()


@dataclass
class Line:
    text: str


@dataclass
class Transcript:
    lines: list[Line]


class FakeStream:
    def __init__(self, engine: "FakeTranscriber") -> None:
        self.engine = engine
        self.started = False
        self.closed = False
        self.samples: list[int] = []
        self.read: list[Line] = []

    def start(self) -> None:
        self.started = True

    def add_audio(self, samples: list[float], sample_rate: int) -> None:
        assert self.started and not self.closed
        assert sample_rate == SAMPLE_RATE
        self.engine.entered.set()
        assert self.engine.release.wait(3)
        self.samples.extend(round(sample * 32768) for sample in samples)

    def update_transcription(self, flags: int) -> Transcript:
        """Like the library: without the flag, the newest sound may not be read yet."""
        if flags != 1:
            return Transcript(self.read)
        samples = np.asarray(self.samples)
        edges = np.r_[0, np.flatnonzero(samples[1:] != samples[:-1]) + 1, len(samples)]
        lines = [
            Line(str(samples[left]))
            for left, right in zip(edges[:-1], edges[1:], strict=True)
            if samples[left] and len(samples) - right >= SAMPLE_RATE // 4
        ]
        self.read = lines
        return Transcript(lines)

    def close(self) -> None:
        assert not self.closed
        self.closed = True


class FakeTranscriber:
    def __init__(self) -> None:
        self.entered = Event()
        self.release = Event()
        self.release.set()
        self.streams: list[FakeStream] = []
        self.closed = False

    def create_stream(self) -> FakeStream:
        stream = FakeStream(self)
        self.streams.append(stream)
        return stream

    def close(self) -> None:
        assert all(stream.closed for stream in self.streams)
        self.closed = True


@pytest.fixture
def listening() -> Iterator[tuple[Hearing, FakeTranscriber]]:
    engine = FakeTranscriber()
    hearing = Hearing(lambda: engine)
    try:
        yield hearing, engine
    finally:
        engine.release.set()
        hearing.close()


def test_order_coalescing_and_no_audio_replay(listening: tuple[Hearing, FakeTranscriber]) -> None:
    hearing, engine = listening
    engine.release.clear()
    session, answer = uuid4(), uuid4()
    hearing.append(session, answer, 0, pcm(1000))
    assert engine.entered.wait(1)
    start = monotonic()
    heard = hearing.append(session, answer, 1, pcm(2000))
    assert monotonic() - start < 0.020
    assert heard.text == ""
    with pytest.raises(AudioBufferError, match="Expected audio sequence 2"):
        hearing.append(session, answer, 3, pcm(9000))
    hearing.append(session, answer, 1, pcm(9000))
    hearing.append(session, answer, 2, pcm(3000))
    engine.release.set()
    assert hearing.words(session, answer, 1) == Words("1000 2000 3000", True)
    (stream,) = engine.streams
    assert stream.samples == [1000] * SAMPLE_RATE + [2000] * SAMPLE_RATE + [3000] * SAMPLE_RATE + [
        0
    ] * (SAMPLE_RATE // 4)


def test_final_word_and_resumed_talking(listening: tuple[Hearing, FakeTranscriber]) -> None:
    hearing, engine = listening
    session, answer = uuid4(), uuid4()
    hearing.append(session, answer, 0, pcm(1000) + pcm(0, 0.125))
    assert hearing.words(session, answer, 1) == Words("1000", True)
    assert hearing.words(session, answer, 0) == Words("1000", True)
    hearing.append(session, answer, 1, pcm(2000) + pcm(0, 0.125))
    hearing.append(session, answer, 2, pcm(0, 0.125))
    assert hearing.words(session, answer, 1) == Words("1000 2000", True)
    (stream,) = engine.streams
    assert stream.samples == (
        [1000] * SAMPLE_RATE
        + [0] * (SAMPLE_RATE // 4)
        + [2000] * SAMPLE_RATE
        + [0] * (SAMPLE_RATE // 4)
    )


def test_limits_and_expiry(
    listening: tuple[Hearing, FakeTranscriber], monkeypatch: pytest.MonkeyPatch
) -> None:
    hearing, engine = listening
    session, answer = uuid4(), uuid4()
    monkeypatch.setattr(hearing_module, "MAX_CHUNK_BYTES", len(pcm(1000)))
    monkeypatch.setattr(hearing_module, "MAX_ANSWER_SECONDS", 1)
    monkeypatch.setattr(hearing_module, "MAX_BUFFERED_BYTES", len(pcm(1000)))
    monkeypatch.setattr(hearing_module, "_MAX_TRACKED_ANSWERS", 1)
    with pytest.raises(AudioBufferError, match="16-bit PCM"):
        hearing.append(session, answer, 0, b"x")
    with pytest.raises(AudioBufferError, match="chunk size"):
        hearing.append(session, answer, 0, pcm(1000, 2))
    engine.release.clear()
    hearing.append(session, answer, 0, pcm(1000))
    assert engine.entered.wait(1)
    with pytest.raises(AudioBufferError, match="duration"):
        hearing.append(session, answer, 1, pcm(1000))
    with pytest.raises(AudioBufferError, match="buffering"):
        hearing.append(session, uuid4(), 0, pcm(2000))
    engine.release.set()
    assert hearing.words(session, answer, 1).is_complete
    with pytest.raises(AudioBufferError, match="active audio answers"):
        hearing.append(session, uuid4(), 0, pcm(2000))
    with monkeypatch.context() as expired:
        expired.setattr(hearing_module, "monotonic", lambda: monotonic() + 10**6)
        assert hearing.words(session, answer, 0) == Words("", True)
    hearing.close()
    assert engine.closed


def test_discard_while_working_and_shutdown(listening: tuple[Hearing, FakeTranscriber]) -> None:
    hearing, engine = listening
    engine.release.clear()
    session, answer = uuid4(), uuid4()
    hearing.append(session, answer, 0, pcm(1000))
    assert engine.entered.wait(1)
    hearing.discard(session)
    assert hearing.words(session, answer, 0) == Words("", True)
    hearing.append(session, answer, 0, pcm(2000))
    assert hearing.words(session, answer, 0) == Words("", False)
    engine.release.set()
    assert hearing.words(session, answer, 1) == Words("2000", True)
    first, second = engine.streams
    assert first.closed
    assert not second.closed
    hearing.close()
    assert second.closed and engine.closed


def test_words_timeout_returns_latest_text(listening: tuple[Hearing, FakeTranscriber]) -> None:
    hearing, engine = listening
    session, answer = uuid4(), uuid4()
    hearing.append(session, answer, 0, pcm(1000))
    assert hearing.words(session, answer, 1) == Words("1000", True)
    engine.release.clear()
    engine.entered.clear()
    hearing.append(session, answer, 1, pcm(2000))
    assert engine.entered.wait(1)
    assert hearing.words(session, answer, 0.04) == Words("1000", False)
    engine.release.set()
    assert hearing.words(session, answer, 1) == Words("1000 2000", True)
