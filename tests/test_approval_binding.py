"""An application goes out only as the owner approved it, and at most once.

The page is the fake employer of `test_application_approval.py`. Its `clicks`
counts what reached the employer, so every test here ends by reading it.
"""

from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from apps.worker.run import APPLY_TASK_KIND, run_once
from packages.ats.base import ParsedPosting
from packages.core.config import get_settings
from packages.core.models import Application, AppliedPosting, Profile
from packages.core.queue import enqueue, expire_leases
from tests.approving import approve
from tests.test_application_approval import URL, employer  # noqa: F401 - fixture

WORKER = "approval-binding"
OTHER_URL = URL.replace("12345", "67890")
WORK_AUTH_QUESTION = "Are you authorized to work in the United States?"
LOCATION_QUESTION = "Current location"


class WorkerDied(BaseException):
    """Process loss: no ordinary exception handler may recover from it."""


def _job(description: str) -> Any:
    async def parse_posting(page: Any) -> ParsedPosting:
        return ParsedPosting(title="Staff Engineer", description_raw=description)

    return parse_posting


async def _run(client: AsyncClient, endpoint: str) -> dict[str, Any]:
    assert await run_once(worker_id=WORKER)
    return (await client.get(endpoint)).json()


async def _parked(client: AsyncClient, owner: dict[str, str]) -> str:
    """An application filled once and waiting for the owner."""
    created = await client.post("/applications", json={**owner, "url": URL})
    assert created.status_code == 201, created.text
    endpoint = f"/applications/{created.json()['id']}"
    assert (await _run(client, endpoint))["status"] == "needs_review"
    return endpoint


async def _approve(client: AsyncClient, endpoint: str) -> None:
    approved = await approve(client, endpoint)
    assert approved.status_code == 200, approved.text


async def _change_profile(client: AsyncClient, owner: dict[str, str], **fields: Any) -> None:
    changed = await client.patch(f"/profiles/{owner['profile_id']}", json=fields)
    assert changed.status_code == 200, changed.text


def _assert_parked_again(result: dict[str, Any], employer: Any, changed: str) -> None:  # noqa: F811
    assert employer.clicks == 0
    assert result["status"] == "needs_review"
    assert result["review"]["owner_approved"] is False
    assert changed in result["review"]["reason"]


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ("resume", "the file for “Resume”"),
        ("answer", f"the answer to “{LOCATION_QUESTION}”"),
        ("work_auth", f"the answer to “{WORK_AUTH_QUESTION}”"),
        ("job_text", "the job's text"),
        ("job_link", "the job's link"),
    ],
)
async def test_a_change_after_approval_parks_again_and_is_named(
    client,
    complete_candidate,
    committing_sessionmaker,
    employer,  # noqa: F811
    change,
    said,
):
    employer.question = LOCATION_QUESTION if change == "answer" else WORK_AUTH_QUESTION
    employer.parse_posting = _job("Build the billing service in Python.")
    endpoint = await _parked(client, complete_candidate)
    await _approve(client, endpoint)

    if change == "resume":
        employer.resume.write_bytes(b"%PDF-1.4 another file at the same path")
    elif change == "answer":
        await _change_profile(client, complete_candidate, location="Oakland, CA")
    elif change == "work_auth":
        await _change_profile(client, complete_candidate, work_auth="H-1B, needs a transfer")
    elif change == "job_text":
        employer.parse_posting = _job("Sell the billing service by phone.")
    else:
        employer.destination = OTHER_URL
        async with committing_sessionmaker() as session:
            application = await session.get(Application, UUID(endpoint.rsplit("/", 1)[1]))
            application.url = OTHER_URL
            await session.commit()

    _assert_parked_again(await _run(client, endpoint), employer, said)

    # The next approval is for what the owner has now been shown.
    await _approve(client, endpoint)
    assert (await _run(client, endpoint))["status"] == "submitted"
    assert employer.clicks == 1


