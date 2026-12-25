"""Read one application's records for a companion session. Reads only.

Everything is scoped by the application: its own candidate's résumé, projects
and internships, its own profile's saved answers, and a prep plan of its own.
The submitted résumé is the copy the submit path recorded. A tailored résumé
that was only selected is not evidence that it was sent
(`service.submitted_document`), so it is offered as a choice instead.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Application, Company, Posting, Profile, Resume
from packages.core.models_interview import InterviewPlan, InterviewRound
from packages.interview.companion.contracts import (
    CompanionContext,
    CompanionReadiness,
    PlanChoice,
    ReadinessItem,
    ReadinessKey,
    ResumeChoice,
)
from packages.interview.companion.records import (
    BackingLine,
    BesideLine,
    Records,
    SavedAnswer,
    backing_line,
    beside_line,
)
from packages.interview.live.protected import protected_reason
from packages.interview.plan import requirements
from packages.interview.service import project_stacks, submitted_document
from packages.tailor.bullets import LineKind, classify, without_mark
from packages.tailor.studio_load import confirmed_evidence
from packages.tailor.studio_sources import InternshipFacts

MAX_CHOICES = 50
MAX_BESIDE_LINES = 400
MAX_HISTORY_LINES = 20
#: A quoted posting, research or note line. The owner's own records are never cut.
MAX_BESIDE_CHARS = 400

#: Résumé sections read, best evidence first. A bare skills list comes last.
_WORK = ("experience", "projects")
_STUDY = ("education", "coursework", "certifications")
#: Evidence kinds a prep plan researched. Everything else in it is read afresh here.
_RESEARCHED = frozenset(
    {"official employer guidance", "firsthand report", "unverified public source"}
)
#: A technology line: it names tools without saying what was done with them.
DECLARED = "declared"


class SourceNotFound(Exception):
    """A plan or résumé that is not this application's. The message names it."""


class ResumeAlreadyRecorded(Exception):
    """The application records which résumé was submitted, and another was named."""


@dataclass(frozen=True)
class _Resume:
    label: str
    detail: str
    url: str
    ready: bool
    sections: Mapping[str, Sequence[str]]


@dataclass(frozen=True)
class _Job:
    company: str
    role: str
    description: str


@dataclass(frozen=True)
class Loaded:
    records: Records
    readiness: CompanionReadiness


async def load(
    db: AsyncSession,
    app: Application,
    *,
    plan_id: uuid.UUID | None = None,
    resume_id: uuid.UUID | None = None,
) -> Loaded:
    """The application's records, and what of them is missing."""
    resume = await _resume(db, app, resume_id)
    job = await _job(db, app)
    plans = await _plans(db, app)
    plan = _chosen_plan(plans, plan_id)
    profile = await db.get(Profile, app.profile_id)
    internships, _certifications = await confirmed_evidence(db, app.candidate_id)
    projects = await _project_lines(db, app.candidate_id)
    saved = _saved_answers(profile)
    context = CompanionContext(
        application_id=app.id,
        company=job.company,
        role=job.role,
        resume=resume.label,
        items=_items(resume, job, plan, len({line.entry for line in projects}), saved),
    )
    records = Records(
        context=context,
        backing=(
            *_resume_lines(resume, _WORK[:1]),
            *_internship_lines(internships),
            *_resume_lines(resume, _WORK[1:]),
            *projects,
            *_resume_lines(resume, _STUDY),
            *_resume_lines(resume, ("skills",)),
        ),
        beside=(*_posting_lines(job, app), *_researched(plan)),
        requirements=tuple(
            beside_line("posting", "Job description", _clip(item.wording), _web(app.url))
            for item in requirements(job.description)
        ),
        ask=_plan_questions(plan),
        protected=(*saved, *_history(resume, internships)),
    )
    submitted = bool(submitted_document(app))
    return Loaded(
        records=records,
        readiness=CompanionReadiness(
            **dict(context),
            resumes=() if submitted else await _resume_choices(db, app),
            plans=tuple(PlanChoice(id=row.id, created_at=row.created_at) for row in plans),
        ),
    )


def note_lines(notes: str) -> tuple[BesideLine, ...]:
    """The owner's notes, a line each. Shown beside an answer and never backing one."""
    return tuple(beside_line("notes", "Your notes", _clip(line), None) for line in _lines(notes))


# --------------------------------------------------------------------------
# The résumé
# --------------------------------------------------------------------------


