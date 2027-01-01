"""Export a single application as a portable, verified folder."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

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
from packages.export.decision import plan_sources, render_decision, strings
from packages.export.files import MANIFEST, OPTIONAL, canonical_json, sha256, write_files
from packages.export.fit import Finding, SavedMatch, posting_findings, short_fit_lines
from packages.export.redaction import RedactedFields, is_saved_answer, pattern_for
from packages.inbox.alias import AliasError, reply_address
from packages.tailor.document_plan import build_plan
from packages.tailor.evidence import linked_evidence
from packages.tailor.guard import SourceCorpus
from packages.tailor.parse import ParsedResume, extract_text, parse_text
from packages.tailor.plan_contract import DocumentPlan
from packages.tailor.studio import RoleTrack
from packages.tailor.targeted import classify

_ArtifactName = Literal["resume.pdf", "resume.docx", "cover-letter.pdf", "cover-letter.docx"]
_APPROVED_ORIGIN = "Owner-approved submission packet"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class PrivateContact(_Frozen):
    name: str | None = None
    email: str | None = None
    phone: str | None = None
    address: str | None = None
    profile_links: tuple[str, ...] = ()


class PrivateDetails(PrivateContact):
    additional_contacts: tuple[PrivateContact, ...] = Field(default=(), repr=False)
    reply_alias: str | None = None
    salary_answers: tuple[str, ...] = ()
    work_authorization_answers: tuple[str, ...] = ()
    recruiter_mail: tuple[str, ...] = ()
    other_values: tuple[str, ...] = Field(default=(), repr=False)


class HistoryEvent(_Frozen):
    kind: str
    at: datetime
    previous_status: str | None = None
    status: str | None = None
    message: str | None = None
    resume_id: UUID | None = None


class ResumeVersion(_Frozen):
    resume_id: UUID
    version: int
    created_at: datetime


class ApprovedFile(_Frozen):
    name: _ArtifactName
    data: bytes = Field(repr=False)


class FormAnswer(_Frozen):
    question: str
    #: None for an uploaded file.
    answer: str | None = Field(default=None, repr=False)


class ApprovedResume(_Frozen):
    resume_id: UUID | None = None
    #: False when it was sent unattended, which no owner approved.
    is_approved: bool = True
    text: str | None = Field(repr=False)
    cover_letter: str | None = Field(default=None, repr=False)
    originals: tuple[ApprovedFile, ...] = ()


class JobFolder(_Frozen):
    application_id: UUID | None = None
    posting_id: UUID | None = None
    title: str
    company: str | None = None
    url: str
    posting_text: str = Field(repr=False)
    read_at: datetime | None
    status: str
    next_action: str
    plan: DocumentPlan | None = Field(default=None, repr=False)
    match: SavedMatch | None = None
    findings: tuple[Finding, ...] = Field(default=(), repr=False)
    events: tuple[HistoryEvent, ...] = Field(default=(), repr=False)
    resume_versions: tuple[ResumeVersion, ...] = ()
    approved_resume: ApprovedResume | None = Field(default=None, repr=False)
    answers: tuple[FormAnswer, ...] = Field(default=(), repr=False)
    private: PrivateDetails = Field(default_factory=PrivateDetails, repr=False)

    def write(self, path: Path, *, include_private: bool = False) -> Path:
        return write(self, path, include_private=include_private)


def render(folder: JobFolder, *, include_private: bool = False) -> dict[str, bytes]:
    """Render a snapshot without touching the database or filesystem."""
    public = None if include_private else pattern_for(folder.private, public=True)
    owner = None if include_private else pattern_for(folder.private, public=False)
    job = RedactedFields("job.md", public)
    summary_fields = RedactedFields("README.md", owner)
    decisions = RedactedFields("decision.md", owner)
    history_fields = RedactedFields("history.json", owner)
    source_fields = RedactedFields(MANIFEST, owner)
    resume = RedactedFields("resume.txt", owner)
    letter = RedactedFields("cover-letter.txt", owner)

    title = job.text(folder.title)
    if folder.company:
        title += f" at {job.text(folder.company)}"
    fit = "\n\n".join(short_fit_lines(folder.match, folder.findings, summary_fields))
    posting_date = folder.read_at.isoformat() if folder.read_at else "Unavailable"
    approved = folder.approved_resume
    is_unattended = approved is not None and not approved.is_approved
    approved_id = approved.resume_id if approved and approved.is_approved else None
    history = {
        "approved_resume_id": str(approved_id) if approved_id else None,
        "current_status": history_fields.text(folder.status),
        "events": history_fields.json([event.model_dump(mode="json") for event in folder.events]),
        "resume_versions": [version.model_dump(mode="json") for version in folder.resume_versions],
    }
    if include_private:
        details = folder.private.model_dump(exclude={"other_values", "additional_contacts"})
        details["work_authorization_answers"] = [
            answer
            for answer in folder.private.work_authorization_answers
            if is_saved_answer(answer)
        ]
        history["private_details"] = details
    has_resume = approved is not None and approved.text is not None
    approval = "Approved résumé included." if has_resume else "No approved résumé."
    if has_resume and is_unattended:
        approval = "The résumé that was sent without a review is included."
    packet_origin = "Submission sent without a review" if is_unattended else _APPROVED_ORIGIN
    files = {
        "README.md": (
            f"# Summary\n\n{title}\n\n"
            f"Status: {summary_fields.text(folder.status)}\n\n"
            f"Next action: {summary_fields.text(folder.next_action)}\n\n{fit}\n\n{approval}\n"
        ).encode(),
        "job.md": (
            f"# {title}\n\nLink: {job.text(folder.url)}\n\n"
            f"Read: {posting_date}\n\n{job.text(folder.posting_text)}\n"
        ).encode(),
        "history.json": canonical_json(history),
    }
    files["decision.md"] = render_decision(
        folder, decisions, job_sha256=sha256(files["job.md"]), include_private=include_private
    ).encode()
    if approved:
        if approved.text is not None:
            files["resume.txt"] = resume.text(approved.text).encode()
        if approved.cover_letter is not None:
            files["cover-letter.txt"] = letter.text(approved.cover_letter).encode()
        if include_private:
            files.update((artifact.name, artifact.data) for artifact in approved.originals)
    if include_private and folder.answers:
        files["answers.json"] = canonical_json([item.model_dump() for item in folder.answers])

    checksums = {name: sha256(content) for name, content in files.items()}
    manifest = {
        "application_id": str(folder.application_id) if folder.application_id else None,
        "posting_id": str(folder.posting_id) if folder.posting_id else None,
        "posting_url": source_fields.text(folder.url),
        "decision": plan_sources(folder.plan, source_fields),
        "origins": {
            "README.md": "Saved application and posting",
            "job.md": "Saved posting",
            "decision.md": "Saved posting, saved match and source résumé",
            "history.json": "Saved application, application events and résumé records",
            **dict.fromkeys(files.keys() & OPTIONAL, packet_origin),
        },
        "sha256": checksums,
        # The manifest hashes its canonical serialization before its own digest is inserted.
        "manifest_sha256_scope": "Canonical JSON with the sources.json digest omitted",
    }
    checksums[MANIFEST] = sha256(canonical_json(manifest))
    files[MANIFEST] = canonical_json(manifest)
    for fields in (job, summary_fields, decisions, history_fields, source_fields, resume, letter):
        fields.check()
    return files


def write(folder: JobFolder, path: Path, *, include_private: bool = False) -> Path:
    """Create a new export at the caller's destination after rendering succeeds."""
    return write_files(render(folder, include_private=include_private), path)


