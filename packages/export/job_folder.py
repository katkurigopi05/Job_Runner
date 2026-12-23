"""Export a single application as a portable, verified folder."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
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
    Posting,
    Profile,
    Resume,
    User,
)
from packages.core.storage import get_storage
from packages.export.redaction import RedactedFields, is_saved_answer, pattern_for
from packages.inbox.alias import AliasError, reply_address
from packages.tailor.document_plan import build_plan
from packages.tailor.guard import SourceCorpus
from packages.tailor.parse import ParsedResume, extract_text, parse_text
from packages.tailor.plan_contract import DocumentPlan
from packages.tailor.studio import RoleTrack
from packages.tailor.targeted import classify

_REQUIRED = frozenset({"README.md", "job.md", "decision.md", "history.json"})
_ArtifactName = Literal["resume.pdf", "resume.docx", "cover-letter.pdf", "cover-letter.docx"]
_DOCUMENTS = frozenset({"resume.pdf", "resume.docx", "cover-letter.pdf", "cover-letter.docx"})
_OPTIONAL = _DOCUMENTS | {"resume.txt", "cover-letter.txt"}
_MANIFEST = "sources.json"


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


class ApprovedResume(_Frozen):
    resume_id: UUID | None = None
    text: str = Field(repr=False)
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
    events: tuple[HistoryEvent, ...] = Field(default=(), repr=False)
    resume_versions: tuple[ResumeVersion, ...] = ()
    approved_resume: ApprovedResume | None = Field(default=None, repr=False)
    private: PrivateDetails = Field(default_factory=PrivateDetails, repr=False)

    def write(self, path: Path, *, include_private: bool = False) -> Path:
        return write(self, path, include_private=include_private)


def _strings(value: object) -> Iterable[str]:
    if isinstance(value, str):
        if value.strip():
            yield value.strip()
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        yield str(value)


def _json(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _decision(
    folder: JobFolder, redact: RedactedFields, sources: RedactedFields
) -> tuple[str, dict[str, object]]:
    plan = folder.plan
    lines = ["# Decision", "", "## Next action", "", redact.text(folder.next_action)]
    if plan is None:
        lines += ["", "No decision plan is available."]
        return "\n".join(lines) + "\n", {}
    needs = []
    for need in plan.top_needs:
        priority = "required" if need.required else "preferred"
        label = f"- {redact.text(need.term)} ({priority}, {need.status})"
        if need.or_any:
            label += " · alternatives: " + redact.text(", ".join(need.or_any))
        needs.append(label)
        needs.extend(
            f"  - {redact.text(source.ref)}: {redact.text(source.excerpt)}"
            for source in need.sources
        )
    sections = {
        "Needs": needs,
        "Gaps": [f"- {redact.text(gap)}" for gap in plan.gaps],
        "Unknowns": [f"- {redact.text(unknown)}" for unknown in plan.unknowns],
        "Concerns": [f"- {redact.text(concern)}" for concern in plan.concerns],
        "Résumé lines": [f"- {redact.text(line.text)}" for line in plan.lead_with],
    }
    for heading, items in sections.items():
        lines += ["", f"## {heading}", "", *(items or ["None recorded."])]
    return "\n".join(lines) + "\n", {
        "resume_id": str(plan.resume_id),
        "needs": sources.json([need.model_dump(mode="json") for need in plan.top_needs]),
        "resume_lines": sources.json([line.model_dump(mode="json") for line in plan.lead_with]),
        "gaps_and_unknowns": "Comparison of the saved posting and the plan's source résumé",
    }


def render(folder: JobFolder, *, include_private: bool = False) -> dict[str, bytes]:
    """Render a snapshot without touching the database or filesystem."""
    public = None if include_private else pattern_for(folder.private, public=True)
    owner = None if include_private else pattern_for(folder.private, public=False)
    job = RedactedFields("job.md", public)
    summary_fields = RedactedFields("README.md", owner)
    decisions = RedactedFields("decision.md", owner)
    history_fields = RedactedFields("history.json", owner)
    source_fields = RedactedFields(_MANIFEST, owner)
    resume = RedactedFields("resume.txt", owner)
    letter = RedactedFields("cover-letter.txt", owner)

    title = job.text(folder.title)
    if folder.company:
        title += f" at {job.text(folder.company)}"
    decision, plan_sources = _decision(folder, decisions, source_fields)
    posting_date = folder.read_at.isoformat() if folder.read_at else "Unavailable"
    approved = folder.approved_resume
    history = {
        "approved_resume_id": str(approved.resume_id) if approved and approved.resume_id else None,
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
    approval = "Approved résumé included." if folder.approved_resume else "No approved résumé."
    files = {
        "README.md": (
            f"# Summary\n\n{title}\n\n"
            f"Status: {summary_fields.text(folder.status)}\n\n"
            f"Next action: {summary_fields.text(folder.next_action)}\n\n{approval}\n"
        ).encode(),
        "job.md": (
            f"# {title}\n\nLink: {job.text(folder.url)}\n\n"
            f"Read: {posting_date}\n\n{job.text(folder.posting_text)}\n"
        ).encode(),
        "decision.md": decision.encode(),
        "history.json": _json(history),
    }
    if approved:
        files["resume.txt"] = resume.text(approved.text).encode()
        if approved.cover_letter is not None:
            files["cover-letter.txt"] = letter.text(approved.cover_letter).encode()
        if include_private:
            files.update((artifact.name, artifact.data) for artifact in approved.originals)

    checksums = {name: _sha256(content) for name, content in files.items()}
    manifest = {
        "application_id": str(folder.application_id) if folder.application_id else None,
        "posting_id": str(folder.posting_id) if folder.posting_id else None,
        "posting_url": source_fields.text(folder.url),
        "decision": plan_sources,
        "origins": {
            "README.md": "Saved application and posting",
            "job.md": "Saved posting",
            "decision.md": "Saved posting and source résumé",
            "history.json": "Saved application, application events and résumé records",
            **{name: "Owner-approved submission packet" for name in files.keys() & _OPTIONAL},
        },
        "sha256": checksums,
        # The manifest hashes its canonical serialization before its own digest is inserted.
        "manifest_sha256_scope": "Canonical JSON with the sources.json digest omitted",
    }
    checksums[_MANIFEST] = _sha256(_json(manifest))
    files[_MANIFEST] = _json(manifest)
    for fields in (job, summary_fields, decisions, history_fields, source_fields, resume, letter):
        fields.check()
    return files


def write(folder: JobFolder, path: Path, *, include_private: bool = False) -> Path:
    """Create a new export at the caller's destination after rendering succeeds."""
    files = render(folder, include_private=include_private)
    path.mkdir()
    created: list[Path] = []
    try:
        for name, data in files.items():
            target = path / name
            with target.open("xb") as stream:
                created.append(target)
                stream.write(data)
    except OSError:
        for target in created:
            target.unlink(missing_ok=True)
        path.rmdir()
        raise
    return path


