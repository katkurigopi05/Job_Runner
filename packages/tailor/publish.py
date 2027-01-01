"""Turn a set of vetted rewrites into a file the owner can actually upload.

Tailoring already worked before this module existed — `tailor_bullets` ran,
the guard vetted every rewrite, and a diff went onto the review screen. What
never happened was the last step: nothing rendered the result, so
`Application.tailored_resume_id` stayed null on every row ever written and the
owner finishing an application by hand had the *original* résumé to upload.
A rewrite nobody can attach is a rewrite that did not happen.

**Why this is safe to render.** `tailor_bullet` returns the source line
verbatim whenever the guard refuses a rewrite — rejection is a fallback, not a
flag. So every line in a `TailorResult` is either an approved rewrite or the
original text, and there is no third case. That property, not any check here,
is what lets this write a PDF without re-litigating §2.1.

**Why the rewrites are re-applied positionally.** The bullets handed to the
tailor were the non-blank lines of the experience section, in order. Matching
the results back by string equality would collapse two identical bullets under
different employers into one, so the walk here consumes results in the same
order they were produced and leaves blank lines untouched.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import re
import uuid
from collections.abc import Sequence
from datetime import date
from time import perf_counter

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.config import Settings, get_settings
from packages.core.enums import ResumeLayout
from packages.core.models import Project, Resume
from packages.core.storage import cover_letter_key, get_storage, resume_key
from packages.evals.telemetry import observe
from packages.llm.timing import StageUsage
from packages.tailor.assemble import (
    COMPACT_SECTIONS,
    COMPACT_TITLES,
    AssemblyOptions,
    render_resume,
)
from packages.tailor.cache import MODE_STAMP, UNVERIFIED_STAMP, order_stamp
from packages.tailor.file_name import JobName, job_name, resume_file_name
from packages.tailor.insights import REVIEW_BASIS_KEY, ReviewBasis
from packages.tailor.one_page import select_for_one_page
from packages.tailor.parse import Contact, ParsedResume
from packages.tailor.pdf_finish import finish, letter_in_style
from packages.tailor.pdf_style import chosen
from packages.tailor.projects import LinkStyle
from packages.tailor.rewrite import BulletRewrite, TailorResult, guard_enforced, system_prompt
from packages.tailor.skills import reorder_skills
from packages.tailor.style import (
    COMPACT_STYLE,
    ResumeFont,
    ResumeStyle,
    letter_css,
    unkerned_css,
    uses_face,
)
from packages.tailor.verifier import BulletVerification, verify_result

#: The key beside `MODE_STAMP` that records how a stored résumé was set.
STYLE_STAMP = "resume_style"
#: The key that records which layout its file was made in.
LAYOUT_STAMP = "resume_layout"
#: Beside it when the owner picked that layout for this one draft, so an edit
#: of the draft keeps it whatever `RESUME_LAYOUT` says.
LAYOUT_PICKED_STAMP = "resume_layout_picked"

log = structlog.get_logger(__name__)

#: The section re-emphasized against the posting. Named here so it cannot
#: drift from packages/tailor/parse.py::SECTION_PATTERNS.
SKILLS_SECTION = "skills"

#: The section the tailor rewrites, when a résumé has one.
#:
#: Retained for callers that still name it, but `apply_rewrites` no longer uses
#: it: a résumé with no employment section is tailored on Projects instead, and
#: writing rewrites back into a fixed section would put project bullets under a
#: heading the owner does not have. `packages/tailor/bullets.py` is the single
#: answer to "which section", shared with everything that extracts them.
TAILORED_SECTION = "experience"


def apply_rewrites(
    parsed: ParsedResume, result: TailorResult, *, posting_text: str = ""
) -> ParsedResume:
    """A new résumé with the vetted rewrites substituted in.

    Returns a copy — the parsed source is the record of what the owner
    actually wrote and must survive tailoring unchanged, or the guard loses
    the thing it checks against.

    With `posting_text`, the Skills section is also re-emphasized: the skills
    the posting names move to the front of their own line. Order only — see
    `packages.tailor.skills`, which cannot add or remove one. `raw_lines` is
    deliberately left alone, because it is what the guard treats as "was this
    in the source" and reordering is not a change to that answer.
    """
    # The same two functions the extractor used, so the bullets cannot be taken
    # from one section and written back into another, and cannot be written back
    # onto lines that were never sent.
    from packages.tailor.bullets import rewritable_indices, tailorable_sections

    sections = tailorable_sections(parsed)
    if not sections:
        return _finished(parsed.model_copy(deep=True), parsed, result, posting_text)

    # Walk every populated tailorable section in the same deterministic order
    # as `tailorable_bullets`. Each rewrite matches its original position so
    # headings, stack lines, and remaining bullets stay aligned.
    tailored = parsed.model_copy(deep=True)
    pending = iter(result.bullets)
    wrote = False
    for section in sections:
        lines = parsed.section(section)
        targets = set(rewritable_indices(lines))
        if not targets:
            continue
        rewritten: list[str] = []
        for index, line in enumerate(lines):
            if index not in targets:
                rewritten.append(line)
                continue
            bullet = next(pending, None)
            # Falling back to the source line covers the case where the result is
            # shorter than the section — a truncated result must never shift every
            # later bullet onto the wrong employer or project.
            rewritten.append(bullet.tailored if bullet is not None else line)
        tailored.sections[section] = rewritten
        wrote = True

    if not wrote:
        return _finished(parsed.model_copy(deep=True), parsed, result, posting_text)
    return _finished(tailored, parsed, result, posting_text)


def _finished(
    resume: ParsedResume, source: ParsedResume, result: TailorResult, posting_text: str
) -> ParsedResume:
    """The skills, the summary and the projects' order, on an already-copied résumé."""
    from packages.tailor.project_order import reordered

    resume = _with_summary(_with_ordered_skills(resume, posting_text), result)
    # Last: every bullet above was written back by its place in the source.
    return reordered(resume, result.project_order, source) if result.project_order else resume


