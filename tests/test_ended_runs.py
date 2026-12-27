"""A run that ended without saying how is settled once, with its task (2026-12-25).

The steps a second review of the approval gate gave, each run here against the
real queue. "Dies" is a `BaseException`, which no handler recovers from.
"""

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from apps.worker import apply_job
from apps.worker.run import APPLY_TASK_KIND, run_once
from packages.core import state, submissions
from packages.core.config import get_settings
from packages.core.enums import ApplicationStatus
from packages.core.models import Application, QueueTask
from packages.core.queue import enqueue
from tests.approving import approve
from tests.test_application_approval import employer  # noqa: F401 - fixture
from tests.test_approval_binding import (
    WORK_AUTH_QUESTION,
    _assert_parked_again,
    _change_profile,
    _parked,
    _run,
)
from tests.test_approval_gaps import SALARY_QUESTION, _dies_at, _id, _use_up_the_tries
from tests.test_submission_ledger import Employer, _application

#: Long enough for a statement to reach the lock it waits for.
REACHES_THE_LOCK_S = 0.5
NEVER_THIS_LONG_S = 5


async def _tasks(maker: Any) -> list[QueueTask]:
    async with maker() as session:
        return list(await session.scalars(select(QueueTask).order_by(QueueTask.created_at)))


async def _status(maker: Any, application_id: UUID) -> str:
    async with maker() as session:
        return await session.scalar(
            select(Application.status).where(Application.id == application_id)
        )


async def _sql(maker: Any, statement: str, **values: Any) -> None:
    async with maker() as session:
        await session.execute(text(statement), values)
        await session.commit()


async def _back_to_its_last_try(maker: Any, task: QueueTask, *, attempts: int = 3) -> None:
    """The worker died after its commit and before it could complete the task."""
    await _sql(
        maker,
        "UPDATE queue_tasks SET status = 'running', attempts = :attempts, locked_by = 'dead', "
        "finished_at = NULL, lease_expires_at = clock_timestamp() - interval '1 second' "
        "WHERE id = :id",
        id=task.id,
        attempts=attempts,
    )


@pytest_asyncio.fixture
async def abandoned(
    client,
    complete_candidate,
    committing_sessionmaker,
    employer,  # noqa: F811
) -> AsyncIterator[str]:
    """An approved application whose worker died on its last try, before any send."""
    employer.question = WORK_AUTH_QUESTION
    endpoint = await _parked(client, complete_candidate)
    assert (await approve(client, endpoint)).status_code == 200
    await _dies_at(client, employer, endpoint, "fill")
    await _use_up_the_tries(committing_sessionmaker)
    yield endpoint


# ---- The reaper beside others -----------------------------------------------


async def test_an_approval_given_while_the_reaper_looks_is_not_failed(
    client,
    complete_candidate,
    committing_sessionmaker,
    employer,  # noqa: F811
):
    maker = committing_sessionmaker
    employer.question = WORK_AUTH_QUESTION
    endpoint = await _parked(client, complete_candidate)
    [parked] = await _tasks(maker)
    await _back_to_its_last_try(maker, parked)

    async with maker() as owner:
        application = await owner.get(Application, _id(endpoint))
        await submissions.lock_candidate(owner, application.candidate_id)
        await owner.refresh(application, with_for_update=True)
        await state.transition(owner, application, ApplicationStatus.RUNNING)
        await enqueue(owner, APPLY_TASK_KIND, {"application_id": str(application.id)})
        reaper = asyncio.create_task(run_once(worker_id="reaper"))
        await asyncio.sleep(REACHES_THE_LOCK_S)
        await owner.commit()
    await asyncio.wait_for(reaper, NEVER_THIS_LONG_S)
    await run_once(worker_id="next")

    assert await _status(maker, _id(endpoint)) == "needs_review"
    assert sorted(task.status for task in await _tasks(maker)) == ["done", "failed"]


