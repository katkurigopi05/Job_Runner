"""Process-local streaming interview transcription for 16 kHz mono PCM."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Lock, Timer
from time import monotonic, perf_counter
from uuid import UUID

import numpy as np
import structlog
from numpy.typing import NDArray

from packages.interview import coach_media, coach_metrics
from packages.interview.live.contracts import (
    MAX_ANSWER_SECONDS,
    MAX_CHUNK_BYTES,
    SAMPLE_RATE,
    DeliveryMetrics,
    FinalTranscript,
    PartialTranscript,
    StreamingTranscriber,
    Word,
)

log = structlog.get_logger(__name__)

_BYTES_PER_SECOND = 2 * SAMPLE_RATE
MAX_BUFFERED_BYTES = 64 * 1024 * 1024
_MAX_TRACKED_ANSWERS = 128
_IDLE_SECONDS = 15 * 60
_STABLE_LAG_S = 10
_TAIL_OVERLAP_S = 0.25
_INFERENCE_LOCK = Lock()


class AudioBufferError(ValueError):
    """The incoming PCM or its sequence exceeds the buffer's limits."""


@dataclass
class _Answer:
    pcm: bytearray = field(default_factory=bytearray)
    lock: Lock = field(default_factory=Lock)
    partial: PartialTranscript | None = None
    tentative: tuple[Word, ...] = ()
    # Audio before this boundary was agreed on by two consecutive predictions.
    committed_through: float = 0
    last_used: float = 0
    users: int = 0


def _decode(
    samples: NDArray[np.float32], *, final: bool, offset: float = 0
) -> tuple[str, tuple[Word, ...]]:
    # One deterministic pass keeps a low-confidence fragment from triggering
    # repeated decoding. Final transcription has a wider beam than partials.
    # Whisper's transcribe returns a lazy iterator. Hold the lock while consuming it.
    with _INFERENCE_LOCK:
        segments, _ = coach_media._whisper_model().transcribe(
            samples,
            language="en",
            vad_filter=True,
            word_timestamps=True,
            beam_size=2 if final else 1,
            temperature=0.0,
            initial_prompt=coach_media.WHISPER_DISFLUENCY_PROMPT if final else None,
        )
        parts: list[str] = []
        words: list[Word] = []
        for segment in segments:
            parts.append(segment.text.strip())
            for word in segment.words or ():
                token = word.word.strip()
                if token:
                    start = offset + max(0.0, word.start)
                    words.append(
                        Word(
                            word=token,
                            start=start,
                            end=max(start, offset + word.end),
                            probability=word.probability,
                        )
                    )
    return " ".join(filter(None, parts)), tuple(words)


def _partials(
    answer: _Answer, answer_id: UUID, seq: int
) -> tuple[PartialTranscript, tuple[Word, ...], float]:
    duration = len(answer.pcm) / _BYTES_PER_SECOND
    start = max(0, round((answer.committed_through - _TAIL_OVERLAP_S) * SAMPLE_RATE))
    pcm = np.frombuffer(answer.pcm, dtype="<i2", offset=2 * start)
    _, words = _decode(pcm.astype(np.float32) / 32768.0, final=False, offset=start / SAMPLE_RATE)
    # Use the midpoint to place a boundary word whose timestamps shifted slightly.
    current = tuple(
        word for word in words if (word.start + word.end) / 2 >= answer.committed_through
    )

    cutoff = max(answer.committed_through, duration - _STABLE_LAG_S)
    agreed = 0
    for previous, word in zip(answer.tentative, current, strict=False):
        if (
            max(previous.end, word.end) > cutoff
            or abs(previous.start - word.start) > 0.75
            or previous.word.casefold().strip(".,!?;:") != word.word.casefold().strip(".,!?;:")
        ):
            break
        agreed += 1

    stable = answer.partial.stable_text if answer.partial else ""
    if agreed:
        stable = " ".join(filter(None, (stable, *(word.word for word in current[:agreed]))))
    tentative = current[agreed:]

    # Advance across corroborated silence as well. Preserve context before the
    # first unconfirmed word in either prediction so it can be heard again.
    boundary = max(answer.committed_through, current[agreed - 1].end if agreed else 0)
    if answer.partial:
        for undecided in (answer.tentative[agreed:], tentative):
            if undecided:
                cutoff = min(cutoff, undecided[0].start - _TAIL_OVERLAP_S)
        boundary = max(boundary, cutoff)
    tail = " ".join(word.word for word in tentative)
    partial = PartialTranscript(
        answer_id=answer_id,
        seq=seq,
        text=" ".join(filter(None, (stable, tail))),
        stable_text=stable,
        audio_s=duration,
    )
    return partial, tentative, boundary


