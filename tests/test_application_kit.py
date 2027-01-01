"""What was sent is kept, and an application's kit holds that application and no other."""

import json
import uuid
from contextlib import nullcontext
from dataclasses import dataclass
from unittest.mock import AsyncMock

import pytest

from packages.core.application_review import fingerprint
from packages.core.enums import ResumeLayout
from packages.core.models import Application, Candidate, Company, Posting, Profile, Resume, User
from packages.core.storage import get_storage, resume_key
from packages.export.files import sha256
from packages.export.job_folder import load, render
from packages.tailor.assemble import render_resume
from packages.tailor.parse import Contact, ParsedResume, extract_text, parse_text
from packages.tailor.publish import publish_cover_letter, studio_options
from packages.tailor.revise import save_edit
from tests.test_resume_read_back import RESUMES, words

BASE = """Avery Fiction
avery@example.test | 555-010-4477

Experience
Engineer, Fictional Works
Built a Python telemetry pipeline for a made-up plant.

Skills
Python, PostgreSQL
"""
QUESTION = "Why this made-up plant?"


@dataclass(frozen=True)
class Sent:
    application_id: uuid.UUID
    profile_id: uuid.UUID
    resume_id: uuid.UUID
    resume_file: bytes
    letter_file: bytes
    answer: str


def _pdf(resume: ParsedResume) -> bytes:
    return render_resume(resume, [], studio_options([], ResumeLayout.STANDARD)).pdf


async def _profile(session) -> Profile:
    user = User(email=f"{uuid.uuid4().hex[:8]}@example.test")
    session.add(user)
    await session.flush()
    candidate = Candidate(user_id=user.id, name="Avery Fiction", email="avery@example.test")
    session.add(candidate)
    await session.flush()
    resume = await _resume(session, candidate.id, 1, BASE)
    profile = Profile(candidate_id=candidate.id, label="backend", base_resume_id=resume.id)
    session.add(profile)
    await session.flush()
    return profile


async def _resume(session, candidate_id: uuid.UUID, version: int, text: str) -> Resume:
    parsed = parse_text(text)
    key = resume_key(str(candidate_id), version, "tailored.pdf")
    resume = Resume(
        candidate_id=candidate_id,
        version=version,
        storage_ref=get_storage().put(key, _pdf(parsed)),
        parsed_json=parsed.model_dump(mode="json"),
    )
    session.add(resume)
    await session.flush()
    return resume


async def _send(
    session, profile: Profile, name: str, version: int, *, is_approved: bool = True
) -> Sent:
    """An application as `apply_job._submit` leaves it once the site confirmed."""
    company = Company(name=f"{name} Plants")
    session.add(company)
    await session.flush()
    job = f"{name} needs Python for its kilns."
    posting = Posting(
        company_id=company.id,
        url=f"https://jobs.example.test/{name}",
        title=f"{name} Engineer",
        description_raw=job,
    )
    session.add(posting)
    resume = await _resume(
        session, profile.candidate_id, version, BASE.replace("telemetry", f"{name} telemetry")
    )
    application = Application(
        candidate_id=profile.candidate_id,
        profile_id=profile.id,
        posting_id=posting.id,
        url=posting.url,
        status="submitted",
        tailored_resume_id=resume.id,
    )
    session.add(application)
    await session.flush()
    letter = f"Dear {name} team,\n\nI build made-up plants."
    ref = publish_cover_letter(letter, application_id=str(application.id))
    assert ref is not None
    storage = get_storage()
    resume_file, letter_file = storage.get(resume.storage_ref), storage.get(ref)
    answer = f"{name} kilns are imaginary"
    digests = {
        "resume": sha256(resume_file),
        "letter": sha256(letter_file),
        "why": fingerprint(answer),
    }
    application.cover_letter_ref = ref
    application.review_json = {
        "packet": {
            "form": "form",
            "answers": digests,
            "answer_fields": ["letter", "resume", "why"],
            "file_fields": ["letter", "resume"],
            "resume_fields": ["resume"],
        },
        "filled": [
            {"key": "resume", "label": "Résumé", "kind": "file", "value": None},
            {"key": "letter", "label": "Cover letter", "kind": "file", "value": None},
            {"key": "why", "label": QUESTION, "kind": "textarea", "value": answer},
        ],
        "cover_letter": {"accepted": True, "text": letter, "ref": ref},
    }
    if is_approved:
        application.review_json = {
            **application.review_json,
            "owner_approved": True,
            "approved_packet": {"form": "form", "answers": digests},
        }
    application.submission_sources = {
        "resume": {"id": str(resume.id), "version": version, "parsed": resume.parsed_json},
        "posting": {"id": str(posting.id), "description": job, "role": posting.title},
    }
    application.receipt_json = {"submitted": True}
    await session.commit()
    return Sent(application.id, profile.id, resume.id, resume_file, letter_file, answer)


