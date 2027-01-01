"""Application routes — create, list, get, review."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from apps.api.application_matches import jobs_for, matches_for
from apps.api.deps import SessionDep
from apps.api.errors import ApiError
from apps.api.resume_insights import application_insights, require_no_insight_hold
from apps.api.status_stream import stream
from packages.core import submissions
from packages.core.application_review import (
    APPROVED_PARTS,
    RERUN_KEY,
    file_fingerprint,
    fingerprint,
    shown_fingerprint,
    with_resume,
)
from packages.core.completeness import missing_requirements
from packages.core.enums import ApplicationStatus, ErrorCode, FailureReason, LatexLook
from packages.core.job_link import saved_job
from packages.core.models import (
    Application,
    ApplicationEvent,
    AppliedPosting,
    Candidate,
    Posting,
    Profile,
    Resume,
    ResumeFindingAcknowledgment,
)
from packages.core.queue import enqueue
from packages.core.schemas import (
    ApplicationCreate,
    ApplicationEventOut,
    ApplicationListItem,
    ApplicationOut,
    ApplicationPacketOut,
    ApplicationResumeEdit,
    ApplicationResumeOut,
    ManualSubmission,
    NotSubmitted,
    OtpSubmission,
    PacketAnswer,
    PacketPosting,
    PacketQuestion,
    PacketResume,
    ReviewDecision,
    TailoringChoice,
    TailoringCompareRequest,
)
from packages.core.state import transition
from packages.core.storage import get_storage
from packages.crawler.leads import UNCHECKED_MESSAGE, is_unchecked_job
from packages.matching.dice_import import MANUAL_APPLICATION_MESSAGE, requires_manual_application
from packages.tailor.file_name import job_name
from packages.tailor.insights import (
    REVIEW_BASIS_KEY,
    ContradictionOut,
    FindingAcknowledgmentIn,
    ResumeInsightsOut,
    ReviewBasis,
)
from packages.tailor.latex_build import LatexFailed, LatexMissing, build_letter, latex_headers
from packages.tailor.parse import Contact

router = APIRouter(prefix="/applications", tags=["applications"])

APPLY_TASK_KIND = "apply"

#: The Finish page lists every such attempt, whatever its application's status.
UNCERTAIN_SEND = (
    "the last attempt to send this may have reached the employer, so check with "
    "them and choose “It was sent” or “It was not sent” on the Finish page first"
)
CHANGED_SINCE_SHOWN = (
    "This application changed since you opened it. Look it over again, then approve it."
)


def _announce() -> None:
    """Tell any connected dashboard to look now rather than at the next tick.

    Called **after** the commit, never before, and for the same reason
    `packages/core/notify.py` is: a stream told about a status change inside
    the transaction announces one that may still roll back. §15 records the
    doorbell learning this the hard way.

    It carries no payload. The watcher reads the committed event row itself,
    so this is latency and nothing else — delete every call and the dashboard
    is a second slower, not wrong. That is why it is safe to call from a
    handler that must not fail: there is nothing here to get wrong.
    """
    stream.wake()


async def _reject_dice_application(
    session: SessionDep, url: str, application: Application | None = None
) -> None:
    posting_id = application.posting_id if application is not None else None
    if not await requires_manual_application(session, url, posting_id):
        return
    if application is not None:
        if application.status in (
            ApplicationStatus.NEEDS_REVIEW.value,
            ApplicationStatus.NEEDS_OTP.value,
        ):
            await transition(session, application, ApplicationStatus.RUNNING)
        await transition(
            session,
            application,
            ApplicationStatus.FAILED,
            failure_reason=FailureReason.MANUAL_COMPLETION_REQUIRED,
            payload={"message": MANUAL_APPLICATION_MESSAGE},
        )
        await session.commit()
        _announce()
    raise ApiError(ErrorCode.INVALID_STATE, MANUAL_APPLICATION_MESSAGE)


async def _refuse_unchecked_lead(
    session: SessionDep, url: str, posting_id: uuid.UUID | None = None
) -> None:
    """No application and no tailoring for a job the employer has not confirmed."""
    if await is_unchecked_job(session, url, posting_id):
        raise ApiError(ErrorCode.INVALID_STATE, UNCHECKED_MESSAGE)


@router.post("", response_model=ApplicationOut, status_code=status.HTTP_201_CREATED)
async def create_application(body: ApplicationCreate, session: SessionDep) -> Application:
    await _reject_dice_application(session, body.url)
    await _refuse_unchecked_lead(session, body.url)
    candidate = await session.get(Candidate, body.candidate_id)
    if candidate is None:
        raise ApiError(ErrorCode.INVALID_REQUEST, "candidate_id does not exist")

    profile = await session.get(Profile, body.profile_id)
    if profile is None:
        raise ApiError(ErrorCode.INVALID_REQUEST, "profile_id does not exist")

    if profile.candidate_id != candidate.id:
        raise ApiError(ErrorCode.INVALID_REQUEST, "profile does not belong to candidate")

    await submissions.lock_candidate(session, candidate.id)
    existing = await submissions.find_existing(session, candidate.id, body.url)
    if existing is not None:
        raise ApiError(
            ErrorCode.DUPLICATE_APPLICATION,
            f"this job already has a {existing.state} submission record; "
            f"review application {existing.application_id} instead",
        )

    # `incomplete_candidate` is knowable here, so it is rejected here. An
    # application that provably cannot be completed is never created — no row,
    # no queued task, nothing to fail later.
    missing = missing_requirements(candidate, profile)
    if missing:
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            f"profile is incomplete, cannot apply: missing {', '.join(missing)}",
        )

    application = Application(
        candidate_id=body.candidate_id,
        profile_id=body.profile_id,
        # The stored job, when this link is one: its title, company and text
        # are what the owner is shown when they finish the form by hand.
        posting_id=job.id if (job := await saved_job(session, body.url)) else None,
        url=body.url,
        ats=body.ats,
        status=ApplicationStatus.QUEUED.value,
    )
    session.add(application)

    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        constraint = getattr(getattr(exc.orig, "__cause__", None), "constraint_name", None)
        if constraint == "uq_applications_candidate_url":
            raise ApiError(
                ErrorCode.DUPLICATE_APPLICATION,
                "an application for this candidate and url already exists",
            ) from exc
        raise

    session.add(
        ApplicationEvent(
            application_id=application.id,
            type="created",
            payload_json={"url": body.url, "ats": body.ats},
        )
    )
    # The row and its task commit together — a queued application always has a
    # task, and a task always has a row.
    await enqueue(session, APPLY_TASK_KIND, {"application_id": str(application.id)})

    await session.commit()
    _announce()
    await session.refresh(application)
    return application


@router.get("", response_model=list[ApplicationListItem])
async def list_applications(
    session: SessionDep,
    # `status` over the wire, `status_filter` in Python. The local name exists
    # only to avoid shadowing `fastapi.status`, imported above, and that is an
    # implementation detail no client should have to know.
    #
    # Before the alias the parameter was named `status_filter` all the way out
    # to the HTTP surface, so `?status=needs_review` bound to nothing and
    # FastAPI ignored it — the caller got *every* application and no error. On
    # a review queue that is the dangerous direction to be wrong in: the screen
    # fills with applications that were never parked for review, and the point
    # of the queue is that everything on it is waiting for a decision.
    status_filter: Annotated[ApplicationStatus | None, Query(alias="status")] = None,
) -> list[ApplicationListItem]:
    stmt = select(Application).order_by(Application.created_at.desc())
    if status_filter is not None:
        stmt = stmt.where(Application.status == status_filter.value)
    applications = (await session.scalars(stmt)).all()
    listed = [application.id for application in applications]
    matches = await matches_for(session, listed)
    jobs = await jobs_for(session, listed)
    return [
        ApplicationListItem.model_validate(application).model_copy(
            update={"match": matches.get(application.id), "job": jobs.get(application.id)}
        )
        for application in applications
    ]


@router.get("/{application_id}", response_model=ApplicationOut)
async def get_application(application_id: uuid.UUID, session: SessionDep) -> Application:
    application = await session.get(Application, application_id)
    if application is None:
        raise ApiError(ErrorCode.NOT_FOUND, "application not found")
    return application


@router.get("/{application_id}/events", response_model=list[ApplicationEventOut])
async def get_application_events(
    application_id: uuid.UUID, session: SessionDep
) -> list[ApplicationEvent]:
    application = await session.get(Application, application_id)
    if application is None:
        raise ApiError(ErrorCode.NOT_FOUND, "application not found")
    result = await session.scalars(
        select(ApplicationEvent)
        .where(ApplicationEvent.application_id == application_id)
        .order_by(ApplicationEvent.at)
    )
    return list(result.all())


@router.post("/{application_id}/review", response_model=ApplicationOut)
async def review_application(
    application_id: uuid.UUID, body: ReviewDecision, session: SessionDep
) -> Application:
    """Approve or reject a parked application.

    This is the approval gate. Nothing reaches an employer without passing
    through here (or through an explicit per-profile auto-submit above
    threshold). CLAUDE.md §2.3.

    The row is locked while it is decided. Read without a lock, two requests
    at once each saw `needs_review` before the other committed, and both went
    through: two runs queued for one application, or an approval and a
    rejection both accepted. With more than one worker, two runs of one
    application is the form sent twice. The second caller now waits, reads
    what the first left, and is told the application has moved on.
    """
    application = await session.get(Application, application_id)
    if application is None:
        raise ApiError(ErrorCode.NOT_FOUND, "application not found")
    # The worker's lock order, as `mark_submitted` keeps it: the candidate,
    # under which the ledger is read, then the row being decided.
    await submissions.lock_candidate(session, application.candidate_id)
    await session.refresh(application, with_for_update=True)

    if application.status != ApplicationStatus.NEEDS_REVIEW.value:
        raise ApiError(
            ErrorCode.INVALID_STATE,
            f"application is {application.status}, not needs_review",
        )

    if body.approve:
        await _reject_dice_application(session, application.url, application)
        await _refuse_unchecked_lead(session, application.url, application.posting_id)
        # The ledger as it is now, not what the park saved (defect #16). Only a
        # new run clears what a park saved, and a new run is what is being
        # refused, so a split that ended a conflict was refused for ever.
        blocker = await submissions.blocking(session, application)
        if blocker is not None:
            raise ApiError(
                ErrorCode.INVALID_STATE, await _cannot_approve(session, application, blocker)
            )

        # "Approve" does not say whether the last attempt arrived, and if it did
        # another run sends it twice. Only the owner's answer settles that.
        if await _may_have_been_sent(session, application):
            raise ApiError(ErrorCode.INVALID_STATE, f"cannot approve: {UNCERTAIN_SEND}")

        # The yes is to what the owner was shown. A tab opened before another
        # one changed the résumé, or before a run parked again, shows less than
        # what would be sent, so it has to be looked at again.
        if body.review_fingerprint != shown_fingerprint(
            application.review_json, application.tailored_resume_id
        ):
            raise ApiError(ErrorCode.INVALID_STATE, CHANGED_SINCE_SHOWN)

        await require_no_insight_hold(session, application)

        payload: dict[str, Any] = {"decision": "approve"}
        if body.note:
            payload["note"] = body.note

        # The approval has to be recorded on the application, not only as an
        # event: the resumed run re-enters the submit gate, and without this it
        # cannot tell an owner-approved run from a fresh one. With AUTO_SUBMIT
        # off — the shipped default — it would park again, and approving would
        # never submit anything.
        review = dict(application.review_json or {})
        review["owner_approved"] = True
        review.pop(RERUN_KEY, None)
        packet = review.get("packet")
        answers = body.answers
        if packet is not None:
            answers = {
                key: value for key, value in answers.items() if key in packet["answer_fields"]
            }
            approved_answers = {
                key: file_fingerprint(str(value))
                if key in packet["file_fields"]
                else fingerprint(value)
                for key, value in answers.items()
                if value not in (None, "")
            }
            review["approved_packet"] = {
                **{part: packet[part] for part in APPROVED_PARTS if part in packet},
                "answers": {**packet["answers"], **approved_answers},
            }
        # Answers the owner supplied get merged into the review record so the
        # worker can pick them up on resume.
        if answers:
            review["owner_answers"] = {**(review.get("owner_answers") or {}), **answers}
            payload["answered"] = sorted(answers)
        application.review_json = review

        await transition(session, application, ApplicationStatus.RUNNING, payload=payload)
        await enqueue(session, APPLY_TASK_KIND, {"application_id": str(application.id)})
    else:
        # "Rejected" reads as "never sent", which nobody can say of this one yet.
        if await _may_have_been_sent(session, application):
            raise ApiError(ErrorCode.INVALID_STATE, f"cannot reject: {UNCERTAIN_SEND}")
        await transition(
            session,
            application,
            ApplicationStatus.FAILED,
            failure_reason=FailureReason.REJECTED_AT_REVIEW,
            payload={"decision": "reject", "note": body.note} if body.note else None,
        )

    await session.commit()
    _announce()
    await session.refresh(application)
    return application


async def _may_have_been_sent(session: AsyncSession, application: Application) -> bool:
    fence = await session.get(AppliedPosting, application.id)
    return fence is not None and fence.state in ("attempting", "uncertain")


async def _cannot_approve(
    session: AsyncSession, application: Application, blocker: AppliedPosting
) -> str:
    """Why approving cannot send this application, and what to do instead."""
    if blocker.application_id == application.id:
        sent = await submissions.sent_through(session, blocker)
        return (
            "cannot approve: this job is already recorded as submitted, through "
            f"application {sent}; reject this application"
        )
    ways = "reject, or mark submitted if it was sent"
    if submissions.through_group(blocker, application.url):
        ways = "reject, mark submitted if it was sent, or split the posting out of the group"
    return (
        "cannot approve: job already has a submission record in "
        f"application {blocker.application_id}; ways out: {ways}"
    )


@router.post("/{application_id}/tailoring/compare", response_model=ApplicationOut)
async def compare_tailoring(
    application_id: uuid.UUID,
    session: SessionDep,
    body: TailoringCompareRequest | None = None,
) -> Application:
    """Tailor this posting with the local model and the cloud one, for a choice.

    On demand rather than on every application, and that is a §2.8 decision
    rather than a performance one: each remote side is another upload of the
    owner's résumé to a third party. Running both up front would double that on
    every application, including the ones rejected at review — so it happens
    when the owner asks, and the tailoring cache means asking twice sends
    nothing.

    Both sides are vetted by the fabrication guard before either is shown. A
    comparison offers each column as something the owner may choose and send;
    an unvetted draft presented that way is a fabricated bullet with a button
    under it.

    `cloud` names the remote half for this comparison only — it moves no
    setting and leaves real tailoring routed exactly as it was. Omitted, the
    remote half is whatever real tailoring would use.

    `clouds` names several, for "which of these should I use" rather than "is
    the cloud one better". Each name is another upload under §2.8, so a
    four-way comparison sends the résumé three times and the list has to be
    written out — there is deliberately no "every provider I have a key for".
    """
    application = await session.get(Application, application_id)
    if application is None:
        raise ApiError(ErrorCode.NOT_FOUND, "application not found")

    # Parked, not terminal. Re-tailoring something already submitted uploads the
    # résumé again to produce a document that cannot be sent.
    if application.status != ApplicationStatus.NEEDS_REVIEW.value:
        raise ApiError(
            ErrorCode.INVALID_STATE,
            f"application is {application.status}, not needs_review",
        )
    await _refuse_unchecked_lead(session, application.url, application.posting_id)

    profile = await session.get(Profile, application.profile_id)
    if profile is None:
        raise ApiError(ErrorCode.NOT_FOUND, "profile not found")

    posting = await session.get(Posting, application.posting_id) if application.posting_id else None
    if posting is None:
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            "this application has no posting on record, so there is no job description "
            "to tailor against",
        )

    from packages.tailor.compare import CannotCompare, compare_tailorings

    try:
        candidates = await compare_tailorings(
            session,
            profile=profile,
            posting=posting,
            cloud=(body.cloud if body else None),
            clouds=(body.clouds if body else None),
            targeted=(body.targeted if body else False),
        )
    except CannotCompare as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, str(exc)) from exc

    application.review_json = {
        **(application.review_json or {}),
        "tailoring_comparison": [candidate.as_dict() for candidate in candidates],
    }
    await session.commit()
    await session.refresh(application)
    return application


@router.post("/{application_id}/tailoring/select", response_model=ApplicationOut)
async def select_tailoring(
    application_id: uuid.UUID, body: TailoringChoice, session: SessionDep
) -> Application:
    """Send this one. Sets the résumé the apply run will upload.

    The id is checked against the stored comparison rather than merely against
    the candidate's résumés. This decides the file that reaches an employer, and
    the screen only ever offers two — accepting any id the candidate happens to
    own would be a wider door than the feature needs.
    """
    application = await session.get(Application, application_id, with_for_update=True)
    if application is None:
        raise ApiError(ErrorCode.NOT_FOUND, "application not found")
    if application.status != ApplicationStatus.NEEDS_REVIEW.value:
        raise ApiError(
            ErrorCode.INVALID_STATE, "résumé selection requires an application in review"
        )
    await _refuse_unchecked_lead(session, application.url, application.posting_id)

    review = application.review_json or {}
    offered = {
        candidate.get("resume_id")
        for candidate in review.get("tailoring_comparison") or []
        if candidate.get("resume_id")
    }
    if str(body.resume_id) not in offered:
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            "that résumé is not one of the compared versions for this application",
        )
    resume = await session.get(Resume, body.resume_id)
    if resume is None:
        raise ApiError(ErrorCode.NOT_FOUND, "compared résumé not found")
    review = with_resume(review, get_storage().path_for(resume.storage_ref))

    previous_tailored_resume_id = application.tailored_resume_id
    application.tailored_resume_id = body.resume_id
    # Pinned for the same reason an owner's edit is: approving re-enters
    # `_tailor` from the top, which reattaches whatever the router's default
    # provider produces or has cached. Choosing the cloud column and approving
    # used to send the local one — the choice was recorded on this row and then
    # quietly overwritten on the resumed run, with nothing on the screen to say
    # so. `apply_job._tailor` reads this and keeps the owner's choice.
    application.review_json = {
        **review,
        "resume_diff": _stale_diff(review, "comparison"),
        "resume_pinned": {"resume_id": str(body.resume_id), "source": "comparison"},
    }
    session.add(
        ApplicationEvent(
            application_id=application.id,
            type="tailoring_selected",
            payload_json={
                "resume_id": str(body.resume_id),
                "previous_tailored_resume_id": (
                    str(previous_tailored_resume_id) if previous_tailored_resume_id else None
                ),
            },
        )
    )
    await session.commit()
    await session.refresh(application)
    return application


def _stale_diff(review: dict[str, Any], source: str) -> dict[str, Any]:
    """The stored tailoring diff, marked as no longer describing the attached file.

    Kept rather than cleared. It is still the honest account of what tailoring
    did to the document the owner's version was derived from, and deleting it
    would lose the guard's refusal count — the one number that says whether the
    model kept trying to invent. What it must not do is go on looking like a
    description of the file about to be uploaded.

    Marked with no diff stored too, as the resumed run marks it: the mark is
    what has the screen compare the attached file with the original.
    """
    return {**(review.get("resume_diff") or {}), "owner_pinned": source}


async def _attached_resume(session: AsyncSession, application: Application) -> Resume | None:
    """The résumé this application will actually upload.

    The tailored one when tailoring has run, otherwise the profile's base —
    the same rule `apply_job._resume_path` applies when it picks the file. It
    has to be the same rule: the review screen exists to show the owner the
    document that is going to be sent, and a screen deciding that differently
    from the uploader is the defect CLAUDE.md §15 records.
    """
    if application.tailored_resume_id is not None:
        resume = await session.get(Resume, application.tailored_resume_id)
        if resume is not None:
            return resume

    profile = await session.get(Profile, application.profile_id)
    if profile is None or profile.base_resume_id is None:
        return None
    return await session.get(Resume, profile.base_resume_id)


@router.get("/{application_id}/cover-letter/latex-pdf")
async def download_cover_letter_latex_pdf(
    application_id: uuid.UUID, session: SessionDep, look: LatexLook = LatexLook.BLUE
) -> Response:
    """This application's letter as a PDF built by LaTeX on this machine.

    The words are the letter's as the guard passed them, under the name and
    contact line of the résumé it goes with. Nothing is stored, and the file
    the application uploads does not change.
    """
    application = await session.get(Application, application_id)
    if application is None:
        raise ApiError(ErrorCode.NOT_FOUND, "application not found")
    letter = (application.review_json or {}).get("cover_letter") or {}
    text = letter.get("text")
    if not letter.get("accepted") or not text:
        raise ApiError(ErrorCode.NOT_FOUND, "this application has no cover letter")
    resume = await _attached_resume(session, application)
    contact = Contact.model_validate(
        ((resume.parsed_json if resume else None) or {}).get("contact") or {}
    )
    try:
        built = await asyncio.to_thread(build_letter, text, contact, look)
    except (LatexMissing, LatexFailed) as exc:
        raise ApiError(ErrorCode.INVALID_REQUEST, str(exc)) from exc
    return Response(
        content=built.pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="cover_letter_latex_{look}.pdf"',
            **latex_headers(built),
        },
    )


@router.get("/{application_id}/resume", response_model=ApplicationResumeOut)
async def get_application_resume(
    application_id: uuid.UUID, session: SessionDep
) -> ApplicationResumeOut:
    """The résumé this application will upload, as the parser reads it.

    One definition of "which résumé", shared by every caller. A client that
    worked it out for itself would eventually disagree with the uploader, and
    that disagreement is invisible until an employer receives the wrong file.
    """
    application = await session.get(Application, application_id)
    if application is None:
        raise ApiError(ErrorCode.NOT_FOUND, "application not found")

    resume = await _attached_resume(session, application)
    if resume is None:
        raise ApiError(
            ErrorCode.NOT_FOUND,
            "this application has no résumé attached — set a base résumé on the profile",
        )

    parsed = resume.parsed_json or {}
    return ApplicationResumeOut(
        application_id=application.id,
        resume_id=resume.id,
        version=resume.version,
        is_tailored=application.tailored_resume_id == resume.id,
        editable=application.status == ApplicationStatus.NEEDS_REVIEW.value,
        contact=parsed.get("contact") or {},
        sections=parsed.get("sections") or {},
    )


@router.get("/{application_id}/resume/insights", response_model=ResumeInsightsOut)
async def get_resume_insights(
    application_id: uuid.UUID,
    session: SessionDep,
    version_id: uuid.UUID | None = None,
) -> ResumeInsightsOut:
    application = await session.get(Application, application_id)
    if application is None:
        raise ApiError(ErrorCode.NOT_FOUND, "application not found")
    return await application_insights(session, application, version_id)


@router.post(
    "/{application_id}/resume/insights/acknowledgments",
    response_model=ContradictionOut,
    status_code=status.HTTP_201_CREATED,
    responses={200: {"model": ContradictionOut}},
)
async def acknowledge_resume_finding(
    application_id: uuid.UUID,
    body: FindingAcknowledgmentIn,
    response: Response,
    session: SessionDep,
) -> ContradictionOut:
    application = await session.get(Application, application_id, with_for_update=True)
    if application is None:
        raise ApiError(ErrorCode.NOT_FOUND, "application not found")
    if body.tailored_version_id != application.tailored_resume_id:
        raise ApiError(
            ErrorCode.INVALID_STATE, "acknowledge a finding on the current tailored résumé"
        )
    await session.get(Resume, body.tailored_version_id, with_for_update=True)
    insights = await application_insights(session, application)
    finding = next(
        (item for item in insights.contradictions if item.id == str(body.finding_id)), None
    )
    if finding is None:
        raise ApiError(
            ErrorCode.INVALID_REQUEST, "finding was not found in the current résumé insights"
        )
    if finding.kind == "profile_mismatch":
        raise ApiError(
            ErrorCode.INVALID_STATE,
            "Correct the résumé or the profile before approval. "
            "Protected profile mismatches cannot be acknowledged.",
        )
    if finding.severity != "blocking":
        raise ApiError(ErrorCode.INVALID_STATE, "only blocking résumé findings can be acknowledged")
    if finding.acknowledged_at is not None:
        response.status_code = status.HTTP_200_OK
        return finding

    row = await session.scalar(
        select(ResumeFindingAcknowledgment).where(
            ResumeFindingAcknowledgment.tailored_version_id == insights.tailored_version_id,
            ResumeFindingAcknowledgment.finding_id == finding.id,
        )
    )
    if row is None:
        row = ResumeFindingAcknowledgment(
            application_id=application.id,
            tailored_version_id=insights.tailored_version_id,
            finding_id=finding.id,
            insight_version=insights.insight_version,
        )
        session.add(row)
    else:
        row.application_id = application.id
        row.insight_version = insights.insight_version
        row.acknowledged_at = datetime.now(UTC)
    await session.flush()
    finding.acknowledged_at = row.acknowledged_at
    await session.commit()
    return finding


@router.post("/{application_id}/resume/edit", response_model=ApplicationOut)
async def edit_application_resume(
    application_id: uuid.UUID, body: ApplicationResumeEdit, session: SessionDep
) -> Application:
    """Edit the résumé this application is about to send, before approving it.

    The review screen already showed the attached document; it could not change
    it. So the owner's only options for a tailored bullet that read wrong were
    to reject the application or to send it anyway — and editing the *base* on
    the résumés page would not touch a document already tailored for this
    posting.

    Scoped to this application by design. The edit lands on
    `tailored_resume_id`, not on the profile, because on this screen the subject
    is one employer: adopting one posting's phrasing as the base for every
    future application is not what "fix this line" means. `adopt` opts into the
    wider change when the owner does mean it, and then only for this
    application's profile — another profile on the same base keeps it.

    **The edit is pinned.** Approving resumes the pipeline, which re-enters
    `_tailor` from the top and would otherwise re-attach a machine-tailored
    résumé over the owner's edit — the edit would be visible on this screen and
    absent from the file the employer received. `resume_pinned` in the review
    record is what stops that; `apply_job._tailor` reads it.

    Parked only. A `running` application is mid-fill in a browser and an
    already-`submitted` one has sent its file; editing either would change a
    screen without changing anything an employer sees.
    """
    application = await session.get(Application, application_id, with_for_update=True)
    if application is None:
        raise ApiError(ErrorCode.NOT_FOUND, "application not found")

    if application.status != ApplicationStatus.NEEDS_REVIEW.value:
        raise ApiError(
            ErrorCode.INVALID_STATE,
            f"application is {application.status}, not needs_review",
        )

    source = await _attached_resume(session, application)
    if source is None:
        raise ApiError(
            ErrorCode.INVALID_REQUEST,
            "this application has no résumé attached, so there is nothing to edit — "
            "set a base résumé on the profile first",
        )
    if body.built_on is not None and body.built_on != source.id:
        raise ApiError(
            ErrorCode.INVALID_STATE,
            "another résumé is attached to this application now — read it again before editing",
        )

    from packages.tailor.parse import Contact
    from packages.tailor.revise import ReviseError, guard_edit, save_edit

    if body.guard:
        try:
            guard_edit(source, body.sections)
        except ReviseError as exc:
            raise ApiError(ErrorCode.INVALID_REQUEST, str(exc)) from exc

    try:
        resume = await save_edit(
            session,
            source,
            contact=Contact.model_validate(
                {
                    **((source.parsed_json or {}).get("contact") or {}),
                    **body.contact.model_dump(exclude_unset=True),
                }
                if body.keep_contact
                else body.contact.model_dump()
            ),
            sections=body.sections,
        )
    except ReviseError as exc:
        code = ErrorCode.INTERNAL_ERROR if exc.internal else ErrorCode.INVALID_REQUEST
        raise ApiError(code, str(exc)) from exc

    profile = await session.get(Profile, application.profile_id)
    # A profile with no base has nothing to move, and the answer has to say so.
    adopted = body.adopt and profile is not None and profile.base_resume_id is not None
    if adopted and profile is not None:
        # Only this application's profile moves. The edited document can be one
        # tailored for this posting, so another profile on the same base keeps it.
        profile.base_resume_id = resume.id

    basis_data = (source.parsed_json or {}).get(REVIEW_BASIS_KEY)
    previous_basis = ReviewBasis.model_validate(basis_data) if basis_data else None
    base_id = previous_basis.source_resume_id if previous_basis else source.id
    rewrite_id = previous_basis.rewrite_resume_id if previous_basis else None
    if application.tailored_resume_id == source.id and (
        previous_basis is None or previous_basis.origin == "rewrite"
    ):
        rewrite_id = source.id
    basis = ReviewBasis(
        source_resume_id=base_id,
        guard=previous_basis.guard if previous_basis else ("on" if body.guard else "off"),
        origin="owner_edit",
        rewrite_resume_id=rewrite_id,
    )
    resume.parsed_json = {
        **(resume.parsed_json or {}),
        REVIEW_BASIS_KEY: basis.model_dump(mode="json"),
    }
    previous_tailored_resume_id = application.tailored_resume_id
    application.tailored_resume_id = resume.id
    review = with_resume(application.review_json or {}, get_storage().path_for(resume.storage_ref))
    application.review_json = {
        **review,
        # Marked now, not only when the resumed run rewrites this record. The
        # owner is looking at the diff on this screen the moment they save, and
        # from that moment it describes the document this edit came *from*
        # rather than the one that will be uploaded. An unmarked diff here is a
        # review screen describing a file nobody is sending — §15, in miniature.
        "resume_diff": _stale_diff(review, "owner_edit"),
        # Read by `apply_job._tailor` on the resumed run. Without it the owner's
        # edit is overwritten by re-tailoring and never reaches the employer.
        "resume_pinned": {
            "resume_id": str(resume.id),
            "source": "owner_edit",
            "from_resume_id": str(source.id),
            "from_version": source.version,
            "version": resume.version,
            "adopted": adopted,
        },
    }
    session.add(
        ApplicationEvent(
            application_id=application.id,
            type="resume_edited",
            payload_json={
                "resume_id": str(resume.id),
                "from_resume_id": str(source.id),
                "previous_tailored_resume_id": (
                    str(previous_tailored_resume_id) if previous_tailored_resume_id else None
                ),
                "adopted": adopted,
            },
        )
    )

    await session.commit()
    await session.refresh(application)
    return application


@router.post("/{application_id}/otp", response_model=ApplicationOut)
async def submit_otp(
    application_id: uuid.UUID, body: OtpSubmission, session: SessionDep
) -> Application:
    """Supply a verification code to an application parked at `needs_otp`.

    Without this the state machine has a dead end: a run that hits an OTP
    challenge parks and can never resume.

    The code is stored on the application for the worker to consume and is
    deliberately kept out of the event payload, which is append-only.

    Locked while it is decided, as a review is: a code sent twice at once
    queued two runs.
    """
    application = await session.get(Application, application_id, with_for_update=True)
    if application is None:
        raise ApiError(ErrorCode.NOT_FOUND, "application not found")

    if application.status != ApplicationStatus.NEEDS_OTP.value:
        raise ApiError(
            ErrorCode.INVALID_STATE,
            f"application is {application.status}, not needs_otp",
        )

    await _reject_dice_application(session, application.url, application)
    application.review_json = {**(application.review_json or {}), "otp": body.code}

    await transition(
        session,
        application,
        ApplicationStatus.RUNNING,
        payload={"otp_supplied": True},
    )
    await enqueue(session, APPLY_TASK_KIND, {"application_id": str(application.id)})

    await session.commit()
    _announce()
    await session.refresh(application)
    return application


#: How much of the job description the handoff screen carries. The full text
#: stays on the posting record; this is what a person reads before deciding
#: they recognize the job.
DESCRIPTION_PREVIEW_CHARS = 4000


@router.get("/{application_id}/packet", response_model=ApplicationPacketOut)
async def application_packet(
    application_id: uuid.UUID, session: SessionDep
) -> ApplicationPacketOut:
    """Everything needed to finish this application by hand.

    Every ATS this project supports mounts a captcha at the fill stage, and
    §2.5 rules out working around one, so submission is the owner's step. The
    run still did the expensive parts — it found the posting, scored it,
    tailored the résumé, and answered the form — and this is where that work
    is handed over: the posting to confirm, the file to upload, the answers to
    copy in the employer's own wording, and the questions nobody could answer.
    """
    application = await session.get(Application, application_id)
    if application is None:
        raise ApiError(ErrorCode.NOT_FOUND, "application not found")

    review = application.review_json or {}

    posting_out: PacketPosting | None = None
    # By link too: an application made before jobs were linked has no id.
    posting = await saved_job(session, application.url, application.posting_id)
    if posting is not None:
        job = await job_name(session, posting.id)
        posting_out = PacketPosting(
            id=posting.id,
            title=posting.title,
            company=job.company if job else None,
            location=posting.location,
            url=posting.url,
            description=(posting.description_raw or "")[:DESCRIPTION_PREVIEW_CHARS] or None,
        )

    resume_out = await _packet_resume(session, application, review, posting)

    # `value` is None for file uploads and anything the adapter redacted, and
    # a blank row on the handoff screen is worse than no row.
    answers = [
        PacketAnswer(question=field["label"], value=str(field["value"]))
        for field in review.get("filled") or []
        if field.get("label") and field.get("value") is not None
    ]

    unanswered = [
        PacketQuestion(
            question=item["question"],
            kind=item.get("kind"),
            required=bool(item.get("required")),
        )
        for item in review.get("unanswered") or []
        if item.get("question")
    ]

    screenshot_ref = review.get("screenshot_ref")
    screenshot_path = None
    if screenshot_ref:
        path = get_storage().path_for(screenshot_ref)
        screenshot_path = str(path) if path.is_file() else None

    return ApplicationPacketOut(
        application_id=application.id,
        status=application.status,
        failure_reason=application.failure_reason,
        ats=application.ats,
        apply_url=application.url,
        posting=posting_out,
        resume=resume_out,
        answers=answers,
        unanswered=unanswered,
        screenshot_path=screenshot_path,
        ready_to_submit=bool(screenshot_ref)
        and not any(question.required for question in unanswered),
    )


async def _packet_resume(
    session: AsyncSession,
    application: Application,
    review: dict[str, object],
    posting: Posting | None,
) -> PacketResume | None:
    """The document to upload — tailored if one was rendered, base otherwise.

    Falling back to the base résumé matters more than it looks. Tailoring is
    an enhancement that is allowed to fail, and when it does the owner still
    needs a file; handing back nothing would turn a degraded run into a
    useless one. `is_tailored` says which they got.

    A version the owner wrote for this job in the Resume Studio comes before
    the base résumé: it is the one they made for it.
    """
    diff = review.get("resume_diff") or {}
    resume_id = application.tailored_resume_id
    if resume_id is None and posting is not None:
        resume_id = await session.scalar(
            select(Resume.id)
            .where(
                Resume.candidate_id == application.candidate_id,
                Resume.tailored_for_posting_id == posting.id,
            )
            .order_by(Resume.version.desc())
            .limit(1)
        )
    is_tailored = resume_id is not None

    if resume_id is None:
        profile = await session.get(Profile, application.profile_id)
        if profile is None or profile.base_resume_id is None:
            return None
        resume_id = profile.base_resume_id

    resume = await session.get(Resume, resume_id)
    if resume is None:
        return None

    return PacketResume(
        resume_id=resume.id,
        download_path=f"/resumes/{resume.id}/file",
        is_tailored=is_tailored,
        rewritten_bullets=int(diff.get("changed", 0)) if isinstance(diff, dict) else 0,
        rejected_rewrites=int(diff.get("rejected", 0)) if isinstance(diff, dict) else 0,
    )


@router.post("/{application_id}/submitted", response_model=ApplicationOut)
async def mark_submitted(
    application_id: uuid.UUID, body: ManualSubmission, session: SessionDep
) -> Application:
    """Record that the owner submitted this application by hand.

    The end of the path §2.5 forces. Every supported ATS mounts a captcha on
    the apply form, this project will not work around one, so the last click
    is the owner's — and until now there was nowhere to put the fact that they
    made it. A finished application sat on the board as `needs_review` or
    `failed[manual_completion_required]` forever, which makes the pipeline
    lie and makes the funnel report meaningless.

    This is the only route that may move a terminal row, and only to
    `submitted`. The worker cannot reach it, so redelivery still cannot
    resurrect anything — a person saying "I sent this myself" is a different
    thing from a retry.
    """
    application = await session.get(Application, application_id)
    if application is None:
        raise ApiError(ErrorCode.NOT_FOUND, "application not found")

    # Same lock order as the worker: candidate, then application. Otherwise
    # flushing the status before acquiring the candidate lock can deadlock.
    await submissions.lock_candidate(session, application.candidate_id)
    await session.refresh(application, with_for_update=True)

    if application.status == ApplicationStatus.SUBMITTED.value:
        # Already recorded. Idempotent rather than an error: at a hundred a
        # day the owner will double-tap, and a queue that punishes that is a
        # queue that gets used slowly.
        await submissions.record_manual(session, application)
        await session.commit()
        return application

    # Fence the job so automated workers will not submit it again (defect #16).
    fence = await submissions.record_manual(session, application)

    await transition(
        session,
        application,
        ApplicationStatus.SUBMITTED,
        payload={
            "by": "owner",
            "note": body.note,
            # Kept because it says *why* this needed a person: a captcha, an
            # unsupported site, a question nobody could answer.
            "was": application.status,
            "failure_reason": application.failure_reason,
            "confirmed_fence_application_id": str(fence.application_id),
        },
    )
    # The reason it could not be automated is history now, not current state.
    application.failure_reason = None
    await session.commit()
    _announce()
    await session.refresh(application)
    return application


@router.post("/{application_id}/not-submitted", response_model=ApplicationOut)
async def mark_not_submitted(
    application_id: uuid.UUID, body: NotSubmitted, session: SessionDep
) -> Application:
    """Record that the employer did not receive this application.

    The other answer to an attempt nobody could vouch for (`/submitted` is
    the first), given after checking with the employer. It removes the
    application's ledger row, which otherwise blocks the job for good, and
    keeps it in a `note` event (`submissions.forget_unsent`). The status is
    left as it is: a failed application stays failed, a parked one stays
    parked and can then be approved, which is refused until this is said.

    Not an MCP tool, and refused while a run is in progress: the click it
    would be undoing may be happening.
    """
    application = await session.get(Application, application_id)
    if application is None:
        raise ApiError(ErrorCode.NOT_FOUND, "application not found")

    # Same lock order as the worker and `mark_submitted`: candidate, then row.
    await submissions.lock_candidate(session, application.candidate_id)
    await session.refresh(application, with_for_update=True)

    if application.status == ApplicationStatus.RUNNING.value:
        raise ApiError(
            ErrorCode.INVALID_STATE,
            "a run is in progress for this application; wait for it to park or finish",
        )
    row = await session.get(AppliedPosting, application.id)
    if row is None:
        raise ApiError(ErrorCode.INVALID_STATE, "no attempt to send this application is recorded")
    if row.state == "submitted" or application.status == ApplicationStatus.SUBMITTED.value:
        raise ApiError(
            ErrorCode.INVALID_STATE,
            "this application is recorded as submitted; nothing unconfirmed is left to settle",
        )

    await submissions.forget_unsent(session, row, note=body.note)
    if application.review_json:
        review = dict(application.review_json)
        if review.pop("submission_uncertain", None):
            # The reason asked the question that has just been answered.
            review.pop("reason", None)
        review.pop("attempted_at", None)
        application.review_json = review
    await session.commit()
    await session.refresh(application)
    return application


@router.get("/queue/manual", response_model=list[ApplicationPacketOut])
async def manual_queue(
    session: SessionDep,
    limit: int = Query(default=25, ge=1, le=100),
) -> list[ApplicationPacketOut]:
    """Everything waiting on the owner, as complete handoff packets.

    One request rather than one per application. At a hundred a day the round
    trips are the difference between a queue that flows and one that stutters,
    and every packet is needed anyway the moment its card is shown.
    """
    stmt = (
        select(Application)
        .where(
            Application.status.in_(
                [ApplicationStatus.NEEDS_REVIEW.value, ApplicationStatus.FAILED.value]
            )
        )
        .order_by(Application.updated_at.asc())
        .limit(limit)
    )
    waiting = (await session.scalars(stmt)).all()

    packets: list[ApplicationPacketOut] = []
    for application in waiting:
        # A failed application only belongs here if a person could finish it.
        if (
            application.status == ApplicationStatus.FAILED.value
            and application.failure_reason != FailureReason.MANUAL_COMPLETION_REQUIRED.value
        ):
            continue
        packets.append(await application_packet(application.id, session))
    return packets
