"""Résumé routes — upload, list, fetch, and set as a profile's base.

Résumés are PII (CLAUDE.md §2.8). The file itself goes to local storage; the
database holds a reference and the parsed structure, never the bytes.
"""

from __future__ import annotations

import asyncio
import uuid
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, File, Form, Response, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from packages.core.config import get_settings
from packages.core.enums import ErrorCode, LatexLook
from packages.core.models import Candidate, Profile, Project, Resume
from packages.core.schemas import (
    LayoutFindingOut,
    ResumeEdit,
    ResumeLayoutOut,
    ResumeOut,
    ResumeParsedOut,
    ResumePreviewOut,
    ResumeRoleIn,
)
from packages.core.storage import get_storage, resume_key
from packages.github.select import select_projects
from packages.matching.roles import ROLE_ALIASES, role_key
from packages.matching.skill_links import link_resume
from packages.tailor.assemble import AssemblyOptions, describe
from packages.tailor.docx_export import render_docx
from packages.tailor.file_name import download_name
from packages.tailor.latex_build import (
    LatexFailed,
    LatexMissing,
    build_resume,
    latex_headers,
    letters_lost,
    printed_text,
)
from packages.tailor.latex_export import render_latex
from packages.tailor.layout import measure, section_headings
from packages.tailor.parse import ParsedResume, ParseError, extract_text, parse_resume
from packages.tailor.pdf_style import FELL_BACK_STAMP
from packages.tailor.projects import LinkStyle, ProjectEntry, link_text
from packages.tailor.publish import layout_of, studio_options
from packages.tailor.readback import readback_findings
from packages.tailor.studio import STUDIO_STAMP
from packages.tailor.studio_load import candidate_projects

#: Files whose measured layout is kept. A résumé PDF is about 100 KB.
LAYOUTS_KEPT = 64

router = APIRouter(prefix="/resumes", tags=["resumes"])

ALLOWED_SUFFIXES = {".pdf", ".docx", ".txt", ".md"}


@router.post("", response_model=ResumeOut, status_code=status.HTTP_201_CREATED)
async def upload_resume(
    session: SessionDep,
    candidate_id: Annotated[uuid.UUID, Form()],
    file: Annotated[UploadFile, File()],
    is_default: Annotated[bool, Form()] = False,
) -> Resume:
    """Upload a résumé, parse it, and store it.

    Parsing happens at upload so a file that cannot be read fails here — while
    you are watching — rather than mid-application later.
    """
    candidate = await session.get(Candidate, candidate_id)
    if candidate is None:
        raise ApiError(ErrorCode.INVALID_REQUEST, "candidate_id does not exist")

    filename = file.filename or "resume"
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            f"unsupported format {suffix or 'unknown'}; use PDF, DOCX, or TXT",
        )

    data = await file.read()
    if not data:
        raise ApiError(ErrorCode.INVALID_REQUEST, "the uploaded file is empty")

    try:
        parsed = parse_resume(data, filename)
    except ParseError as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, str(exc)) from exc

    next_version = (
        await session.scalar(
            select(func.coalesce(func.max(Resume.version), 0) + 1).where(
                Resume.candidate_id == candidate_id
            )
        )
    ) or 1

    storage = get_storage()
    key = resume_key(str(candidate_id), next_version, Path(filename).name)
    try:
        key = storage.put_new(key, data)
    except Exception as exc:  # noqa: BLE001 - surfaces size limits too
        raise ApiError(ErrorCode.INVALID_REQUEST, f"could not store résumé: {exc}") from exc

    if is_default:
        for existing in (
            await session.scalars(select(Resume).where(Resume.candidate_id == candidate_id))
        ).all():
            existing.is_default = False

    resume = Resume(
        candidate_id=candidate_id,
        version=next_version,
        storage_ref=key,
        parsed_json=parsed.model_dump(),
        is_default=is_default,
    )
    session.add(resume)
    await session.flush()
    await link_resume(session, resume)
    await session.commit()
    await session.refresh(resume)
    return resume


@router.get("", response_model=list[ResumeOut])
async def list_resumes(session: SessionDep, candidate_id: uuid.UUID) -> list[Resume]:
    result = await session.scalars(
        select(Resume).where(Resume.candidate_id == candidate_id).order_by(Resume.version.desc())
    )
    return list(result.all())