def _with_summary(resume: ParsedResume, result: TailorResult) -> ParsedResume:
    """The kept summary rewrite in place of the summary, on an already-copied résumé."""
    from packages.tailor.summary import SUMMARY_SECTION

    if result.summary is None or not result.summary.changed:
        return resume
    resume.sections[SUMMARY_SECTION] = [result.summary.tailored]
    return resume


def _with_ordered_skills(resume: ParsedResume, posting_text: str) -> ParsedResume:
    """Re-emphasize the Skills section in place on an already-copied résumé."""
    if not posting_text.strip():
        return resume
    existing = resume.sections.get(SKILLS_SECTION)
    if not existing:
        return resume
    resume.sections[SKILLS_SECTION] = reorder_skills(existing, posting_text)
    return resume


async def _next_version(session: AsyncSession, candidate_id: uuid.UUID) -> int:
    highest = await session.scalar(
        select(func.max(Resume.version)).where(Resume.candidate_id == candidate_id)
    )
    return int(highest or 0) + 1


def house_options(
    settings: Settings | None = None, *, layout: ResumeLayout | None = None
) -> AssemblyOptions:
    """The face, and whether to fit, for a document an employer receives.

    From settings (`RESUME_FONT`, `RESUME_FIT_PAGES`, `RESUME_MAX_PAGES`), so
    a tailored résumé, an edit made at review and the cover letter beside
    them are set alike. `layout` is the owner's pick for one document, in
    place of `RESUME_LAYOUT`.
    """
    configured = settings or get_settings()
    chosen = layout or configured.resume_layout
    if chosen == ResumeLayout.COMPACT:
        return _compact_options(configured)
    is_ats = chosen == ResumeLayout.ATS
    return AssemblyOptions(
        layout=chosen,
        style=ResumeStyle(font=configured.resume_font, plain=is_ats),
        fit=configured.resume_fit_pages,
        max_pages=configured.resume_max_pages,
        link_style=LinkStyle.FULL_URL if is_ats else LinkStyle.ICON_SLUG,
        plain_structure=is_ats,
    )


def studio_options(
    projects: Sequence[Project], layout: ResumeLayout | None = None
) -> AssemblyOptions:
    """How a Studio version is set: its projects beside the résumé's own, never instead."""
    return house_options(layout=layout).model_copy(
        update={"include_projects": bool(projects), "replace_source_projects": False}
    )


def layout_stamps(layout: ResumeLayout, *, picked: bool) -> dict[str, object]:
    """What a stored résumé records about its layout, beside its own fields."""
    return {LAYOUT_STAMP: str(layout), **({LAYOUT_PICKED_STAMP: True} if picked else {})}


def layout_of(resume: Resume) -> ResumeLayout | None:
    """The layout a stored résumé's file was made in. None for one older than the record."""
    stamp = (resume.parsed_json or {}).get(LAYOUT_STAMP)
    return ResumeLayout(stamp) if stamp in set(ResumeLayout) else None


def picked_layout(resume: Resume) -> ResumeLayout | None:
    """The layout the owner picked for this one document, or None to follow the setting."""
    return layout_of(resume) if (resume.parsed_json or {}).get(LAYOUT_PICKED_STAMP) else None