async def _kit(session, sent: Sent, *, include_private: bool = True) -> dict[str, bytes]:
    session.expire_all()
    return render(await load(session, sent.application_id), include_private=include_private)


# 1. what was sent is kept --------------------------------------------------


async def test_the_sent_files_and_answers_open_after_the_resume_moved_on(worker_session) -> None:
    profile = await _profile(worker_session)
    sent = await _send(worker_session, profile, "Alder", 2)

    # Edited, tailored again for another job, and made the profile's base.
    source = await worker_session.get(Resume, sent.resume_id)
    edited = await save_edit(
        worker_session,
        source,
        contact=Contact(name="Avery Fiction"),
        sections={"skills": ["Rust"]},
    )
    profile.base_resume_id = edited.id
    profile.answers_kv_json = {"why": "Another reason"}
    await _send(worker_session, profile, "Birch", 4)

    files = await _kit(worker_session, sent)
    assert files["resume.pdf"] == sent.resume_file
    assert files["cover-letter.pdf"] == sent.letter_file
    assert {"question": QUESTION, "answer": sent.answer} in json.loads(files["answers.json"])


async def test_two_resumes_saved_at_once_keep_a_file_each(committing_sessionmaker) -> None:
    """Both read the same highest version, so both were given the same file."""
    async with committing_sessionmaker() as first, committing_sessionmaker() as second:
        profile = await _profile(first)
        await first.commit()
        saved = []
        for session, skill in ((first, "Rust"), (second, "Go")):
            source = await session.get(Resume, profile.base_resume_id)
            saved.append(
                await save_edit(
                    session, source, contact=Contact(name="Avery"), sections={"skills": [skill]}
                )
            )
        await first.commit()
        await second.commit()

    files = [get_storage().get(resume.storage_ref) for resume in saved]
    assert "Rust" in extract_text(files[0], "resume.pdf")
    assert "Go" in extract_text(files[1], "resume.pdf")


@pytest.fixture
def sent_snapshot():
    company = Company(id=uuid.uuid4(), name="Current Company")
    posting = Posting(
        id=uuid.uuid4(),
        company_id=company.id,
        title="Current Title",
        description_raw="Current description",
        url="https://jobs.example.test/Alder",
    )
    candidate = Candidate(id=uuid.uuid4(), name="Avery Fiction", email="avery@example.test")
    profile = Profile(id=uuid.uuid4(), candidate_id=candidate.id)
    application = Application(
        id=uuid.uuid4(),
        candidate_id=candidate.id,
        profile_id=profile.id,
        posting_id=posting.id,
        status="submitted",
        url=posting.url,
        submission_sources={
            "posting": {
                "role": "Sent Title",
                "company": "Sent Company",
                "description": "Sent description",
            }
        },
    )
    records = {
        type(record): record for record in (application, candidate, profile, posting, company)
    }
    session = AsyncMock()
    session.no_autoflush = nullcontext()
    session.get.side_effect = lambda model, _: records.get(model)
    session.scalars.return_value = []
    session.scalar.return_value = None
    return session, application


async def test_the_kit_uses_the_sent_title_and_company(sent_snapshot) -> None:
    session, application = sent_snapshot
    files = render(await load(session, application.id))
    assert files["job.md"].startswith(b"# Sent Title at Sent Company\n")
    assert b"Sent description" in files["job.md"]
    assert b"Sent Title at Sent Company" in files["README.md"]


async def test_a_sent_cover_letter_survives_without_a_resume_field(
    sent_snapshot, monkeypatch
) -> None:
    session, application = sent_snapshot
    letter = "I build made-up plants."
    original = b"%PDF cover letter"
    application.cover_letter_ref = "cover-letter.pdf"
    application.review_json = {
        "packet": {
            "answers": {"letter_text": fingerprint(letter), "letter_file": sha256(original)},
            "file_fields": ["letter_file"],
            "resume_fields": [],
        },
        "cover_letter": {"text": letter},
    }
    monkeypatch.setattr("packages.export.job_folder._read_artifact", lambda _: original)

    files = render(await load(session, application.id), include_private=True)
    assert files["cover-letter.txt"] == letter.encode()
    assert files["cover-letter.pdf"] == original
    assert "resume.txt" not in files


async def test_the_job_text_is_the_one_applied_to(worker_session) -> None:
    sent = await _send(worker_session, await _profile(worker_session), "Alder", 2)
    application = await worker_session.get(Application, sent.application_id)
    posting = await worker_session.get(Posting, application.posting_id)

    posting.description_raw = "A rewritten advert for a different kiln."
    await worker_session.commit()
    changed = await _kit(worker_session, sent)
    await worker_session.delete(await worker_session.get(Posting, application.posting_id))
    await worker_session.commit()
    deleted = await _kit(worker_session, sent)

    for files in (changed, deleted):
        job = files["job.md"].decode()
        assert "Alder needs Python for its kilns." in job and "rewritten" not in job
        assert "Alder Engineer" in job and "https://jobs.example.test/Alder" in job