async def _resume(db: AsyncSession, app: Application, resume_id: uuid.UUID | None) -> _Resume:
    sent = submitted_document(app)
    if sent:
        if resume_id is not None and str(resume_id) != sent["id"]:
            raise ResumeAlreadyRecorded
        sections = _sections(sent.get("parsed"))
        kept = "" if sections else " Its text was not kept, so it backs nothing here."
        label = f"Résumé v{sent['version']}, submitted"
        return _Resume(
            label, f"{label}.{kept}", f"/applications/{app.id}", bool(sections), sections
        )
    if resume_id is None:
        detail = "No record of which résumé was submitted. Choose the version you sent."
        return _Resume("No résumé", detail, "/resumes", False, {})
    chosen = await db.get(Resume, resume_id)
    if chosen is None or chosen.candidate_id != app.candidate_id:
        raise SourceNotFound("That résumé does not belong to this application's candidate.")
    sections = _sections(chosen.parsed_json)
    label = f"Résumé v{chosen.version}, you chose it (not recorded as submitted)"
    kept = "" if sections else " Its text was not read, so it backs nothing here."
    return _Resume(label, f"{label}.{kept}", "/resumes", bool(sections), sections)


def _sections(parsed: object) -> dict[str, list[str]]:
    sections = parsed.get("sections") if isinstance(parsed, dict) else None
    if not isinstance(sections, dict):
        return {}
    return {
        str(name): [line for line in lines if isinstance(line, str) and line.strip()]
        for name, lines in sections.items()
        if isinstance(lines, list)
    }


def _resume_lines(resume: _Resume, names: Sequence[str]) -> Iterator[BackingLine]:
    for name in names:
        reference = f"{resume.label}: {name.capitalize()}"
        entry: str | None = None
        for raw in resume.sections.get(name, ()):
            text = without_mark(raw).strip()
            kind = classify(raw) if name in _WORK else None
            if kind is LineKind.ENTRY:
                entry = text
            section = DECLARED if kind is LineKind.META else name
            yield backing_line(section, reference, text, resume.url, entry)


async def _resume_choices(db: AsyncSession, app: Application) -> tuple[ResumeChoice, ...]:
    """The candidate's base résumés, and the ones written for this posting."""
    rows = await db.scalars(
        select(Resume)
        .where(
            Resume.candidate_id == app.candidate_id,
            or_(
                Resume.tailored_for_posting_id.is_(None),
                Resume.tailored_for_posting_id == app.posting_id,
            ),
        )
        .order_by(Resume.created_at.desc(), Resume.id)
        .limit(MAX_CHOICES)
    )
    return tuple(
        ResumeChoice(id=row.id, version=row.version, created_at=row.created_at) for row in rows
    )


# --------------------------------------------------------------------------
# Projects and internships
# --------------------------------------------------------------------------


async def _project_lines(db: AsyncSession, candidate_id: uuid.UUID) -> tuple[BackingLine, ...]:
    lines: list[BackingLine] = []
    for project, stack in await project_stacks(db, candidate_id):
        url = f"https://github.com/{project.full_name}"
        if project.description:
            lines.append(
                backing_line(
                    "github", "GitHub description", project.description, url, project.full_name
                )
            )
        if tools := ", ".join(item for item in stack if item):
            lines.append(
                backing_line(
                    DECLARED, "GitHub, declared in its files", tools, url, project.full_name
                )
            )
    return tuple(lines)


def _internship_lines(internships: Sequence[InternshipFacts]) -> Iterator[BackingLine]:
    for job in internships:
        entry = f"{job.role}, {job.company}"
        for bullet in job.bullets:
            yield backing_line(
                "internship", "Internship you confirmed", bullet, "/resumes/studio", entry
            )


# --------------------------------------------------------------------------
# The job, the plan, the profile
# --------------------------------------------------------------------------


async def _job(db: AsyncSession, app: Application) -> _Job:
    """The posting as it was submitted to, or as it stands when that was not kept."""
    sent = (app.submission_sources or {}).get("posting") or {}
    posting = await db.get(Posting, app.posting_id) if app.posting_id else None
    company = await db.get(Company, posting.company_id) if posting and posting.company_id else None
    return _Job(
        company=sent.get("company") or (company.name if company else ""),
        role=sent.get("role") or (posting.title if posting else "") or "",
        description=sent.get("description") or (posting.description_raw if posting else "") or "",
    )


def _posting_lines(job: _Job, app: Application) -> tuple[BesideLine, ...]:
    return tuple(
        beside_line("posting", "Job description", _clip(line), _web(app.url))
        for line in _lines(job.description)[:MAX_BESIDE_LINES]
    )


async def _plans(db: AsyncSession, app: Application) -> list[InterviewPlan]:
    rows = await db.scalars(
        select(InterviewPlan)
        .join(InterviewRound, InterviewRound.id == InterviewPlan.round_id)
        .where(InterviewRound.application_id == app.id)
        .order_by(InterviewPlan.created_at.desc(), InterviewPlan.id)
        .limit(MAX_CHOICES)
    )
    return list(rows)