@router.get("/{resume_id}/parsed", response_model=ResumeParsedOut)
async def get_parsed(resume_id: uuid.UUID, session: SessionDep) -> ResumeParsedOut:
    """The extracted structure, so you can check what the parser actually saw.

    Worth looking at before trusting an application: if a section is missing
    here, an ATS reading the same file may miss it too.
    """
    resume = await session.get(Resume, resume_id)
    if resume is None:
        raise ApiError(ErrorCode.NOT_FOUND, "resume not found")

    parsed = resume.parsed_json or {}
    sections = parsed.get("sections") or {}
    # Off the event loop: it reads the file and walks every page of it.
    layout = await asyncio.to_thread(
        _layout_of, resume.storage_ref, ParsedResume.model_validate(parsed)
    )
    return ResumeParsedOut(
        id=resume.id,
        version=resume.version,
        contact=parsed.get("contact", {}),
        sections={name: len(lines) for name, lines in sections.items()},
        line_count=len(parsed.get("raw_lines") or []),
        parsed=parsed,
        layout=_with_style_note(layout, parsed.get(FELL_BACK_STAMP)),
    )


def _with_style_note(layout: ResumeLayoutOut | None, note: object) -> ResumeLayoutOut | None:
    """The layout, and why the file is not in the PDF style that was picked."""
    if layout is None or not isinstance(note, str):
        return layout
    said = LayoutFindingOut(code="pdf_style", page=1, detail=note)
    return layout.model_copy(update={"findings": [said, *layout.findings]})


def _layout_of(storage_ref: str, parsed: ParsedResume) -> ResumeLayoutOut | None:
    """How the stored file sits on its pages and reads back, when it is a PDF that can be read.

    The file is read every time and not kept on the row: the review screen
    shows the document that will be sent, and an edit there writes a new file.
    """
    if not storage_ref.lower().endswith(".pdf"):
        return None
    try:
        data = get_storage().get(storage_ref)
    except OSError:
        # A missing file is the download route's to report.
        return None
    return _measured(data, parsed.model_dump_json())


@lru_cache(maxsize=LAYOUTS_KEPT)
def _measured(data: bytes, parsed_json: str) -> ResumeLayoutOut | None:
    """Kept by the file's own bytes, so a changed file is always measured again.

    Walking a PDF's pages takes about an eighth of a second, and the résumés
    page asked for 27 of them.
    """
    parsed = ParsedResume.model_validate_json(parsed_json)
    report = measure(data, headings=section_headings(parsed.sections))
    if report is None:
        return None
    findings = [*report.findings, *readback_findings(data, parsed)]
    return ResumeLayoutOut.model_validate(
        {**report.model_dump(), "findings": [f.model_dump() for f in findings]}
    )


@router.post("/{resume_id}/edit", response_model=ResumeOut, status_code=status.HTTP_201_CREATED)
async def edit_resume(resume_id: uuid.UUID, body: ResumeEdit, session: SessionDep) -> Resume:
    """Save an edited résumé as a new version, rendered and adopted.

    Until now the parsed form was read-only: fixing a typo, or a section the
    parser mis-split, meant editing the source document elsewhere and
    re-uploading.

    Three things this does that a plain form save would not, each of which is a
    silent wrong answer if skipped.

    **A new version, never a mutation.** An `Application` may already point at
    the source résumé and may already have sent it. Rewriting that row in place
    would leave a receipt describing a document that no longer exists.

    **The PDF is re-rendered from the edit.** `apply_job._resume_path` uploads
    the *file*, while tailoring renders from `parsed_json`. Storing the edit
    without a new file would make it invisible on untailored applications and
    visible on tailored ones — the same divergence that let the base résumé go
    out while the review screen showed a tailored diff.

    **`raw_lines` is rebuilt**, in `packages/tailor/edit.py`. It is what the
    fabrication guard treats as "was this in the source", so an edit that added
    a real employer while leaving it stale would have the guard refuse the
    owner's own fact and the rewriter would look broken.

    With `adopt` (the default) every profile pointing at the source is moved to
    the new version. Without it the edit is stored and nothing uses it, which
    reads as having done nothing.
    """
    source = await session.get(Resume, resume_id)
    if source is None:
        raise ApiError(ErrorCode.NOT_FOUND, "resume not found")

    from packages.tailor.parse import Contact
    from packages.tailor.revise import ReviseError, save_edit

    try:
        resume = await save_edit(
            session,
            source,
            contact=Contact.model_validate(body.contact.model_dump()),
            sections=body.sections,
        )
    except ReviseError as exc:
        code = ErrorCode.INTERNAL_ERROR if exc.internal else ErrorCode.INVALID_REQUEST
        raise ApiError(code, str(exc)) from exc

    if body.adopt:
        for profile in (
            await session.scalars(select(Profile).where(Profile.base_resume_id == source.id))
        ).all():
            profile.base_resume_id = resume.id

    await session.commit()
    await session.refresh(resume)
    return resume


