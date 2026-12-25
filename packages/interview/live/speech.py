"""Process-local streaming interview transcription for 16 kHz mono PCM."""

from __future__ import annotations

from collections import Counter, OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from math import ceil
from pathlib import Path
from threading import Lock, Timer
from time import monotonic, perf_counter
from typing import TYPE_CHECKING
from uuid import UUID

import numpy as np
import structlog
from numpy.typing import NDArray

from packages.interview import coach_media
from packages.interview.live import delivery
from packages.interview.live.contracts import (
    MAX_ANSWER_SECONDS,
    MAX_CHUNK_BYTES,
    SAMPLE_RATE,
    AnswerClosed,
    DeliveryMetrics,
    FinalTranscript,
    PartialTranscript,
    StreamingTranscriber,
    Word,
)

if TYPE_CHECKING:
    from faster_whisper import WhisperModel

log = structlog.get_logger(__name__)

_BYTES_PER_SECOND = 2 * SAMPLE_RATE
MAX_BUFFERED_BYTES = 64 * 1024 * 1024
_MAX_TRACKED_ANSWERS = 128
_MAX_CLOSED_ANSWERS = 4096
_IDLE_SECONDS = 15 * 60
_STABLE_LAG_S = 10
_TAIL_OVERLAP_S = 0.25
# A small score penalty breaks repetitive partials without forbidding any word sequence.
_PARTIAL_REPETITION_PENALTY = 1.08
_WHISPER_WINDOW_S = 30
_PARTIAL_TOKENS_PER_SECOND = 12
_PARTIAL_MIN_TOKENS = 48
_INFERENCE_LOCK = Lock()
_AnswerKey = tuple[UUID, UUID]


class AudioBufferError(ValueError):
    """The incoming PCM or its sequence exceeds the buffer's limits."""


class SpeechDecodeError(RuntimeError):
    """A speech failure that can be reported without exposing decoder details."""


def local_snapshot(name: str) -> Path:
    """Where a complete copy of the model is on this machine. Raises when there is none."""
    from faster_whisper.utils import download_model

    snapshot = Path(download_model(name, local_files_only=True))
    # WhisperModel can otherwise fetch a fallback tokenizer, even in local-only mode.
    if not (snapshot / "tokenizer.json").is_file():
        raise FileNotFoundError
    return snapshot


def load_model(name: str) -> WhisperModel:
    try:
        from faster_whisper import WhisperModel

        snapshot = str(local_snapshot(name))
        return WhisperModel(snapshot, device="cpu", compute_type="int8", local_files_only=True)
    except Exception:
        raise SpeechDecodeError(
            f"The local {name} speech model is unavailable. Install a complete local model."
        ) from None


@lru_cache(maxsize=1)
def _whisper_model() -> WhisperModel:
    return load_model(coach_media.WHISPER_MODEL)


def _live_model() -> WhisperModel:
    """The mock interview's model, looked up at each call."""
    return _whisper_model()


@dataclass
class _Answer:
    pcm: bytearray = field(default_factory=bytearray)
    lock: Lock = field(default_factory=Lock)
    partial: PartialTranscript | None = None
    tentative: tuple[Word, ...] = ()
    committed_words: tuple[Word, ...] = ()
    # Audio before this boundary was agreed on by two consecutive predictions.
    committed_through: float = 0
    last_used: float = 0
    users: int = 0
    closed: bool = False


