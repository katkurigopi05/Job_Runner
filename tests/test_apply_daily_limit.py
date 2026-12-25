"""Daily submission limits at the worker's durable submit fence."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, tzinfo
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from apps.worker import apply_job
from packages.ats.base import Receipt
from packages.core.config import Settings, get_settings
from packages.core.enums import ApplicationStatus
from packages.core.models import Application, AppliedPosting

NewApplication = Callable[..., Awaitable[UUID]]
LIMIT_REASON = "today's limit of 1 automatic submissions is reached"


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, 10), ("1", 1), ("100", 100), ("0", None), ("101", None), ("2.5", None)],
)
def test_daily_limit_setting(
    monkeypatch: pytest.MonkeyPatch, value: str | None, expected: int | None
) -> None:
    if value is None:
        monkeypatch.delenv("AUTO_SUBMIT_DAILY_LIMIT", raising=False)
    else:
        monkeypatch.setenv("AUTO_SUBMIT_DAILY_LIMIT", value)
    if expected is None:
        with pytest.raises(ValidationError, match="auto_submit_daily_limit"):
            Settings(_env_file=None)
    else:
        assert Settings(_env_file=None).auto_submit_daily_limit == expected


@pytest_asyncio.fixture
async def cap_application(
    committing_sessionmaker: async_sessionmaker[AsyncSession],
    auto_submit_candidate: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> NewApplication:
    monkeypatch.setattr(
        apply_job,
        "get_settings",
        lambda: get_settings().model_copy(update={"auto_submit_daily_limit": 1}),
    )
    monkeypatch.setattr(apply_job, "_capture", AsyncMock(return_value=None))

    async def create(*, approved: bool = False) -> UUID:
        async with committing_sessionmaker() as session:
            application = Application(
                candidate_id=UUID(auto_submit_candidate["candidate_id"]),
                profile_id=UUID(auto_submit_candidate["profile_id"]),
                url=f"https://boards.greenhouse.io/acme/jobs/{uuid4().int}",
                ats="greenhouse",
                status=ApplicationStatus.RUNNING.value,
                review_json={"owner_approved": approved},
            )
            session.add(application)
            await session.commit()
            return application.id

    return create


def _adapter(*, submitted: bool = True) -> AsyncMock:
    return AsyncMock(
        spec=["submit"],
        submit=AsyncMock(
            return_value=Receipt(
                submitted=submitted, ats="greenhouse", url="https://boards.greenhouse.io/acme"
            )
        ),
    )


async def _submit_application(
    maker: async_sessionmaker[AsyncSession], app_id: UUID, adapter: AsyncMock
) -> Application:
    async with maker() as session:
        application = await session.get(Application, app_id)
        assert application is not None
        await apply_job._submit(session, application, adapter, None)
        return application


def _assert_capped(application: Application) -> None:
    assert application.status == ApplicationStatus.NEEDS_REVIEW.value
    assert application.failure_reason is None
    assert (application.review_json or {}).get("reason") == LIMIT_REASON


async def test_automatic_submit_below_daily_limit(
    cap_application: NewApplication, committing_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    adapter = _adapter()
    app = await _submit_application(committing_sessionmaker, await cap_application(), adapter)
    assert app.status == ApplicationStatus.SUBMITTED.value
    adapter.submit.assert_awaited_once()


async def test_automatic_submit_at_daily_limit(
    cap_application: NewApplication, committing_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    first = await _submit_application(committing_sessionmaker, await cap_application(), _adapter())
    assert first.status == ApplicationStatus.SUBMITTED.value
    adapter = _adapter()
    app = await _submit_application(committing_sessionmaker, await cap_application(), adapter)
    _assert_capped(app)
    adapter.submit.assert_not_awaited()
    async with committing_sessionmaker() as session:
        assert await session.get(AppliedPosting, app.id) is None


async def test_automatic_submit_limit_resets_at_local_midnight(
    cap_application: NewApplication,
    committing_sessionmaker: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Spring-forward day is 23 hours long in Los Angeles.
    now = datetime(2026, 3, 9, 6, 59, tzinfo=UTC)

    class Clock:
        @staticmethod
        def now(tz: tzinfo | None = None) -> datetime:
            return now.astimezone(tz)

    monkeypatch.setattr(apply_job, "datetime", Clock)
    first = await _submit_application(committing_sessionmaker, await cap_application(), _adapter())
    assert first.status == ApplicationStatus.SUBMITTED.value
    capped = await _submit_application(committing_sessionmaker, await cap_application(), _adapter())
    _assert_capped(capped)

    now = datetime(2026, 3, 9, 7, tzinfo=UTC)
    adapter = _adapter()
    app = await _submit_application(committing_sessionmaker, await cap_application(), adapter)
    assert app.status == ApplicationStatus.SUBMITTED.value
    adapter.submit.assert_awaited_once()


async def test_approved_submit_bypasses_daily_limit(
    cap_application: NewApplication, committing_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    for approved in (True, False, True):
        adapter = _adapter()
        app = await _submit_application(
            committing_sessionmaker, await cap_application(approved=approved), adapter
        )
        assert app.status == ApplicationStatus.SUBMITTED.value
        adapter.submit.assert_awaited_once()


async def test_uncertain_submit_counts_toward_daily_limit(
    cap_application: NewApplication, committing_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    uncertain = await _submit_application(
        committing_sessionmaker, await cap_application(), _adapter(submitted=False)
    )
    assert (uncertain.review_json or {}).get("submission_uncertain") is True
    adapter = _adapter()
    app = await _submit_application(committing_sessionmaker, await cap_application(), adapter)
    _assert_capped(app)
    adapter.submit.assert_not_awaited()


async def test_concurrent_automatic_submits_share_the_last_slot(
    cap_application: NewApplication, committing_sessionmaker: async_sessionmaker[AsyncSession]
) -> None:
    first_id, second_id = await cap_application(), await cap_application()
    adapter = _adapter()
    receipt = Receipt(submitted=True, ats="greenhouse", url="https://boards.greenhouse.io/acme")
    finish_submit = asyncio.Event()

    async def submit(page: object) -> Receipt:
        await finish_submit.wait()
        return receipt

    adapter.submit.side_effect = submit
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        first = group.create_task(_submit_application(committing_sessionmaker, first_id, adapter))
        second = group.create_task(_submit_application(committing_sessionmaker, second_id, adapter))
        try:
            done, _ = await asyncio.wait({first, second}, return_when=asyncio.FIRST_COMPLETED)
            capped = done.pop()
            _assert_capped(capped.result())
        finally:
            finish_submit.set()

    sent = second if capped is first else first
    assert sent.result().status == ApplicationStatus.SUBMITTED.value
    adapter.submit.assert_awaited_once()
