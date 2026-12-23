"""Resume Studio: a role-targeted draft of the owner's résumé for one pasted posting.

Built 2026-11-14 at the owner's asking. Everything on the draft is one of:

- **The base résumé**, as uploaded.
- **What the owner confirmed on the dashboard**: internships and
  certifications (`studio_sources.py`).
- **GitHub projects**, ranked by directly required technology coverage. Their
  descriptions may be rewritten against the posting when requested, checked
  against that project's own description and technology evidence. A private repository is
  printed only once the owner includes or pins it (`select.is_listed`), and
  never with its address.
- **A targeted revision** of a bullet that can truthfully gain a posting
  term (`targeted.revise`), held to `rewrite.vet` and the rest of the
  targeted checks. Selected project descriptions and eligible bullets reach a
  model only when asked.
- **An editorial rewording** of up to eight bullets (`editorial.improve`), when
  the owner turns it on.

The role preset never reaches the page. Its words help rank projects for a
short posting, nothing more: a headline written from a preset would be a claim
about the owner that nothing they wrote supports (CLAUDE.md §2.1).

A draft is only a preview. Saving it is `saved_lines_check`, then the router.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING

from packages.core.models import Project
from packages.core.timing import Step, step
from packages.github.select import (
    is_eligible,
    matched_requirements,
    projects_for_posting,
    required_skills,
    score,
    select_projects,
)
from packages.llm.provider import LLMProvider
from packages.matching.requirements import Requirement, extract
from packages.matching.skill_vocab import CODE_SKILLS
from packages.tailor import ats
from packages.tailor.assemble import AssemblyOptions, assemble_html
from packages.tailor.bullets import tailorable_lines
from packages.tailor.edit import rebuild_raw_lines
from packages.tailor.evidence import comparable_name
from packages.tailor.guard import SourceCorpus, line_key, project_names
from packages.tailor.kept_findings import STUDIO_STAMP as STUDIO_STAMP
from packages.tailor.parse import ParsedResume
from packages.tailor.project_rewrite import (
    ProjectRewrite,
    rewrite_projects,
    sends_to_model,
    with_description,
)
from packages.tailor.projects import ProjectEntry
from packages.tailor.publish import apply_rewrites
from packages.tailor.rewrite import BulletRewrite, TailorResult, refusal
from packages.tailor.studio_sources import Source, same_skills
from packages.tailor.targeted import Plan, Revision, classify, judge, revise

if TYPE_CHECKING:
    from packages.tailor.editorial import EditorialMode, EditorialPass


class RoleTrack(StrEnum):
    SWE = "swe"
    FULLSTACK = "fullstack"
    DATA_ML = "data_ml"
    AI_AGENTIC = "ai_agentic"
    CLOUD_DEVOPS = "cloud_devops"
    FDE_HARNESS = "fde_harness"


@dataclass(frozen=True)
class RolePreset:
    label: str
    #: Words that rank a project for this kind of role. Never printed.
    focus: tuple[str, ...]


ROLE_PRESETS: Mapping[RoleTrack, RolePreset] = {
    RoleTrack.SWE: RolePreset(
        "Software Engineer",
        ("backend", "api", "service", "testing", "python", "java", "go", "sql", "postgresql"),
    ),
    RoleTrack.FULLSTACK: RolePreset(
        "Full-Stack Engineer",
        ("react", "typescript", "next.js", "node", "frontend", "api", "javascript", "css"),
    ),
    RoleTrack.DATA_ML: RolePreset(
        "Data / ML Engineer",
        ("pandas", "spark", "sql", "pytorch", "scikit-learn", "pipeline", "etl", "model"),
    ),
    RoleTrack.AI_AGENTIC: RolePreset(
        "AI / Agentic AI Engineer",
        ("llm", "agent", "rag", "retrieval", "embedding", "langchain", "mcp", "evaluation"),
    ),
    RoleTrack.CLOUD_DEVOPS: RolePreset(
        "Cloud / DevOps Engineer",
        ("docker", "kubernetes", "terraform", "aws", "gcp", "azure", "ci", "github actions"),
    ),
    RoleTrack.FDE_HARNESS: RolePreset(
        "FDE / Harness Engineer",
        ("integration", "customer", "api", "harness", "evaluation", "agent", "deployment"),
    ),
}


def ranking_text(job_description: str, track: RoleTrack) -> str:
    return f"{job_description}\n{' '.join(ROLE_PRESETS[track].focus)}"


@dataclass(frozen=True)
class ProjectPick:
    project: Project
    score: float
    matched_terms: tuple[str, ...]
    chosen: bool
    #: Why it is not printed: `evidence only`, `excluded`, `on the résumé`, ``.
    held_back: str = ""


def pick_projects(
    projects: Sequence[Project],
    base: ParsedResume,
    job_description: str,
    track: RoleTrack,
    *,
    selected_ids: Sequence[str] | None = None,
    limit: int = 4,
    replace_source_projects: bool = False,
    declared: Mapping[uuid.UUID, Collection[str]] | None = None,
    code_verified: Mapping[uuid.UUID, Collection[str]] | None = None,
) -> list[ProjectPick]:
    """Rank every project; choose the owner's selection, or the best eligible ones."""
    projects = [project for project in projects if not project.is_fork]
    on_resume = {comparable_name(name) for name in project_names(base)}
    text = (
        job_description
        if required_skills(job_description)
        else ranking_text(job_description, track)
    )

    def held_back(project: Project) -> str:
        if (
            not replace_source_projects
            and comparable_name(project.resume_entry or project.name) in on_resume
        ):
            return "on the résumé"
        if project.include is False:
            return "excluded"
        if not project.resume_listed:
            return "evidence only"
        return ""

    usable = [p for p in projects if not held_back(p)]
    weights: dict[str, int] = {}
    direct_labels: dict[str, str] = {}
    if code_verified is not None:
        needs = extract(job_description, vocabulary=CODE_SKILLS).skills
        direct_labels = {
            need.skill: need.label
            for need in needs
            if need.requirement is Requirement.REQUIRED and not need.option
        }
        weights = {
            need.skill: len(needs) + 1 if need.skill in direct_labels else 1 for need in needs
        }

    def rank(project: Project) -> float:
        if code_verified is not None:
            matched = sum(weights.get(skill, 0) for skill in code_verified.get(project.id, ()))
            return matched / max(sum(weights.values()), 1)
        return score(
            project, text, declared=None if declared is None else declared.get(project.id, ())
        )

    def order(project: Project) -> tuple[bool, float]:
        return bool(project.pinned), rank(project)

    if code_verified is not None:
        usable.sort(key=order, reverse=True)

    if selected_ids is not None:
        wanted = [str(i) for i in selected_ids]
        by_id = {str(p.id): p for p in usable if is_eligible(p, require_description=False)}
        chosen = [by_id[i] for i in wanted if i in by_id][:limit]
    elif code_verified is not None:
        chosen = [
            project
            for project in usable
            if is_eligible(project, require_description=False)
            and (project.pinned or code_verified.get(project.id))
        ][:limit]
    else:
        if required_skills(job_description):
            chosen = projects_for_posting(usable, text, limit=limit, declared=declared)
        else:
            chosen = select_projects(usable, text, limit=limit)
    chosen_ids = {p.id for p in chosen}

    def matched(project: Project) -> tuple[str, ...]:
        if code_verified is not None:
            keys = direct_labels.keys() & set(code_verified.get(project.id, ()))
            return tuple(direct_labels[key] for key in sorted(keys))
        return tuple(
            matched_requirements(
                project,
                job_description,
                declared=None if declared is None else declared.get(project.id, ()),
            )
        )

    return [
        ProjectPick(
            project=project,
            score=round(rank(project), 4),
            matched_terms=matched(project),
            chosen=project.id in chosen_ids,
            held_back=held_back(project),
        )
        for project in sorted(projects, key=order, reverse=True)
    ]