def _metrics(samples: NDArray[np.int16], text: str) -> DeliveryMetrics:
    duration, volume, pauses = coach_media.analyze_pcm_samples(samples, SAMPLE_RATE)
    tokens = coach_metrics._WORD_RE.findall(text.lower())
    fillers = Counter(coach_metrics._extract_fillers(text, tokens))
    fillers.update(token for token in tokens if token in coach_metrics.UM_TOKENS)
    phrases = Counter(zip(tokens, tokens[1:], tokens[2:], strict=False))
    clipping_ratio = float(np.mean(np.abs(samples.astype(np.float32)) >= 0.985 * 32768))
    return DeliveryMetrics(
        duration_s=duration,
        words=len(tokens),
        words_per_minute=round(60 * len(tokens) * SAMPLE_RATE / samples.size, 1),
        filler_count=fillers.total(),
        fillers=dict(fillers),
        long_pauses=pauses.count_gt_3s if pauses else 0,
        longest_pause_s=pauses.longest_sec if pauses else None,
        repeated_phrases=[" ".join(phrase) for phrase, count in phrases.items() if count >= 3],
        volume=volume,
        clipping_ratio=clipping_ratio,
    )


class LocalStreamingTranscriber:
    def __init__(self) -> None:
        self._answers: dict[UUID, _Answer] = {}
        self._registry_lock = Lock()
        self._buffered_bytes = 0
        self._expiry_timer: Timer | None = None

    @contextmanager
    def _locked_answer(self, answer_id: UUID, *, create: bool = False) -> Iterator[_Answer | None]:
        with self._registry_lock:
            self._expire_idle()
            answer = self._answers.get(answer_id)
            if answer is None and create:
                if len(self._answers) >= _MAX_TRACKED_ANSWERS:
                    raise AudioBufferError("Too many live interview audio buffers are open.")
                answer = self._answers[answer_id] = _Answer()
            if answer is not None:
                # Pin waiters as well as the holder so eviction cannot orphan an upload.
                answer.users += 1
        if answer is None:
            yield None
            return
        try:
            with answer.lock:
                yield answer
        finally:
            with self._registry_lock:
                answer.users -= 1
                answer.last_used = monotonic()
                if not answer.users and answer.partial is None:
                    del self._answers[answer_id]
                self._schedule_expiry()

    def _expire_idle(self) -> None:
        cutoff = monotonic() - _IDLE_SECONDS
        for answer_id, answer in list(self._answers.items()):
            if not answer.users and answer.last_used <= cutoff:
                self._buffered_bytes -= len(answer.pcm)
                del self._answers[answer_id]

    def _schedule_expiry(self) -> None:
        idle = [answer.last_used for answer in self._answers.values() if not answer.users]
        if not idle:
            if self._expiry_timer is not None:
                self._expiry_timer.cancel()
                self._expiry_timer = None
            return
        if self._expiry_timer is not None:
            return

        def expire() -> None:
            with self._registry_lock:
                if self._expiry_timer is timer:
                    self._expiry_timer = None
                    self._expire_idle()
                    self._schedule_expiry()

        timer = Timer(max(0, min(idle) + _IDLE_SECONDS - monotonic()), expire)
        timer.daemon = True
        self._expiry_timer = timer
        timer.start()

    def _reserve(self, answer: _Answer, nbytes: int) -> None:
        if len(answer.pcm) + nbytes > MAX_ANSWER_SECONDS * _BYTES_PER_SECOND:
            raise AudioBufferError("This answer has reached its audio duration limit.")
        with self._registry_lock:
            self._expire_idle()
            if self._buffered_bytes + nbytes > MAX_BUFFERED_BYTES:
                raise AudioBufferError("The live interview audio buffer is full.")
            self._buffered_bytes += nbytes

    def _release(self, nbytes: int) -> None:
        with self._registry_lock:
            self._buffered_bytes -= nbytes

    def _clear(self, answer: _Answer) -> None:
        nbytes = len(answer.pcm)
        answer.pcm = bytearray()
        answer.partial = None
        answer.tentative = ()
        answer.committed_through = 0
        self._release(nbytes)

    def append(self, answer_id: UUID, seq: int, pcm: bytes) -> PartialTranscript:
        started = perf_counter()
        if seq < 0:
            raise AudioBufferError("Audio sequence numbers must be nonnegative.")
        if len(pcm) > MAX_CHUNK_BYTES or len(pcm) % 2:
            raise AudioBufferError("Audio must be 16-bit PCM within the chunk size limit.")

        with self._locked_answer(answer_id, create=True) as answer:
            assert answer is not None
            previous = answer.partial
            if previous is not None and seq <= previous.seq:
                return previous
            if not pcm:
                answer.partial = (
                    previous.model_copy(update={"seq": seq})
                    if previous is not None
                    else PartialTranscript(
                        answer_id=answer_id, seq=seq, text="", stable_text="", audio_s=0
                    )
                )
                return answer.partial

            self._reserve(answer, len(pcm))
            original_size = len(answer.pcm)
            try:
                answer.pcm.extend(pcm)
                partial, tentative, boundary = _partials(answer, answer_id, seq)
            except BaseException:
                # A decoder exception can retain the NumPy view in a traceback.
                # Replace the bytearray rather than resizing the exported buffer.
                answer.pcm = answer.pcm[:original_size]
                self._release(len(pcm))
                raise
            answer.partial = partial
            answer.tentative = tentative
            answer.committed_through = boundary

        log.debug(
            "live_audio_append",
            answer_id=str(answer_id),
            seq=seq,
            chunk_bytes=len(pcm),
            audio_s=partial.audio_s,
            elapsed_ms=round((perf_counter() - started) * 1000, 2),
        )
        return partial

    def finalize(self, answer_id: UUID) -> FinalTranscript | None:
        started = perf_counter()
        with self._locked_answer(answer_id) as answer:
            if answer is None:
                return None
            if not answer.pcm:
                self._clear(answer)
                return None
            # Decode while holding the per-answer lock so discard/finalize cannot
            # race the same audio. The int16 view is local to this call.
            samples = np.frombuffer(answer.pcm, dtype="<i2")
            try:
                text, words = _decode(samples.astype(np.float32) / 32768.0, final=True)
                result = FinalTranscript(text=text, words=words, metrics=_metrics(samples, text))
            finally:
                del samples
                self._clear(answer)

        log.debug(
            "live_audio_finalize",
            answer_id=str(answer_id),
            audio_s=result.metrics.duration_s,
            elapsed_ms=round((perf_counter() - started) * 1000, 2),
        )
        return result

    def discard(self, answer_id: UUID) -> None:
        with self._locked_answer(answer_id) as answer:
            if answer is not None:
                self._clear(answer)

    def ready(self) -> tuple[str, bool]:
        return coach_media.WHISPER_MODEL, bool(coach_media._whisper_model.cache_info().currsize)


_TRANSCRIBER = LocalStreamingTranscriber()


def get_transcriber() -> StreamingTranscriber:
    return _TRANSCRIBER