async def test_only_what_changed_is_named(client, complete_candidate, employer):  # noqa: F811
    employer.question = WORK_AUTH_QUESTION
    endpoint = await _parked(client, complete_candidate)
    await _approve(client, endpoint)
    await _change_profile(client, complete_candidate, work_auth="Green card")

    reason = (await _run(client, endpoint))["review"]["reason"]

    assert reason == (
        f"changed since approval: the answer to “{WORK_AUTH_QUESTION}”; review it again"
    )


async def test_the_same_job_text_laid_out_differently_is_not_a_change(
    client,
    complete_candidate,
    employer,  # noqa: F811
):
    employer.question = WORK_AUTH_QUESTION
    employer.parse_posting = _job("Build the billing service.\n\nIn Python.")
    endpoint = await _parked(client, complete_candidate)
    await _approve(client, endpoint)
    employer.parse_posting = _job("Build the billing service.\n In  Python.\n")

    assert (await _run(client, endpoint))["status"] == "submitted"


async def test_a_page_that_only_counts_up_does_not_park_again(
    client,
    complete_candidate,
    employer,  # noqa: F811
):
    employer.question = WORK_AUTH_QUESTION
    employer.parse_posting = _job("Posted 3 days ago · 127 applicants\nBuild the billing service.")
    endpoint = await _parked(client, complete_candidate)
    await _approve(client, endpoint)
    employer.parse_posting = _job("Posted 4 days ago · 131 applicants\nBuild the billing service.")

    assert (await _run(client, endpoint))["status"] == "submitted"
    assert employer.clicks == 1


async def test_a_review_that_never_recorded_the_job_is_asked_for_again(
    client,
    complete_candidate,
    committing_sessionmaker,
    employer,  # noqa: F811
):
    """Parked by a version whose packet held the form and the answers only."""
    employer.question = WORK_AUTH_QUESTION
    endpoint = await _parked(client, complete_candidate)
    async with committing_sessionmaker() as session:
        application = await session.get(Application, UUID(endpoint.rsplit("/", 1)[1]))
        packet = {
            key: value
            for key, value in application.review_json["packet"].items()
            if key not in ("profile", "job_link", "job_text")
        }
        application.review_json = {**application.review_json, "packet": packet}
        await session.commit()
    await _approve(client, endpoint)

    again = await _run(client, endpoint)

    _assert_parked_again(again, employer, "approve it again")
    assert "only once" in again["review"]["reason"]
    assert "changed" not in again["review"]["reason"]

    await _approve(client, endpoint)
    assert (await _run(client, endpoint))["status"] == "submitted"
    assert employer.clicks == 1


async def test_an_approval_for_one_profile_does_not_send_another(
    client,
    complete_candidate,
    committing_sessionmaker,
    employer,  # noqa: F811
):
    """Every answer is the same in both, so only the profile itself can tell."""
    employer.question = WORK_AUTH_QUESTION
    endpoint = await _parked(client, complete_candidate)
    await _approve(client, endpoint)

    async with committing_sessionmaker() as session:
        approved = await session.get(Profile, UUID(complete_candidate["profile_id"]))
        other = Profile(
            candidate_id=approved.candidate_id,
            label="another search",
            phone=approved.phone,
            location=approved.location,
            work_auth=approved.work_auth,
            needs_sponsorship=approved.needs_sponsorship,
            base_resume_id=approved.base_resume_id,
        )
        session.add(other)
        await session.flush()
        application = await session.get(Application, UUID(endpoint.rsplit("/", 1)[1]))
        application.profile_id = other.id
        await session.commit()

    _assert_parked_again(await _run(client, endpoint), employer, "the profile")


async def test_a_timeout_after_the_click_is_uncertain_and_a_retry_sends_nothing(
    client,
    complete_candidate,
    committing_sessionmaker,
    employer,  # noqa: F811
):
    employer.question = WORK_AUTH_QUESTION
    endpoint = await _parked(client, complete_candidate)
    app_id = endpoint.rsplit("/", 1)[1]

    async def times_out(page: Any) -> None:
        employer.clicks += 1
        raise PlaywrightTimeoutError("Timeout 30000ms exceeded.")

    employer.submit = times_out
    await _approve(client, endpoint)
    first = await _run(client, endpoint)

    async with committing_sessionmaker() as session:
        await enqueue(session, APPLY_TASK_KIND, {"application_id": app_id})
        await session.commit()
    again = await _run(client, endpoint)

    for result in (first, again):
        assert result["status"] == "needs_review"
        assert result["review"]["submission_uncertain"] is True
        assert "may already have received it" in result["review"]["reason"]
    assert employer.clicks == 1
    async with committing_sessionmaker() as session:
        fence = await session.get(AppliedPosting, UUID(app_id))
        assert fence.state == "uncertain"


