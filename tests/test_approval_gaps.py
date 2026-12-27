"""The gaps a review of the approval gate found (2026-12-25), one test or more each.

The page is the fake employer of `test_application_approval.py`. Its `clicks`
counts what reached the employer.
"""

import asyncio
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text

from apps.worker import apply_job
from apps.worker import run as worker_run
from apps.worker.run import APPLY_TASK_KIND, run_once
from packages.ats.base import ParsedPosting
from packages.core import submissions
from packages.core.models import Application, AppliedPosting, QueueTask
from packages.core.queue import enqueue
from tests.approving import approve
from tests.test_application_approval import URL, employer  # noqa: F401 - fixture
from tests.test_approval_binding import (
    LOCATION_QUESTION,
    WORK_AUTH_QUESTION,
    WorkerDied,
    _assert_parked_again,
    _change_profile,
    _parked,
    _run,
)
from tests.test_submission_ledger import Employer, _application

SALARY_QUESTION = "What is your salary expectation?"
WEB = Path(__file__).resolve().parent.parent / "apps/web/src"


def _id(endpoint: str) -> UUID:
    return UUID(endpoint.rsplit("/", 1)[1])


async def _approved(client: AsyncClient, endpoint: str) -> None:
    reply = await approve(client, endpoint)
    assert reply.status_code == 200, reply.text


# ---- 1. An old tab ---------------------------------------------------------


async def test_an_old_tab_cannot_approve_a_resume_it_never_showed(
    client,
    complete_candidate,
    employer,  # noqa: F811
):
    employer.question = WORK_AUTH_QUESTION
    endpoint = await _parked(client, complete_candidate)
    old_tab = (await client.get(endpoint)).json().get("review_fingerprint")
    edited = await client.post(
        f"{endpoint}/resume/edit",
        json={
            "contact": {"name": "Ada Lovelace"},
            "sections": {"experience": ["Staff Engineer, Analytical Engines Ltd"]},
        },
    )
    assert edited.status_code == 200, edited.text

    for sent in ({"review_fingerprint": old_tab}, {"review_fingerprint": None}, {}):
        refused = await client.post(f"{endpoint}/review", json={"approve": True, **sent})
        assert refused.status_code == 409, refused.text
        assert refused.json()["error"]["code"] == "invalid_state"
        assert "changed since you opened it" in refused.json()["error"]["message"]
    after = (await client.get(endpoint)).json()
    assert after["status"] == "needs_review"
    assert not after["review"].get("owner_approved")

    await _approved(client, endpoint)
    assert (await _run(client, endpoint))["status"] == "submitted"
    assert employer.clicks == 1


async def test_a_tab_left_open_while_the_run_parked_again_cannot_approve(
    client,
    complete_candidate,
    employer,  # noqa: F811
):
    employer.question = WORK_AUTH_QUESTION
    endpoint = await _parked(client, complete_candidate)
    old_tab = (await client.get(endpoint)).json().get("review_fingerprint")
    await _approved(client, endpoint)
    employer.question = "Why this role?"
    assert (await _run(client, endpoint))["status"] == "needs_review"

    refused = await client.post(
        f"{endpoint}/review", json={"approve": True, "review_fingerprint": old_tab}
    )

    assert refused.status_code == 409, refused.text
    assert employer.clicks == 0


async def test_only_an_application_waiting_for_review_has_a_fingerprint(
    client,
    complete_candidate,
    employer,  # noqa: F811
):
    created = await client.post("/applications", json={**complete_candidate, "url": URL})
    assert created.json()["review_fingerprint"] is None


def test_the_review_page_sends_back_what_it_showed():
    card = (WEB / "app/review/review-card.tsx").read_text(encoding="utf-8")
    actions = (WEB / "app/review/actions.ts").read_text(encoding="utf-8")
    assert "approve.bind(null, application.id, application.review_fingerprint," in card
    assert "review_fingerprint: reviewFingerprint" in actions


# ---- 2. The same job at two links ------------------------------------------

