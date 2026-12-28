"""In-memory streaming transcription for an AnyJob answer."""

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from importlib import import_module
from threading import Condition
from time import monotonic
from typing import Protocol, cast
from uuid import UUID

import numpy as np

from packages.interview.anyjob.speech import hearing_unavailable_detail, moonshine_model_dir
from packages.interview.live.contracts import MAX_ANSWER_SECONDS, MAX_CHUNK_BYTES, SAMPLE_RATE
from packages.interview.live.speech import (
    _BYTES_PER_SECOND,
    _IDLE_SECONDS,
    _MAX_TRACKED_ANSWERS,
    MAX_BUFFERED_BYTES,
    AudioBufferError,
)

_TAIL_SAMPLES = SAMPLE_RATE // 4
#: The library's 0.5 drops short, quiet remarks. Lower than this it stops finding the
#: pauses between sentences, and one long stretch takes over a second to read again.
_SPEECH_THRESHOLD = "0.3"
#: Read every sound given so far, not only what the library has got round to.
_READ_ALL = 1
_Key = tuple[UUID, UUID]


class _Line(Protocol):
    @property
    def text(self) -> str: ...


class _Transcript(Protocol):
    @property
    def lines(self) -> Sequence[_Line]: ...


class _Stream(Protocol):
    def start(self) -> None: ...
    def add_audio(self, samples: list[float], sample_rate: int) -> None: ...
    def update_transcription(self, flags: int) -> _Transcript: ...
    def close(self) -> None: ...


class _Transcriber(Protocol):
    def create_stream(self) -> _Stream: ...
    def close(self) -> None: ...


class HearingUnavailable(RuntimeError):
    pass


def _moonshine() -> _Transcriber:
    if detail := hearing_unavailable_detail():
        raise HearingUnavailable(detail)
    moonshine = import_module("moonshine_voice")
    return cast(
        _Transcriber,
        moonshine.Transcriber(
            str(moonshine_model_dir()),
            moonshine.ModelArch.SMALL_STREAMING,
            update_interval=0.3,
            options={"vad_threshold": _SPEECH_THRESHOLD},
        ),
    )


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
    end: int = 0
    flush_to: int = 0
    flushed: int = 0
    trailing_silence: int = 0
    seq: int = -1
    used: float = field(default_factory=monotonic)
    queued: bool = False
    text: str = ""
    error: str | None = None
    stream: _Stream | None = None


class Hearing:
    def __init__(self, load: Callable[[], _Transcriber] = _moonshine) -> None:
        self._load = load
        self._transcriber: _Transcriber | None = None
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="anyjob-hearing")
        self._changed = Condition()
        self._answers: dict[_Key, _Answer] = {}
        self._buffered = 0
        self._closed = False

    def append(self, session_id: UUID, answer_id: UUID, seq: int, pcm: bytes) -> Heard:
        key = (session_id, answer_id)
        with self._changed:
            if self._closed:
                raise HearingUnavailable("Local transcription is shutting down.")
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
            if answer.error is not None:
                raise HearingUnavailable(answer.error)
            answer.pcm.extend(pcm)
            answer.end += len(pcm)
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
            answer.flush_to = target
            if answer.flushed < target and not answer.queued and answer.error is None:
                self._queue(key, answer)
            self._changed.wait_for(
                lambda: (
                    answer.flushed >= target
                    or answer.error is not None
                    or self._answers.get(key) is not answer
                ),
                timeout=wait_s,
            )
            if self._answers.get(key) is not answer:
                return Words("", False)
            if answer.error is not None:
                raise HearingUnavailable(answer.error)
            return Words(answer.text, answer.flushed >= target)

    def discard(self, session_id: UUID) -> None:
        with self._changed:
            for key in list(self._answers):
                if key[0] == session_id:
                    self._drop(key)
            self._changed.notify_all()

    def close(self) -> None:
        with self._changed:
            if self._closed:
                return
            self._closed = True
            # Queued answers close their streams when the worker sees the removal.
            idle = [answer.stream for answer in self._answers.values() if not answer.queued]
            for answer in self._answers.values():
                self._buffered -= len(answer.pcm)
                answer.pcm.clear()
            self._answers.clear()
            self._changed.notify_all()
        self._worker.shutdown(wait=True)
        for stream in idle:
            if stream is not None:
                stream.close()
        if self._transcriber is not None:
            self._transcriber.close()
            self._transcriber = None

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
        if not answer.queued and answer.stream is not None:
            self._worker.submit(answer.stream.close)

    def _queue(self, key: _Key, answer: _Answer) -> None:
        answer.queued = True
        self._worker.submit(self._run, key, answer)

    def _run(self, key: _Key, answer: _Answer) -> None:
        while True:
            with self._changed:
                if self._answers.get(key) is not answer:
                    break
                pcm, answer.pcm = answer.pcm, bytearray()
                end = answer.end
                flush = answer.flush_to > answer.flushed
                if not pcm and not flush:
                    answer.queued = False
                    return

            error = None
            try:
                text = self._update(answer, pcm, flush)
            except HearingUnavailable as exc:
                error = str(exc)
            except Exception:
                error = "Moonshine could not transcribe the audio."

            with self._changed:
                self._buffered -= len(pcm)
                if self._answers.get(key) is not answer:
                    break
                if error is not None:
                    answer.error = error
                    self._buffered -= len(answer.pcm)
                    answer.pcm.clear()
                    self._changed.notify_all()
                    break
                answer.text = text
                if flush or answer.trailing_silence >= _TAIL_SAMPLES:
                    answer.flushed = end
                self._changed.notify_all()
        if answer.stream is not None:
            answer.stream.close()

    def _update(self, answer: _Answer, pcm: bytearray, flush: bool) -> str:
        if self._transcriber is None:
            self._transcriber = self._load()
        stream = answer.stream
        if stream is None:
            stream = answer.stream = self._transcriber.create_stream()
            stream.start()
        if pcm:
            samples = np.frombuffer(pcm, dtype="<i2")
            # Count PCM silence across chunks without classifying quiet speech as silence.
            nonzero = np.flatnonzero(samples[-_TAIL_SAMPLES:])
            if nonzero.size:
                answer.trailing_silence = min(len(samples), _TAIL_SAMPLES) - int(nonzero[-1]) - 1
            else:
                answer.trailing_silence = min(_TAIL_SAMPLES, answer.trailing_silence + len(samples))
            stream.add_audio((samples.astype(np.float32) / np.float32(32768)).tolist(), SAMPLE_RATE)
        if flush and answer.trailing_silence < _TAIL_SAMPLES:
            stream.add_audio([0.0] * (_TAIL_SAMPLES - answer.trailing_silence), SAMPLE_RATE)
            answer.trailing_silence = _TAIL_SAMPLES
        is_paused = answer.trailing_silence >= _TAIL_SAMPLES
        transcript = stream.update_transcription(_READ_ALL if is_paused else 0)
        return " ".join(line.text for line in transcript.lines)