def _chosen_plan(plans: Sequence[InterviewPlan], plan_id: uuid.UUID | None) -> InterviewPlan | None:
    if plan_id is None:
        return plans[0] if plans else None
    found = next((row for row in plans if row.id == plan_id), None)
    if found is None:
        raise SourceNotFound("That prep plan does not belong to this application.")
    return found


def _plan_questions(plan: InterviewPlan | None) -> tuple[str, ...]:
    body = (plan.progress or {}).get("plan") if plan is not None else None
    asked = body.get("ask") if isinstance(body, dict) else None
    return tuple(text for text in asked if isinstance(text, str)) if isinstance(asked, list) else ()


def _researched(plan: InterviewPlan | None) -> tuple[BesideLine, ...]:
    found = (plan.progress or {}).get("evidence") if plan is not None else None
    if not isinstance(found, list):
        return ()
    return tuple(
        beside_line(
            "research",
            f"Prep plan, {item['kind']}",
            _clip(str(item.get("excerpt") or "")),
            _web(item.get("url")),
        )
        for item in found
        if isinstance(item, dict)
        and item.get("kind") in _RESEARCHED
        and item.get("excerpt")
        and not item.get("superseded")
    )


def _saved_answers(profile: Profile | None) -> tuple[SavedAnswer, ...]:
    """§2.2: the profile's own values, word for word. Nothing here is worded by code."""
    if profile is None:
        return ()
    answers: list[SavedAnswer] = []
    if profile.work_auth:
        answers.append(SavedAnswer("work_authorization", "Work authorization", profile.work_auth))
    if profile.needs_sponsorship is not None:
        needed = "Yes" if profile.needs_sponsorship else "No"
        answers.append(SavedAnswer("work_authorization", "Needs sponsorship", needed))
    if profile.salary_expectation:
        answers.append(SavedAnswer("pay", "Salary expectation", profile.salary_expectation))
    for key, value in (profile.answers_kv_json or {}).items():
        reason = protected_reason(key.replace("_", " "))
        if reason is not None and isinstance(value, str) and value.strip():
            answers.append(SavedAnswer(reason, f"Saved answer: {key}", value))
    return tuple(answers)


def _history(resume: _Resume, internships: Sequence[InternshipFacts]) -> tuple[SavedAnswer, ...]:
    """Where the owner worked: the résumé's own entry lines, and confirmed internships."""
    entries = [
        SavedAnswer("employment_history", resume.label, line.strip(), resume.url)
        for line in resume.sections.get("experience", ())
        if classify(line) is LineKind.ENTRY
    ]
    confirmed = [
        SavedAnswer(
            "employment_history",
            "Internship you confirmed",
            " · ".join(part for part in (job.role, job.company, job.started, job.ended) if part),
            "/resumes/studio",
        )
        for job in internships
    ]
    return tuple([*entries, *confirmed][:MAX_HISTORY_LINES])


def _items(
    resume: _Resume,
    job: _Job,
    plan: InterviewPlan | None,
    projects: int,
    saved: Sequence[SavedAnswer],
) -> tuple[ReadinessItem, ...]:
    reasons = {answer.reason for answer in saved}
    unsaved = [
        name
        for reason, name in (("work_authorization", "work authorization"), ("pay", "salary"))
        if reason not in reasons
    ]

    def item(key: ReadinessKey, label: str, ready: bool, yes: str, no: str) -> ReadinessItem:
        return ReadinessItem(key=key, label=label, ready=ready, detail=yes if ready else no)

    return (
        item("resume", "Submitted résumé", resume.ready, resume.detail, resume.detail),
        item(
            "job_description",
            "Job description",
            bool(job.description.strip()),
            "Saved.",
            "Not saved, so nothing can be matched to what they ask for.",
        ),
        item("company", "Company", bool(job.company), job.company, "Not recorded."),
        item("prep_plan", "Prep plan", plan is not None, "Saved.", "None for this application."),
        item(
            "projects",
            "Verified projects",
            projects > 0,
            f"{projects} public on GitHub.",
            "No public GitHub project is synced.",
        ),
        item(
            "profile_answers",
            "Saved profile answers",
            not unsaved,
            "Work authorization and salary are saved.",
            f"Not saved: {', '.join(unsaved)}.",
        ),
    )


# --------------------------------------------------------------------------
# Text
# --------------------------------------------------------------------------


def _lines(text: str) -> list[str]:
    return [line for raw in text.splitlines() if (line := without_mark(raw).strip())]


def _clip(text: str) -> str:
    if len(text) <= MAX_BESIDE_CHARS:
        return text
    return text[:MAX_BESIDE_CHARS].rsplit(" ", 1)[0] + "…"


def _web(url: object) -> str | None:
    """A link the page may open: http or https, and nothing else."""
    return url if isinstance(url, str) and url.startswith(("https://", "http://")) else None