LEVER = "https://jobs.lever.co/acme/1f0c2f9e-1111-4222-8333-444455556666"
SAME_JOB = [
    (URL, f"{URL}?referral=friend"),
    (URL, "https://boards.greenhouse.io/embed/job_app?for=acme&token=12345"),
    (LEVER, f"{LEVER}?lever-source=LinkedIn"),
    (LEVER, f"{LEVER.upper().replace('HTTPS://JOBS.LEVER.CO/ACME', 'https://jobs.lever.co/acme')}"),
    (
        "https://jobs.ashbyhq.com/acme/1f0c2f9e-1111-4222-8333-444455556666",
        "https://jobs.ashbyhq.com/acme/1f0c2f9e-1111-4222-8333-444455556666/application?ref=x",
    ),
    (
        "https://apply.workable.com/acme/j/AB12CD34EF/",
        "https://apply.workable.com/acme/j/AB12CD34EF/apply?source=x",
    ),
    # The token is the id 1234, percent-encoded.
    (
        "https://boards.greenhouse.io/embed/job_app?for=acme&token=%31%32%33%34",
        "https://boards.greenhouse.io/acme/jobs/1234",
    ),
]


@pytest.mark.parametrize(("sent", "other"), SAME_JOB)
async def test_one_job_at_two_links_is_not_applied_to_twice(
    client, complete_candidate, committing_sessionmaker, sent, other
):
    first = await client.post("/applications", json={**complete_candidate, "url": sent})
    assert first.status_code == 201, first.text
    async with committing_sessionmaker() as session:
        application = await session.get(Application, UUID(first.json()["id"]))
        await submissions.record(session, application, state="submitted", source="worker_approved")
        await session.commit()

    again = await client.post("/applications", json={**complete_candidate, "url": other})

    assert again.status_code == 409, again.text
    assert again.json()["error"]["code"] == "duplicate_application"


async def test_the_other_link_is_checked_again_just_before_the_click(committing_sessionmaker):
    """Both were made before either was sent, so creation could not refuse one."""
    maker = committing_sessionmaker
    first_id = await _application(maker, url=LEVER)
    async with maker() as session:
        first = await session.get(Application, first_id)
        second = Application(
            candidate_id=first.candidate_id,
            profile_id=first.profile_id,
            url=f"{LEVER}?lever-source=LinkedIn",
            status="running",
        )
        session.add(second)
        await session.commit()
        second_id = second.id
    site = Employer()
    for application_id in (first_id, second_id):
        async with maker() as session:
            application = await session.get(Application, application_id)
            await apply_job._submit(session, application, site, None)
            await session.commit()

    assert site.clicks == 1
    async with maker() as session:
        second = await session.get(Application, second_id)
        assert second.status == "needs_review"
        assert second.review_json["submission_conflict_application_id"] == str(first_id)
        # Splitting a group is no way out: this is one job, whatever the group says.
        assert second.review_json["submission_conflict_by_canonical"] is False


async def test_another_job_on_the_same_board_is_not_the_same_job(committing_sessionmaker):
    maker = committing_sessionmaker
    first_id = await _application(maker, url=f"{URL}?referral=friend")
    async with maker() as session:
        first = await session.get(Application, first_id)
        await submissions.record(session, first, state="submitted", source="owner")
        await session.commit()
        for other in (f"{URL}6", URL.replace("12345", "2345"), "https://example.com/jobs/12345"):
            assert await submissions.find_existing(session, first.candidate_id, other) is None


# ---- 4. A crash on the last try --------------------------------------------


async def _use_up_the_tries(maker: Any, *, lease_over: bool = True) -> None:
    async with maker() as session:
        await session.execute(
            text(
                "UPDATE queue_tasks SET attempts = :tries, "
                "lease_expires_at = CASE WHEN :over THEN clock_timestamp() - interval '1 second' "
                "ELSE lease_expires_at END"
            ),
            {"tries": 3 if lease_over else 2, "over": lease_over},
        )
        await session.commit()


async def _dies_at(client: AsyncClient, employer: Any, endpoint: str, step: str) -> None:  # noqa: F811
    async def dies(*args: Any) -> None:
        raise WorkerDied()

    working = getattr(employer, step)
    setattr(employer, step, dies)
    with pytest.raises(WorkerDied):
        await run_once(worker_id="last-try")
    setattr(employer, step, working)


