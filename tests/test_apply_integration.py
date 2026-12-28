"""End-to-end apply: worker → real pipeline → real adapter → real browser.

This closes a seam. tests/test_worker.py stubs `_run_pipeline`, so nothing
there would notice if `handle_apply` and the pipeline drifted apart — which is
exactly the bug class that bit during Phase 1 (a changed signature the stubbed
tests could not see). Here the only thing faked is the network: Playwright
serves the local Greenhouse fixture in place of the live posting.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from apps.worker import browser as browser_mod
from apps.worker import run as worker_run
from packages.core.config import get_settings
from packages.core.enums import ApplicationStatus, QueueTaskStatus
from packages.core.models import QueueTask
from packages.core.storage import LocalStorage, set_storage
from tests.approving import approve

FIXTURE = Path(__file__).parent / "fixtures" / "greenhouse_posting.html"
APPLY_URL = "https://boards.greenhouse.io/acme/jobs/4012345"

#: What Greenhouse answers a sent form with. This served the posting again
#: before, so a submission was never confirmed, and the test passed only
#: because any click used to count as sent.
CONFIRMATION = (
    '<html><body><div id="application_confirmation">'
    "Thank you for applying to Acme.</div></body></html>"
)


@pytest.fixture(autouse=True)
def _serve_fixture(monkeypatch, tmp_path):
    """Intercept navigation and serve the fixture. Everything else is real."""
    body = FIXTURE.read_text()

    def _answer(route):
        sent = route.request.method == "POST"
        return route.fulfill(
            status=200, content_type="text/html", body=CONFIRMATION if sent else body
        )

    @asynccontextmanager
    async def _page(ats: str, **kwargs):
        from apps.worker.browser import ephemeral_page

        async with ephemeral_page() as page:
            await page.route("**/*", lambda route: asyncio.ensure_future(_answer(route)))
            yield page

    monkeypatch.setattr(browser_mod, "browser_page", _page)
    monkeypatch.setattr("apps.worker.apply_job.browser_page", _page)

    set_storage(LocalStorage(tmp_path / "storage"))
    yield
    set_storage(None)


async def test_full_apply_parks_with_the_exact_questions(
    client: AsyncClient, complete_candidate, tmp_path
) -> None:
    """The real pipeline runs, and parks carrying the employer's wording."""
    created = await client.post("/applications", json={**complete_candidate, "url": APPLY_URL})
    app_id = created.json()["id"]

    assert await worker_run.run_once(worker_id="integration-worker") is True

    polled = (await client.get(f"/applications/{app_id}")).json()
    assert polled["status"] == ApplicationStatus.NEEDS_REVIEW

    review = polled["review"]
    unanswered = {q["question"] for q in review["unanswered"]}
    assert "Why do you want to work at Acme?" in unanswered
    assert "Are you legally authorized to work in the United States?" in unanswered


async def test_full_apply_fills_from_the_profile(client: AsyncClient, complete_candidate) -> None:
    created = await client.post("/applications", json={**complete_candidate, "url": APPLY_URL})
    app_id = created.json()["id"]

    await worker_run.run_once(worker_id="integration-worker")

    review = (await client.get(f"/applications/{app_id}")).json()["review"]
    filled = {f["key"]: f["value"] for f in review["filled"]}

    assert filled["first_name"] == "Test"
    assert filled["email"].startswith("owner-")
    assert filled["phone"] == "+1-555-0100"
    assert review["fill_rate"] > 0


async def test_full_apply_writes_a_screenshot(
    client: AsyncClient, complete_candidate, tmp_path
) -> None:
    """Gate 1: a screenshot lands in storage/receipts/."""
    created = await client.post("/applications", json={**complete_candidate, "url": APPLY_URL})
    app_id = created.json()["id"]

    await worker_run.run_once(worker_id="integration-worker")

    review = (await client.get(f"/applications/{app_id}")).json()["review"]
    ref = review["screenshot_ref"]
    assert ref == f"receipts/{app_id}/filled-form.png"

    stored = tmp_path / "storage" / ref
    assert stored.is_file()
    assert stored.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


async def test_ats_is_recorded_on_the_application(client: AsyncClient, complete_candidate) -> None:
    created = await client.post("/applications", json={**complete_candidate, "url": APPLY_URL})
    await worker_run.run_once(worker_id="integration-worker")

    listing = (await client.get("/applications")).json()
    assert listing[0]["ats"] == "greenhouse"
    assert created.json()["id"] == listing[0]["id"]


@pytest.mark.parametrize(
    "url",
    [
        "https://acme.com/careers/1",
        "https://acme.wd5.myworkdayjobs.com/External/job/X_R1/apply",
    ],
)
async def test_unsupported_site_fails_without_a_browser(
    client: AsyncClient, complete_candidate, worker_session, url
) -> None:
    """No adapter claims the URL, so it fails rather than parking forever."""
    created = await client.post("/applications", json={**complete_candidate, "url": url})
    app_id = created.json()["id"]

    await worker_run.run_once(worker_id="integration-worker")

    polled = (await client.get(f"/applications/{app_id}")).json()
    assert polled["status"] == ApplicationStatus.FAILED
    assert polled["failure_reason"] == "unsupported_site"


async def _add_by_hand(client: AsyncClient, url: str) -> None:
    job = {
        "title": "Software Engineer",
        "company": "Acme",
        "location": "San Francisco, CA",
        "url": url,
        "description": "Build services in Python.",
    }
    assert (await client.post("/postings/manual", json=job)).json()["disposition"] == "created"