async def test_the_reaper_leaves_a_row_a_worker_holds_and_comes_back(
    committing_sessionmaker, abandoned
):
    """Waiting for it while holding the candidate is half of a deadlock."""
    maker = committing_sessionmaker
    async with maker() as worker:
        await worker.get(Application, _id(abandoned), with_for_update=True)

        assert await asyncio.wait_for(run_once(worker_id="reaper"), NEVER_THIS_LONG_S) is False

        assert (await _tasks(maker))[-1].status == "running"
        assert await _status(maker, _id(abandoned)) == "running"
        # And it holds nothing the worker is about to ask for.
        application = await worker.get(Application, _id(abandoned))
        await asyncio.wait_for(
            submissions.lock_candidate(worker, application.candidate_id), NEVER_THIS_LONG_S
        )

    assert await run_once(worker_id="reaper") is False
    assert (await _tasks(maker))[-1].status == "failed"
    assert await _status(maker, _id(abandoned)) == "failed"


async def test_a_cleanup_that_fails_is_tried_again_with_its_task(
    committing_sessionmaker, abandoned, monkeypatch
):
    maker = committing_sessionmaker

    def refuses(**values: Any) -> None:
        raise RuntimeError("deadlock detected")

    with monkeypatch.context() as patched:
        patched.setattr(state, "ApplicationEvent", refuses)
        assert await run_once(worker_id="reaper") is False

    assert (await _tasks(maker))[-1].status == "running"
    assert await _status(maker, _id(abandoned)) == "running"

    assert await run_once(worker_id="reaper") is False
    assert (await _tasks(maker))[-1].status == "failed"
    assert await _status(maker, _id(abandoned)) == "failed"


async def test_a_worker_about_to_send_does_not_deadlock_with_the_owner(committing_sessionmaker):
    """It wrote to the row while filling the form, so it held it before the candidate."""
    maker = committing_sessionmaker
    application_id = await _application(maker)
    site = Employer()

    async def owner() -> None:
        async with maker() as session:
            application = await session.get(Application, application_id)
            await submissions.lock_candidate(session, application.candidate_id)
            await session.refresh(application, with_for_update=True)
            await session.commit()

    async with maker() as worker:
        application = await worker.get(Application, application_id)
        application.review_json = {**(application.review_json or {}), "fill_rate": 1.0}
        await worker.flush()
        clicking = asyncio.create_task(owner())
        await asyncio.sleep(REACHES_THE_LOCK_S)
        await asyncio.wait_for(
            apply_job._submit(worker, application, site, None), NEVER_THIS_LONG_S
        )
        await asyncio.wait_for(clicking, NEVER_THIS_LONG_S)

    assert site.clicks == 1
    assert await _status(maker, application_id) == "submitted"


# ---- One transaction, and rows already stuck ---------------------------------


async def test_a_task_never_fails_for_good_before_its_application_does(
    client,
    complete_candidate,
    committing_sessionmaker,
    employer,  # noqa: F811
    monkeypatch,
):
    """A worker killed between two commits left the row `running` for ever."""
    maker = committing_sessionmaker
    employer.question = WORK_AUTH_QUESTION
    endpoint = await _parked(client, complete_candidate)
    assert (await approve(client, endpoint)).status_code == 200
    await _use_up_the_tries(maker, lease_over=False)
    commit = AsyncSession.commit
    seen: list[tuple[str, str]] = []

    async def commit_and_look(session: AsyncSession) -> None:
        await commit(session)
        async with session.bind.connect() as other:
            seen.append(
                (
                    await other.execute(
                        text(
                            "SELECT q.status, a.status FROM queue_tasks q JOIN applications a "
                            "ON a.id::text = q.payload_json->>'application_id' "
                            "ORDER BY q.created_at DESC LIMIT 1"
                        )
                    )
                )
                .tuples()
                .one()
            )

    async def breaks(*args: Any) -> None:
        raise RuntimeError("the page went away")

    monkeypatch.setattr(employer, "fill", breaks)
    monkeypatch.setattr(AsyncSession, "commit", commit_and_look)
    await run_once(worker_id="last-try")

    assert seen[-1] == ("failed", "failed")
    assert ("failed", "running") not in seen


