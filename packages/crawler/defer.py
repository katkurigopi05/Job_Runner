"""Hand a task back when its host is busy, instead of sleeping on it.

`apps/worker/run.py::run_once` claims one task and awaits the handler to
completion, and `claim_task` orders `ORDER BY run_after`. So a handler that
sleeps inside `rate_limiter.acquire()` holds its worker slot for the whole wait:
with four workers and four tasks for one throttled host, every slot is asleep
while a task for an idle host sits pending behind them. The per-host counters
were always separate — it is the *pool* that was the bottleneck, not the limiter.

Deferring happens **before any request is made**, which is what makes it safe:

- nothing successful is replayed, because nothing has been sent yet;
- no discovery result or page of a paginated board is lost, because none has
  been fetched;
- no slot is reserved, so the limiter is not charged for a request that did not
  happen — the peek reads the marker and takes nothing.

It is a scheduling hint and never the enforcement. `acquire` still reserves
atomically at request time; between this peek and that reservation another
worker may take the slot, and that is fine — it will be told to wait.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import DateTime, String, cast, func, literal, or_, select, tuple_, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from packages.core.config import get_settings
from packages.core.enums import QueueTaskStatus
from packages.core.models import Company, QueueTask
from packages.core.queue import ClaimedTask, ClaimOwnershipLost, TaskDeferred, defer_task
from packages.crawler.fetch import PoliteFetcher
from packages.crawler.ratelimit import budget_key, host_key

log = structlog.get_logger(__name__)

#: A wait worth giving the slot back for. Below this, sleeping is cheaper than a
#: database round trip and a re-claim — and on a shared ATS host the ordinary
#: floor is 2s, so a threshold much lower than this would defer almost every
#: task almost every time and turn the queue into a spin.
DEFAULT_THRESHOLD_S = 3.0

#: How many times one task may be deferred before it waits instead.
#:
#: Without a bound a task on a host that is always busy could be handed back for
#: ever: each deferral returns it at the moment the host frees, where another
#: worker may already be reserving. That is not a deadlock — someone always
#: progresses — but it could starve one company indefinitely, so after this many
#: deferrals the task takes the slot and waits however long it must.
MAX_DEFERRALS = 5


async def defer_if_host_busy(
    session: AsyncSession,
    claimed: ClaimedTask,
    fetcher: PoliteFetcher,
    url: str,
    *,
    threshold_s: float | None = None,
    max_deferrals: int | None = None,
    now: datetime | None = None,
) -> None:
    """Hand the task back, with a turn of its own, if `url`'s host is busy. Does not commit.

    Raises `TaskDeferred` when it does, because a handler that merely returned
    would be indistinguishable from one that succeeded and `_process` would mark
    the task `done` — overwriting the deferral it had just written.

    The bounds are read here rather than bound as default arguments so a test
    can change them; a default argument is evaluated once at import and
    monkeypatching the module constant then does nothing, which is how the
    control arm of `test_worker_host_blocking` first failed to disable this.
    """
    limiter = fetcher.rate_limiter
    if limiter is None:  # pragma: no cover - build_fetcher always sets one
        return

    threshold = DEFAULT_THRESHOLD_S if threshold_s is None else threshold_s
    bound = MAX_DEFERRALS if max_deferrals is None else max_deferrals

    # The host's own counter; `wait_for` folds in a backoff on its zone.
    host = host_key(url)
    payload = dict(claimed.task.payload_json or {})
    deferrals = int(payload.get("deferrals", 0))
    if deferrals >= bound:
        log.info("host_busy_waiting_rather_than_deferring", host=host, deferrals=deferrals)
        return

    waiting = await limiter.wait_for(host)
    if waiting < threshold:
        return

    frees_at = (now or datetime.now(UTC)) + timedelta(seconds=waiting)
    run_after = await _free_turn(
        session, claimed.task.kind, host, frees_at, timedelta(seconds=limiter.delay_for(host))
    )
    payload["deferrals"] = deferrals + 1
    payload["waiting_for"] = host
    claimed.task.payload_json = payload
    if not await defer_task(session, claimed, run_after=run_after):
        raise ClaimOwnershipLost(str(claimed.task_id))
    log.info(
        "task_deferred_host_busy",
        kind=claimed.task.kind,
        host=host,
        waiting_s=round(waiting, 1),
        turn_s=round((run_after - frees_at).total_seconds() + waiting, 1),
        deferrals=deferrals + 1,
    )
    raise TaskDeferred(f"{host} busy for {waiting:.1f}s", run_after=run_after)


async def _free_turn(
    session: AsyncSession, kind: str, host: str, frees_at: datetime, turn: timedelta
) -> datetime:
    """The first moment from `frees_at` that no other task of this kind has for `host`.

    All handed back to the moment the host frees, they came due together, met
    again, and after `MAX_DEFERRALS` rounds every worker was asleep in the
    host's line anyway: 190 s of it, with 100 workers, on 2026-12-22. Placed by
    the line's *length*, as they were next, a task that lost its turn went to
    the end and left a hole: nothing was due for 17 minutes that night with
    2,800 waiting. A failed task's retry, hours off, is only a turn far away.

    Of one kind, so a board read is not placed behind the company checks it
    goes ahead of in the queue (§24). The lock is held until the deferral
    commits, so two workers never take the same turn.
    """
    await session.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"host-line:{host}", 0)))
    )
    before = frees_at - turn
    taken = select(QueueTask.run_after.label("at")).where(
        QueueTask.kind == kind,
        QueueTask.status == QueueTaskStatus.PENDING.value,
        QueueTask.payload_json["waiting_for"].astext == host,
        QueueTask.run_after > before,
    )
    # `before` stands in for a turn just taken, so `frees_at` itself can be free.
    line = union_all(select(literal(before, DateTime(timezone=True)).label("at")), taken).subquery()
    turns = select(
        line.c.at, func.lead(line.c.at).over(order_by=line.c.at).label("next")
    ).subquery()
    last = await session.scalar(
        select(func.min(turns.c.at)).where(
            or_(turns.c.next.is_(None), turns.c.next - turns.c.at >= 2 * turn)
        )
    )
    return (last or before) + turn


def zone_boards_at_once() -> int:
    """Boards of one zone (`ratelimit.SHARED_ZONES`) read at once.

    Each company in a zone is paced on its own counter, and a 429 from any of
    them backs them all off, so this cap is what bounds the requests the zone
    sees. Without it every free worker could hold a Workday board, as about
    210 did within a second on 2026-11-23. `CRAWLER_ZONE_BOARDS_AT_ONCE`, 8.
    Until 2026-12-08 it was 2, with the whole zone paced as one host.
    """
    return get_settings().crawler_zone_boards_at_once


#: How long a board waiting for its zone is handed back for. A Workday board
#: takes a few minutes to read, so looking more often only spins the queue.
ZONE_RECHECK_S = 120.0


async def defer_if_zone_full(
    session: AsyncSession,
    claimed: ClaimedTask,
    url: str,
    *,
    ats_type: str,
    now: datetime | None = None,
) -> None:
    """Hand the task back while `zone_boards_at_once()` boards of its zone are read.

    Raises `TaskDeferred` when it does, as `defer_if_host_busy` does. A zone's
    boards are one ATS's, so the boards being read are this kind's running
    tasks for that ATS, with a live lease: a worker that died holds no place.

    **Only boards claimed before this one count** (`locked_at`, then id). On
    2026-12-03 every waiting Workday board had been handed back at the same
    moment, so all 20 came due together, were claimed together, and each saw
    the other 19 running: all 20 were handed back again, every two minutes,
    and nothing was read for over an hour. Counted in claim order, a burst
    fills the places the boards already being read leave free, first claimed
    first, and the rest wait. A board ahead that is about to be handed back,
    here or by `defer_if_host_busy`, still counts, so a place can sit empty
    for one recheck. `locked_at` is stamped when a claim is made but seen only
    once it commits, so two claims a few milliseconds apart can still both
    miss each other and a third board go ahead; the zone's counter paces it.
    A claim whose own row is gone counts every board being read, as before.

    Not counted against `MAX_DEFERRALS`. That bound protects one company from
    being outrun on a busy host; here the boards ahead of it finish, so it
    always gets its turn. Like the busy check it is a scheduling hint, and the
    zone's one counter still paces every request the boards make.
    """
    if budget_key(host_key(url)) == host_key(url):
        return
    current = now or datetime.now(UTC)
    mine = aliased(QueueTask)
    claimed_at = func.coalesce(
        select(mine.locked_at).where(mine.id == claimed.task_id).scalar_subquery(), current
    )
    reading = await session.scalar(
        select(func.count())
        .select_from(QueueTask)
        .join(Company, cast(Company.id, String) == QueueTask.payload_json["company_id"].astext)
        .where(
            QueueTask.kind == claimed.task.kind,
            QueueTask.status == QueueTaskStatus.RUNNING.value,
            QueueTask.lease_expires_at > current,
            tuple_(QueueTask.locked_at, QueueTask.id)
            < tuple_(claimed_at, literal(claimed.task_id, type_=QueueTask.id.type)),
            Company.ats_type == ats_type,
        )
    )
    if (reading or 0) < zone_boards_at_once():
        return
    run_after = current + timedelta(seconds=ZONE_RECHECK_S)
    if not await defer_task(session, claimed, run_after=run_after):
        raise ClaimOwnershipLost(str(claimed.task_id))
    log.info("task_deferred_zone_full", ats=ats_type, reading=reading)
    raise TaskDeferred(f"{ats_type}: {reading} boards being read", run_after=run_after)