def _mapping(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _text(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _uuid(value: object) -> UUID | None:
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError:
            pass
    return None


def _history(event: ApplicationEvent) -> HistoryEvent:
    payload = event.payload_json or {}
    return HistoryEvent(
        kind=event.type,
        at=event.at,
        previous_status=payload.get("from") if event.type == "transition" else None,
        status=payload.get("to") if event.type == "transition" else None,
        message=payload.get("decision") if event.type == "transition" else None,
        resume_id=_uuid(payload.get("resume_id")),
    )


def _read_artifact(ref: str) -> bytes | None:
    try:
        return get_storage().get(ref)
    except FileNotFoundError:
        return None


def _digests(application: Application) -> dict[str, object]:
    """The packet that was sent, or the one the owner approved. Empty when neither."""
    review = application.review_json or {}
    if application.submission_sources:
        return _mapping(_mapping(review.get("packet")).get("answers"))
    if review.get("owner_approved") is True:
        return _mapping(_mapping(review.get("approved_packet")).get("answers"))
    return {}


def _answers(application: Application) -> tuple[FormAnswer, ...]:
    """What was typed on the form, once it is what was approved or sent.

    An answer given with the approval is not in `filled` until the next run
    types it, and until then the two packets differ.
    """
    review = application.review_json or {}
    digests = _digests(application)
    filled = review.get("filled")
    if not digests or not isinstance(filled, list):
        return ()
    if digests != _mapping(_mapping(review.get("packet")).get("answers")):
        return ()
    return tuple(
        FormAnswer(question=str(field.get("label") or field.get("key")), answer=field.get("value"))
        for field in map(_mapping, filled)
        if field.get("key") in digests
    )


def _approved(
    application: Application, resumes: Iterable[Resume]
) -> tuple[ApprovedResume | None, Resume | None]:
    review = application.review_json or {}
    approved = _digests(application)
    packet = _mapping(review.get("packet"))
    resume_fields = packet.get("resume_fields")
    resume_hashes = (
        {value for key in resume_fields if isinstance(value := approved.get(key), str)}
        if isinstance(resume_fields, list)
        else set()
    )

    matched_resume = None
    resume_text = None
    originals: list[ApprovedFile] = []
    if resume_hashes:
        for resume in resumes:
            data = _read_artifact(resume.storage_ref)
            if data is None or sha256(data) not in resume_hashes:
                continue
            matched_resume = resume
            suffix = Path(resume.storage_ref).suffix.lower()
            if suffix in {".pdf", ".docx"}:
                originals.append(ApprovedFile(name=f"resume{suffix}", data=data))
            resume_text = extract_text(data, resume.storage_ref)
            break

    letter = _mapping(review.get("cover_letter")).get("text")
    letter_text = (
        letter if isinstance(letter, str) and fingerprint(letter) in approved.values() else None
    )
    file_fields = packet.get("file_fields")
    letter_ref = application.cover_letter_ref
    if approved and letter_ref and isinstance(file_fields, list):
        letter_data = _read_artifact(letter_ref)
        if letter_data is not None:
            letter_hash = sha256(letter_data)
            if any(approved.get(key) == letter_hash for key in file_fields):
                suffix = Path(letter_ref).suffix.lower()
                if suffix in {".pdf", ".docx"}:
                    originals.append(ApprovedFile(name=f"cover-letter{suffix}", data=letter_data))
                if letter_text is None:
                    letter_text = extract_text(letter_data, letter_ref)

    if matched_resume is None and letter_text is None and not originals:
        return None, None
    return ApprovedResume(
        resume_id=matched_resume.id if matched_resume else None,
        is_approved=review.get("owner_approved") is True,
        text=resume_text,
        cover_letter=letter_text,
        originals=tuple(originals),
    ), matched_resume


def _parsed(resume: Resume | None) -> ParsedResume | None:
    if resume is None or not resume.parsed_json:
        return None
    return ParsedResume.model_validate(resume.parsed_json)


def _private_details(
    application: Application,
    candidate: Candidate,
    profile: Profile,
    account_email: str | None,
    mail: Iterable[InboundMessage],
    contacts: Iterable[ParsedResume],
) -> PrivateDetails:
    try:
        alias = reply_address(
            email_mode=candidate.email_mode,
            base_address=candidate.managed_alias,
            application_id=application.id,
        )
    except AliasError:
        alias = None
    review = application.review_json or {}
    additional = [
        PrivateContact(email=email) for email in (account_email, candidate.managed_alias) if email
    ]
    additional.extend(
        PrivateContact(
            name=contact.name,
            email=contact.email,
            phone=contact.phone,
            address=contact.location,
            profile_links=tuple(contact.links),
        )
        for parsed in contacts
        for contact in (parsed.contact,)
    )
    return PrivateDetails(
        additional_contacts=tuple(additional),
        name=candidate.name,
        email=candidate.email,
        phone=profile.phone,
        address=profile.location,
        profile_links=tuple(strings(profile.links_json)),
        reply_alias=alias,
        salary_answers=tuple(strings(profile.salary_expectation)),
        work_authorization_answers=tuple(strings((profile.work_auth, profile.citizenship_status))),
        recruiter_mail=tuple(
            value for item in mail for value in strings((item.from_addr, item.subject, item.body))
        ),
        other_values=tuple(
            strings(
                (
                    profile.answers_kv_json,
                    review.get("owner_answers"),
                )
            )
        ),
    )


async def load(session: AsyncSession, application_id: UUID) -> JobFolder:
    """Read an application's current snapshot without flushing pending ORM changes."""
    with session.no_autoflush:
        return await _load(session, application_id)


async def _load(session: AsyncSession, application_id: UUID) -> JobFolder:
    application = await session.get(Application, application_id)
    if application is None:
        raise LookupError("Application not found")
    candidate = await session.get(Candidate, application.candidate_id)
    profile = await session.get(Profile, application.profile_id)
    if candidate is None or profile is None or profile.candidate_id != candidate.id:
        raise LookupError("Application owner or profile not found")
    account = await session.get(User, candidate.user_id)
    posting = await session.get(Posting, application.posting_id) if application.posting_id else None
    company = (
        await session.get(Company, posting.company_id) if posting and posting.company_id else None
    )
    events = list(
        await session.scalars(
            select(ApplicationEvent)
            .where(ApplicationEvent.application_id == application.id)
            .order_by(ApplicationEvent.at, ApplicationEvent.id)
        )
    )
    mail = await session.scalars(
        select(InboundMessage)
        .where(
            InboundMessage.candidate_id == candidate.id,
            InboundMessage.application_id == application.id,
        )
        .order_by(InboundMessage.at, InboundMessage.id)
    )
    history = tuple(_history(event) for event in events)
    resume_ids = {
        application.tailored_resume_id,
        *[event.resume_id for event in history],
        *[
            _uuid((event.payload_json or {}).get(key))
            for event in events
            for key in ("previous_tailored_resume_id", "from_resume_id")
        ],
    }
    sources = _mapping(application.submission_sources)
    submitted = _mapping(sources.get("resume"))
    resume_ids.add(_uuid(submitted.get("id")))
    resume_ids.discard(None)
    resumes = list(
        await session.scalars(
            select(Resume)
            .where(
                Resume.candidate_id == candidate.id,
                Resume.id.in_(resume_ids | {profile.base_resume_id}),
            )
            .order_by(Resume.created_at, Resume.id)
        )
    )
    base = next((resume for resume in resumes if resume.id == profile.base_resume_id), None)
    parsed_base = _parsed(base)
    saved_text = (posting.description_raw or "") if posting else ""
    # What was applied to, when it was sent: the saved posting can change or go.
    sent_posting = _mapping(sources.get("posting"))
    title = _text(sent_posting.get("role")) or (posting.title if posting else None)
    company_name = (
        _text(sent_posting["company"])
        if "company" in sent_posting
        else (company.name if company else None)
    )
    posting_text = str(sent_posting.get("description") or saved_text)
    is_saved_text = posting_text == saved_text
    plan = None
    if base is not None and parsed_base is not None and posting_text:
        # As the Studio's: a linked repository backs its own entry here too.
        linked = await linked_evidence(session, candidate.id)
        plan = build_plan(
            parsed_base,
            SourceCorpus.from_resume(parsed_base, linked=linked),
            posting_text,
            classified=classify(parsed_base, posting_text, linked=linked),
            resume_id=base.id,
            track=RoleTrack.SWE,
            posting_id=posting.id if posting else None,
            title=title,
        )
    approved, approved_version = _approved(application, reversed(resumes))
    contacts = [parsed for resume in resumes if (parsed := _parsed(resume)) is not None]
    if approved is not None and approved.text is not None:
        contacts.append(parse_text(approved.text))
    return JobFolder(
        application_id=application.id,
        posting_id=application.posting_id,
        title=title or "Untitled job",
        company=company_name,
        url=posting.url if posting else application.url,
        posting_text=posting_text,
        # Both are about the saved text, so neither is told of another one.
        read_at=(posting.last_seen_at or posting.first_seen_at)
        if posting and is_saved_text
        else None,
        status=application.status,
        next_action=_next_action(application.status),
        plan=plan,
        match=await _saved_match(session, profile, posting) if posting else None,
        findings=posting_findings(posting) if posting and is_saved_text else (),
        events=history,
        resume_versions=tuple(
            ResumeVersion(resume_id=resume.id, version=resume.version, created_at=resume.created_at)
            for resume in resumes
            if resume.id in resume_ids or (approved_version and resume.id == approved_version.id)
        ),
        approved_resume=approved,
        answers=_answers(application),
        private=_private_details(
            application, candidate, profile, account.email if account else None, mail, contacts
        ),
    )


async def _saved_match(
    session: AsyncSession, profile: Profile, posting: Posting
) -> SavedMatch | None:
    match = await session.scalar(
        select(Match).where(Match.profile_id == profile.id, Match.posting_id == posting.id)
    )
    if match is None:
        return None
    return SavedMatch.of(
        match, posting_hash=posting.content_hash, threshold=profile.min_match_score
    )


def _next_action(status: str) -> str:
    return {
        "needs_review": "Review the application in Job Runner.",
        "needs_otp": "Complete the one-time verification in Job Runner.",
        "submitted": "Monitor for an employer response.",
        "queued": "Wait for Job Runner to process the application.",
        "running": "Wait for Job Runner to finish processing the application.",
    }.get(status, "Check the application status in Job Runner.")
