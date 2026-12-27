"""Closing an application whose run ended without saying how.

Its task used up its tries, or its worker was killed, so no run is left to move
the application on. `_settle` is the one rule for what becomes of it: uncertain
if a send was recorded, failed if none was.

Locks are taken in one order everywhere: the candidate, the application, then
the queue task. The task and the application are settled in one transaction, so
neither is ever seen without the other.
"""

import uuid
from typing import Any

import structlog
from sqlalchemy import Text, cast, select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.worker.apply_job import APPLY_TASK_KIND, park_uncertain
from packages.core import db as core_db
from packages.core import submissions
from packages.core.enums import ApplicationStatus, FailureReason, QueueTaskStatus
from packages.core.models import Application, AppliedPosting, QueueTask
from packages.core.queue import db_now_plus, exhausted_tasks, fail_exhausted_task
from packages.core.state import begin_work, transition

log = structlog.get_logger(__name__)

STOPPED = "the worker stopped before it finished"
#: Rows already stuck that one look takes on. The next look takes the rest.
_AT_ONCE = 20


def application_id_of(payload: dict[str, Any] | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(str((payload or {}).get("application_id")))
    except ValueError:
        return None


async def settle_last_try(
    session: AsyncSession, application_id: uuid.UUID, task_id: uuid.UUID, message: str
) -> None:
    """Close the application of a task whose last try has just failed.

    The caller then fails the task and commits both, or neither.
    """
    application = await session.get(Application, application_id)
    if application is None:
        return
    await submissions.lock_candidate(session, application.candidate_id)
    await session.refresh(application, with_for_update=True)
    await _settle(session, application, message, task_id=task_id)


async def close_abandoned_runs(*, lease_seconds: int) -> list[uuid.UUID]:
    """Settle the runs nobody is left to finish. Returns the applications closed.

    It never waits for a lock, so it cannot be half of a deadlock. What it
    cannot settle now it leaves whole, task and application, for the next look.
    """
    maker = core_db.get_sessionmaker()
    async with maker() as session:
        runs: list[tuple[uuid.UUID | None, uuid.UUID | None]] = [
            (application_id_of(payload), task_id)
            for task_id, payload in await exhausted_tasks(session, APPLY_TASK_KIND)
        ]
        stuck = select(Application.id).where(*_is_stuck(lease_seconds)).limit(_AT_ONCE)
        runs += [(application_id, None) for application_id in await session.scalars(stuck)]

    closed: list[uuid.UUID] = []
    for application_id, task_id in runs:
        try:
            async with maker() as session, session.begin():
                is_closed = await _close(session, application_id, task_id, lease_seconds)
        except Exception as exc:  # noqa: BLE001 - one row must not stop every claim
            log.error(
                "abandoned_run_not_closed",
                application_id=str(application_id),
                error=type(exc).__name__,
            )
            continue
        if is_closed and application_id is not None:
            closed.append(application_id)
    return closed


async def _close(
    session: AsyncSession,
    application_id: uuid.UUID | None,
    task_id: uuid.UUID | None,
    lease_seconds: int,
) -> bool:
    """Settle one abandoned run, with its task if it still has one."""
    application = await session.get(Application, application_id) if application_id else None
    if application is not None and not await _lock_now(session, application):
        return False
    if task_id is not None and not await fail_exhausted_task(session, task_id):
        return False
    if application is None:
        return False
    if task_id is None:
        still = select(Application.id).where(
            Application.id == application.id, *_is_stuck(lease_seconds)
        )
        if await session.scalar(still) is None:
            return False
    return await _settle(session, application, STOPPED, task_id=task_id)


async def _lock_now(session: AsyncSession, application: Application) -> bool:
    """Take the candidate and the row if both are free, and read the row again."""
    if not await submissions.try_lock_candidate(session, application.candidate_id):
        return False
    row = await session.scalar(
        select(Application)
        .where(Application.id == application.id)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    return row is not None


def _runs_of(application_id: Any) -> tuple[Any, ...]:
    return (
        QueueTask.kind == APPLY_TASK_KIND,
        QueueTask.status.in_((QueueTaskStatus.PENDING.value, QueueTaskStatus.RUNNING.value)),
        QueueTask.payload_json["application_id"].astext == application_id,
    )


def _is_stuck(lease_seconds: int) -> tuple[Any, ...]:
    """`running`, unchanged for longer than a lease, with no run waiting or going."""
    return (
        Application.status == ApplicationStatus.RUNNING.value,
        Application.updated_at < db_now_plus(-lease_seconds),
        ~select(QueueTask.id).where(*_runs_of(cast(Application.id, Text))).exists(),
    )


async def _settle(
    session: AsyncSession, application: Application, message: str, *, task_id: uuid.UUID | None
) -> bool:
    """Say what became of an ended run. The caller holds both locks.

    Left alone when the application waits for the owner or is finished, and when
    another run of it is waiting or going: that run settles it. Both are read
    after the locks, since an approval changes both under them.
    """
    if application.status not in (
        ApplicationStatus.QUEUED.value,
        ApplicationStatus.RUNNING.value,
    ):
        return False
    another = select(QueueTask.id).where(*_runs_of(str(application.id))).limit(1)
    if task_id is not None:
        another = another.where(QueueTask.id != task_id)
    if await session.scalar(another) is not None:
        return False

    await begin_work(session, application)
    fence = await session.get(AppliedPosting, application.id, populate_existing=True)
    if fence is not None and fence.state in ("attempting", "uncertain"):
        # Recorded before the click, so the employer may have it.
        await park_uncertain(session, application, fence)
        return True
    await transition(
        session,
        application,
        ApplicationStatus.FAILED,
        failure_reason=FailureReason.SITE_ERROR,
        payload={"message": message[:500]},
    )
    return True
