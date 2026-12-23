"""Where the time goes in a draft: the timer, the steps that write to it, the report.

Offline but for the last test, which runs both Studio routes on the test
database with a made-up résumé and a fake model.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import asdict

import pytest

from packages.core.timing import Reading, Step, Timings, listening, step
from packages.llm.provider import StubProvider
from packages.tailor.parse import ParsedResume
from packages.tailor.studio import RoleTrack, synthesize
from packages.tailor.studio_sources import Source
from packages.tailor.targeted import run_rewrites
from scripts import draft_timings


def ticking(*times: float) -> Callable[[], float]:
    """A clock that reads these times in order."""
    left = iter(times)
    return lambda: next(left)


def test_time_passed_and_time_summed_are_kept_apart() -> None:
    # Two calls from 0 to 10 and 4 to 12, then one alone from 20 to 21.
    timings = Timings(clock=ticking(0, 4, 10, 12, 20, 21))
    with listening(timings):
        first, second = step(Step.MODEL_CALLS), step(Step.MODEL_CALLS)
        first.__enter__()
        second.__enter__()
        first.__exit__(None, None, None)
        second.__exit__(None, None, None)
        with step(Step.MODEL_CALLS):
            pass

    assert timings.readings() == (Reading(Step.MODEL_CALLS, count=3, elapsed=13, summed=19),)


def test_time_covered_counts_overlapping_steps_once() -> None:
    timings = Timings(clock=ticking(0, 2, 5, 9))
    with listening(timings), step(Step.MODEL_CALLS), step(Step.CHECKS):
        pass

    assert {r.step: r.elapsed for r in timings.readings()} == {
        Step.MODEL_CALLS: 9,
        Step.CHECKS: 3,
    }
    assert timings.covered == 9


def test_nothing_is_recorded_or_built_when_nobody_listens() -> None:
    timings = Timings()
    with listening(timings):
        pass

    assert step(Step.HTML) is step(Step.PDF)
    with step(Step.HTML), step(Step.HTML):
        pass
    assert timings.readings() == ()


def test_a_step_that_fails_is_recorded_and_the_error_is_not_kept() -> None:
    timings = Timings(clock=ticking(0, 3))
    with (
        listening(timings),
        pytest.raises(ValueError, match="private"),
        step(Step.DATABASE_READS),
    ):
        raise ValueError("private text")

    (reading,) = timings.readings()
    assert asdict(reading) == {
        "step": "database reads",
        "count": 1,
        "elapsed": 3,
        "summed": 3,
    }


async def test_a_rewrite_past_the_cap_waits_for_a_slot() -> None:
    class Capped(StubProvider):
        REWRITE_CONCURRENCY = 2

    release = asyncio.Event()
    started: list[int] = []

    async def work(index: int) -> int:
        started.append(index)
        await release.wait()
        return index

    timings = Timings()
    with listening(timings):
        running = asyncio.create_task(
            run_rewrites(Capped(), [lambda i=i: work(i) for i in range(3)])
        )
        while len(started) < 2:
            await asyncio.sleep(0)
        await asyncio.sleep(0.02)
        assert started == [0, 1]
        release.set()
        assert await running == [0, 1, 2]

    (wait,) = timings.readings()
    assert wait.step is Step.SLOT_WAIT and wait.count == 3
    assert wait.summed >= 0.015


async def test_a_draft_is_the_same_with_and_without_a_listener() -> None:
    base = ParsedResume.model_validate(draft_timings.RESUME)

    async def draft():  # noqa: ANN202
        return await synthesize(
            base,
            Source(resume=base),
            draft_timings.POSTING,
            RoleTrack.SWE,
            provider=draft_timings.FixedDelay(delay=0, slots=3),
        )

    silent = await draft()
    timings = Timings()
    with listening(timings):
        heard = await draft()

    assert heard == silent
    assert heard.calls == 3
    assert [i for i, b in enumerate(heard.bullets) if b.original != b.tailored] == [0, 3, 6]
    counts = {reading.step: reading.count for reading in timings.readings()}
    assert counts[Step.MODEL_CALLS] == 3
    assert {Step.PLANNING, Step.CHECKS, Step.HTML, Step.SLOT_WAIT} <= counts.keys()


def test_the_summary_takes_the_median_and_the_nearest_rank_p95() -> None:
    summary = draft_timings.summarize([float(n) for n in range(20, 0, -1)])
    assert (summary.runs, summary.median, summary.p95) == (20, 10.5, 19.0)


def test_the_report_keeps_the_first_run_apart() -> None:
    def run(seconds: float) -> draft_timings.Run:
        reading = Reading(Step.HTML, count=1, elapsed=seconds, summed=seconds)
        return draft_timings.Run(total=seconds, covered=seconds, readings=(reading,))

    report = draft_timings.report("Preview", [run(9.0), run(1.0), run(1.0)])
    html = next(line for line in report.splitlines() if line.startswith("html"))
    assert html.split() == ["html", "2", "1", "1000.00", "1000.00", "1000.00", "9000.00"]


def test_a_step_only_some_runs_took_stays_in_the_report() -> None:
    """Its time is out of "in no step", so leaving the row out would hide it."""

    def run(seconds: float, calls: int) -> draft_timings.Run:
        reading = Reading(Step.PDF, count=calls, elapsed=seconds, summed=seconds)
        return draft_timings.Run(seconds, seconds, (reading,) if calls else ())

    report = draft_timings.report("Save", [run(9.0, 1), run(2.0, 2), run(4.0, 2), run(0.0, 0)])
    pdf = next(line for line in report.splitlines() if line.startswith("pdf"))
    assert pdf.split() == ["pdf", "3", "2", "2000.00", "4000.00", "2000.00", "9000.00"]


@pytest.mark.parametrize(
    "url", [None, "postgresql+asyncpg://localhost/jobrunner", "postgresql+asyncpg://localhost"]
)
def test_the_command_refuses_any_database_but_a_test_one(url: str | None) -> None:
    with pytest.raises(SystemExit, match="test database"):
        draft_timings.checked_url(url)


async def test_both_routes_are_timed_and_answer_as_before(db_session) -> None:
    ids = await draft_timings.seed(db_session)
    provider = draft_timings.FixedDelay(delay=0, slots=3)
    with draft_timings.fakes(provider, evidence_delay=0):
        silent = await draft_timings.preview(db_session, ids)
        timings = Timings()
        with listening(timings):
            heard = await draft_timings.preview(db_session, ids)
        saving = Timings()
        with listening(saving):
            saved = await draft_timings.save(db_session, ids, heard)

    assert heard == silent
    assert heard.calls == 3
    counts = {reading.step: reading.count for reading in timings.readings()}
    assert counts == {
        Step.DATABASE_READS: 5,
        Step.EVIDENCE_REFRESH: 1,
        Step.PLANNING: 2,
        Step.MODEL_CALLS: 3,
        Step.SLOT_WAIT: 3,
        Step.CHECKS: 4,
        Step.HTML: 1,
    }
    assert saved.resume.version == 2
    assert {Step.DATABASE_READS, Step.EVIDENCE_REFRESH, Step.CHECKS, Step.PDF} == {
        reading.step for reading in saving.readings()
    }