def reshapes_untouched(settings: Settings | None = None) -> bool:
    """Whether publishing a résumé no rewrite touched still changes it.

    The compact layout does: one page, the posting's skills in bold. The ATS
    layout does too, whatever the uploaded base looks like, and so does a
    LaTeX look picked on the Résumés page. Apply
    then publishes a targeted run with nothing to gain instead of sending the
    base. The nightly batch still passes one over: apply publishes it, and a
    night's ceiling is for postings that need a model.
    """
    compact_or_ats = (settings or get_settings()).resume_layout != ResumeLayout.STANDARD
    return compact_or_ats or chosen().look is not None


def _compact_options(configured: Settings) -> AssemblyOptions:
    """One page, the owner's order, hyphens. A face the owner set outranks Times."""
    font = configured.resume_font
    if font is ResumeFont.DEFAULT:
        font = COMPACT_STYLE.font
    return AssemblyOptions(
        layout=ResumeLayout.COMPACT,
        style=COMPACT_STYLE.model_copy(update={"font": font}),
        sections=COMPACT_SECTIONS,
        titles=dict(COMPACT_TITLES),
        phone_first=True,
        fit=configured.resume_fit_pages,
        max_pages=1,
        plain_dashes=True,
        bold_asked=True,
        select_to_fit=True,
    )


def _asked_keys(posting_text: str) -> tuple[str, ...]:
    """The skills a posting asks for, as vocabulary keys, required first."""
    if not posting_text.strip():
        return ()
    from packages.tailor.ats import posting_skills

    return tuple(dict.fromkeys(ask.key for ask in posting_skills(posting_text)))


def assembly_options(
    parsed: ParsedResume,
    options: AssemblyOptions | None = None,
    *,
    settings: Settings | None = None,
) -> AssemblyOptions:
    """The options a tailoring of `parsed` is rendered with.

    A résumé tailored on its Projects section keeps that section. The GitHub
    set is rebuilt per posting and is the right Projects section for an
    employment résumé, where it is supporting material — but here it would
    overwrite the only substantive thing the document has, discarding every
    rewrite `publish_tailored` was called to render. The review screen would
    report eighteen changes and the PDF would contain none of them.

    Its own function so that whoever renders the *base* for a like-for-like
    comparison (`scripts/tailor_targeted.py`) gets the same template.
    Options a caller passes are used as given.
    """
    from packages.tailor.bullets import tailorable_sections

    if options is not None:
        return options
    house = house_options(settings)
    sections = tailorable_sections(parsed)
    if sections == ("projects",):
        return house.model_copy(
            update={"include_projects": False, "replace_source_projects": False}
        )
    if "projects" in sections:
        return house.model_copy(update={"replace_source_projects": False})
    return house


#: `rewrite.vet`'s reason for an empty reply. It is recorded as a refusal, and
#: is no answer all the same.
_EMPTY_REPLY = "model returned nothing"


def _got_no_answer(line: BulletRewrite) -> bool:
    return line.provider_failed or line.rejected_reason == _EMPTY_REPLY


def _second_try_failed(line: BulletRewrite) -> bool:
    """Refused, asked again, and nothing came back.

    A second try that was answered and refused leaves its own reason.
    """
    return line.guard_refused and line.attempts > 1 and line.repair_refused_reason is None


def was_answered(result: TailorResult) -> bool:
    """Whether a model answered for any line of a pass that sent every line."""
    return any(not _got_no_answer(line) for line in result.bullets)


def unanswered(result: TailorResult) -> int:
    """How many requests ended without an answer: lines, the summary, the order.

    Above zero the document is not what the model would have written, so it
    may be sent but not reused. A line the checks refused is not one of these.
    One whose second opinion never came is (`second_opinion.py`).
    """
    lines = (*result.bullets, *([result.summary] if result.summary is not None else []))
    # `provider_failures` holds the failed calls, the project order's too.
    return result.provider_failures + sum(
        1
        for line in lines
        if not line.provider_failed
        and (_got_no_answer(line) or _second_try_failed(line) or line.opinion_missing)
    )


class GroundingBlocked(ValueError):
    """No document has been rendered. Only safe diagnostics belong in review."""

    def __init__(self, records: tuple[BulletVerification, ...] = ()) -> None:
        self.records = records
        super().__init__("Résumé grounding failed. Review source facts before retrying.")