async def _apply_to_hand_added(client: AsyncClient, candidate, url: str) -> dict:
    await _add_by_hand(client, url)
    created = await client.post("/applications", json={**candidate, "url": url})
    assert created.status_code == 201, created.text
    for _ in range(2):  # the job's scoring task, then the application's
        assert await worker_run.run_once(worker_id="integration-worker") is True
    return (await client.get(f"/applications/{created.json()['id']}")).json()


async def test_a_hand_added_job_on_a_supported_site_goes_to_review(
    client: AsyncClient, complete_candidate
) -> None:
    polled = await _apply_to_hand_added(client, complete_candidate, APPLY_URL)

    assert polled["status"] == ApplicationStatus.NEEDS_REVIEW
    assert polled["ats"] == "greenhouse"
    assert polled["review"]["filled"]


async def test_a_hand_added_job_on_an_unsupported_site_is_left_to_the_owner(
    client: AsyncClient, complete_candidate
) -> None:
    url = "https://acme.com/careers/1"

    polled = await _apply_to_hand_added(client, complete_candidate, url)

    assert polled["status"] == ApplicationStatus.FAILED
    assert polled["failure_reason"] == "manual_completion_required"
    events = (await client.get(f"/applications/{polled['id']}/events")).json()
    assert any("cannot fill in this site" in str(event["payload"]) for event in events)
    waiting = (await client.get("/applications/queue/manual")).json()
    assert [(item["application_id"], item["apply_url"]) for item in waiting] == [
        (polled["id"], url)
    ]


async def test_task_completes_even_when_application_fails(
    client: AsyncClient, complete_candidate, worker_session
) -> None:
    """A handled failure is a finished task, not a retry loop."""
    await client.post(
        "/applications", json={**complete_candidate, "url": "https://acme.com/careers/2"}
    )
    await worker_run.run_once(worker_id="integration-worker")

    task = await worker_session.scalar(select(QueueTask))
    assert task is not None
    await worker_session.refresh(task)
    assert task.status == QueueTaskStatus.DONE


async def test_approval_with_answers_resumes_and_submits(
    client: AsyncClient, auto_submit_candidate, monkeypatch
) -> None:
    """The whole loop: park on real questions, answer them, resume, submit."""
    created = await client.post("/applications", json={**auto_submit_candidate, "url": APPLY_URL})
    app_id = created.json()["id"]

    await worker_run.run_once(worker_id="integration-worker")
    parked = (await client.get(f"/applications/{app_id}")).json()
    assert parked["status"] == ApplicationStatus.NEEDS_REVIEW

    # The résumé is attached to the profile, so only the employer's custom
    # questions are still open.
    open_keys = {q["key"] for q in parked["review"]["unanswered"]}
    assert "resume" not in open_keys, "an attached résumé should fill the file field"

    answers = {
        "job_application_answers_attributes_1_boolean_value": "1",
        "job_application_answers_attributes_2_text_value": "I admire the work.",
    }

    approved = await approve(client, f"/applications/{app_id}", answers=answers)
    assert approved.status_code == 200

    monkeypatch.setenv("AUTO_SUBMIT", "true")
    get_settings.cache_clear()
    try:
        await worker_run.run_once(worker_id="integration-worker")
    finally:
        monkeypatch.delenv("AUTO_SUBMIT", raising=False)
        get_settings.cache_clear()

    final = (await client.get(f"/applications/{app_id}")).json()
    # Everything required is now answered, so the approved run completes.
    assert final["status"] == ApplicationStatus.SUBMITTED, final["review"].get("unanswered")


async def test_the_review_record_carries_the_tailoring_diff(
    client: AsyncClient, complete_candidate, tmp_path
) -> None:
    """§9 Phase 3 — the diff has to be on screen before the owner approves.

    The rewriter, the fabrication guard, and the diff were all built and
    nothing called them: tailored_resume_id was always null, so the review
    screen had nothing to show. This asserts the pipeline now produces the
    record the screen renders.
    """
    created = await client.post("/applications", json={**complete_candidate, "url": APPLY_URL})
    app_id = created.json()["id"]

    await worker_run.run_once(worker_id="diff-worker")

    review = (await client.get(f"/applications/{app_id}")).json()["review"]
    assert review is not None
    # Present as a key even when tailoring produced nothing, so the UI can tell
    # "not attempted" from "attempted and changed nothing".
    assert "resume_diff" in review


async def test_blocked_resume_stops_before_form_fill(client, complete_candidate, monkeypatch):
    from unittest.mock import AsyncMock, Mock

    from packages.tailor.publish import GroundingBlocked

    reject = AsyncMock(side_effect=GroundingBlocked())
    build = Mock(side_effect=AssertionError("unexpected form preparation"))
    monkeypatch.setattr("apps.worker.apply_job._tailor", reject)
    monkeypatch.setattr("apps.worker.apply_job.build_answers", build)
    created = await client.post("/applications", json={**complete_candidate, "url": APPLY_URL})
    app_id = created.json()["id"]
    assert await worker_run.run_once(worker_id="integration-worker")
    result = (await client.get(f"/applications/{app_id}")).json()
    reject.assert_awaited_once()
    build.assert_not_called()
    assert result["status"] == ApplicationStatus.NEEDS_REVIEW
    assert result["review"]["owner_approved"] is False
    assert result["review"]["resume_diff"]["attached"] is False
