"""An application read from a real database, and the route that serves it."""

import json
import uuid
from base64 import b64decode
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from packages.core.application_review import fingerprint
from packages.core.models import (
    Application,
    ApplicationEvent,
    Candidate,
    Company,
    InboundMessage,
    Match,
    Posting,
    Profile,
    Resume,
    User,
)
from packages.core.storage import get_storage
from packages.export.files import sha256
from packages.export.job_folder import load, render
from packages.tailor.docx_export import render_docx
from packages.tailor.parse import parse_text

AT = datetime(2026, 12, 1, tzinfo=UTC)
BASE = """Avery Fiction
avery@example.test | 555-010-4477

Experience
Engineer, Fictional Works
Built a Python telemetry pipeline for a made-up plant.

Skills
Python, PostgreSQL
"""
TAILORED = BASE.replace("telemetry pipeline", "telemetry service")
JOB = "Requirements:\nPython and Docker for platform services.\nWrite to avery+jobs@example.test\n"
LETTER = "Dear team,\nI build made-up plants.\nAvery Fiction"
MAIL = "Robin Recruiter would like a fictional call."
SECRETS = ("Avery", "Fiction\n", "avery@", "avery+jobs", "010-4477", "Elm St", "Robin", "145000")


@dataclass(frozen=True)
class Saved:
    application_id: uuid.UUID
    posting_id: uuid.UUID
    base_id: uuid.UUID
    tailored_id: uuid.UUID
    tailored_file: bytes


@pytest.fixture
async def saved(worker_session) -> Saved:
    user = User(email="account@example.test")
    worker_session.add(user)
    await worker_session.flush()
    candidate = Candidate(
        user_id=user.id,
        name="Avery Fiction",
        email="avery@example.test",
        email_mode="managed",
        managed_alias="avery.apply@example.test",
    )
    company = Company(name="Imaginary Plants")
    worker_session.add_all([candidate, company])
    await worker_session.flush()
    posting = Posting(
        company_id=company.id,
        url="https://jobs.example.test/1",
        title="Platform Engineer",
        description_raw=JOB,
    )
    tailored_file = render_docx(parse_text(TAILORED))
    folder = f"resumes/{candidate.id}"
    base = Resume(
        candidate_id=candidate.id,
        version=1,
        storage_ref=get_storage().put(f"{folder}/v1/resume.txt", BASE.encode()),
        parsed_json=parse_text(BASE).model_dump(mode="json"),
        created_at=AT,
    )
    tailored = Resume(
        candidate_id=candidate.id,
        version=2,
        storage_ref=get_storage().put(f"{folder}/v2/resume.docx", tailored_file),
        parsed_json=parse_text(TAILORED).model_dump(mode="json"),
        created_at=AT + timedelta(days=1),
    )
    worker_session.add_all([posting, base, tailored])
    await worker_session.flush()
    profile = Profile(
        candidate_id=candidate.id,
        label="backend",
        base_resume_id=base.id,
        phone="555-010-4477",
        location="12 Elm St, Oakridge, CA 90000",
        work_auth="Fictional work permit",
        links_json={"github": "https://github.com/avery-fic"},
        salary_expectation="145000",
        answers_kv_json={"why": "Because plants are imaginary"},
    )
    worker_session.add(profile)
    await worker_session.flush()
    digest = sha256(tailored_file)
    answers = {"resume": digest, "letter": fingerprint(LETTER)}
    packet = {
        "form": "form",
        "answers": answers,
        "resume_fields": ["resume"],
        "file_fields": ["resume"],
        "answer_fields": ["letter"],
    }
    application = Application(
        candidate_id=candidate.id,
        profile_id=profile.id,
        posting_id=posting.id,
        url=posting.url,
        status="running",
        tailored_resume_id=tailored.id,
        review_json={
            "owner_approved": True,
            "packet": packet,
            "approved_packet": {"form": "form", "answers": answers},
            "cover_letter": {"text": LETTER},
            "owner_answers": {"pay": "145000"},
        },
    )
    worker_session.add(application)
    await worker_session.flush()
    steps = [("queued", "running", None), ("running", "needs_review", None)]
    steps.append(("needs_review", "running", "approve"))
    worker_session.add_all(
        [
            *(
                ApplicationEvent(
                    application_id=application.id,
                    type="transition",
                    payload_json={"from": old, "to": new, "decision": decision},
                    at=AT + timedelta(hours=hour),
                )
                for hour, (old, new, decision) in enumerate(steps)
            ),
            InboundMessage(
                candidate_id=candidate.id,
                application_id=application.id,
                from_addr="Robin Recruiter <robin@recruiter.test>",
                subject="A made-up call",
                body=MAIL,
            ),
        ]
    )
    await worker_session.commit()
    return Saved(application.id, posting.id, base.id, tailored.id, tailored_file)