@router.post("/{resume_id}/set-base", response_model=ResumeOut)
async def set_as_profile_base(
    resume_id: uuid.UUID, session: SessionDep, profile_id: uuid.UUID
) -> Resume:
    """Point a profile at this résumé as its base for tailoring."""
    resume = await session.get(Resume, resume_id)
    if resume is None:
        raise ApiError(ErrorCode.NOT_FOUND, "resume not found")

    profile = await session.get(Profile, profile_id)
    if profile is None:
        raise ApiError(ErrorCode.INVALID_REQUEST, "profile_id does not exist")

    if profile.candidate_id != resume.candidate_id:
        raise ApiError(ErrorCode.INVALID_REQUEST, "resume belongs to a different candidate")

    profile.base_resume_id = resume.id
    if (resume.parsed_json or {}).get(STUDIO_STAMP):
        # Saved for one job, now a starting point for all of them. One still
        # tied to a job is never offered as a base (`matching/pick_resume.py`).
        resume.tailored_for_posting_id = None
    await session.commit()
    await session.refresh(resume)
    return resume


@router.put("/{resume_id}/role", response_model=ResumeOut)
async def set_role(resume_id: uuid.UUID, body: ResumeRoleIn, session: SessionDep) -> Resume:
    """Name the role a base résumé is written for, or clear it with null.

    `pick_resume` prefers a base for the role a posting's title names. A role
    the role table does not know could never be matched, so it is refused.
    """
    resume = await session.get(Resume, resume_id)
    if resume is None:
        raise ApiError(ErrorCode.NOT_FOUND, "resume not found")
    if resume.tailored_for_posting_id is not None:
        raise ApiError(
            ErrorCode.INVALID_REQUEST, "a tailored résumé is never a base, so it takes no role"
        )
    role = None
    if body.role is not None:
        role = role_key(body.role.strip())
        if role is None:
            known = ", ".join(sorted(ROLE_ALIASES))
            raise ApiError(
                ErrorCode.INVALID_REQUEST, f"unknown role {body.role!r}; roles are {known}"
            )
    resume.role = role
    await session.commit()
    await session.refresh(resume)
    return resume


@router.get("/{resume_id}/file")
async def download_resume(resume_id: uuid.UUID, session: SessionDep) -> object:
    """Fetch the stored file. Localhost only — this is PII."""
    from fastapi.responses import FileResponse

    resume = await session.get(Resume, resume_id)
    if resume is None:
        raise ApiError(ErrorCode.NOT_FOUND, "resume not found")

    path = get_storage().path_for(resume.storage_ref)
    if not path.is_file():
        raise ApiError(ErrorCode.NOT_FOUND, "the stored file is missing")

    get_settings()  # keep settings resolution on the same path as storage
    return FileResponse(path, filename=await download_name(session, resume, path.suffix))


@router.post("/{resume_id}/preview", response_model=ResumePreviewOut)
async def preview_assembly(
    resume_id: uuid.UUID, session: SessionDep, job_text: str = "", limit: int = 4
) -> ResumePreviewOut:
    """What an assembled résumé would contain for a given posting.

    Inspectable before anything is sent: which sections survive parsing, which
    projects the ranking picked, and exactly how each link will read.
    """
    resume = await session.get(Resume, resume_id)
    if resume is None:
        raise ApiError(ErrorCode.NOT_FOUND, "resume not found")

    parsed = ParsedResume.model_validate(resume.parsed_json or {})

    projects = list(
        (
            await session.scalars(
                select(Project).where(Project.candidate_id == resume.candidate_id)
            )
        ).all()
    )
    chosen = select_projects(projects, job_text, limit=limit)
    report = describe(parsed, chosen)

    return ResumePreviewOut(
        resume_id=resume.id,
        version=resume.version,
        sections=report.sections,
        project_names=report.project_names,
        source_line_count=report.source_line_count,
        rendered_links=[
            link_text(ProjectEntry.from_project(p), LinkStyle.ICON_SLUG) for p in chosen
        ],
    )


