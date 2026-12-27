from threading import Event
from time import monotonic
from uuid import uuid4

import numpy as np
import pytest
from numpy.typing import NDArray

from packages.interview.anyjob.hearing import Hearing, Words
from packages.interview.live.contracts import SAMPLE_RATE, Word
from packages.interview.live.speech import AudioBufferError


def pcm(value: int, seconds: float = 1) -> bytes:
    return np.full(round(seconds * SAMPLE_RATE), value, dtype="<i2").tobytes()


class FakeDecoder:
    def __init__(self, *, block_first: bool = False) -> None:
        self.entered = Event()
        self.release = Event()
        self.calls: list[tuple[float, float]] = []
        if not block_first:
            self.release.set()

    def __call__(self, samples: NDArray[np.float32], offset: float) -> tuple[str, tuple[Word, ...]]:
        self.calls.append((offset, len(samples) / SAMPLE_RATE))
        self.entered.set()
        assert self.release.wait(3)
        edges = np.r_[0, np.flatnonzero(samples[1:] != samples[:-1]) + 1, len(samples)]
        words = tuple(
            Word(
                word=str(round(float(samples[left]) * 32768)),
                start=offset + left / SAMPLE_RATE,
                end=offset + right / SAMPLE_RATE,
                probability=1,
            )
            for left, right in zip(edges[:-1], edges[1:], strict=True)
            if samples[left]
        )
        return " ".join(word.word for word in words), words


def test_append_stays_fast_and_coalesces_pending_audio() -> None:
    decoder = FakeDecoder(block_first=True)
    hearing = Hearing(decoder)
    session, answer = uuid4(), uuid4()
    try:
        hearing.append(session, answer, 0, pcm(1000))
        assert decoder.entered.wait(1)
        start = monotonic()
        heard = hearing.append(session, answer, 1, pcm(2000))
        assert monotonic() - start < 0.020
        assert heard.text == ""
        with pytest.raises(AudioBufferError, match="Expected audio sequence 2"):
            hearing.append(session, answer, 3, pcm(9000))
        hearing.append(session, answer, 1, pcm(9000))
        hearing.append(session, answer, 2, pcm(3000))
    finally:
        decoder.release.set()
    assert hearing.words(session, answer, 1) == Words("1000 2000 3000", True)
    assert decoder.calls == [(0, 1), (0, 3)]


def test_agreed_prefix_is_cut_in_the_pause_once() -> None:
    decoder = FakeDecoder()
    hearing = Hearing(decoder)
    session, answer = uuid4(), uuid4()
    for seq, value in enumerate((1000, 2000, 3000)):
        hearing.append(session, answer, seq, pcm(value) + pcm(0, 0.4))
        assert hearing.words(session, answer, 1).is_complete
    assert hearing.words(session, answer, 0) == Words("1000 2000 3000", True)
    assert decoder.calls == [(0, 1.4), (0, 2.8), (1.2, 3)]


def test_backlog_longer_than_window_is_decoded_without_losing_words() -> None:
    decoder = FakeDecoder()
    hearing = Hearing(decoder)
    session, answer = uuid4(), uuid4()
    chunk = b"".join(pcm(value * 1000) + pcm(0, 0.25) for value in range(1, 10))
    hearing.append(session, answer, 0, chunk)
    assert hearing.words(session, answer, 1) == Words(
        "1000 2000 3000 4000 5000 6000 7000 8000 9000", True
    )
    assert decoder.calls[0] == (0, 8)
    assert decoder.calls[1][0] == 7.38
    assert all(duration <= 8 for _, duration in decoder.calls)


def test_late_decode_cannot_publish_to_a_discarded_answer() -> None:
    decoder = FakeDecoder(block_first=True)
    hearing = Hearing(decoder)
    session, answer = uuid4(), uuid4()
    try:
        hearing.append(session, answer, 0, pcm(1000))
        assert decoder.entered.wait(1)
        hearing.discard(session)
        assert hearing.words(session, answer, 0).text == ""
        hearing.append(session, answer, 0, pcm(2000))
        assert hearing.words(session, answer, 0) == Words("", False)
    finally:
        decoder.release.set()
    assert hearing.words(session, answer, 1) == Words("2000", True)


def test_words_times_out_with_the_latest_available_text() -> None:
    decoder = FakeDecoder()
    hearing = Hearing(decoder)
    session, answer = uuid4(), uuid4()
    hearing.append(session, answer, 0, pcm(1000))
    assert hearing.words(session, answer, 1) == Words("1000", True)
    decoder.release.clear()
    decoder.entered.clear()
    try:
        hearing.append(session, answer, 1, pcm(2000))
        assert decoder.entered.wait(1)
        start = monotonic()
        assert hearing.words(session, answer, 0.04) == Words("1000", False)
        assert 0.035 <= monotonic() - start < 0.15
    finally:
        decoder.release.set()
    assert hearing.words(session, answer, 1) == Words("1000 2000", True)