@dataclass(frozen=True)
class BulletTrace:
    """One tailorable bullet: what was sent, what came back, and on what evidence."""

    ref: str
    original: str
    tailored: str
    #: `kept`, `rewritten`, `refused`, `provider failed`, `not asked`, or
    #: `edited` for one the editorial pass reworded.
    status: str
    reason: str | None = None
    #: (term, evidence, kind) per target. Kind is `bullet`, `practice` or `repository`.
    targets: tuple[tuple[str, str, str], ...] = ()


@dataclass(frozen=True)
class Draft:
    source: Source
    resume: ParsedResume
    projects: tuple[Project, ...]
    plan: Plan
    bullets: tuple[BulletTrace, ...]
    ats_before: ats.AtsReport
    ats_after: ats.AtsReport
    html: str
    tailored_by: str | None = None
    calls: int = 0
    picks: tuple[ProjectPick, ...] = field(default_factory=tuple)
    project_rewrites: tuple[ProjectRewrite, ...] = ()
    #: The résumé `plan` was read from, before any rewrite, and its evidence.
    before: ParsedResume = field(default_factory=ParsedResume)
    corpus: SourceCorpus = field(default_factory=SourceCorpus.from_texts)
    #: The generated projects `plan` could draw on, as their owner described them.
    plan_projects: tuple[Project, ...] = ()