async def test_a_crash_on_the_last_try_leaves_a_send_the_owner_can_settle(
    client,
    complete_candidate,
    committing_sessionmaker,
    employer,  # noqa: F811
):
    employer.question = WORK_AUTH_QUESTION
    endpoint = await _parked(client, complete_candidate)
    await _approved(client, endpoint)
    await _dies_at(client, employer, endpoint, "submit")
    await _use_up_the_tries(committing_sessionmaker)

    assert await run_once(worker_id="another") is False

    result = (await client.get(endpoint)).json()
    assert result["status"] == "needs_review"
    assert result["review"]["submission_uncertain"] is True
    assert "may already have received it" in result["review"]["reason"]
    [waiting] = (await client.get("/submissions/unsettled")).json()
    assert waiting["application_id"] == result["id"] and waiting["state"] == "uncertain"

    settled = await client.post(f"{endpoint}/not-submitted", json={})
    assert settled.status_code == 200, settled.text
    await _approved(client, endpoint)
    assert (await _run(client, endpoint))["status"] == "submitted"
    assert employer.clicks == 1


async def test_a_crash_before_any_send_on_the_last_try_is_a_failure(
    client,
    complete_candidate,
    committing_sessionmaker,
    employer,  # noqa: F811
):
    """No attempt was recorded, so nothing was clicked and there is nothing to settle."""
    employer.question = WORK_AUTH_QUESTION
    endpoint = await _parked(client, complete_candidate)
    await _approved(client, endpoint)
    await _dies_at(client, employer, endpoint, "fill")
    await _use_up_the_tries(committing_sessionmaker)

    assert await run_once(worker_id="another") is False

    result = (await client.get(endpoint)).json()
    assert (result["status"], result["failure_reason"]) == ("failed", "site_error")
    assert (await client.get("/submissions/unsettled")).json() == []


async def test_an_application_with_another_run_coming_is_left_to_it(
    client,
    complete_candidate,
    committing_sessionmaker,
    employer,  # noqa: F811
):
    employer.question = WORK_AUTH_QUESTION
    endpoint = await _parked(client, complete_candidate)
    await _approved(client, endpoint)
    await _dies_at(client, employer, endpoint, "submit")
    await _use_up_the_tries(committing_sessionmaker)
    async with committing_sessionmaker() as session:
        await enqueue(session, APPLY_TASK_KIND, {"application_id": str(_id(endpoint))})
        await session.commit()

    result = await _run(client, endpoint)

    assert result["status"] == "needs_review"
    assert result["review"]["submission_uncertain"] is True
    async with committing_sessionmaker() as session:
        parks = await session.scalar(
            text(
                "SELECT count(*) FROM application_events "
                "WHERE payload_json->>'submission_uncertain' = 'true'"
            )
        )
    assert parks == 1


async def test_the_last_try_stopped_at_its_time_limit_mid_send_is_uncertain(
    client,
    complete_candidate,
    committing_sessionmaker,
    employer,  # noqa: F811
    monkeypatch,
):
    employer.question = WORK_AUTH_QUESTION
    endpoint = await _parked(client, complete_candidate)
    await _approved(client, endpoint)
    await _use_up_the_tries(committing_sessionmaker, lease_over=False)
    sending = asyncio.Event()

    async def hangs(page: Any) -> None:
        sending.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(employer, "submit", hangs, raising=False)
    monkeypatch.setitem(worker_run.TIME_LIMITS, APPLY_TASK_KIND, 3)

    result = await _run(client, endpoint)

    assert sending.is_set()
    assert result["status"] == "needs_review"
    assert result["review"]["submission_uncertain"] is True


# ---- 5. The company, the form's address and the closing date ----------------


def _job(description: str) -> Any:
    async def parse_posting(page: Any) -> ParsedPosting:
        return ParsedPosting(title="Staff Engineer", description_raw=description)

    return parse_posting


@pytest.mark.parametrize(
    ("destination", "said"),
    [
        (URL.replace("acme", "globex"), ("the company", "the form's address")),
        (f"{URL}?board=internal", ("the form's address",)),
        (URL.replace("boards.", "job-boards."), ()),
        (f"{URL}?utm_source=x&gh_src=y", ()),
    ],
)
async def test_a_redirect_to_another_company_or_form_parks_again(
    client,
    complete_candidate,
    employer,  # noqa: F811
    destination,
    said,
):
    employer.question = WORK_AUTH_QUESTION
    endpoint = await _parked(client, complete_candidate)
    await _approved(client, endpoint)
    employer.destination = destination

    result = await _run(client, endpoint)

    if not said:
        assert result["status"] == "submitted"
        return
    _assert_parked_again(result, employer, f"changed since approval: {', '.join(said)};")


