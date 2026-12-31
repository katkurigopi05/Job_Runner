"""What a résumé file is called: whose it is, the job it is for, and the day.

`Ada-Lovelace_Acme_Data-Engineer_2026-12-30.pdf`. The employer sees this name,
since the file is uploaded under it, and the owner sees it when downloading.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from datetime import date
from pathlib import Path

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Company, Posting, Resume

#: Long enough for a real title. The whole name stays well under the 255 bytes
#: a file system allows.
MAX_PART_CHARS = 60
#: Names given before a file said what it was for. A download of one is renamed.
GENERIC_STEMS = frozenset({"tailored", "studio", "resume"})
_UNSAFE_RE = re.compile(r"[^A-Za-z0-9+]+")


class JobName(BaseModel):
    """The job a résumé was written for. A part nobody knows is left out."""

    company: str | None = None
    position: str | None = None


def _part(text: str | None) -> str:
    """One part of the name: plain letters and digits, words joined by hyphens."""
    plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    words = _UNSAFE_RE.sub("-", plain).strip("-")
    if len(words) <= MAX_PART_CHARS:
        return words
    cut = words[: MAX_PART_CHARS + 1].rpartition("-")[0]
    return cut or words[:MAX_PART_CHARS]


def resume_file_name(
    owner: str | None, job: JobName | None, on: date, *, suffix: str = ".pdf"
) -> str:
    """`Name_Company_Position_Date`, or `Name_Resume_Date` for no particular job."""
    named = [part for part in (_part(job.company), _part(job.position)) if part] if job else []
    parts = [_part(owner), *(named or ["Resume"]), on.isoformat()]
    return "_".join(part for part in parts if part) + suffix


async def job_name(session: AsyncSession, posting_id: uuid.UUID | None) -> JobName | None:
    """The stored job's company and title. None when there is no such job."""
    from packages.matching.manual_import import typed_companies

    posting = await session.get(Posting, posting_id) if posting_id else None
    if posting is None:
        return None
    typed = (await typed_companies(session, [posting.id])).get(posting.id)
    company = await session.get(Company, posting.company_id) if posting.company_id else None
    return JobName(company=typed or (company.name if company else None), position=posting.title)


async def download_name(session: AsyncSession, resume: Resume, suffix: str) -> str:
    """The name to download this version under, whatever format it is asked for in."""
    stem = Path(resume.storage_ref).stem
    if stem.lower() not in GENERIC_STEMS:
        return f"{stem}{suffix}"
    contact = (resume.parsed_json or {}).get("contact") or {}
    return resume_file_name(
        contact.get("name"),
        await job_name(session, resume.tailored_for_posting_id),
        resume.created_at.astimezone().date(),
        suffix=suffix,
    )
