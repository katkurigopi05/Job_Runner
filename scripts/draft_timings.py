"""Where the time goes when a résumé draft is made, step by step.

    TEST_DATABASE_URL=... python -m scripts.draft_timings
    TEST_DATABASE_URL=... python -m scripts.draft_timings --runs 40 --delay 0.5 --slots 2

Runs the two real Studio routes, preview then save, on a made-up nine-bullet
résumé. Bullets 0, 3 and 6 can gain a term, so only those need the model. The
model and the GitHub check are fakes that wait a fixed time and send nothing:
their rows say how often each is waited for, not how fast a real one is.

The database is a real one and has to be a test one. Everything happens in one
transaction, tables included, and is rolled back. No file is written.

"passed" is the time during which a step was running. "summed" adds up every
call's own time, so calls that ran together count once in the first and each in
the second. The first run pays for imports and caches and is shown apart.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import os
import statistics
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from time import perf_counter
from unittest.mock import MagicMock, patch

import structlog
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from apps.api.routers import resume_studio
from packages.core.config import get_settings
from packages.core.models import Base, Candidate, Profile, Project, Resume, User
from packages.core.schemas_studio import (
    EvidenceState,
    StudioPreview,
    StudioRequest,
    StudioSave,
    StudioSaved,
)
from packages.core.timing import Reading, Step, Timings, listening, step
from packages.llm.provider import StubProvider

MIN_RUNS = 20
DEFAULT_DELAY = 0.2
DEFAULT_EVIDENCE_DELAY = 0.05
#: What the Kaggle provider allows at once.
DEFAULT_SLOTS = 3
COST_LOOPS = 50_000
MS = 1000
TEST_DATABASE_PREFIX = "jobrunner_test"
#: The shipped value of each setting that changes the work timed here, so two
#: machines with different `.env` files time the same thing.
SHIPPED = {
    "LLM_TASK_TAILOR": "auto",
    "RESUME_LAYOUT": "standard",
    "TAILOR_FABRICATION_GUARD": "true",
}

POSTING = "Requirements:\nAutomated testing, PostgreSQL and Kubernetes.\n"
BULLETS = [
    "Loaded 1,000 billing records with pytest checks.",
    "Wrote the on-call handbook for the support rotation.",
    "Answered 40 tickets a week from the billing team.",
    "Moved 12 invoice tables to Postgres without downtime.",
    "Ran the weekly review of open incidents.",
    "Trained two new hires on the release steps.",
    "Deployed 9 internal services on k8s for the finance group.",
    "Wrote the monthly report for the finance group.",
    "Kept the office asset list up to date.",
]
#: What the fake model answers for the three bullets that can gain a term.
ANSWERS = {
    BULLETS[0]: "Loaded 1,000 billing records with automated testing via pytest checks.",
    BULLETS[3]: "Moved 12 invoice tables to PostgreSQL without downtime.",
    BULLETS[6]: "Deployed 9 internal services on Kubernetes for the finance group.",
}
SKILLS = "Languages  Python, pandas"
RESUME = {
    "contact": {"name": "Fixture Owner", "email": "fixture@example.com", "links": []},
    "preamble": [],
    "sections": {"experience": BULLETS, "skills": [SKILLS]},
    "raw_lines": ["Experience", *BULLETS, "Skills", SKILLS],
}


class FixedDelay(StubProvider):
    """Answers a known bullet after a fixed wait. No network and no audit row."""

    def __init__(self, delay: float, slots: int) -> None:
        super().__init__()
        self.REWRITE_CONCURRENCY = slots
        self._delay = delay

    async def complete(
        self, system: str, user: str, *, max_tokens: int = 1024, temperature: float = 0.2
    ) -> str:
        await asyncio.sleep(self._delay)
        return ANSWERS[user.splitlines()[1]]


@dataclass(frozen=True)
class Ids:
    candidate: uuid.UUID
    profile: uuid.UUID
    project: uuid.UUID


@dataclass(frozen=True)
class Run:
    """One route call, in seconds."""

    total: float
    covered: float
    readings: tuple[Reading, ...]


@dataclass(frozen=True)
class Summary:
    runs: int
    median: float
    p95: float


def summarize(values: Sequence[float]) -> Summary:
    """The median, and the nearest-rank 95th percentile."""
    ordered = sorted(values)
    return Summary(
        runs=len(ordered),
        median=statistics.median(ordered),
        p95=ordered[math.ceil(0.95 * len(ordered)) - 1],
    )


def checked_url(url: str | None) -> str:
    """`url`, if it names a test database."""
    try:
        name = make_url(url or "").database or ""
    except ArgumentError:
        name = ""
    if not url or not name.startswith(TEST_DATABASE_PREFIX):
        raise SystemExit(
            f"Set TEST_DATABASE_URL to a test database (a name starting {TEST_DATABASE_PREFIX})."
        )
    return url


async def seed(session: AsyncSession) -> Ids:
    """A made-up candidate with the nine-bullet résumé and one public project."""
    suffix = uuid.uuid4().hex[:8]
    email = f"timings-{suffix}@example.com"
    user = User(email=email)
    session.add(user)
    await session.flush()
    candidate = Candidate(user_id=user.id, name="Fixture Owner", email=email)
    session.add(candidate)
    await session.flush()
    resume = Resume(
        candidate_id=candidate.id, version=1, storage_ref=f"r/{suffix}", parsed_json=RESUME
    )
    # No description, so the project itself is never a model call.
    project = Project(
        candidate_id=candidate.id,
        external_id="1",
        name="fixture-kit",
        full_name="fixture/fixture-kit",
        url="https://example.com/fixture-kit",
        language="Python",
        topics_json=["kubernetes"],
    )
    session.add_all([resume, project])
    await session.flush()
    profile = Profile(candidate_id=candidate.id, label="default", base_resume_id=resume.id)
    session.add(profile)
    await session.flush()
    return Ids(candidate.id, profile.id, project.id)


@contextmanager
def fakes(provider: FixedDelay, evidence_delay: float) -> Iterator[None]:
    """Stand in for everything a draft reaches outside this process but the database."""

    async def refresh(projects: list[Project]) -> tuple[list[Project], str, EvidenceState]:
        await asyncio.sleep(evidence_delay)
        return projects, "Fake check.", "checked"

    storage = MagicMock()
    storage.return_value.put_new.side_effect = lambda key, _: key
    router = MagicMock()
    router.tailor_resume.return_value = router.build_provider.return_value = provider
    with (
        patch.object(resume_studio, "llm_router", router),
        patch.object(resume_studio, "refresh_projects", refresh),
        patch.object(resume_studio, "get_storage", storage),
    ):
        yield


async def preview(session: AsyncSession, ids: Ids) -> StudioPreview:
    return await resume_studio.synthesize_draft(
        StudioRequest(
            candidate_id=ids.candidate,
            profile_id=ids.profile,
            job_description=POSTING,
            use_model=True,
            live_projects=True,
            selected_project_ids=[ids.project],
        ),
        session,
    )


async def save(session: AsyncSession, ids: Ids, draft: StudioPreview) -> StudioSaved:
    return await resume_studio.save_draft(
        StudioSave.model_validate(
            {
                "candidate_id": ids.candidate,
                "profile_id": ids.profile,
                "base_resume_id": draft.base_resume_id,
                "job_description": POSTING,
                "live_projects": True,
                "selected_project_ids": [pick.id for pick in draft.projects if pick.chosen],
                "contact": draft.contact.model_dump(),
                "sections": draft.sections,
                "rewrites": [
                    {"original": bullet.original, "tailored": bullet.tailored}
                    for bullet in draft.bullets
                    if bullet.original != bullet.tailored
                ],
            }
        ),
        session,
    )


async def timed_pair(session: AsyncSession, ids: Ids) -> tuple[Run, Run]:
    """One preview and one save, each with its own timings."""
    previewing, saving = Timings(), Timings()
    started = perf_counter()
    with listening(previewing):
        draft = await preview(session, ids)
    drafted = perf_counter()
    with listening(saving):
        await save(session, ids, draft)
    saved = perf_counter()
    return (
        Run(drafted - started, previewing.covered, previewing.readings()),
        Run(saved - drafted, saving.covered, saving.readings()),
    )


def _row(name: str, calls: int, passed: Sequence[float], summed: Sequence[float]) -> str:
    """One line. The first value of each list is the first run."""
    rest = summarize(passed[1:])
    cells = (rest.median, rest.p95, statistics.median(summed[1:]), passed[0])
    return f"{name:<20}{rest.runs:>5}{calls:>7}" + "".join(
        f"{value * MS:>12.2f}" for value in cells
    )


def report(title: str, runs: Sequence[Run]) -> str:
    """The table for one route, in milliseconds, with the first run apart."""
    lines = [
        f"{title} (ms)",
        f"{'step':<20}{'runs':>5}{'calls':>7}"
        f"{'passed p50':>12}{'passed p95':>12}{'summed p50':>12}{'first run':>12}",
    ]
    by_run = [{reading.step: reading for reading in run.readings} for run in runs]
    for name in Step:
        if not any(name in readings for readings in by_run):
            continue
        # A run that skipped the step spent nothing on it.
        skipped = Reading(name, count=0, elapsed=0.0, summed=0.0)
        found = [readings.get(name, skipped) for readings in by_run]
        calls = statistics.median_high(reading.count for reading in found[1:])
        lines.append(_row(name, calls, [r.elapsed for r in found], [r.summed for r in found]))
    outside = [run.total - run.covered for run in runs]
    totals = [run.total for run in runs]
    return "\n".join(
        [*lines, _row("in no step", 1, outside, outside), _row("whole call", 1, totals, totals)]
    )


def _seconds_per_step() -> float:
    started = perf_counter()
    for _ in range(COST_LOOPS):
        with step(Step.CHECKS):
            pass
    return (perf_counter() - started) / COST_LOOPS


def cost(steps: int) -> str:
    """What the timer adds to one preview, the empty loop included."""
    silent = _seconds_per_step()
    with listening(Timings()):
        heard = _seconds_per_step()
    return (
        f"The timer itself, {steps} steps in one preview: "
        f"{silent * steps * MS:.4f} ms with nobody listening ({silent * 1e9:.0f} ns a step), "
        f"{heard * steps * MS:.4f} ms while timing ({heard * 1e9:.0f} ns a step)."
    )


async def measure(url: str, runs: int, provider: FixedDelay) -> list[tuple[Run, Run]]:
    """`runs` drafts after a first one, in a transaction that is rolled back."""
    engine = create_async_engine(url, hide_parameters=True)
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                await connection.run_sync(Base.metadata.create_all)
                async with AsyncSession(bind=connection, expire_on_commit=False) as session:
                    ids = await seed(session)
                    with fakes(provider, DEFAULT_EVIDENCE_DELAY):
                        return [await timed_pair(session, ids) for _ in range(runs + 1)]
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Time the steps of a made-up résumé draft.")
    parser.add_argument("--runs", type=int, default=MIN_RUNS, help="runs after the first")
    parser.add_argument("--delay", type=float, default=DEFAULT_DELAY, help="seconds a model call")
    parser.add_argument("--slots", type=int, default=DEFAULT_SLOTS, help="model calls at once")
    args = parser.parse_args()
    if args.runs < MIN_RUNS:
        parser.error(f"--runs is at least {MIN_RUNS}")
    if args.delay < 0 or args.slots < 1:
        parser.error("--delay is 0 or more and --slots is 1 or more")
    return args


def main() -> None:
    args = _arguments()
    url = checked_url(os.environ.get("TEST_DATABASE_URL"))
    os.environ.update(SHIPPED)
    get_settings.cache_clear()
    # The MCP client turns on INFO for every library, WeasyPrint's steps included.
    logging.getLogger().setLevel(logging.WARNING)
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))
    pairs = asyncio.run(measure(url, args.runs, FixedDelay(args.delay, args.slots)))
    previews = [first for first, _ in pairs]
    print(
        f"Nine bullets, three for the model. Fake model {args.delay * MS:.0f} ms a call, "
        f"{args.slots} at once. Fake GitHub check {DEFAULT_EVIDENCE_DELAY * MS:.0f} ms.\n"
    )
    print(report("Preview", previews), end="\n\n")
    print(report("Save", [second for _, second in pairs]), end="\n\n")
    print(cost(sum(reading.count for reading in previews[-1].readings)))


if __name__ == "__main__":
    main()
