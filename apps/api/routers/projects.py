"""Project routes — GitHub sync, listing, and curation."""

from __future__ import annotations

import asyncio
import uuid

from fastapi import APIRouter
from sqlalchemy import select

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from packages.core.config import get_settings
from packages.core.enums import ErrorCode
from packages.core.models import Candidate, Project, Resume
from packages.core.schemas import (
    ProjectEntriesOut,
    ProjectOut,
    ProjectPreview,
    ProjectUpdate,
    SyncGitHubRequest,
    SyncResultOut,
)
from packages.core.schemas_graph import ProjectJobOut, ProjectJobsOut
from packages.github.client import GitHubClient, GitHubError, RateLimited
from packages.github.contributions import MergedContributions, read_merged_contributions
from packages.github.live import LiveProjectEvidence, read_live_project
from packages.github.select import score, select_projects
from packages.github.sync import sync_from_github
from packages.matching.graph_rag import retrieve_graph
from packages.tailor.evidence import matched_job_terms, suggest_links
from packages.tailor.guard import project_names
from packages.tailor.parse import ParsedResume
from packages.tailor.projects import LinkStyle, ProjectEntry, link_text

router = APIRouter(prefix="/projects", tags=["projects"])


@router.post("/sync/github", response_model=SyncResultOut)
async def sync_github(body: SyncGitHubRequest, session: SessionDep) -> SyncResultOut:
    """Import the owner's repositories from GitHub.

    Re-running updates in place; `include` and `pinned` choices survive.
    With `include_private` and a token, private repositories and ones the
    owner collaborates on are listed too; without a token the public listing
    is read and `private_included` says so. A private repository is evidence
    only until the owner includes or pins it (`Project.resume_listed`).
    """
    candidate = await session.get(Candidate, body.candidate_id)
    if candidate is None:
        raise ApiError(ErrorCode.INVALID_REQUEST, "candidate_id does not exist")

    token = body.token or get_settings().github_token
    try:
        result = await sync_from_github(
            session,
            candidate.id,
            body.username,
            token=token,
            include_private=body.include_private,
            force_evidence=body.force_evidence,
        )
    except RateLimited as exc:
        raise ApiError(ErrorCode.RATE_LIMITED, str(exc)) from exc
    except GitHubError as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, str(exc)) from exc

    await session.commit()
    return SyncResultOut(
        added=result.added,
        updated=result.updated,
        total=result.total,
        dependencies_read=result.dependencies_read,
        dependencies_skipped=result.dependencies_skipped,
        private_included=result.private_included,
        private=result.private,
    )


@router.get("", response_model=list[ProjectOut])
async def list_projects(session: SessionDep, candidate_id: uuid.UUID) -> list[Project]:
    result = await session.scalars(
        select(Project)
        .where(Project.candidate_id == candidate_id)
        .order_by(Project.pushed_at.desc().nullslast())
    )
    return list(result.all())


@router.get("/entries", response_model=ProjectEntriesOut)
async def resume_project_entries(resume_id: uuid.UUID, session: SessionDep) -> ProjectEntriesOut:
    """The résumé's Projects entries a repository can be linked to, with suggestions."""
    resume = await session.get(Resume, resume_id)
    if resume is None or not resume.parsed_json:
        raise ApiError(ErrorCode.NOT_FOUND, "résumé not found or not parsed")
    names = project_names(ParsedResume.model_validate(resume.parsed_json))
    projects = list(
        (
            await session.scalars(
                select(Project).where(Project.candidate_id == resume.candidate_id)
            )
        ).all()
    )
    return ProjectEntriesOut(entries=names, suggestions=suggest_links(names, projects))


@router.patch("/{project_id}", response_model=ProjectOut)
async def update_project(
    project_id: uuid.UUID, body: ProjectUpdate, session: SessionDep
) -> Project:
    """Curate a project: force it in, force it out, pin it, or link it to a résumé entry."""
    project = await session.get(Project, project_id)
    if project is None:
        raise ApiError(ErrorCode.NOT_FOUND, "project not found")

    fields = body.model_dump(exclude_unset=True)
    if "include" in fields:
        project.include = fields["include"]
    if "pinned" in fields:
        project.pinned = fields["pinned"]
    if "resume_entry" in fields:
        entry = " ".join((fields["resume_entry"] or "").split())
        project.resume_entry = entry or None

    await session.commit()
    await session.refresh(project)
    return project