def _status(rewrite: BulletRewrite, asked: bool) -> str:
    if rewrite.provider_failed:
        return "provider failed"
    if rewrite.rejected_reason:
        return "refused"
    if rewrite.changed:
        return "rewritten"
    return "kept" if asked else "not asked"


def _traces(
    plan: Plan, result: TailorResult, corpus: SourceCorpus, asked: bool
) -> list[BulletTrace]:
    traces = []
    for index, rewrite in enumerate(result.bullets):
        targets = plan.targets.get(index, ())
        item = corpus.locate(rewrite.original)
        traces.append(
            BulletTrace(
                ref=item.ref if item else "",
                original=rewrite.original,
                tailored=rewrite.tailored,
                status=_status(rewrite, asked and bool(targets)),
                reason=rewrite.rejected_reason,
                targets=tuple(
                    (
                        target.term,
                        target.evidence,
                        "repository"
                        if target.from_repository
                        else "practice"
                        if target.practice
                        else "bullet",
                    )
                    for target in targets
                ),
            )
        )
    return traces


def _unlocked(plan: Plan, resume: ParsedResume, locked: Collection[str]) -> Plan:
    """`plan` with no target in a section the owner locked."""
    sections = [section for section, _ in tailorable_lines(resume)]
    targets = {i: found for i, found in plan.targets.items() if sections[i] not in locked}
    return replace(plan, targets=targets)


def _with_edits(result: TailorResult, edits: EditorialPass) -> TailorResult:
    rewrites = [edits.rewrites.get(i, rewrite) for i, rewrite in enumerate(result.bullets)]
    return result.model_copy(update={"bullets": rewrites})


def _edited(traces: Sequence[BulletTrace], edits: EditorialPass) -> list[BulletTrace]:
    """`traces` naming what the editorial pass changed, which a save judges as line edits."""
    return [
        replace(trace, status="edited")
        if (rewrite := edits.rewrites.get(i)) is not None and rewrite.changed
        else trace
        for i, trace in enumerate(traces)
    ]


def project_lines(project: Project) -> list[str]:
    """How a generated project reads as text: for the ATS score and the DOCX."""
    entry = ProjectEntry.from_project(project)
    title = f"{entry.name} — {entry.description}" if entry.description else entry.name
    lines = [title]
    if entry.stack:
        lines.append(", ".join(entry.stack))
    if not entry.is_private:
        lines.append(entry.slug)
    return lines


def as_printed(resume: ParsedResume, projects: Sequence[Project] = ()) -> ParsedResume:
    """`resume` with the generated projects in its text, for scoring as it would read."""
    printed = resume.model_copy(deep=True)
    if projects:
        generated = [line for project in projects for line in project_lines(project)]
        printed.sections["projects"] = [*generated, *printed.section("projects")]
    return rebuild_raw_lines(printed)