async def _change(session, saved: Saved, **values) -> None:
    application = await session.get(Application, saved.application_id)
    for name, value in values.items():
        setattr(application, name, value)
    await session.commit()


async def test_an_approved_application_loads_whole(worker_session, saved) -> None:
    folder = await load(worker_session, saved.application_id)
    assert (folder.title, folder.company) == ("Platform Engineer", "Imaginary Plants")
    assert folder.posting_text == JOB and folder.read_at is not None
    assert [event.status for event in folder.events] == ["running", "needs_review", "running"]
    assert folder.events[-1].message == "approve"
    assert [v.version for v in folder.resume_versions] == [2]
    assert folder.plan is not None and folder.plan.resume_id == saved.base_id
    approved = folder.approved_resume
    assert approved is not None and approved.resume_id == saved.tailored_id
    assert "telemetry service" in approved.text and approved.cover_letter == LETTER
    assert [(f.name, f.data) for f in approved.originals] == [("resume.docx", saved.tailored_file)]
    assert folder.private.reply_alias and MAIL in folder.private.recruiter_mail


async def test_no_private_value_reaches_the_loaded_files(worker_session, saved) -> None:
    folder = await load(worker_session, saved.application_id)
    files = render(folder)
    assert "resume.docx" not in files
    for name, data in files.items():
        for secret in SECRETS:
            assert secret not in data.decode(), (name, secret)
    history = json.loads(files["history.json"])
    assert history["approved_resume_id"] == str(saved.tailored_id)
    private = render(folder, include_private=True)
    assert (
        private["resume.docx"] == saved.tailored_file and MAIL.encode() in private["history.json"]
    )


async def test_the_city_on_a_resume_is_not_in_a_shared_folder(worker_session, saved) -> None:
    """The résumé's own city, which may be newer than the profile's."""
    tailored = await worker_session.get(Resume, saved.tailored_id)
    contact = {**tailored.parsed_json["contact"], "location": "Fernhollow, CA"}
    tailored.parsed_json = {**tailored.parsed_json, "contact": contact}
    await worker_session.flush()

    folder = await load(worker_session, saved.application_id)

    assert "Fernhollow, CA" in {contact.address for contact in folder.private.additional_contacts}
    for name, data in render(folder).items():
        assert "Fernhollow" not in data.decode(), name


async def test_an_application_not_approved_has_no_resume(worker_session, saved) -> None:
    application = await worker_session.get(Application, saved.application_id)
    review = {**application.review_json, "owner_approved": False, "approved_packet": None}
    await _change(worker_session, saved, review_json=review, status="needs_review")
    folder = await load(worker_session, saved.application_id)
    assert folder.approved_resume is None
    assert folder.next_action == "Review the application in Job Runner."
    files = render(folder)
    assert "resume.txt" not in files and b"No approved" in files["README.md"]


async def test_an_application_never_reviewed_loads(worker_session, saved) -> None:
    await _change(worker_session, saved, review_json=None, tailored_resume_id=None, status="queued")
    folder = await load(worker_session, saved.application_id)
    assert folder.approved_resume is None and render(folder)