def _decode(
    samples: NDArray[np.float32],
    *,
    final: bool,
    offset: float = 0,
    load: Callable[[], WhisperModel] = _live_model,
) -> tuple[str, tuple[Word, ...]]:
    # Keep partials deterministic for prefix agreement. Finals get one fallback
    # per window when Whisper detects repetitive or low-confidence output.
    # Bound runaway partial decoding by the audio in one Whisper window.
    window_s = min(len(samples) / SAMPLE_RATE, _WHISPER_WINDOW_S)
    partial_budget = max(_PARTIAL_MIN_TOKENS, ceil(window_s * _PARTIAL_TOKENS_PER_SECOND))
    # Whisper's transcribe returns a lazy iterator. Hold the lock while consuming it.
    with _INFERENCE_LOCK:
        model = load()
        try:
            segments, _ = model.transcribe(
                samples,
                language="en",
                vad_filter=True,
                word_timestamps=True,
                beam_size=2 if final else 1,
                temperature=(0.0, 0.2) if final else 0.0,
                condition_on_previous_text=False,
                compression_ratio_threshold=2.4,
                log_prob_threshold=-1.0,
                repetition_penalty=1.0 if final else _PARTIAL_REPETITION_PENALTY,
                max_new_tokens=None if final else partial_budget,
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
        except Exception:
            raise SpeechDecodeError("Local speech transcription failed. Try again.") from None
    return " ".join(filter(None, parts)), tuple(words)


def _tail_start(boundary: float) -> int:
    return max(0, round((boundary - _TAIL_OVERLAP_S) * SAMPLE_RATE))


def _words_after(words: tuple[Word, ...], boundary: float) -> tuple[Word, ...]:
    # Use the midpoint to place a boundary word whose timestamps shifted slightly.
    return tuple(word for word in words if (word.start + word.end) / 2 >= boundary)


def _partials(
    answer: _Answer, answer_id: UUID, seq: int, load: Callable[[], WhisperModel]
) -> tuple[PartialTranscript, tuple[Word, ...], tuple[Word, ...], float]:
    duration = len(answer.pcm) / _BYTES_PER_SECOND
    start = _tail_start(answer.committed_through)
    pcm = np.frombuffer(answer.pcm, dtype="<i2", offset=2 * start)
    _, words = _decode(
        pcm.astype(np.float32) / 32768.0, final=False, offset=start / SAMPLE_RATE, load=load
    )
    current = _words_after(words, answer.committed_through)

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
    text = " ".join(filter(None, (stable, tail)))
    partial = PartialTranscript(
        answer_id=answer_id,
        seq=seq,
        text=text,
        stable_text=stable,
        audio_s=duration,
        live=delivery.live(text, duration),  # Wave 2's coaching strip; None under 15 words
    )
    return partial, current[:agreed], tentative, boundary


def _final_transcript(answer: _Answer, load: Callable[[], WhisperModel]) -> FinalTranscript:
    samples = np.frombuffer(answer.pcm, dtype="<i2")
    start = _tail_start(answer.committed_through) if answer.committed_words else 0
    text, words = _decode(
        samples[start:].astype(np.float32) / 32768.0,
        final=True,
        offset=start / SAMPLE_RATE,
        load=load,
    )
    if start:
        if text and not words:
            # Untimed text cannot safely be stitched across the overlap.
            text, words = _decode(samples.astype(np.float32) / 32768.0, final=True, load=load)
        else:
            tail = _words_after(words, answer.committed_through)
            last_end = answer.committed_words[-1].end
            if tail and tail[0].start < last_end:
                tail = (tail[0].model_copy(update={"start": last_end}), *tail[1:])
            words = answer.committed_words + tail
            text = " ".join(word.word for word in words)
    return FinalTranscript(text=text, words=words, metrics=_metrics(samples, text))


def _metrics(samples: NDArray[np.int16], text: str) -> DeliveryMetrics:
    duration, volume, pauses = coach_media.analyze_pcm_samples(samples, SAMPLE_RATE)
    tokens = delivery.tokens(text)
    fillers = delivery.fillers(text, tokens)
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
    """`load` gives the model to decode with, and `idle_seconds` is how long the
    audio of an answer that stopped arriving is kept."""

    def __init__(
        self,
        load: Callable[[], WhisperModel] = _live_model,
        idle_seconds: float = _IDLE_SECONDS,
    ) -> None:
        self._load = load
        self._idle_seconds = idle_seconds
        self._answers: dict[_AnswerKey, _Answer] = {}
        self._closed_answers: OrderedDict[_AnswerKey, None] = OrderedDict()
        self._registry_lock = Lock()
        self._buffered_bytes = 0
        self._expiry_timer: Timer | None = None

    @contextmanager
    def _locked_answer(self, key: _AnswerKey, *, create: bool = False) -> Iterator[_Answer | None]:
        with self._registry_lock:
            self._expire_idle()
            answer = self._answers.get(key)
            if key in self._closed_answers:
                if create:
                    raise AnswerClosed
                answer = None
            elif answer is None:
                if create:
                    if len(self._answers) >= _MAX_TRACKED_ANSWERS:
                        raise AudioBufferError("Too many live interview audio buffers are open.")
                    answer = self._answers[key] = _Answer()
                else:
                    # Close an empty answer atomically with the lookup (typed answer or retake).
                    self._remember_closed(key)
            if answer is not None:
                # Pin waiters as well as the holder so eviction cannot orphan an upload.
                answer.users += 1
        if answer is None:
            yield None
            return
        try:
            with answer.lock:
                if answer.closed and create:
                    raise AnswerClosed
                yield None if answer.closed else answer
        finally:
            with self._registry_lock:
                answer.users -= 1
                answer.last_used = monotonic()
                if not answer.users and answer.partial is None:
                    del self._answers[key]
                self._schedule_expiry()

    def _remember_closed(self, key: _AnswerKey) -> None:
        self._closed_answers[key] = None
        if len(self._closed_answers) > _MAX_CLOSED_ANSWERS:
            self._closed_answers.popitem(last=False)

    def _expire_idle(self) -> None:
        cutoff = monotonic() - self._idle_seconds
        for key, answer in list(self._answers.items()):
            if not answer.users and answer.last_used <= cutoff:
                self._buffered_bytes -= len(answer.pcm)
                del self._answers[key]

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

        timer = Timer(max(0, min(idle) + self._idle_seconds - monotonic()), expire)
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

    def _close(self, key: _AnswerKey, answer: _Answer) -> None:
        nbytes = len(answer.pcm)
        answer.pcm = bytearray()
        answer.partial = None
        answer.tentative = ()
        answer.committed_words = ()
        answer.closed = True
        with self._registry_lock:
            self._buffered_bytes -= nbytes
            self._remember_closed(key)

    def append(self, session_id: UUID, answer_id: UUID, seq: int, pcm: bytes) -> PartialTranscript:
        started = perf_counter()
        if seq < 0:
            raise AudioBufferError("Audio sequence numbers must be nonnegative.")
        if len(pcm) > MAX_CHUNK_BYTES or len(pcm) % 2:
            raise AudioBufferError("Audio must be 16-bit PCM within the chunk size limit.")

        with self._locked_answer((session_id, answer_id), create=True) as answer:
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
                partial, committed, tentative, boundary = _partials(
                    answer, answer_id, seq, self._load
                )
            except BaseException:
                # A decoder exception can retain the NumPy view in a traceback.
                # Replace the bytearray rather than resizing the exported buffer.
                answer.pcm = answer.pcm[:original_size]
                self._release(len(pcm))
                raise
            answer.partial = partial
            answer.tentative = tentative
            answer.committed_words += committed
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

    def finalize(self, session_id: UUID, answer_id: UUID) -> FinalTranscript | None:
        started = perf_counter()
        key = (session_id, answer_id)
        with self._locked_answer(key) as answer:
            if answer is None:
                return None
            if not answer.pcm:
                self._close(key, answer)
                return None
            result = _final_transcript(answer, self._load)
            self._close(key, answer)

        log.debug(
            "live_audio_finalize",
            answer_id=str(answer_id),
            audio_s=result.metrics.duration_s,
            elapsed_ms=round((perf_counter() - started) * 1000, 2),
        )
        return result

    def discard(self, session_id: UUID, answer_id: UUID) -> None:
        key = (session_id, answer_id)
        with self._locked_answer(key) as answer:
            if answer is not None:
                self._close(key, answer)

    def ready(self) -> tuple[str, bool]:
        return coach_media.WHISPER_MODEL, bool(_whisper_model.cache_info().currsize)


_TRANSCRIBER = LocalStreamingTranscriber()


def get_transcriber() -> StreamingTranscriber:
    return _TRANSCRIBER