@pytest.mark.parametrize(("step", "left"), [("submit", "needs_review"), ("fill", "failed")])
async def test_a_row_already_stuck_is_settled_by_the_same_rule(
    client,
    complete_candidate,
    committing_sessionmaker,
    employer,  # noqa: F811
    step,
    left,
):
    maker = committing_sessionmaker
    employer.question = WORK_AUTH_QUESTION
    endpoint = await _parked(client, complete_candidate)
    assert (await approve(client, endpoint)).status_code == 200
    await _dies_at(client, employer, endpoint, step)
    await _sql(maker, "UPDATE queue_tasks SET status = 'failed', finished_at = now()")

    # Recent, so it may be between two steps of something still going.
    assert await run_once(worker_id="reaper") is False
    assert await _status(maker, _id(endpoint)) == "running"

    await _sql(maker, "UPDATE applications SET updated_at = now() - interval '1 hour'")
    assert await run_once(worker_id="reaper") is False

    result = (await client.get(endpoint)).json()
    assert result["status"] == left
    assert bool(result["review"].get("submission_uncertain")) is (step == "submit")


async def test_an_old_row_whose_run_is_waiting_is_not_stuck(
    client,
    complete_candidate,
    committing_sessionmaker,
    employer,  # noqa: F811
):
    maker = committing_sessionmaker
    employer.question = WORK_AUTH_QUESTION
    endpoint = await _parked(client, complete_candidate)
    assert (await approve(client, endpoint)).status_code == 200
    await _sql(maker, "UPDATE applications SET updated_at = now() - interval '1 day'")
    await _sql(
        maker,
        "UPDATE queue_tasks SET run_after = now() + interval '1 hour' WHERE status = 'pending'",
    )

    assert await run_once(worker_id="reaper") is False

    assert await _status(maker, _id(endpoint)) == "running"


# ---- Reruns -------------------------------------------------------------------


async def test_an_answer_that_keeps_changing_is_run_again_once_then_named(
    client,
    complete_candidate,
    committing_sessionmaker,
    employer,  # noqa: F811
):
    await _change_profile(client, complete_candidate, salary_expectation="$150,000")
    employer.question = SALARY_QUESTION
    endpoint = await _parked(client, complete_candidate)
    fill = employer.fill
    # Back to the approved answer by the time each run reads it, as an edit undone.
    changes = {"$150,000": "$190,000", "$190,000": "$150,000"}

    async def fill_then_change(page: Any, answers: dict[str, Any]) -> Any:
        report = await fill(page, answers)
        await _change_profile(client, complete_candidate, salary_expectation="$190,000")
        return report

    async def undone() -> None:
        await _change_profile(client, complete_candidate, salary_expectation=changes["$190,000"])

    for _ in range(2):  # the second approval has a rerun of its own
        employer.fill = fill
        await undone()
        reply = await approve(client, endpoint)
        assert reply.status_code == 200, reply.text
        employer.fill = fill_then_change
        assert (await _run(client, endpoint))["status"] == "running"
        await undone()

        parked = await _run(client, endpoint)

        _assert_parked_again(parked, employer, f"the answer to “{SALARY_QUESTION}”")
        assert await run_once(worker_id="nothing-left") is False


async def test_a_reclaimed_old_task_leaves_an_application_waiting_for_review_alone(
    client,
    complete_candidate,
    committing_sessionmaker,
    employer,  # noqa: F811
    monkeypatch,
):
    maker = committing_sessionmaker
    employer.question = WORK_AUTH_QUESTION
    endpoint = await _parked(client, complete_candidate)
    [old] = await _tasks(maker)
    await _back_to_its_last_try(maker, old, attempts=1)
    # The rules that would let it send without another yes.
    monkeypatch.setattr(get_settings(), "auto_submit", True)
    await _change_profile(client, complete_candidate, auto_submit=True)
    before = (await client.get(endpoint)).json()

    async def never(*args: Any) -> None:
        raise AssertionError("the form was filled again")

    monkeypatch.setattr(employer, "fill", never)
    result = await _run(client, endpoint)

    assert (result["status"], result["review"]) == ("needs_review", before["review"])
    assert result["updated_at"] == before["updated_at"]
    assert [task.status for task in await _tasks(maker)] == ["done"]