async def test_a_real_page_that_times_out_after_the_click_is_not_a_refusal():
    """`_submit` forgets the attempt when the adapter refuses before clicking.
    A timeout after the click must not reach it as one of those refusals."""
    from apps.worker.browser import ephemeral_page
    from packages.ats.base import ManualCompletionRequired, SiteError
    from packages.ats.greenhouse import GreenhouseAdapter
    from tests.test_adapter_fill import _GREENHOUSE, _REJECTED

    async def never_idle(state: str) -> None:
        raise PlaywrightTimeoutError(f"Timeout 30000ms exceeded waiting for {state}.")

    async with ephemeral_page() as page:
        await page.set_content(_GREENHOUSE + _REJECTED)
        page.wait_for_load_state = never_idle
        with pytest.raises(PlaywrightTimeoutError) as raised:
            await GreenhouseAdapter().submit(page)
        assert await page.locator(".field-error").count() == 1  # the click landed
    assert not isinstance(raised.value, (ManualCompletionRequired, SiteError))


@pytest.mark.parametrize("switched_off", ["setting", "profile", "profile_while_filling"])
async def test_automatic_submission_switched_off_after_queueing_sends_nothing(
    client,
    auto_submit_candidate,
    score_application,
    employer,  # noqa: F811
    monkeypatch,
    switched_off,
):
    employer.question = WORK_AUTH_QUESTION
    monkeypatch.setenv("AUTO_SUBMIT", "true")
    get_settings.cache_clear()
    created = await client.post("/applications", json={**auto_submit_candidate, "url": URL})
    assert created.status_code == 201, created.text
    app_id = created.json()["id"]
    await score_application(app_id, auto_submit_candidate["profile_id"])

    if switched_off == "setting":
        monkeypatch.setenv("AUTO_SUBMIT", "false")
        get_settings.cache_clear()
    elif switched_off == "profile":
        await _change_profile(client, auto_submit_candidate, auto_submit=False)
    else:
        fill = employer.fill

        async def fill_then_switch_off(page: Any, answers: dict[str, Any]) -> Any:
            report = await fill(page, answers)
            await _change_profile(client, auto_submit_candidate, auto_submit=False)
            return report

        employer.fill = fill_then_switch_off

    result = await _run(client, f"/applications/{app_id}")

    assert employer.clicks == 0
    assert result["status"] == "needs_review"


@pytest.mark.parametrize("dies_at", ["fill", "submit"])
async def test_a_worker_restarted_during_the_form_sends_it_once_at_most(
    client,
    complete_candidate,
    committing_sessionmaker,
    employer,  # noqa: F811
    dies_at,
):
    employer.question = WORK_AUTH_QUESTION
    endpoint = await _parked(client, complete_candidate)
    await _approve(client, endpoint)
    step = getattr(employer, dies_at)

    async def dies_after(*args: Any) -> None:
        await step(*args)
        raise WorkerDied()

    setattr(employer, dies_at, dies_after)
    with pytest.raises(WorkerDied):
        await run_once(worker_id=WORKER)
    setattr(employer, dies_at, step)
    async with committing_sessionmaker() as session:
        await expire_leases(session)
        await session.commit()

    result = await _run(client, endpoint)

    assert employer.clicks == 1
    if dies_at == "fill":
        assert result["status"] == "submitted"
    else:
        assert result["status"] == "needs_review"
        assert result["review"]["submission_uncertain"] is True
    assert not await run_once(worker_id=WORKER, only=APPLY_TASK_KIND)
