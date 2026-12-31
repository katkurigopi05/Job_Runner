"""A résumé for one stored job, made the way an application makes one, without applying.

The same base (`choose_base_resume`), the same projects and the same tailoring
as `apply_job`, kept under the same cache key. So an application to that job
later finds this document and sends no second one to a model, and what the
owner read here is what it uploads.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.enums import TailorMode
from packages.core.models import Posting, Profile, Resume
from packages.core.storage import get_storage
from packages.llm.provider import LLMProvider
from packages.llm.timing import capture_usage
from packages.matching.embed import get_embedder
from packages.matching.pick_resume import choose_base_resume
from packages.tailor import ats
from packages.tailor.bullets import tailorable_bullets
from packages.tailor.cache import find_cached, order_told, tailoring_key
from packages.tailor.dispatch import Tailored, active_mode, hold_to_pdf, tailor
from packages.tailor.evidence import evidence_digest, linked_evidence
from packages.tailor.file_name import job_name
from packages.tailor.guard_switch import keeps_guard
from packages.tailor.parse import ParsedResume
from packages.tailor.project_selection import saved_projects_for
from packages.tailor.publish import GroundingBlocked, publish_tailored, unanswered


class CannotMake(ValueError):
    """Nothing was kept. The message is for the owner."""


class ChangedLine(BaseModel):
    before: str
    after: str
    #: What the line says that no source backs. Only with the guard off (§2.1).
    unverified: list[str]


class MadeResume(BaseModel):
    """What was written for a job. The document itself is not in it."""

    resume_id: uuid.UUID
    version: int
    file: str
    posting_id: uuid.UUID
    title: str | None
    company: str | None
    started_from_version: int
    started_from_role: str | None
    #: It was made before, so nothing was asked of a model this time.
    reused: bool
    written_by: str | None
    changed_lines: list[ChangedLine]
    #: The projects as the résumé lists them. Empty when their order was left alone.
    projects_first_to_last: list[str]
    project_order_note: str | None
    #: Skills the job requires or prefers that this document does not back, as the
    #: ATS check reads them. The base's choice counts only the firm requirements.
    asked_for_and_not_on_it: list[str]


def _changed(tailored: Tailored) -> list[ChangedLine]:
    return [
        ChangedLine(before=line.original, after=line.tailored, unverified=line.unverified)
        for line in tailored.result.bullets
        if line.changed
    ]


async def _write(
    session: AsyncSession,
    profile: Profile,
    posting: Posting,
    base: Resume,
    provider: LLMProvider,
) -> tuple[Resume, list[ChangedLine], bool]:
    """The stored résumé, what changed in it, and whether it was there already."""
    parsed = ParsedResume.model_validate(base.parsed_json)
    text = posting.description_raw or ""
    linked = await linked_evidence(session, base.candidate_id)
    projects = await saved_projects_for(
        session, base.candidate_id, text, embedder_factory=get_embedder
    )
    mode, asked = active_mode(), getattr(provider, "name", "unknown")
    key = tailoring_key(
        source_resume_id=base.id,
        content_hash=posting.content_hash,
        projects=projects,
        provider=asked,
        model=getattr(provider, "model", None),
        mode=mode,
        evidence=evidence_digest(linked),
    )
    if kept := await find_cached(session, candidate_id=base.candidate_id, key=key):
        return kept, [], True

    with capture_usage() as usage:
        tailored = await tailor(
            lambda: provider, parsed, text, projects=projects, mode=mode, linked=linked
        )
    if missing := unanswered(tailored.result):
        raise CannotMake(f"the model did not answer {missing} of the calls; ask again")
    wrote = (getattr(provider, "answered_by", None) or asked) if tailored.answered else None
    try:
        made = await publish_tailored(
            session,
            candidate_id=base.candidate_id,
            source_resume_id=base.id,
            parsed=parsed,
            result=tailored.result,
            projects=projects,
            posting_text=text,
            tailored_key=key,
            posting_id=posting.id,
            answered_by=wrote,
            mode=mode,
            order_note=tailored.order_note,
            usage=usage,
            profile_id=profile.id,
        )
    except GroundingBlocked as exc:
        raise CannotMake(str(exc)) from exc
    if made is None:
        raise CannotMake("the PDF could not be made or stored")
    if mode is TailorMode.TARGETED:
        verdict = hold_to_pdf(made, parsed, tailored.result, text, tailored.gained)
        if not verdict.ok:
            get_storage().delete(made.storage_ref)
            raise CannotMake(verdict.reason or "the PDF does not hold what the résumé says")
    return made, _changed(tailored), False


@keeps_guard
async def make_for_posting(
    session: AsyncSession,
    profile: Profile,
    posting: Posting,
    provider_factory: Callable[[], LLMProvider],
) -> MadeResume:
    """The job's résumé, stored and committed, or the one already made for it.

    Raises `CannotMake` for a job with no text, a line the model never answered,
    or a PDF that does not hold what the résumé says. The caller rolls back, and
    nothing is kept.
    """
    text = (posting.description_raw or "").strip()
    if not text:
        raise CannotMake("no description is stored for this job, so there is nothing to write for")
    choice = await choose_base_resume(
        session, profile, f"{posting.title or ''}\n{text}", title=posting.title
    )
    base_id = choice.resume_id if choice else profile.base_resume_id
    base = await session.get(Resume, base_id) if base_id else None
    if (
        base is None
        or not base.parsed_json
        or not tailorable_bullets(ParsedResume.model_validate(base.parsed_json))[1]
    ):
        raise CannotMake("there is no base résumé with lines to start from")

    made, changed, reused = await _write(session, profile, posting, base, provider_factory())
    await session.commit()
    job, order = await job_name(session, posting.id), order_told(made)
    return MadeResume(
        resume_id=made.id,
        version=made.version,
        file=made.storage_ref.rpartition("/")[2],
        posting_id=posting.id,
        title=posting.title,
        company=job.company if job else None,
        started_from_version=base.version,
        started_from_role=base.role,
        reused=reused,
        written_by=made.tailored_by,
        changed_lines=changed,
        projects_first_to_last=order.get("project_order") or [],
        project_order_note=order.get("project_order_note"),
        asked_for_and_not_on_it=ats.score(
            ParsedResume.model_validate(made.parsed_json), text
        ).skills_missing,
    )