async def test_a_deleted_posting_leaves_the_rest(worker_session, saved) -> None:
    await worker_session.delete(await worker_session.get(Posting, saved.posting_id))
    await worker_session.commit()
    worker_session.expire_all()
    folder = await load(worker_session, saved.application_id)
    assert (folder.posting_id, folder.company, folder.plan) == (None, None, None)
    assert folder.url == "https://jobs.example.test/1" and folder.approved_resume is not None
    files = render(folder)
    assert b"Untitled job" in files["README.md"] and b"Read: Unavailable" in files["job.md"]


async def test_the_saved_match_of_this_profile_is_read(worker_session, saved) -> None:
    assert (await load(worker_session, saved.application_id)).match is None
    application = await worker_session.get(Application, saved.application_id)
    other = Profile(candidate_id=application.candidate_id, label="other")
    worker_session.add(other)
    await worker_session.flush()
    posting = await worker_session.get(Posting, saved.posting_id)
    posting.content_hash = "new"
    worker_session.add_all(
        [
            Match(profile_id=other.id, posting_id=posting.id, score=0.9),
            Match(
                profile_id=application.profile_id,
                posting_id=posting.id,
                score=0.27,
                reasons_json={"title_similarity": 0.5, "missing_terms": ["docker"]},
                content_hash="old",
            ),
        ]
    )
    await worker_session.commit()
    folder = await load(worker_session, saved.application_id)
    assert folder.match is not None and folder.match.score == 0.27
    assert folder.match.is_outdated and not folder.match.is_above_threshold
    files = render(folder)
    assert b"27% similar." in files["README.md"]
    assert b"Work authorization: Unknown" in files["decision.md"]
    assert b"since this plan was made" not in files["decision.md"]


def _stored(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


async def test_load_writes_nothing(committing_sessionmaker, saved, tmp_path) -> None:
    before = _stored(tmp_path / "storage")
    async with committing_sessionmaker() as session:
        # Postgres refuses any write here, so a load that finishes made none.
        await session.execute(text("SET TRANSACTION READ ONLY"))
        pending = await session.get(Application, saved.application_id)
        pending.status = "failed"
        assert (await load(session, saved.application_id)).application_id == saved.application_id
        assert pending in session.dirty
        with pytest.raises(DBAPIError, match="read-only"):
            await session.flush()
    assert before and _stored(tmp_path / "storage") == before


async def test_the_route_serves_the_files_and_changes_nothing(
    client, worker_session, saved
) -> None:
    async def rows() -> tuple:
        return tuple(
            [
                await worker_session.scalar(select(func.count()).select_from(model))
                for model in (ApplicationEvent, Resume, InboundMessage)
            ]
        )

    before = await rows()
    shared = await client.get(f"/applications/{saved.application_id}/export")
    assert shared.status_code == 200 and shared.headers["cache-control"] == "no-store"
    files = {f["name"]: b64decode(f["content_base64"]) for f in shared.json()["files"]}
    assert files == render(await load(worker_session, saved.application_id))
    private = await client.get(
        f"/applications/{saved.application_id}/export", params={"include_private": True}
    )
    assert "resume.docx" in [f["name"] for f in private.json()["files"]]
    assert await rows() == before
    # The connection goes back to the pool able to write again.
    await _change(worker_session, saved, status="failed")


async def test_the_route_refuses_plainly(client, worker_session, saved) -> None:
    assert (await client.get(f"/applications/{uuid.uuid4()}/export")).status_code == 404
    posting = await worker_session.get(Posting, saved.posting_id)
    posting.description_raw = "%25252561very@example.test"
    await worker_session.commit()
    refused = await client.get(f"/applications/{saved.application_id}/export")
    assert refused.status_code == 409 and "very@" not in refused.text


async def test_the_route_is_loopback_only(committing_sessionmaker, saved) -> None:
    from httpx import ASGITransport, AsyncClient

    from apps.api.main import app

    away = ASGITransport(app=app, client=("203.0.113.9", 1))
    async with AsyncClient(transport=away, base_url="http://localhost") as outside:
        answer = await outside.get(f"/applications/{saved.application_id}/export")
    assert answer.status_code == 401