async def test_an_extended_deadline_parks_again(
    client,
    complete_candidate,
    employer,  # noqa: F811
):
    employer.question = WORK_AUTH_QUESTION
    employer.parse_posting = _job("Build the billing service. Applications close in 1 day.")
    endpoint = await _parked(client, complete_candidate)
    await _approved(client, endpoint)
    employer.parse_posting = _job("Build the billing service. Applications close in 14 days.")

    _assert_parked_again(await _run(client, endpoint), employer, "the closing date")

    await _approved(client, endpoint)
    assert (await _run(client, endpoint))["status"] == "submitted"


# ---- 6. Work authorization and salary, read again before the click ----------


@pytest.mark.parametrize(
    ("question", "change", "sent"),
    [
        (WORK_AUTH_QUESTION, {"work_auth": "H-1B, needs a transfer"}, False),
        (SALARY_QUESTION, {"salary_expectation": "$190,000"}, False),
        # The rest stays as the owner approved it.
        (LOCATION_QUESTION, {"location": "Oakland, CA"}, True),
    ],
)
async def test_a_legal_or_salary_answer_changed_during_the_fill_is_not_sent_stale(
    client,
    complete_candidate,
    employer,  # noqa: F811
    question,
    change,
    sent,
):
    await _change_profile(client, complete_candidate, salary_expectation="$150,000")
    employer.question = question
    endpoint = await _parked(client, complete_candidate)
    await _approved(client, endpoint)
    fill = employer.fill

    async def fill_then_change(page: Any, answers: dict[str, Any]) -> Any:
        report = await fill(page, answers)
        await _change_profile(client, complete_candidate, **change)
        return report

    employer.fill = fill_then_change
    result = await _run(client, endpoint)
    employer.fill = fill

    if sent:
        assert result["status"] == "submitted"
        return
    assert employer.clicks == 0
    # The form is filled again with the new answer, and that is a changed approval.
    _assert_parked_again(await _run(client, endpoint), employer, f"the answer to “{question}”")
    await _approved(client, endpoint)
    assert (await _run(client, endpoint))["status"] == "submitted"
    assert employer.clicks == 1


# ---- 3 and 7. After an uncertain send --------------------------------------


async def test_an_uncertain_send_cannot_be_rejected_as_never_sent(client, committing_sessionmaker):
    maker = committing_sessionmaker
    application_id = await _application(maker)
    async with maker() as session:
        application = await session.get(Application, application_id)
        await apply_job._submit(session, application, Employer(confirmed=False), None)
        await session.commit()
    endpoint = f"/applications/{application_id}"

    refused = await client.post(f"{endpoint}/review", json={"approve": False})

    assert refused.status_code == 409, refused.text
    assert "may have reached the employer" in refused.json()["error"]["message"]
    async with maker() as session:
        assert (await session.get(Application, application_id)).status == "needs_review"
        assert (await session.get(AppliedPosting, application_id)).state == "uncertain"
        assert (await session.scalars(select(QueueTask))).all() == []

    assert (await client.post(f"{endpoint}/not-submitted", json={})).status_code == 200
    rejected = await client.post(f"{endpoint}/review", json={"approve": False})
    assert rejected.status_code == 200, rejected.text


def test_the_card_offers_reject_only_when_nothing_can_have_been_sent():
    card = (WEB / "app/review/review-card.tsx").read_text(encoding="utf-8")
    reject_form = card.index("action={runReject}")
    assert "{review.submission_uncertain ? null : (" in card[:reject_form][-200:]


@pytest.mark.parametrize(
    "screen", ["app/review/settle-send.tsx", "components/unsettled-submissions.tsx"]
)
def test_it_was_not_sent_says_it_cannot_be_certain(screen):
    source = " ".join((WEB / screen).read_text(encoding="utf-8").split())
    assert "It was not sent" in source
    assert "cannot rule out that a slow request still reaches them" in source