def preview_options(projects: Sequence[Project]) -> AssemblyOptions:
    """The generated section beside the résumé's own Projects, never instead of it."""
    return AssemblyOptions(include_projects=bool(projects), replace_source_projects=False)


async def synthesize(
    base: ParsedResume,
    source: Source,
    job_description: str,
    track: RoleTrack,
    *,
    projects: Sequence[Project] = (),
    linked: Mapping[str, str] | None = None,
    selected_project_ids: Sequence[str] | None = None,
    project_limit: int = 4,
    provider: LLMProvider | None = None,
    targeted_provider: Callable[[], LLMProvider] | None = None,
    replace_source_projects: bool = False,
    declared: Mapping[uuid.UUID, Collection[str]] | None = None,
    code_verified: Mapping[uuid.UUID, Collection[str]] | None = None,
    editorial: EditorialMode | None = None,
    locked_sections: Collection[str] = (),
) -> Draft:
    """A draft for one posting. Calls `provider` only for bullets that can gain a term.

    `editorial` also rewords bullets that miss nothing. Nothing of a section in
    `locked_sections` is sent by any pass.
    """
    with step(Step.PLANNING):
        picks = pick_projects(
            projects,
            base,
            job_description,
            track,
            selected_ids=selected_project_ids,
            limit=project_limit,
            replace_source_projects=replace_source_projects,
            declared=declared,
            code_verified=code_verified,
        )
    chosen = [pick.project for pick in picks if pick.chosen]
    corpus = SourceCorpus.from_resume(
        source.resume, linked=linked, verified=source.verified, kinds=source.kinds
    )
    working = source.resume.model_copy(deep=True)
    # Replaced only by something: with no project chosen (none matches, all
    # held back, or every live check failed) the résumé keeps its own section.
    if replace_source_projects and chosen:
        working.sections.pop("projects", None)

    plan_projects = tuple(chosen) if code_verified is None else ()
    with step(Step.PLANNING):
        plan = classify(
            working,
            job_description,
            projects=plan_projects,
            linked=linked,
            verified=source.verified,
            kinds=source.kinds,
        )
    if locked_sections:
        plan = _unlocked(plan, working, locked_sections)
    if targeted_provider is not None and plan.targets:
        provider = targeted_provider()
    revision: Revision | None = None
    if provider is not None:
        revision = await revise(
            provider,
            working,
            job_description,
            projects=plan_projects,
            plan=plan,
            linked=linked,
            verified=source.verified,
            kinds=source.kinds,
        )
        plan, result = revision.plan, revision.result
    else:
        result = TailorResult(bullets=[BulletRewrite(original=b, tailored=b) for b in plan.bullets])

    # Kaggle rewrites the chosen projects' descriptions too, for the owner to
    # approve (owner, 2026-12-05), and is started only when one would be sent.
    project_rewrites: list[ProjectRewrite] = []
    project_calls = 0
    rewriter = provider
    sends_projects = code_verified is None and "projects" not in locked_sections
    if (
        rewriter is None
        and targeted_provider is not None
        and sends_projects
        and any(sends_to_model(project) for project in chosen)
    ):
        rewriter = targeted_provider()
    if rewriter is not None and sends_projects:
        project_rewrites, project_calls = await rewrite_projects(rewriter, chosen, job_description)
        descriptions = {item.project_id: item.tailored for item in project_rewrites}
        chosen = [with_description(project, descriptions[project.id]) for project in chosen]

    edits: EditorialPass | None = None
    if editorial is not None:
        # Local import: `editorial` reads `document_plan`, which reads this module.
        from packages.tailor.editorial import improve

        edits = await improve(
            editorial,
            working,
            corpus,
            job_description,
            plan,
            track,
            locked=locked_sections,
            asked=plan.targets if provider is not None else (),
            projects=plan_projects,
            model=rewriter,
        )
        result = _with_edits(result, edits)
        rewriter = rewriter or edits.model

    resume = apply_rewrites(working, result, posting_text=job_description)
    calls = (revision.calls if revision else 0) + project_calls + (edits.calls if edits else 0)
    answered = getattr(rewriter, "answered_by", None) or getattr(rewriter, "name", None)
    with step(Step.CHECKS):
        traces = _traces(plan, result, corpus, provider is not None)
        bullets = tuple(_edited(traces, edits) if edits else traces)
        ats_before = ats.score(as_printed(base), job_description)
        ats_after = ats.score(as_printed(resume, chosen), job_description)
    with step(Step.HTML):
        html = assemble_html(resume, chosen, preview_options(chosen))
    return Draft(
        source=source,
        resume=resume,
        projects=tuple(chosen),
        plan=plan,
        bullets=bullets,
        ats_before=ats_before,
        ats_after=ats_after,
        html=html,
        tailored_by=str(answered) if calls and answered else None,
        calls=calls,
        picks=tuple(picks),
        project_rewrites=tuple(project_rewrites),
        before=working,
        corpus=corpus,
        plan_projects=plan_projects,
    )