async def _printed_projects(session: AsyncSession, resume: Resume) -> list[Project]:
    """The GitHub projects a Studio version was printed with, as they read then.

    `studio.STUDIO_STAMP` names them. One the owner has since made evidence
    only is left out.
    """
    stamp = (resume.parsed_json or {}).get(STUDIO_STAMP) or {}
    wanted = [str(i) for i in stamp.get("project_ids", []) if isinstance(i, str)]
    owned = await candidate_projects(session, resume.candidate_id) if wanted else []
    by_id = {str(p.id): p for p in owned if p.resume_listed}
    projects = [by_id[i] for i in wanted if i in by_id]
    snapshots = stamp.get("project_snapshots") or {}
    return [
        Project(
            **{column.key: getattr(project, column.key) for column in Project.__table__.columns}
            | {
                key: value
                for key, value in snapshots.get(str(project.id), {}).items()
                if key in {"name", "description", "url", "language", "topics_json"}
            }
        )
        for project in projects
    ]


@router.get("/{resume_id}/docx")
async def download_resume_docx(resume_id: uuid.UUID, session: SessionDep) -> Response:
    """The résumé as a single-column .docx, for a site that asks for Word.

    A version saved from the Resume Studio carries the GitHub projects it was
    printed with; they are read again and set the way the PDF sets them.
    """
    resume = await session.get(Resume, resume_id)
    if resume is None:
        raise ApiError(ErrorCode.NOT_FOUND, "resume not found")
    if not resume.parsed_json:
        raise ApiError(ErrorCode.INVALID_REQUEST, "this résumé has no parsed form to export")

    parsed = ParsedResume.model_validate(resume.parsed_json)
    projects = await _printed_projects(session, resume)
    name = await download_name(session, resume, ".docx")
    docx_bytes = await asyncio.to_thread(render_docx, parsed, projects)
    return Response(
        content=docx_bytes,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
        },
    )


async def _for_latex(
    session: AsyncSession, resume_id: uuid.UUID
) -> tuple[Resume, ParsedResume, list[Project], AssemblyOptions]:
    """A stored résumé and how its PDF was set, or an error when that is not all known.

    A Studio version records every project its PDF prints. Any other version
    is set from its saved text, and only when its file holds nothing else:
    a GitHub project printed and not recorded would be left off unsaid.
    """
    resume = await session.get(Resume, resume_id)
    if resume is None:
        raise ApiError(ErrorCode.NOT_FOUND, "resume not found")
    if not resume.parsed_json:
        raise ApiError(ErrorCode.INVALID_REQUEST, "this résumé has no parsed form to export")

    parsed = ParsedResume.model_validate(resume.parsed_json)
    projects = await _printed_projects(session, resume)
    options = studio_options(projects, layout_of(resume))
    if not resume.parsed_json.get(STUDIO_STAMP):
        lost = await asyncio.to_thread(_not_in_saved_text, resume.storage_ref, parsed, options)
        if lost:
            raise ApiError(
                ErrorCode.INVALID_REQUEST,
                "this version's file prints text that is not saved with it, so a LaTeX copy "
                "would leave something out. Save it from the Resume Studio first.",
            )
    return resume, parsed, projects, options


def _not_in_saved_text(ref: str, parsed: ParsedResume, options: AssemblyOptions) -> int:
    try:
        stored = extract_text(get_storage().get(ref), ref)
    except (FileNotFoundError, ParseError) as exc:
        raise ApiError(ErrorCode.NOT_FOUND, "this résumé's file could not be read") from exc
    return letters_lost(stored, printed_text(parsed, [], options))


@router.get("/{resume_id}/latex")
async def download_resume_latex(
    resume_id: uuid.UUID, session: SessionDep, look: LatexLook = LatexLook.PLAIN
) -> Response:
    """A résumé as LaTeX source, in the layout its PDF is in. Not compiled here."""
    resume, parsed, projects, options = await _for_latex(session, resume_id)
    name = await download_name(session, resume, ".tex")
    source = await asyncio.to_thread(render_latex, parsed, projects, options, look)
    return Response(
        content=source,
        media_type="application/x-tex",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
        },
    )


@router.get("/{resume_id}/latex-pdf")
async def download_resume_latex_pdf(
    resume_id: uuid.UUID, session: SessionDep, look: LatexLook = LatexLook.BLUE
) -> Response:
    """A résumé as a PDF built by LaTeX on this machine. Nothing is stored or sent.

    `X-Latex-Pages` and `X-Latex-Note` say how it came out.
    """
    resume, parsed, projects, options = await _for_latex(session, resume_id)
    name = await download_name(session, resume, f"_latex_{look}.pdf")
    try:
        built = await asyncio.to_thread(build_resume, parsed, projects, options, look)
    except (LatexMissing, LatexFailed) as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, str(exc)) from exc
    return Response(
        content=built.pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            **latex_headers(built),
        },
    )
