"""Job-specific project prose, kept separate from the imported source record."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from functools import partial

from packages.core.models import Project
from packages.llm.provider import LLMProvider
from packages.tailor.evidence import repository_technologies_text
from packages.tailor.guard import SourceCorpus
from packages.tailor.keywords import analyze
from packages.tailor.rewrite import refusal, tailor_bullet
from packages.tailor.targeted import run_rewrites


@dataclass(frozen=True)
class ProjectRewrite:
    project_id: uuid.UUID
    original: str
    tailored: str
    status: str
    reason: str | None = None
    #: How many times a model was asked about it, failures included.
    calls: int = 0


def corpus_for(project: Project) -> SourceCorpus:
    # Only THIS project's description and declarations. No other project or
    # employer can lend it a feature, metric, technology or achievement.
    return SourceCorpus.from_texts(project.description or "", repository_technologies_text(project))


def validate_description(project: Project, original: str, tailored: str) -> str | None:
    if project.is_fork:
        return "Forked projects are excluded from project tailoring."
    if original != (project.description or ""):
        return "The source description changed. Generate a new preview."
    if tailored == original:
        return None
    if not original.strip():
        return "A project without a source description cannot have a generated description."
    return refusal(original, tailored, corpus_for(project))


def with_description(project: Project, description: str) -> Project:
    """A transient copy; assigning to an ORM-loaded Project would dirty the source."""
    return Project(
        **{
            column.key: (
                description if column.key == "description" else getattr(project, column.key)
            )
            for column in Project.__table__.columns
        }
    )


def sends_to_model(project: Project) -> bool:
    """Whether `rewrite_project` would ask a model about this project.

    Never a fork, never a private repository, and only a description there is.
    """
    return (
        not project.is_fork and not project.is_private and bool((project.description or "").strip())
    )


async def rewrite_project(
    provider: LLMProvider, project: Project, job_description: str
) -> ProjectRewrite:
    original = project.description or ""
    if project.is_fork:
        return ProjectRewrite(project.id, original, original, "excluded fork")
    if project.is_private:
        # A private repository's text stays on this machine: printed as the
        # owner wrote it, never sent to a model to be rewritten.
        return ProjectRewrite(project.id, original, original, "private project")
    if not original.strip():
        return ProjectRewrite(project.id, original, original, "no source description")
    corpus = corpus_for(project)
    result = await tailor_bullet(
        provider, original, job_description, corpus, analyze(job_description, corpus)
    )
    status = (
        "provider failed"
        if result.provider_failed
        else "refused"
        if result.rejected_reason
        else "rewritten"
        if result.changed
        else "kept"
    )
    return ProjectRewrite(
        project.id,
        original,
        result.tailored,
        status,
        result.rejected_reason,
        calls=result.attempts + result.opinions,
    )


async def rewrite_projects(
    provider: LLMProvider, projects: Sequence[Project], job_description: str
) -> tuple[list[ProjectRewrite], int]:
    """Every project's description in order, and how many times a model was asked."""
    rows: dict[int, ProjectRewrite] = {}
    pending = {}
    for index, project in enumerate(projects):
        if sends_to_model(project):
            pending[index] = partial(rewrite_project, provider, project, job_description)
        else:
            rows[index] = await rewrite_project(provider, project, job_description)

    rows.update(zip(pending, await run_rewrites(provider, list(pending.values())), strict=True))
    return [rows[index] for index in range(len(projects))], sum(r.calls for r in rows.values())
