"""Where the time goes: named steps, written to whoever is listening.

A step is wrapped where it happens (`with step(Step.HTML): ...`) and is
recorded only inside `listening(...)`. With nobody listening `step` reads one
context variable and returns a shared object that does nothing.

A reading is a step's name, two durations and a count. There is nowhere to put
a text, a name, a path or an id, so none can end up in one (CLAUDE.md §10).

The two durations answer different questions. Three model calls of one second
that ran together took one second (`elapsed`) and add up to three (`summed`).

Wrap a step on the event loop, around the `await` of a thread, and not inside
the thread: the counters have no lock. Do not nest a step in itself, or its
`summed` counts that time twice.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from enum import StrEnum
from time import perf_counter


class Step(StrEnum):
    DATABASE_READS = "database reads"
    EVIDENCE_REFRESH = "evidence refresh"
    PLANNING = "planning"
    MODEL_CALLS = "model calls"
    SLOT_WAIT = "waiting for a slot"
    CHECKS = "checks"
    HTML = "html"
    PDF = "pdf"


@dataclass(frozen=True)
class Reading:
    """One step's total, in seconds."""

    step: Step
    count: int
    #: Time during which at least one was running.
    elapsed: float
    #: Every one's own duration, added up.
    summed: float


class _Track:
    """Running totals for spans that may overlap."""

    __slots__ = ("active", "count", "elapsed", "opened", "summed")

    def __init__(self) -> None:
        self.active = self.count = 0
        self.elapsed = self.opened = self.summed = 0.0

    def enter(self, now: float) -> None:
        if not self.active:
            self.opened = now
        self.active += 1

    def leave(self, started: float, now: float) -> None:
        self.active -= 1
        self.count += 1
        self.summed += now - started
        if not self.active:
            self.elapsed += now - self.opened


class Timings:
    """Collects the steps of one piece of work."""

    def __init__(self, clock: Callable[[], float] = perf_counter) -> None:
        self.clock = clock
        self._any = _Track()
        self._tracks: dict[Step, _Track] = {}

    def enter(self, name: Step) -> float:
        track = self._tracks.get(name)
        if track is None:
            track = self._tracks[name] = _Track()
        now = self.clock()
        track.enter(now)
        self._any.enter(now)
        return now

    def leave(self, name: Step, started: float) -> None:
        now = self.clock()
        self._tracks[name].leave(started, now)
        self._any.leave(started, now)

    @property
    def covered(self) -> float:
        """Time during which any step was running, overlaps counted once."""
        return self._any.elapsed

    def readings(self) -> tuple[Reading, ...]:
        """The finished steps, in the order `Step` lists them."""
        return tuple(
            Reading(name, track.count, track.elapsed, track.summed)
            for name in Step
            if (track := self._tracks.get(name)) is not None and track.count
        )


class _Span:
    __slots__ = ("_name", "_started", "_timings")

    def __init__(self, timings: Timings, name: Step) -> None:
        self._timings = timings
        self._name = name
        self._started = 0.0

    def __enter__(self) -> None:
        self._started = self._timings.enter(self._name)

    def __exit__(self, *_: object) -> None:
        self._timings.leave(self._name, self._started)


_listener: ContextVar[Timings | None] = ContextVar("jobrunner_timings", default=None)
_SILENT: AbstractContextManager[None] = nullcontext()


def step(name: Step) -> AbstractContextManager[None]:
    """Time the body as `name`, if anyone is listening."""
    timings = _listener.get()
    return _SILENT if timings is None else _Span(timings, name)


@contextmanager
def listening(timings: Timings) -> Iterator[Timings]:
    """Send the steps of this context, and of tasks started in it, to `timings`."""
    token = _listener.set(timings)
    try:
        yield timings
    finally:
        _listener.reset(token)
