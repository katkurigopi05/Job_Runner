"""What the daemon measured about a call: tokens read, tokens written, and how long.

Ollama answers every chat call with these and the provider used to keep only
the text. Two things follow from keeping the rest:

- **Reading and writing are told apart.** How long before the first word is
  loading plus reading the prompt; how fast the answer comes is a separate
  number. CLAUDE.md §14 needed a benchmark to see that one engine was faster
  at the second and slower at the first.
- **A filled context is visible.** An answer that runs into the end of the
  context is not an error. Measured on Ollama 0.40.0 (2026-10-07): a prompt
  of 3,796 tokens and an answer budget of 600 in a context of 4,096 came back
  as 600 tokens written and `done_reason: "length"`, 4,396 in all. The model
  kept writing by letting go of the start of what it had been given, and the
  reply says nothing about it. Tokens read plus tokens written reaching the
  cap is the only sign.

  A prompt that is itself longer than the context is a different case and is
  not silent: the daemon refuses it (HTTP 400), and `provider._ollama_reason`
  reports both numbers.

This is a second file beside the audit trail, not more lines in it. The trail
answers "what left this machine", and `quota.py` counts its lines: one per
call. Each line here carries the digest the trail recorded for the same call,
so the two can be joined.

Counts, durations and that digest. Nothing of the prompt or the answer (§10).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any

import structlog

from packages.core.trace import current_task_id, current_trace_id
from packages.llm import audit, journal

log = structlog.get_logger(__name__)

#: The daemon reports durations in nanoseconds.
_NS_PER_MS = 1_000_000
_MS_PER_S = 1_000
TIMING_RETENTION_DAYS = 90

#: Reply field -> what it is called here.
_COUNTS = {"prompt_eval_count": "prompt_tokens", "eval_count": "answer_tokens"}
_DURATIONS = {
    "load_duration": "load_ms",
    "prompt_eval_duration": "prompt_ms",
    "eval_duration": "answer_ms",
    "total_duration": "total_ms",
}


@dataclass
class StageUsage:
    started: float = field(default_factory=perf_counter)
    tokens_in: int | None = None
    tokens_out: int | None = None


_usage: ContextVar[StageUsage | None] = ContextVar("stage_usage", default=None)


@contextmanager
def capture_usage() -> Iterator[StageUsage]:
    """Scope reported token totals to a single operation, including retries."""
    usage = StageUsage()
    token = _usage.set(usage)
    try:
        yield usage
    finally:
        _usage.reset(token)


@dataclass(frozen=True)
class CallTiming:
    """One call, as the daemon measured it. A field it did not send is None."""

    at: str
    provider: str
    model: str | None
    #: The digest the audit trail holds for this call's user prompt.
    user_sha256: str
    prompt_tokens: int | None
    answer_tokens: int | None
    load_ms: float | None
    prompt_ms: float | None
    answer_ms: float | None
    total_ms: float | None
    #: The context the request capped the model at. None when it sent no cap,
    #: as for a model Ollama hosts.
    context_limit: int | None
    #: Version 1 predates request/task correlation. See AuditEntry.
    event_version: int = 1
    trace_id: str | None = None
    task_id: str | None = None
    #: From sending the request to the first streamed chunk, measured here.
    #: None for a reply that was not streamed, and on lines written before it.
    first_token_ms: float | None = None

    @property
    def before_first_token_ms(self) -> float | None:
        """Loading the model, if it had to, plus reading the prompt.

        For a remote provider, what was measured here up to the first chunk.
        """
        if self.first_token_ms is not None:
            return self.first_token_ms
        if self.prompt_ms is None:
            return None
        return (self.load_ms or 0.0) + self.prompt_ms

    @property
    def prompt_tokens_per_second(self) -> float | None:
        return _rate(self.prompt_tokens, self.prompt_ms)

    @property
    def answer_tokens_per_second(self) -> float | None:
        return _rate(self.answer_tokens, self.answer_ms)

    @property
    def context_full(self) -> bool:
        """Whether what was read and written reached the cap.

        The answer ran into the end of the context, and the daemon made room
        by dropping the start of what the model had been given. It reports
        that as an ordinary answer, and it means the model did not have all
        of its prompt while it wrote.
        """
        if self.context_limit is None or self.prompt_tokens is None:
            return False
        return self.prompt_tokens + (self.answer_tokens or 0) >= self.context_limit


def _rate(tokens: int | None, ms: float | None) -> float | None:
    if tokens is None or not ms:
        return None
    return tokens / (ms / _MS_PER_S)


def _number(value: Any) -> int | None:
    """An integer the daemon sent, or None. A boolean is an int in Python."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def from_ollama(
    payload: dict[str, Any],
    *,
    provider: str,
    model: str | None,
    user: str,
    context_limit: int | None,
) -> CallTiming | None:
    """Read the measurements out of a chat reply. None when it carries none."""
    counts = {name: _number(payload.get(field)) for field, name in _COUNTS.items()}
    durations = {
        name: None if (ns := _number(payload.get(field))) is None else ns / _NS_PER_MS
        for field, name in _DURATIONS.items()
    }
    if all(value is None for value in (*counts.values(), *durations.values())):
        return None
    return CallTiming(
        at=datetime.now(UTC).isoformat(),
        provider=provider,
        model=model,
        user_sha256=audit.digest_of(user),
        prompt_tokens=counts["prompt_tokens"],
        answer_tokens=counts["answer_tokens"],
        load_ms=durations["load_ms"],
        prompt_ms=durations["prompt_ms"],
        answer_ms=durations["answer_ms"],
        total_ms=durations["total_ms"],
        context_limit=context_limit,
        event_version=audit.CURRENT_EVENT_VERSION,
        trace_id=current_trace_id(),
        task_id=current_task_id(),
    )


