"""Load application-scoped facts for the résumé review routes."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.errors import ApiError
from packages.core.enums import ErrorCode
from packages.core.models import (
    Application,
    ApplicationEvent,
    Posting,
    Profile,
    Project,
    Resume,
    ResumeFindingAcknowledgment,
)
from packages.github.technology_evidence import read_technology_evidence
from packages.tailor.diff import LineChange
from packages.tailor.evidence import repository_technologies_text
from packages.tailor.guard import entry_key
from packages.tailor.insights import (
    REVIEW_BASIS_KEY,
    InsightSource,
    ProtectedAnswers,
    ResumeInsightsOut,
    ReviewBasis,
    build_insights,
)
from packages.tailor.parse import ParsedResume

ATTACHMENT_EVENT = "resume_tailored"


def _version_id(value: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


async def _version(
    session: AsyncSession,
    application: Application,
    version_id: uuid.UUID | None,
) -> Resume:
    current = application.tailored_resume_id
    requested = version_id or current
    if requested is None:
        raise ApiError(ErrorCode.INVALID_STATE, "this application has no tailored résumé")
    if requested != current:
        event = await session.scalar(
            select(ApplicationEvent.id)
            .where(
                ApplicationEvent.application_id == application.id,
                ApplicationEvent.type.in_(
                    (ATTACHMENT_EVENT, "resume_edited", "tailoring_selected")
                ),
                or_(
                    ApplicationEvent.payload_json["resume_id"].astext == str(requested),
                    ApplicationEvent.payload_json["previous_tailored_resume_id"].astext
                    == str(requested),
                ),
            )
            .limit(1)
        )
        if event is None:
            raise ApiError(
                ErrorCode.NOT_FOUND, "tailored résumé version not found for this application"
            )
    version = await session.get(Resume, requested)
    if version is None or version.candidate_id != application.candidate_id:
        raise ApiError(
            ErrorCode.NOT_FOUND, "tailored résumé version not found for this application"
        )
    return version


async def _project_sources(
    session: AsyncSession,
    candidate_id: uuid.UUID,
) -> tuple[dict[str, str], dict[str, dict[str, InsightSource]]]:
    projects = (
        await session.scalars(
            select(Project)
            .where(
                Project.candidate_id == candidate_id,
                Project.resume_entry.is_not(None),
                Project.is_fork.is_(False),
            )
            .order_by(Project.name, Project.id)
        )
    ).all()
    linked: dict[str, str] = {}
    sources: dict[str, dict[str, InsightSource]] = {}
    for project in projects:
        key = entry_key(project.resume_entry or "")
        text = repository_technologies_text(project)
        if not key or not text:
            continue
        linked[key] = f"{linked[key]}\n{text}" if key in linked else text
        project_citations = sources.setdefault(key, {})
        for value in [project.language, *(project.topics_json or [])]:
            if value:
                project_citations.setdefault(
                    value,
                    InsightSource(
                        kind="project_metadata",
                        ref=project.name,
                        excerpt=value[:200],
                    ),
                )
        current = set(project.dependency_technologies or [])
        for evidence in read_technology_evidence(project.id, project.dependencies_pushed_at):
            if evidence.technology not in current:
                continue
            row = f":{evidence.line}" if evidence.line is not None else ""
            project_citations.setdefault(
                evidence.technology,
                InsightSource(
                    kind="repo_evidence",
                    ref=f"{project.name}/{evidence.path}{row}",
                    excerpt=evidence.excerpt,
                ),
            )
    return linked, sources


async def application_insights(
    session: AsyncSession,
    application: Application,
    version_id: uuid.UUID | None = None,
) -> ResumeInsightsOut:
    version = await _version(session, application, version_id)
    stored = version.parsed_json or {}
    basis = (
        ReviewBasis.model_validate(stored[REVIEW_BASIS_KEY]) if REVIEW_BASIS_KEY in stored else None
    )
    review = application.review_json or {}
    profile = await session.get(Profile, application.profile_id)
    source_id = (
        basis.source_resume_id
        if basis
        else _version_id((review.get("base_resume") or {}).get("resume_id"))
        or (profile.base_resume_id if profile else None)
    )
    source = await session.get(Resume, source_id) if source_id is not None else None
    if source is not None and source.candidate_id != application.candidate_id:
        source = None
    original_rewrite = (
        await session.get(Resume, basis.rewrite_resume_id)
        if basis and basis.rewrite_resume_id
        else None
    )
    if original_rewrite is not None and original_rewrite.candidate_id != application.candidate_id:
        original_rewrite = None
    posting = await session.get(Posting, application.posting_id) if application.posting_id else None
    raw_diff = review.get("resume_diff") or {}
    pinned = review.get("resume_pinned") or {}
    legacy_owner_edit = (
        pinned.get("resume_id") == str(version.id) and pinned.get("source") == "owner_edit"
    )
    diff = (
        [LineChange.model_validate(change) for change in raw_diff.get("changes", [])]
        if version.id == application.tailored_resume_id and not raw_diff.get("owner_pinned")
        else []
    )
    linked, citations = await _project_sources(session, application.candidate_id)
    answers = None
    if profile is not None:
        fields = profile.answers_kv_json or {}
        history = fields.get("employment_history")
        answers = ProtectedAnswers(
            work_authorization=profile.work_auth,
            sponsorship=profile.needs_sponsorship,
            employment_history=(
                history.splitlines()
                if isinstance(history, str)
                else [entry for entry in history if isinstance(entry, str)]
                if isinstance(history, list)
                else []
            ),
        )
    result = build_insights(
        version.id,
        ParsedResume.model_validate((source.parsed_json or {}) if source else {}),
        ParsedResume.model_validate(stored),
        posting_title=(posting.title or "") if posting else "",
        posting_text=(posting.description_raw or "") if posting else "",
        today=datetime.now(UTC).date(),
        mode=basis.guard if basis else ("off" if any(line.unverified for line in diff) else "on"),
        origin=basis.origin if basis else ("owner_edit" if legacy_owner_edit else "rewrite"),
        stored_diff=diff,
        linked=linked,
        project_sources=citations,
        answers=answers,
        original_rewrite=(
            ParsedResume.model_validate(original_rewrite.parsed_json or {})
            if original_rewrite
            else None
        ),
    )
    if not result.contradictions:
        return result
    timestamps = dict(
        (
            await session.execute(
                select(
                    ResumeFindingAcknowledgment.finding_id,
                    ResumeFindingAcknowledgment.acknowledged_at,
                ).where(
                    ResumeFindingAcknowledgment.tailored_version_id == version.id,
                    ResumeFindingAcknowledgment.insight_version == result.insight_version,
                )
            )
        )
        .tuples()
        .all()
    )
    for finding in result.contradictions:
        if finding.kind != "profile_mismatch":
            finding.acknowledged_at = timestamps.get(finding.id)
    return result


async def require_no_insight_hold(session: AsyncSession, application: Application) -> None:
    if application.tailored_resume_id is None:
        return
    insights = await application_insights(session, application)
    pending = [
        finding
        for finding in insights.contradictions
        if finding.severity == "blocking" and finding.acknowledged_at is None
    ]
    if pending:
        kinds = ", ".join(sorted({finding.kind for finding in pending}))
        raise ApiError(
            ErrorCode.INVALID_STATE,
            f"Approval held by {len(pending)} unresolved résumé findings ({kinds}).",
        )
