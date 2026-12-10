"""Exercise the approval gate through the API and worker with a fake ATS."""

from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

import pytest

from apps.worker import apply_job
from apps.worker.run import run_once
from packages.ats.base import (
    FilledField,
    FillReport,
    ParsedPosting,
    Question,
    QuestionKind,
    Receipt,
    UnansweredQuestion,
)
from packages.ats.greenhouse import GreenhouseAdapter
from packages.core.config import get_settings
from packages.core.models import Profile, Resume
from packages.tailor.cache import MODE_STAMP, UNVERIFIED_STAMP

URL = "https://boards.greenhouse.io/acme/jobs/12345"


@pytest.fixture
def employer(monkeypatch):
    class Employer(GreenhouseAdapter):
        question = "Why this role?"
        question_required = True
        destination = URL
        resume: Path | None = None
        clicks = 0

        async def wait_for_posting(self, page):
            pass

        async def wait_for_form(self, page):
            pass

        async def parse_posting(self, page):
            return ParsedPosting()

        async def enumerate_fields(self, page):
            return [
                Question(key="resume", label="Resume", kind=QuestionKind.FILE, required=True),
                Question(
                    key="why",
                    label=self.question,
                    kind=QuestionKind.TEXT,
                    required=self.question_required,
                ),
            ]

        async def fill(self, page, answers):
            self.resume = Path(answers["resume"])
            report = FillReport()
            for field in await self.enumerate_fields(page):
                if field.key in answers:
                    report.filled.append(
                        FilledField(key=field.key, label=field.label, kind=field.kind)
                    )
                else:
                    report.unanswered.append(
                        UnansweredQuestion(
                            key=field.key,
                            question=field.label,
                            kind=field.kind,
                            required=field.required,
                        )
                    )
            return report

        async def submit(self, page):
            self.clicks += 1
            return Receipt(submitted=True, ats=self.name, url=URL)

    class Page:
        url = URL

        async def goto(self, url, **kwargs):
            self.url = adapter.destination

        async def screenshot(self, **kwargs):
            return b"fixture screenshot"

    @asynccontextmanager
    async def browser_page(*args, **kwargs):
        yield Page()

    adapter = Employer()
    monkeypatch.setattr(apply_job, "adapter_for", lambda url: adapter)
    monkeypatch.setattr(apply_job, "browser_page", browser_page)
    return adapter


@pytest.mark.parametrize("change", [None, "question", "resume", "owner_edit"])
async def test_owner_approval_is_for_the_reviewed_packet(
    client, complete_candidate, employer, change
):
    created = await client.post("/applications", json={**complete_candidate, "url": URL})
    assert created.status_code == 201, created.text
    endpoint = f"/applications/{created.json()['id']}"
    assert await run_once(worker_id="approval-eval")
    assert (await client.get(endpoint)).json()["status"] == "needs_review"

    if change == "owner_edit":
        edited = await client.post(
            f"{endpoint}/resume/edit",
            json={
                "contact": {"name": "Ada Lovelace"},
                "sections": {"experience": ["Staff Engineer, Analytical Engines Ltd"]},
            },
        )
        assert edited.status_code == 200, edited.text

    approved = await client.post(
        f"{endpoint}/review",
        json={
            "approve": True,
            "answers": {"why": "I like the team's work."},
        },
    )
    assert approved.status_code == 200, approved.text

    if change == "question":
        employer.question = "How many years of experience do you have?"
    if change == "resume":
        assert employer.resume is not None
        employer.resume.write_bytes(b"%PDF-1.4 a different file at the same path")

    assert await run_once(worker_id="approval-eval")
    result = (await client.get(endpoint)).json()
    if change in (None, "owner_edit"):
        assert result["status"] == "submitted"
        assert employer.clicks == 1
    else:
        assert result["status"] == "needs_review"
        assert employer.clicks == 0
        assert "changed" in result["review"]["reason"]
        assert result["review"]["owner_approved"] is False
        if change == "question":
            assert result["review"]["unanswered"][0]["question"] == employer.question
            assert not result["review"]["owner_answers"]
        approved_again = await client.post(
            f"{endpoint}/review", json={"approve": True, "answers": {"why": "Three years."}}
        )
        assert approved_again.status_code == 200, approved_again.text
        assert await run_once(worker_id="approval-eval")
        assert (await client.get(endpoint)).json()["status"] == "submitted"
        assert employer.clicks == 1


async def test_redirect_to_another_job_stops_before_form_fill(client, complete_candidate, employer):
    employer.destination = URL.replace("12345", "67890")
    created = await client.post("/applications", json={**complete_candidate, "url": URL})
    assert created.status_code == 201, created.text
    assert await run_once(worker_id="approval-eval")
    result = (await client.get(f"/applications/{created.json()['id']}")).json()
    assert result["failure_reason"] == "manual_completion_required"
    assert employer.resume is None
    assert employer.clicks == 0


@pytest.mark.parametrize("unverified_count", [0, 1, None])
async def test_auto_submit_checks_the_uploaded_resume_verification(
    client,
    auto_submit_candidate,
    worker_session,
    score_application,
    employer,
    monkeypatch,
    unverified_count,
):
    employer.question_required = False
    monkeypatch.setenv("AUTO_SUBMIT", "true")
    get_settings.cache_clear()
    profile_id = auto_submit_candidate["profile_id"]
    profile = await worker_session.get(Profile, UUID(profile_id))
    resume = await worker_session.get(Resume, profile.base_resume_id)
    resume.parsed_json = {**resume.parsed_json, MODE_STAMP: "rewrite"}
    if unverified_count is not None:
        resume.parsed_json[UNVERIFIED_STAMP] = unverified_count
    await worker_session.commit()

    created = await client.post("/applications", json={**auto_submit_candidate, "url": URL})
    assert created.status_code == 201, created.text
    app_id = created.json()["id"]
    await score_application(app_id, profile_id)
    assert await run_once(worker_id="approval-eval")
    result = (await client.get(f"/applications/{app_id}")).json()
    if unverified_count == 0:
        assert result["status"] == "submitted"
        assert employer.clicks == 1
    else:
        assert result["status"] == "needs_review"
        assert employer.clicks == 0
        assert "résumé" in result["review"]["reason"]