@router.get("/job-matches", response_model=ProjectJobsOut)
async def project_job_matches(session: SessionDep) -> ProjectJobsOut:
    """Open jobs that directly require a technology the owner's projects declare.

    The assistant's graph answer to "Which jobs match skills from my projects?",
    without a model: the best five with their source-backed evidence. Only
    public, non-fork, included projects take part. Read-only.
    """
    result = await retrieve_graph(session, "projects")
    jobs = [
        ProjectJobOut(
            posting_id=passage.posting_id,
            title=passage.title,
            company=passage.company,
            location=passage.location,
            url=passage.url,
            evidence=item.text,
        )
        for passage, item in zip(result.found.passages, result.evidence, strict=True)
    ]
    return ProjectJobsOut(
        scope=result.scope,
        searched=result.found.searched,
        summary=result.summary,
        note=result.answer_note,
        jobs=jobs,
    )


#: Seconds a live check may take before it is reported as unavailable.
LIVE_CHECK_TIMEOUT_S = 60


@router.get("/{project_id}/live-evidence", response_model=LiveProjectEvidence)
async def live_project_evidence(project_id: uuid.UUID, session: SessionDep) -> LiveProjectEvidence:
    """Check an imported public GitHub project now, at its current commit. Never writes.

    The jobrunner MCP server's `github_project_evidence` reaches this through the
    API like every other tool. Cached evidence is never substituted for a failed
    check.
    """
    try:
        async with asyncio.timeout(LIVE_CHECK_TIMEOUT_S):
            return await read_live_project(session, project_id)
    except RateLimited as exc:
        raise ApiError(
            ErrorCode.RATE_LIMITED,
            "GitHub rate limit reached. Retry after the quota resets or configure "
            "GITHUB_TOKEN on the host. No cached evidence was substituted.",
        ) from exc
    except GitHubError as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, str(exc)) from exc
    except TimeoutError as exc:
        raise ApiError(
            ErrorCode.INTERNAL_ERROR,
            "Live GitHub evidence is unavailable; cached evidence was not substituted.",
        ) from exc


@router.get("/contributions", response_model=MergedContributions)
async def merged_contributions(username: str) -> MergedContributions:
    """The owner's merged pull requests in repositories they do not own. Never stored.

    Read from GitHub each time the owner asks. It backs no résumé line: see
    `packages/github/contributions.py`.
    """
    try:
        async with asyncio.timeout(LIVE_CHECK_TIMEOUT_S):
            return await read_merged_contributions(
                GitHubClient(token=get_settings().github_token), username.strip()
            )
    except RateLimited as exc:
        raise ApiError(
            ErrorCode.RATE_LIMITED,
            "GitHub's rate limit is reached, so nothing was read. Try again later, or set "
            "GITHUB_TOKEN for a higher limit.",
        ) from exc
    except GitHubError as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, str(exc)) from exc
    except TimeoutError as exc:
        raise ApiError(
            ErrorCode.INTERNAL_ERROR, "GitHub took too long to answer, so nothing was read."
        ) from exc


@router.post("/preview", response_model=list[ProjectPreview])
async def preview_selection(
    session: SessionDep,
    candidate_id: uuid.UUID,
    job_text: str = "",
    limit: int = 4,
    style: LinkStyle = LinkStyle.ICON_SLUG,
) -> list[ProjectPreview]:
    """Which projects would go on a résumé for this posting, and how they read.

    Exists so the ranking is inspectable before it lands on something you send.
    """
    projects = list(
        (await session.scalars(select(Project).where(Project.candidate_id == candidate_id))).all()
    )
    chosen = select_projects(projects, job_text, limit=limit)

    return [
        ProjectPreview(
            id=project.id,
            name=project.name,
            description=project.description,
            url=project.url,
            score=round(score(project, job_text), 4),
            pinned=project.pinned,
            matched_terms=matched_job_terms(project, job_text),
            evidence_source="github_metadata",
            rendered_link=link_text(ProjectEntry.from_project(project), style),
        )
        for project in chosen
    ]