def _read_regular(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected a regular file at {path.name}")
    return path.read_bytes()


def summary(path: Path) -> str:
    """Read the README after verifying every file in the folder."""
    raw = _read_regular(path / _MANIFEST)
    manifest = json.loads(raw)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("sha256"), dict):
        raise ValueError("Invalid SHA-256 manifest")
    checksums = manifest["sha256"]
    names = set(checksums)
    if not (_REQUIRED | {_MANIFEST}) <= names <= (_REQUIRED | _OPTIONAL | {_MANIFEST}) or names != {
        entry.name for entry in path.iterdir()
    }:
        raise ValueError("Export files do not match the SHA-256 manifest")
    expected = checksums.pop(_MANIFEST)
    actual = _sha256(_json(manifest))
    checksums[_MANIFEST] = expected
    if actual != expected or _json(manifest) != raw:
        raise ValueError("SHA-256 mismatch for sources.json")
    readme = b""
    for name, expected in checksums.items():
        if name == _MANIFEST:
            continue
        data = _read_regular(path / name)
        if _sha256(data) != expected:
            raise ValueError(f"SHA-256 mismatch for {name}")
        if name == "README.md":
            readme = data
    return readme.decode()


def _mapping(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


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


def _approved(
    application: Application, resumes: Iterable[Resume]
) -> tuple[ApprovedResume | None, Resume | None]:
    review = application.review_json or {}
    if review.get("owner_approved") is not True:
        return None, None
    approved = _mapping(_mapping(review.get("approved_packet")).get("answers"))
    packet = _mapping(review.get("packet"))
    resume_fields = packet.get("resume_fields")
    if not isinstance(resume_fields, list):
        return None, None
    resume_hashes = {value for key in resume_fields if isinstance(value := approved.get(key), str)}
    if not resume_hashes:
        return None, None

    for resume in resumes:
        data = _read_artifact(resume.storage_ref)
        if data is None or _sha256(data) not in resume_hashes:
            continue
        originals = []
        suffix = Path(resume.storage_ref).suffix.lower()
        if suffix == ".pdf":
            originals.append(ApprovedFile(name="resume.pdf", data=data))
        elif suffix == ".docx":
            originals.append(ApprovedFile(name="resume.docx", data=data))
        text = extract_text(data, resume.storage_ref)

        letter = _mapping(review.get("cover_letter")).get("text")
        letter_text = (
            letter if isinstance(letter, str) and fingerprint(letter) in approved.values() else None
        )
        file_fields = packet.get("file_fields")
        if application.cover_letter_ref and isinstance(file_fields, list):
            letter_data = _read_artifact(application.cover_letter_ref)
            if letter_data is not None:
                letter_hash = _sha256(letter_data)
                if any(approved.get(key) == letter_hash for key in file_fields):
                    suffix = Path(application.cover_letter_ref).suffix.lower()
                    if suffix == ".pdf":
                        originals.append(ApprovedFile(name="cover-letter.pdf", data=letter_data))
                    elif suffix == ".docx":
                        originals.append(ApprovedFile(name="cover-letter.docx", data=letter_data))
                    if letter_text is None:
                        letter_text = extract_text(letter_data, application.cover_letter_ref)
        return ApprovedResume(
            resume_id=resume.id,
            text=text,
            cover_letter=letter_text,
            originals=tuple(originals),
        ), resume
    return None, None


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
        profile_links=tuple(_strings(profile.links_json)),
        reply_alias=alias,
        salary_answers=tuple(_strings(profile.salary_expectation)),
        work_authorization_answers=tuple(_strings((profile.work_auth, profile.citizenship_status))),
        recruiter_mail=tuple(
            value for item in mail for value in _strings((item.from_addr, item.subject, item.body))
        ),
        other_values=tuple(
            _strings(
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
    submitted = _mapping(_mapping(application.submission_sources).get("resume"))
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
    posting_text = (posting.description_raw or "") if posting else ""
    plan = None
    if base is not None and parsed_base is not None and posting_text:
        plan = build_plan(
            parsed_base,
            SourceCorpus.from_resume(parsed_base),
            posting_text,
            classified=classify(parsed_base, posting_text),
            resume_id=base.id,
            track=RoleTrack.SWE,
            posting_id=posting.id if posting else None,
        )
    approved, approved_version = _approved(application, reversed(resumes))
    contacts = [parsed for resume in resumes if (parsed := _parsed(resume)) is not None]
    if approved is not None:
        contacts.append(parse_text(approved.text))
    return JobFolder(
        application_id=application.id,
        posting_id=application.posting_id,
        title=(posting.title if posting else None) or "Untitled job",
        company=company.name if company else None,
        url=posting.url if posting else application.url,
        posting_text=posting_text,
        read_at=(posting.last_seen_at or posting.first_seen_at) if posting else None,
        status=application.status,
        next_action=_next_action(application.status),
        plan=plan,
        events=history,
        resume_versions=tuple(
            ResumeVersion(resume_id=resume.id, version=resume.version, created_at=resume.created_at)
            for resume in resumes
            if resume.id in resume_ids or (approved_version and resume.id == approved_version.id)
        ),
        approved_resume=approved,
        private=_private_details(
            application, candidate, profile, account.email if account else None, mail, contacts
        ),
    )


def _next_action(status: str) -> str:
    return {
        "needs_review": "Review the application in Job Runner.",
        "needs_otp": "Complete the one-time verification in Job Runner.",
        "submitted": "Monitor for an employer response.",
        "queued": "Wait for Job Runner to process the application.",
        "running": "Wait for Job Runner to finish processing the application.",
    }.get(status, "Check the application status in Job Runner.")


async def _export(application_id: UUID, path: Path, *, include_private: bool) -> None:
    from packages.core.db import get_sessionmaker

    async with get_sessionmaker()() as session:
        folder = await load(session, application_id)
    write(folder, path, include_private=include_private)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export")
    export.add_argument("application_id", type=UUID)
    export.add_argument("path", type=Path)
    export.add_argument("--include-private", action="store_true")
    reader = commands.add_parser("summary")
    reader.add_argument("path", type=Path)
    args = parser.parse_args(argv)
    if args.command == "export":
        asyncio.run(_export(args.application_id, args.path, include_private=args.include_private))
    else:
        print(summary(args.path), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
