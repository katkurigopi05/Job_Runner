"""In-memory streaming transcription for an AnyJob answer."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from threading import Condition
from time import monotonic
from uuid import UUID

import numpy as np
from numpy.typing import NDArray

from packages.interview.live.contracts import MAX_ANSWER_SECONDS, MAX_CHUNK_BYTES, SAMPLE_RATE, Word
from packages.interview.live.speech import (
    _BYTES_PER_SECOND,
    _IDLE_SECONDS,
    _MAX_TRACKED_ANSWERS,
    MAX_BUFFERED_BYTES,
    AudioBufferError,
    _decode,
)

_WINDOW = 8 * _BYTES_PER_SECOND
_FRAME = SAMPLE_RATE // 50
_MIN_PAUSE_FRAMES = 8
_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="anyjob-hearing")
_Key = tuple[UUID, UUID]
_Decoder = Callable[[NDArray[np.float32], float], tuple[str, tuple[Word, ...]]]


@dataclass(frozen=True)
class Heard:
    seq: int
    text: str


@dataclass(frozen=True)
class Words:
    text: str
    is_complete: bool


@dataclass
class _Answer:
    pcm: bytearray = field(default_factory=bytearray)
    start: int = 0
    decoded: int = 0
    seq: int = -1
    used: float = field(default_factory=monotonic)
    queued: bool = False
    stable: str = ""
    tentative: tuple[Word, ...] = ()
    text: str = ""

    @property
    def end(self) -> int:
        return self.start + len(self.pcm)


def _whisper(samples: NDArray[np.float32], offset: float) -> tuple[str, tuple[Word, ...]]:
    return _decode(samples, final=False, offset=offset)


def _pauses(samples: NDArray[np.float32], start: int) -> list[int]:
    frames = samples[:len(samples) // _FRAME * _FRAME].reshape(-1, _FRAME)
    quiet = np.mean(frames ** 2, axis=1) < 0.01 ** 2
    edges = np.flatnonzero(np.diff(np.r_[False, quiet, False]))
    return [
        start + int(left + right) * _FRAME
        for left, right in zip(edges[::2], edges[1::2], strict=True)
        if right - left >= _MIN_PAUSE_FRAMES
    ]


def _agreement_end(answer: _Answer, words: tuple[Word, ...], end: int) -> int:
    """Latest byte where both decodes agree on the words preceding it."""
    agreed = 0
    limit = min(answer.decoded, end)
    for previous, current in zip(answer.tentative, words, strict=False):
        if (
            abs(previous.start - current.start) > 0.5
            or previous.word.casefold().strip(".,!?;:") != current.word.casefold().strip(".,!?;:")
        ):
            break
        agreed += 1

    for remainder in (answer.tentative[agreed:], words[agreed:]):
        if remainder:
            limit = min(limit, int(remainder[0].start * _BYTES_PER_SECOND))
    return limit


def _join(prefix: str, text: str) -> str:
    return " ".join(filter(None, (prefix, text)))


class Hearing:
    def __init__(self, decode: _Decoder = _whisper) -> None:
        self._decode = decode
        self._changed = Condition()
        self._answers: dict[_Key, _Answer] = {}
        self._buffered = 0

    def append(self, session_id: UUID, answer_id: UUID, seq: int, pcm: bytes) -> Heard:
        key = (session_id, answer_id)
        with self._changed:
            self._expire()
            answer = self._answers.get(key)
            if answer is not None and 0 <= seq <= answer.seq:
                answer.used = monotonic()
                return Heard(answer.seq, answer.text)
            expected = answer.seq + 1 if answer is not None else 0
            if seq != expected:
                raise AudioBufferError(f"Expected audio sequence {expected}.")
            if len(pcm) > MAX_CHUNK_BYTES or len(pcm) % 2:
                raise AudioBufferError("Audio must be 16-bit PCM within the chunk size limit.")
            end = answer.end if answer is not None else 0
            if end + len(pcm) > MAX_ANSWER_SECONDS * _BYTES_PER_SECOND:
                raise AudioBufferError("Audio exceeds the answer duration limit.")
            if self._buffered + len(pcm) > MAX_BUFFERED_BYTES:
                raise AudioBufferError("Audio exceeds the buffering limit.")
            if answer is None:
                if len(self._answers) >= _MAX_TRACKED_ANSWERS:
                    raise AudioBufferError("Too many active audio answers.")
                answer = self._answers[key] = _Answer()
            answer.pcm.extend(pcm)
            answer.seq = seq
            answer.used = monotonic()
            self._buffered += len(pcm)
            if pcm and not answer.queued:
                self._queue(key, answer)
            return Heard(answer.seq, answer.text)

    def words(self, session_id: UUID, answer_id: UUID, wait_s: float) -> Words:
        key = (session_id, answer_id)
        with self._changed:
            self._expire()
            answer = self._answers.get(key)
            if answer is None:
                return Words("", True)
            answer.used = monotonic()
            target = answer.end
            self._changed.wait_for(
                lambda: answer.decoded >= target or self._answers.get(key) is not answer,
                timeout=wait_s,
            )
            if self._answers.get(key) is not answer:
                return Words("", False)
            return Words(answer.text, answer.decoded >= target)

    def discard(self, session_id: UUID) -> None:
        with self._changed:
            for key in list(self._answers):
                if key[0] == session_id:
                    self._drop(key)
            self._changed.notify_all()

    def _expire(self) -> None:
        cutoff = monotonic() - _IDLE_SECONDS
        expired = [key for key, answer in self._answers.items() if answer.used < cutoff]
        for key in expired:
            self._drop(key)
        if expired:
            self._changed.notify_all()

    def _drop(self, key: _Key) -> None:
        answer = self._answers.pop(key)
        self._buffered -= len(answer.pcm)
        answer.pcm.clear()
        answer.stable = answer.text = ""
        answer.tentative = ()

    def _queue(self, key: _Key, answer: _Answer) -> None:
        answer.queued = True
        _WORKER.submit(self._run, key, answer)

    def _run(self, key: _Key, answer: _Answer) -> None:
        with self._changed:
            if self._answers.get(key) is not answer:
                return
            start = answer.start
            pcm = bytes(memoryview(answer.pcm)[:_WINDOW])
            end = start + len(pcm)
            available = answer.end
        try:
            samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / np.float32(32768)
            text, words = self._decode(samples, start / _BYTES_PER_SECOND)
            pauses = _pauses(samples, start)
        except Exception:
            with self._changed:
                answer.queued = False
                if self._answers.get(key) is answer and answer.end > available:
                    self._queue(key, answer)
            return

        with self._changed:
            if self._answers.get(key) is not answer:
                return
            limit = _agreement_end(answer, words, end)
            cut = max((pause for pause in pauses if pause <= limit), default=start)
            if end - start == _WINDOW and answer.end > end and cut == start:
                # An overdue window must advance even when it has no confirmed pause.
                # Leave room to decode the last part again in the next window.
                cut_limit = end - _BYTES_PER_SECOND // 4
                cut = max((pause for pause in pauses if pause <= cut_limit), default=start)
                if cut == start:
                    cut = self._fallback_cut(start, cut_limit, words)
            if cut > start:
                boundary = cut / _BYTES_PER_SECOND
                prefix = tuple(word for word in words if (word.start + word.end) / 2 < boundary)
                answer.stable = _join(answer.stable, " ".join(word.word for word in prefix))
                words = words[len(prefix):]
                text = " ".join(word.word for word in words)
                del answer.pcm[:cut - start]
                self._buffered -= cut - start
                answer.start = cut
            answer.tentative = words
            answer.text = _join(answer.stable, text)
            answer.decoded = end
            answer.queued = False
            if answer.end > end:
                self._queue(key, answer)
            self._changed.notify_all()

    @staticmethod
    def _fallback_cut(start: int, limit: int, words: tuple[Word, ...]) -> int:
        for left, right in reversed(list(zip(words, words[1:], strict=False))):
            boundary = round((left.end + right.start) / 2 * SAMPLE_RATE) * 2
            if start < boundary <= limit and left.end <= right.start:
                return boundary
        return limit