def _seconds_to_ms(start: float, end: float) -> float:
    return max(0.0, end - start) * _MS_PER_S


def from_kaggle(
    usage: Mapping[str, int],
    *,
    started: float,
    first_token_at: float | None,
    finished: float,
    model: str | None,
    user: str,
    context_limit: int | None,
) -> CallTiming:
    """A Kaggle reply's counts with the durations measured on this machine.

    `started`, `first_token_at` and `finished` are `time.monotonic()` readings.
    `first_token_at` is the first streamed chunk; None when the reply was not
    streamed, and then the time to first token is unknown, not the whole call.
    The answer rate is read over the streamed part, or over the kernel's own
    `generation_ms` when it sent one; otherwise it is unknown.
    """
    answer_tokens = _number(usage.get("completion_tokens"))
    if first_token_at is not None:
        answer_ms: float | None = _seconds_to_ms(first_token_at, finished)
    else:
        generation_ms = _number(usage.get("generation_ms"))
        answer_ms = None if generation_ms is None else float(generation_ms)
    return CallTiming(
        at=datetime.now(UTC).isoformat(),
        provider="kaggle",
        model=model,
        user_sha256=audit.digest_of(user),
        prompt_tokens=_number(usage.get("prompt_tokens")),
        answer_tokens=answer_tokens,
        load_ms=None,
        prompt_ms=None,
        answer_ms=answer_ms,
        total_ms=_seconds_to_ms(started, finished),
        context_limit=context_limit,
        event_version=audit.CURRENT_EVENT_VERSION,
        trace_id=current_trace_id(),
        task_id=current_task_id(),
        first_token_ms=(
            None if first_token_at is None else _seconds_to_ms(started, first_token_at)
        ),
    )


def note(
    payload: dict[str, Any],
    *,
    provider: str,
    model: str | None,
    user: str,
    context_limit: int | None,
) -> CallTiming | None:
    """Keep an Ollama reply's measurements and say so if the context was full."""
    return _keep(
        lambda: from_ollama(
            payload, provider=provider, model=model, user=user, context_limit=context_limit
        )
    )


def note_kaggle(
    usage: Mapping[str, int],
    *,
    started: float,
    first_token_at: float | None,
    finished: float,
    model: str | None,
    user: str,
    context_limit: int | None,
) -> CallTiming | None:
    """Keep a Kaggle reply's measurements; see `from_kaggle`."""
    return _keep(
        lambda: from_kaggle(
            usage,
            started=started,
            first_token_at=first_token_at,
            finished=finished,
            model=model,
            user=user,
            context_limit=context_limit,
        )
    )


def _keep(build: Callable[[], CallTiming | None]) -> CallTiming | None:
    """Write one call's line and log it.

    Never raises. The answer has already arrived, and a line that cannot be
    written must not turn it into a failed call.
    """
    try:
        kept = build()
        if kept is None:
            return None
        usage = _usage.get()
        if usage is not None:
            if kept.prompt_tokens is not None:
                usage.tokens_in = (usage.tokens_in or 0) + kept.prompt_tokens
            if kept.answer_tokens is not None:
                usage.tokens_out = (usage.tokens_out or 0) + kept.answer_tokens
        _append(kept)
    except Exception as exc:  # noqa: BLE001 - the measurement is optional; the answer is not
        # The type only: an OSError's message carries a path.
        log.error("llm_timing_write_failed", error=type(exc).__name__)
        return None

    log.info(
        "llm_call_timing",
        provider=kept.provider,
        model=kept.model,
        prompt_tokens=kept.prompt_tokens,
        answer_tokens=kept.answer_tokens,
        before_first_token_ms=kept.before_first_token_ms,
        answer_ms=kept.answer_ms,
        answer_tokens_per_second=kept.answer_tokens_per_second,
        trace_id=kept.trace_id,
        task_id=kept.task_id,
    )
    if kept.context_full:
        log.warning(
            "llm_context_full",
            provider=kept.provider,
            model=kept.model,
            prompt_tokens=kept.prompt_tokens,
            answer_tokens=kept.answer_tokens,
            context_limit=kept.context_limit,
        )
    return kept


def _append(kept: CallTiming) -> None:
    path = timings_path()
    with journal.locked(path, exclusive=True):
        journal.prune_unlocked(path, retention_days=TIMING_RETENTION_DAYS)
        journal.append_unlocked(path, asdict(kept))


def timings_path() -> Path:
    """Beside the audit trail, and outside storage/ for the same reason it is."""
    return audit.audit_path().with_name("llm-timings.jsonl")


def read_timings(limit: int | None = None) -> list[CallTiming]:
    """The measurements, oldest first. Empty when no local call has been made."""
    path = timings_path()
    if not path.is_file():
        return []
    with journal.locked(path, exclusive=False):
        payloads = (
            journal.read_last_payloads_unlocked(path, limit)
            if limit
            else journal.read_payloads_unlocked(path)
        )
    return [CallTiming(**payload) for payload in payloads]


def enforce_retention() -> int:
    """Apply the approved 90-day policy immediately."""
    path = timings_path()
    with journal.locked(path, exclusive=True):
        return journal.prune_unlocked(path, retention_days=TIMING_RETENTION_DAYS, force=True)