# 2. the kit ----------------------------------------------------------------


@pytest.mark.parametrize("is_approved", [True, False])
async def test_the_kit_holds_its_own_application_and_no_other(worker_session, is_approved) -> None:
    """Sent on the owner's yes, or unattended (`AUTO_SUBMIT`): both were sent."""
    profile = await _profile(worker_session)
    alder = await _send(worker_session, profile, "Alder", 2, is_approved=is_approved)
    birch = await _send(worker_session, profile, "Birch", 3, is_approved=is_approved)

    for sent, own, other in ((alder, "Alder", "Birch"), (birch, "Birch", "Alder")):
        files = await _kit(worker_session, sent)
        assert files["resume.pdf"] == sent.resume_file
        assert files["cover-letter.pdf"] == sent.letter_file
        texts = ("resume.txt", "cover-letter.txt", "answers.json", "job.md")
        assert all(own in files[name].decode() for name in texts)
        assert f"https://jobs.example.test/{own}" in files["job.md"].decode()
        written = [data for name, data in files.items() if not name.endswith(".pdf")]
        assert not [data for data in written if other.encode() in data]


async def test_a_resume_sent_unattended_is_not_called_approved(worker_session) -> None:
    profile = await _profile(worker_session)
    sent = await _send(worker_session, profile, "Alder", 2, is_approved=False)
    files = await _kit(worker_session, sent)
    assert json.loads(files["history.json"])["approved_resume_id"] is None
    assert b"Approved" not in files["README.md"] and b"Owner-approved" not in files["sources.json"]


async def test_answers_and_contact_details_need_asking_for(worker_session) -> None:
    sent = await _send(worker_session, await _profile(worker_session), "Alder", 2)
    files = await _kit(worker_session, sent, include_private=False)
    assert not {"answers.json", "resume.pdf", "cover-letter.pdf"} & set(files)
    for secret in ("avery@example.test", "010-4477", "Avery Fiction", sent.answer):
        assert not [name for name, data in files.items() if secret.encode() in data], secret


# 3. a made PDF reads back --------------------------------------------------


@pytest.mark.parametrize("name", RESUMES)
@pytest.mark.parametrize("layout", ResumeLayout)
def test_the_pdf_reads_back_in_order(name: str, layout: ResumeLayout) -> None:
    """`test_the_pdf_holds_every_line` finds each line. This finds each after the last."""
    resume = RESUMES[name]
    options = studio_options([], layout)
    pdf = render_resume(resume, [], options).pdf
    said = words(extract_text(pdf, "resume.pdf"))

    contact = resume.contact
    at = 0
    details = (contact.email, contact.phone)
    # The one-page layout sets the phone first (owner, 2026-12-31).
    ordered = tuple(reversed(details)) if options.phone_first else details
    for line in (contact.name, *ordered, *contact.links):
        found = said.find(words(line), at)
        assert found >= 0, line
        at = found + 1
    # Each layout has its own order of sections.
    printed = [section for section in options.sections if section in resume.sections]
    assert sorted(printed) == sorted(resume.sections)
    for section in printed:
        for line in (section, *resume.sections[section]):
            found = said.find(words(line.replace("[GitHub]", "")), at)
            assert found >= 0, (section, line)
            at = found + 1


# 4. what changed against the original --------------------------------------


async def test_the_owners_edit_is_compared_with_the_original_line_by_line(
    client, worker_session
) -> None:
    """The stored diff is of the rewrite, so an edit made at review is not in it."""
    old = "Built a Python telemetry pipeline for a made-up plant."
    new = "Built and ran a Python telemetry pipeline for a made-up plant."
    profile = await _profile(worker_session)
    application = Application(
        candidate_id=profile.candidate_id,
        profile_id=profile.id,
        url="https://jobs.example.test/edited",
        status="needs_review",
    )
    worker_session.add(application)
    await worker_session.commit()
    base = await worker_session.get(Resume, profile.base_resume_id)
    sections = {**base.parsed_json["sections"]}
    sections["experience"] = [new if line == old else line for line in sections["experience"]]

    path = f"/applications/{application.id}/resume"
    edited = await client.post(f"{path}/edit", json={"contact": {}, "sections": sections})
    assert edited.status_code < 300, edited.text
    # The mark that has the review page show the comparison below.
    assert edited.json()["review"]["resume_diff"] == {"owner_pinned": "owner_edit"}
    lines = (await client.get(f"{path}/insights")).json()["explanations"]

    assert [(line["before"], line["after"]) for line in lines] == [(old, new)]