def saved_lines_check(
    source: Source,
    sections: Mapping[str, Sequence[str]],
    *,
    rewrites: Sequence[tuple[str, str]] = (),
    owner_edits: Sequence[str] = (),
    linked: Mapping[str, str] | None = None,
    live_posting: str | None = None,
    line_edits: Sequence[tuple[str, str, str]] = (),
    posting: str = "",
) -> list[str]:
    """Lines of a draft about to be saved that nothing backs. Empty means it may be saved.

    Every line must be the source's, a rewrite of a source line that passes
    `rewrite.vet` again here, or one the owner typed. The draft comes back
    from the browser, so a rewrite is judged again rather than trusted, and a
    line that is none of the three is refused rather than saved.

    `line_edits` are one-line changes the owner accepted, judged for `posting`
    by `line_edit.safe_edits` whether or not the draft came from live code:
    the owner may change a line the posting has no target on.
    """
    # Local import: `line_edit` reads `document_plan`, which reads this module.
    from packages.tailor.line_edit import safe_edits

    corpus = SourceCorpus.from_resume(
        source.resume, linked=linked, verified=source.verified, kinds=source.kinds
    )
    source_by_section = {
        name: {line_key(line) for line in lines} for name, lines in source.resume.sections.items()
    }
    source_keys = set().union(*source_by_section.values())
    skills = source.resume.section("skills")
    authored = {line_key(edit) for edit in owner_edits}
    accepted = []
    if live_posting is not None and rewrites:
        plan = classify(
            source.resume, live_posting, linked=linked, verified=source.verified, kinds=source.kinds
        )
        targets_by_line = {
            line_key(plan.bullets[index]): targets for index, targets in plan.targets.items()
        }
        for original, tailored in rewrites:
            targets = targets_by_line.get(line_key(original))
            if not targets or line_key(original) not in source_keys:
                continue
            asked = {target.term for target in targets}
            off_limits = tuple(term.term for term in plan.terms if term.term not in asked)
            if judge(original, tailored, targets, corpus, off_limits)[0]:
                accepted.append((line_key(original), line_key(tailored)))
    else:
        accepted = [
            (line_key(original), line_key(tailored))
            for original, tailored in rewrites
            if line_key(original) in source_keys and refusal(original, tailored, corpus) is None
        ]

    edited = safe_edits(source.resume, corpus, posting, line_edits) if line_edits else frozenset()

    def backed(section: str, line: str) -> bool:
        key = line_key(line)
        if not key or key in authored or (section, key) in edited:
            return True
        local = source_by_section.get(section, set()) if live_posting is not None else source_keys
        if key in local or any(
            original in local and key == tailored for original, tailored in accepted
        ):
            return True
        return section == "skills" and any(same_skills(line, s) for s in skills)

    return [line for name, lines in sections.items() for line in lines if not backed(name, line)]