async def publish_tailored(
    session: AsyncSession,
    *,
    candidate_id: uuid.UUID,
    parsed: ParsedResume,
    result: TailorResult,
    projects: list[Project] | None = None,
    posting_text: str = "",
    options: AssemblyOptions | None = None,
    tailored_key: str | None = None,
    posting_id: uuid.UUID | None = None,
    answered_by: str | None = None,
    mode: str = "rewrite",
    source_resume_id: uuid.UUID | None = None,
    order_note: str | None = None,
    usage: StageUsage | None = None,
    profile_id: uuid.UUID | None = None,
    job: JobName | None = None,
) -> Resume | None:
    """Render the tailored résumé to PDF, store it, and return its row.

    `order_note` is `dispatch.Tailored.order_note`, stored with the order the
    projects are shown in. `job` names the file when `posting_id` names no
    stored job.

    Returns None rather than raising if rendering fails. WeasyPrint needs
    system libraries (Pango, cairo) that a given machine may not have, and an
    application that reached this point has a filled form and a screenshot
    waiting — losing that over a missing font library would be the worse
    outcome. The failure is logged and the owner uploads the base résumé.

    Not committed here. The caller owns the transaction, so the new résumé and
    the application row that points at it land together or not at all.
    """
    from packages.tailor.evidence import linked_evidence
    from packages.tailor.project_order import titles_shown

    started = perf_counter()
    try:
        linked = (
            await linked_evidence(session, candidate_id) if parsed.section("projects") else None
        )
        records = verify_result(parsed, result, linked=linked)
    except Exception as exc:
        raise GroundingBlocked() from exc
    blocked = any(not rec.ok for rec in records)
    observe(
        session,
        "tailor",
        model=answered_by or "unknown",
        prompt=system_prompt(guard_enforced()),
        inputs=(parsed.model_dump(mode="json"), posting_text, result.model_dump(mode="json")),
        job_id=posting_id,
        profile_id=profile_id,
        usage=usage,
        start=started,
        status="BLOCK" if blocked else "PASS",
    )
    if blocked:
        raise GroundingBlocked(records)
    tailored = apply_rewrites(parsed, result, posting_text=posting_text)

    options = assembly_options(parsed, options)
    asked = _asked_keys(posting_text) if options.bold_asked or options.select_to_fit else ()
    if options.bold_asked:
        options = options.model_copy(update={"emphasis": asked})

    try:
        if options.select_to_fit:
            # What goes on one page is what is stored: `parsed_json` below is
            # the parsed form of what was rendered.
            page = select_for_one_page(
                tailored, projects, options, asked=asked, render=render_resume
            )
            tailored, projects, rendered = page.resume, page.projects, page.rendered
        else:
            rendered = render_resume(tailored, projects, options)
    except Exception as exc:  # noqa: BLE001 - a render failure must not fail the run
        log.warning("tailored_render_failed", error=type(exc).__name__)
        return None
    # LaTeX is a subprocess of a second or so; the worker's heartbeat runs on.
    finished = await asyncio.to_thread(finish, tailored, projects, options, rendered)
    pdf = finished.pdf
    if rendered.note:
        log.info("tailored_resume_styled", pages=rendered.pages, note=rendered.note)

    version = await _next_version(session, candidate_id)
    name = resume_file_name(
        tailored.contact.name, await job_name(session, posting_id) or job, date.today()
    )
    key = resume_key(str(candidate_id), version, name)

    try:
        key = get_storage().put_new(key, pdf)
    except Exception as exc:  # noqa: BLE001 - same reasoning as the render
        log.warning("tailored_store_failed", error=type(exc).__name__)
        return None

    # Beside the résumé's own fields and not one of them: `ParsedResume`
    # ignores a key it does not know. It is how apply tells a document the
    # batch prepared under one mode from one prepared under the other
    # (`cache.mode_of`); the cache key says the same and cannot be read back.
    stored_json = tailored.model_dump(mode="json")
    stored_json["grounding"] = [record.model_dump(mode="json") for record in records]
    stored_json["verified_pdf_sha256"] = hashlib.sha256(pdf).hexdigest()
    stored_json[MODE_STAMP] = str(mode)
    stored_json[UNVERIFIED_STAMP] = result.unverified
    # From the page as rendered: one page can leave a project off.
    stored_json.update(
        order_stamp(titles_shown(parsed, result.project_order, tailored), order_note)
    )
    # The same, for how it was set: the face, the sizes fitting chose, and
    # why, so the review screen can say a résumé was tightened to fit.
    stored_json[STYLE_STAMP] = {**rendered.stamp(), "pages": finished.pages}
    stored_json.update(finished.stamps())
    stored_json.update(layout_stamps(options.layout, picked=False))
    if source_resume_id is not None:
        stored_json[REVIEW_BASIS_KEY] = ReviewBasis(
            source_resume_id=source_resume_id,
            guard="on" if guard_enforced(None) else "off",
        ).model_dump(mode="json")

    resume = Resume(
        candidate_id=candidate_id,
        version=version,
        storage_ref=key,
        # The parsed form of what was rendered, so a later tailoring pass reads
        # the tailored text rather than re-deriving it from the PDF.
        parsed_json=stored_json,
        is_default=False,
        # Written only on the miss that produced this row. Left NULL when the
        # caller had nothing safe to key on, which keeps it out of every future
        # lookup rather than making it reusable by accident.
        # A provider outage produced a reviewable fallback, not a completed
        # tailoring. Leave it uncached so a later attempt can recover.
        tailored_key=None if unanswered(result) else tailored_key,
        # Independent of the key above: `tailored_key` decides reuse and is a
        # digest, this answers "which job was this written for" and is
        # readable. A posting with no content hash is uncacheable but still
        # perfectly nameable, so this is set even when the key is not.
        tailored_for_posting_id=posting_id,
        # Read off the provider *after* the rewrites, so a run that fell back to
        # the local model records the model that answered rather than the one
        # that was asked. Left NULL when the caller did not say: unrecorded is
        # an honest answer, a guessed model name is not.
        tailored_by=answered_by,
    )
    session.add(resume)
    await session.flush()

    log.info(
        "tailored_resume_published",
        resume_id=str(resume.id),
        version=version,
        bytes=len(pdf),
        rewritten=result.changed_count,
        tailored_by=answered_by,
    )
    return resume


