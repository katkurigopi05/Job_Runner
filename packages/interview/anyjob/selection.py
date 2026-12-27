"""The owner's choice, read from the database once and frozen.

Nothing is chosen for them: a job or résumé that is not found is an error, and a
résumé they did not name is not used.
"""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Application, Company, Posting, Resume
from packages.interview.anyjob.contracts import Basis, JobChoice, JobSnapshot
from packages.interview.anyjob.snapshot import freeze

#: The résumé parts that say what was done. Contact details are not among them.
_PARTS = ("experience", "projects", "education", "certifications", "skills")


class NotFound(Exception):
    """The message is for the owner."""


async def _posting(db: AsyncSession, choice: JobChoice) -> tuple[Posting | None, Basis]:
    if choice.application_id is not None:
        application = await db.get(Application, choice.application_id)
        if application is None:
            raise NotFound("That application was not found.")
        if application.posting_id is None:
            raise NotFound("That application has no saved job. Paste its description instead.")
        return await db.get(Posting, application.posting_id), "application"
    if choice.posting_id is not None:
        posting = await db.get(Posting, choice.posting_id)
        if posting is None:
            raise NotFound("That job was not found.")
        return posting, "posting"
    return None, "pasted"


async def _resume_lines(db: AsyncSession, resume_id: uuid.UUID | None) -> list[str]:
    if resume_id is None:
        return []
    resume = await db.get(Resume, resume_id)
    if resume is None:
        raise NotFound("That résumé was not found.")
    parsed = resume.parsed_json if isinstance(resume.parsed_json, dict) else {}
    sections = parsed.get("sections")
    sections = sections if isinstance(sections, dict) else {}
    return [
        line
        for part in _PARTS
        for line in (sections.get(part) or [])
        if isinstance(line, str) and line.strip()
    ]


async def select(db: AsyncSession, choice: JobChoice) -> JobSnapshot:
    """What the owner typed wins over what the saved job says."""
    posting, basis = await _posting(db, choice)
    lines = await _resume_lines(db, choice.resume_id)
    if posting is None:
        return freeze(choice, basis=basis, description=choice.description, resume_lines=lines)
    company = await db.get(Company, posting.company_id) if posting.company_id else None
    title = choice.title.strip() or (posting.title or "").strip()
    if not title:
        raise NotFound("That job has no title. Type one.")
    filled = choice.model_copy(
        update={
            "title": title,
            "employer": choice.employer.strip() or (company.name if company else ""),
            "location": choice.location.strip() or (posting.location or ""),
        }
    )
    return freeze(
        filled, basis=basis, description=posting.description_raw or "", resume_lines=lines
    )