#: The letter's stylesheet in the default face (`style.letter_css`).
LETTER_CSS = letter_css(ResumeFont.DEFAULT)


def render_cover_letter(text: str, *, font: ResumeFont | None = None) -> bytes:
    """The letter as a PDF, laid out one paragraph per blank-line block.

    Set in the résumé's face (`RESUME_FONT` unless `font` names one), and in
    the default face when that one is not installed, as the résumé is.
    """
    from weasyprint import CSS, HTML

    chosen = font if font is not None else get_settings().resume_font
    paragraphs = [block.strip() for block in re.split(r"\n\s*\n", text) if block.strip()]
    body = "\n".join(
        # Single newlines inside a block are the letter's own line breaks —
        # a signature block is three lines and one paragraph.
        "<p>" + "<br/>".join(html.escape(line) for line in block.splitlines()) + "</p>"
        for block in paragraphs
    )
    document = HTML(string=f"<body>{body}</body>")
    css = letter_css(chosen)
    pdf = bytes(document.write_pdf(stylesheets=[CSS(string=css)]))
    if not uses_face(pdf, chosen):
        log.warning("cover_letter_face_unavailable", font=str(chosen))
        css = LETTER_CSS
        pdf = bytes(document.write_pdf(stylesheets=[CSS(string=css)]))
    unkerned = unkerned_css(pdf)
    if not unkerned:
        return pdf
    return bytes(document.write_pdf(stylesheets=[CSS(string=css + unkerned)]))


def publish_cover_letter(
    text: str, *, application_id: str, contact: Contact | None = None
) -> str | None:
    """Store the letter and return its storage ref, or None if it could not be.

    Two formats, and the fallback is the point. The PDF is what gets uploaded
    when the employer offers "Attach"; the `.txt` is what survives a machine
    without Pango, where WeasyPrint raises. A form that offers a textarea
    needs neither — the text goes straight into the field — so losing the
    render must not lose the letter.

    In a LaTeX look (`pdf_style.py`) it goes under the name and contact line
    of its résumé, `contact`, and is set the standard way when that fails.

    Returns None only when storage itself failed, which is the one case where
    there is nothing to point `Application.cover_letter_ref` at.
    """
    storage = get_storage()

    try:
        pdf = letter_in_style(text, contact) or render_cover_letter(text)
    except Exception as exc:  # noqa: BLE001 - a render failure must not lose the letter
        log.warning("cover_letter_render_failed", error=type(exc).__name__)
        key = cover_letter_key(application_id, "cover-letter.txt")
        payload = text.encode("utf-8")
    else:
        key = cover_letter_key(application_id, "cover-letter.pdf")
        payload = pdf

    try:
        storage.put(key, payload)
    except Exception as exc:  # noqa: BLE001 - same reasoning as the render
        log.warning("cover_letter_store_failed", error=type(exc).__name__)
        return None

    log.info("cover_letter_published", key=key, bytes=len(payload))
    return key
