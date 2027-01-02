"""The apply pipeline.

parse_posting → enumerate_fields → fill → screenshot → (approval) → submit.

The shape of the run is fixed by two rules:

- Nothing submits without approval unless AUTO_SUBMIT is on *and* the profile
  opts in above its match threshold (CLAUDE.md §2.3).
- Any required question the agent cannot answer parks the application at
  `needs_review` carrying the question's exact text (CLAUDE.md §2.4).

Submission ledger (defect #16):
`_submit` commits partway through the handler because external side effects
(clicking Submit on an employer's ATS) cannot be atomically rolled back by a
database transaction. Commits in `_submit` commit everything the session did
before them. That is acceptable here: sessions use expire_on_commit=False,
and making the submission fence durable before and immediately after the click
is the only way to prevent duplicate submissions on retries or crashes.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
from typing import Any
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from apps.worker.browser import browser_page
from packages.ats.answers import VERBATIM_KEYS, asks_for_cover_letter, build_answers
from packages.ats.base import (
    FillReport,
    ManualCompletionRequired,
    ParsedPosting,
    PostingGone,
    Question,
    QuestionKind,
    SiteError,
    UnsupportedSiteError,
)
from packages.ats.navigate import open_application, over_https, verify_application_destination
from packages.ats.registry import adapter_for
from packages.ats.screen import ScreenReport, screen
from packages.career.contracts import CALENDAR_TZ
from packages.core import submissions
from packages.core.application_review import (
    RERUN_KEY,
    file_fingerprint,
    fingerprint,
    job_text_fingerprint,
    why_approve_again,
)
from packages.core.config import get_settings
from packages.core.enums import ApplicationStatus, FailureReason, TailorMode
from packages.core.job_text import closing_times
from packages.core.models import (
    Application,
    ApplicationEvent,
    AppliedPosting,
    Candidate,
    Company,
    Match,
    Posting,
    Profile,
    Project,
    Resume,
)
from packages.core.models_jobs import PostingVersion
from packages.core.queue import ClaimedTask, enqueue
from packages.core.state import WorkClaim, begin_work, transition
from packages.core.storage import get_storage, receipt_key
from packages.core.submission_identity import submission_key_v1
from packages.core.worker_controls import load_worker_controls
from packages.crawler.leads import UNCHECKED_MESSAGE, is_unchecked_job
from packages.inbox.alias import AliasError, reply_address
from packages.llm import router as llm_router
from packages.llm.timing import capture_usage
from packages.matching.dice_import import MANUAL_APPLICATION_MESSAGE, requires_manual_application
from packages.matching.embed import get_embedder
from packages.matching.manual_import import UNSUPPORTED_SITE_MESSAGE, is_hand_added
from packages.matching.pick_resume import choose_base_resume
from packages.tailor.bullets import tailorable_bullets
from packages.tailor.cache import (
    MODE_STAMP,
    UNVERIFIED_STAMP,
    find_cached,
    mode_of,
    order_told,
    tailoring_key,
)
from packages.tailor.file_name import JobName
from packages.tailor.guard_switch import keeps_guard
from packages.tailor.insights import REVIEW_BASIS_KEY
from packages.tailor.project_selection import saved_projects_for
from packages.tailor.publish import GroundingBlocked
from packages.tailor.readiness import assess

log = structlog.get_logger(__name__)

APPLY_TASK_KIND = "apply"


async def _match_score(session: AsyncSession, application: Application) -> float | None:
    """This profile's score for the posting, or None if it was never scored.

    An application created straight from a URL has no posting attached, so
    there is nothing to have scored. Callers must treat None as "did not clear
    the threshold" rather than substituting a default.
    """
    if application.posting_id is None:
        return None
    score = await session.scalar(
        select(Match.score).where(
            Match.profile_id == application.profile_id,
            Match.posting_id == application.posting_id,
        )
    )
    return float(score) if score is not None else None


class TaskPayloadError(Exception):
    """The task payload does not name a workable application."""


async def handle_apply(session: AsyncSession, claimed: ClaimedTask) -> None:
    """Run one apply task. Caller holds the lease and owns the transaction.

    Idempotent: safe to run again after a crash at any point.
    """
    raw_id = claimed.task.payload_json.get("application_id")
    if not raw_id:
        raise TaskPayloadError("payload has no application_id")

    application = await session.get(Application, raw_id)
    if application is None:
        raise TaskPayloadError(f"application {raw_id} does not exist")

    if claimed.reclaimed:
        log.info(
            "reclaimed_expired_lease",
            application_id=str(application.id),
            previous_owner=claimed.previous_owner,
            own_lease=claimed.reclaimed_from_self,
            attempts=claimed.task.attempts,
        )

    if application.status in (
        ApplicationStatus.NEEDS_REVIEW.value,
        ApplicationStatus.NEEDS_OTP.value,
    ):
        # The owner's answer makes it `running` and then queues a run, so this
        # task is from before: its run parked, and it died before completing.
        # Running it again would undo the park, and could send with no new yes.
        log.info("application_waits_for_the_owner", application_id=str(application.id))
        return

    claim = await begin_work(session, application)

    if claim is WorkClaim.ALREADY_DONE:
        log.info(
            "application_already_terminal",
            application_id=str(application.id),
            status=application.status,
        )
        return

    if claim is WorkClaim.RESUMED:
        log.info("resuming_abandoned_run", application_id=str(application.id))

    candidate = await session.get(Candidate, application.candidate_id)
    profile = await session.get(Profile, application.profile_id)
    if candidate is None or profile is None:  # pragma: no cover - FK guarantees
        raise TaskPayloadError("application is missing its candidate or profile")

    try:
        await _run_pipeline(session, application, candidate, profile)
    except UnsupportedSiteError as exc:
        if await is_hand_added(session, application.url, application.posting_id):
            # The owner chose this job, so it waits for them to finish it.
            await _fail(
                session,
                application,
                FailureReason.MANUAL_COMPLETION_REQUIRED,
                f"{UNSUPPORTED_SITE_MESSAGE} ({exc})",
            )
        else:
            await _fail(session, application, FailureReason.UNSUPPORTED_SITE, str(exc))
    except PostingGone as exc:
        # A board that redirects away from a posting it no longer carries. The
        # HTTP check below only sees 404 and 410; this one answers 200.
        await _fail(session, application, FailureReason.JOB_CLOSED, str(exc))
    except ManualCompletionRequired as exc:
        # A blocked site is a scope boundary, not a bug to work around.
        await _fail(session, application, FailureReason.MANUAL_COMPLETION_REQUIRED, str(exc))
    except SiteError as exc:
        await _fail(session, application, FailureReason.SITE_ERROR, str(exc))


async def _park_unchecked_lead(session: AsyncSession, application: Application) -> bool:
    """Leave a job the employer has not confirmed to the owner. True when parked."""
    if not await is_unchecked_job(session, application.url, application.posting_id):
        return False
    await transition(
        session,
        application,
        ApplicationStatus.NEEDS_REVIEW,
        payload={"reason": UNCHECKED_MESSAGE},
    )
    return True


async def _run_pipeline(
    session: AsyncSession,
    application: Application,
    candidate: Candidate,
    profile: Profile,
) -> None:
    if await requires_manual_application(session, application.url, application.posting_id):
        raise ManualCompletionRequired(MANUAL_APPLICATION_MESSAGE)
    adapter = adapter_for(application.url)
    application.ats = adapter.name

    # Before the page is opened: every way back into the queue (an approval, a
    # code, a retry) comes through here, and tailoring is a few steps below.
    if await _park_unchecked_lead(session, application):
        return

    review = getattr(application, "review_json", None)
    if review:
        cleaned = dict(review)
        cleaned.pop("submission_uncertain", None)
        cleaned.pop("attempted_at", None)
        cleaned.pop("reason", None)
        cleaned.pop("submission_conflict_application_id", None)
        cleaned.pop("submission_conflict_state", None)
        cleaned.pop("submission_conflict_by_canonical", None)
        cleaned.pop("submission_recorded_application_id", None)
        application.review_json = cleaned

    async with browser_page(adapter.name) as page:
        response = await page.goto(over_https(application.url), wait_until="domcontentloaded")

        # A withdrawn posting is `job_closed`, not `site_error`.
        #
        # The adapters read "closed" from on-page text — "this posting is
        # closed", "position has been filled" — which a 404 page does not
        # carry. So a job taken down entirely got as far as `enumerate_fields`,
        # found no form, and was recorded as `site_error`: a code that says
        # *our side is broken* and invites a retry, for the one outcome that is
        # both expected and permanent.
        #
        # Checked here rather than per adapter because the HTTP status is the
        # authoritative signal and is the same for every ATS. 410 says removed;
        # 404 on a board URL that we hold a record of means the same thing. 403
        # is deliberately not included — that is usually automation being
        # blocked, which §2.5 makes `manual_completion_required`.
        if response is not None and response.status in (404, 410):
            await _fail(
                session,
                application,
                FailureReason.JOB_CLOSED,
                f"posting returned HTTP {response.status} — it has been taken down",
            )
            return

        # Same defect as the form below, one step earlier and with worse
        # consequences. A live Ashby posting is an empty `<div id="root">` at
        # `domcontentloaded`, so title, location and `description_raw` all came
        # back None — and the application was then tailored against an empty
        # job description, scored for ATS keywords against no vocabulary, and
        # filtered on a location nobody had read. Every one of those reads as
        # "poor match" rather than as "we never looked".
        await adapter.wait_for_posting(page)

        posting = await adapter.parse_posting(page)
        if posting.closed:
            await _fail(session, application, FailureReason.JOB_CLOSED, "posting is closed")
            return

        # The posting URL is not always the form. Greenhouse serves both on one
        # page; Lever, Ashby and Workable each put the application on a route of
        # its own, and all three render it with React *after*
        # `domcontentloaded`. Enumerating straight off the `goto` above
        # therefore read an empty page and reported "no application form found"
        # — which reads as a broken selector, and sent a live run looking at the
        # adapter instead of at the navigation that never happened. A live probe
        # of those routes found 40 Lever controls and nine Ashby fields waiting.
        #
        # `application.url` is deliberately not updated: it is half of the
        # `UNIQUE(candidate_id, url)` that stops us applying twice, and the
        # posting URL is the stable identity of the job.
        try:
            await open_application(page, adapter, application.url)
            questions = await adapter.enumerate_fields(page)
        except ManualCompletionRequired:
            # The form is the owner's to finish (§2.5). The résumé needs only
            # the job's text, so they get one written for this job.
            await _prepare_for_hand(session, application, profile, posting)
            raise

        # Read the form before answering any of it. A question whose honest
        # answer ends the application, or one an employer should not be
        # asking, is worth surfacing while the decision is still the owner's
        # — not after a fill, a screenshot and a rejection.
        screening = screen(questions, profile)

        # Answers the owner supplied at review, if this is a resumed run.
        review = application.review_json or {}
        form = fingerprint(
            sorted(
                (q.model_dump(mode="json", exclude={"selector"}) for q in questions),
                key=lambda field: field["key"],
            )
        )
        previous_packet = review.get("packet")
        if previous_packet is not None and previous_packet["form"] != form:
            # The ATS can reuse a field key for a different question.
            review = {**review, "owner_answers": {}}
            application.review_json = review
        owner_answers = review.get("owner_answers") or {}

        # §9 Phase 3 — before the fill, not after it. This ran after
        # `adapter.fill` for as long as it existed, which meant the tailored
        # PDF was written, linked to the application and rendered into the
        # review diff *after* the form had already been handed the base
        # résumé. Every application uploaded the untailored document while the
        # comment here claimed the opposite and the review screen showed a diff
        # of a file nobody sent. Tailoring has to finish before there is
        # anything worth uploading.
        if review.get("owner_approved") and previous_packet is not None:
            # The reviewed attachment is already on the application. A fresh
            # render can change its bytes even when the inputs are the same.
            diff = review.get("resume_diff")
        else:
            previous_resume_id = application.tailored_resume_id
            try:
                diff = await _tailor(session, application, profile, posting)
            except GroundingBlocked as exc:
                application.tailored_resume_id = None
                diagnostics = []
                for record in exc.records:
                    item = record.model_dump(mode="json")
                    if not record.ok:
                        item["tailored_text"] = "[blocked proposal]"
                        if any(
                            v.code in {"SOURCE_MISMATCH", "ORPHAN_FACT"} for v in record.violations
                        ):
                            item["original_text"] = "[unverified source]"
                    diagnostics.append(item)
                application.review_json = {
                    **review,
                    "owner_approved": False,
                    "reason": str(exc),
                    "resume_diff": {"grounding": diagnostics, "attached": False, "changes": []},
                }
                await transition(
                    session,
                    application,
                    ApplicationStatus.NEEDS_REVIEW,
                    payload={"reason": str(exc)},
                )
                return
            _record_tailored(session, application, previous_resume_id)
        await _review_github_code(session, application, posting.description_raw or "")

        # Same rule as the résumé above, for the same reason: the document has
        # to exist before there is anything to put in the field. Reads
        # `questions` because most forms never ask for a letter, and writing
        # one for a form with nowhere to put it is a provider call spent on a
        # document no employer sees.
        #
        # After `_tailor` rather than before it: the two are independent —
        # `_cover_letter` grounds on the base résumé's `parsed_json`, not on
        # the tailored file — but tailoring is the one carrying a §15 ordering
        # constraint, and running it first means a failure there costs no
        # letter.
        letter = await _cover_letter(session, application, profile, posting, questions)

        try:
            resume_path, resume = await _resume_upload(session, application, profile)
        except GroundingBlocked as exc:
            application.review_json = {**review, "owner_approved": False, "reason": str(exc)}
            await transition(
                session, application, ApplicationStatus.NEEDS_REVIEW, payload={"reason": str(exc)}
            )
            return
        build = partial(
            build_answers,
            questions,
            candidate,
            profile,
            extra=owner_answers,
            resume_path=resume_path,
            cover_letter_text=(letter or {}).get("text"),
            cover_letter_path=_letter_path(application),
            reply_to=_reply_to(candidate, application),
            # The adapter's own field-name map answers before the label
            # rules do. Three adapters carried one and nothing asked.
            ats=adapter.name,
        )
        answers = build()

        async def changed_answers() -> list[str]:
            """The questions whose work-authorization or salary answer is new.

            Only those two are read again: they are the ones with consequences
            for the applicant (§2.2), and everything else goes as approved.
            """
            await session.refresh(profile, sorted(VERBATIM_KEYS))
            latest = build()
            return [q.label for q in questions if latest.get(q.key) != answers.get(q.key)]

        file_fields = {q.key for q in questions if q.kind is QuestionKind.FILE}
        answer_digests = {
            key: file_fingerprint(str(value)) if key in file_fields else fingerprint(value)
            for key, value in answers.items()
        }
        verify_application_destination(adapter, page.url, application.url)
        report = await adapter.fill(page, answers)
        filled = {field.key for field in report.filled}
        job_texts = (posting.title, posting.location, posting.description_raw)
        packet = {
            "profile": str(profile.id),
            "job_link": application.url,
            "job_text": job_text_fingerprint(*job_texts),
            "closing": closing_times(job_texts, datetime.now(UTC)),
            "company": posting.company or adapter.company_slug(page.url),
            # Where the form is, not where the application says it is: a
            # redirect can keep the job's id and change whose form it is.
            "form_address": submission_key_v1(page.url),
            "form": form,
            "answers": {key: value for key, value in answer_digests.items() if key in filled},
            "answer_fields": sorted({q.key for q in questions}),
            "file_fields": sorted(file_fields),
            "resume_fields": sorted(
                key
                for key in file_fields & filled
                if resume_path and answers.get(key) == resume_path
            ),
        }

        source = {}
        if resume is not None and any(
            field.kind.value == "file" and answers.get(field.key) == resume_path
            for field in report.filled
        ):
            source["resume"] = {
                "id": str(resume.id),
                "version": resume.version,
                "parsed": (
                    {
                        key: value
                        for key, value in resume.parsed_json.items()
                        if key != REVIEW_BASIS_KEY
                    }
                    if resume.parsed_json is not None
                    else None
                ),
            }
        source["posting"] = await _submission_posting(session, application, posting)
        report.screenshot_ref = await _capture(page, application, "filled-form.png")
        verify_application_destination(adapter, page.url, application.url)

        await _decide(
            session,
            application,
            profile,
            report,
            adapter,
            page,
            diff,
            screening=screening,
            cover_letter=letter,
            submission_sources=source,
            packet=packet,
            changed_answers=changed_answers,
        )


async def _review_github_code(
    session: AsyncSession, application: Application, posting_text: str
) -> None:
    """Add an advisory coverage report to review. Studio owns claim approval."""
    if not get_settings().tailor_live_github_code:
        return

    from packages.matching.skill_vocab import CODE_SKILLS
    from packages.tailor.code_evidence import retrieve_evidence
    from packages.tailor.studio_load import candidate_projects

    projects = await candidate_projects(session, application.candidate_id)
    result = await retrieve_evidence(posting_text, projects)
    skills = sorted({skill for keys in result.implemented().values() for skill in keys})
    application.review_json = {
        **(application.review_json or {}),
        "github_code_evidence": {
            "repositories_checked": result.searched,
            "implemented_skills": [skill.label for skill in CODE_SKILLS if skill.key in skills],
            "limitations": result.limitations,
        },
    }


def _record_tailored(
    session: AsyncSession, application: Application, previous_resume_id: uuid.UUID | None
) -> None:
    """Keep both documents in the history when tailoring replaced one."""
    if application.tailored_resume_id == previous_resume_id:
        return
    for resume_id in (previous_resume_id, application.tailored_resume_id):
        if resume_id is not None:
            session.add(
                ApplicationEvent(
                    application_id=application.id,
                    type="resume_tailored",
                    payload_json={"resume_id": str(resume_id)},
                )
            )


async def _prepare_for_hand(
    session: AsyncSession,
    application: Application,
    profile: Profile,
    posting: ParsedPosting,
) -> None:
    """Write the résumé for a job whose form the owner has to finish.

    A captcha used to end the run before this, so every such job was handed
    over with the base résumé. An approved run keeps the document it was
    approved with, and one the guard blocks leaves the base résumé.
    """
    review = application.review_json or {}
    if review.get("owner_approved") and review.get("packet") is not None:
        return
    previous_resume_id = application.tailored_resume_id
    diff: dict[str, Any] | None
    try:
        diff = await _tailor(session, application, profile, posting)
    except GroundingBlocked as exc:
        application.tailored_resume_id = None
        diff = {"attached": False, "changes": [], "fallback_reason": str(exc)}
    if diff is not None:
        application.review_json = {**(application.review_json or {}), "resume_diff": diff}
    _record_tailored(session, application, previous_resume_id)


async def _submission_posting(
    session: AsyncSession,
    application: Application,
    posting: ParsedPosting,
) -> dict[str, Any]:
    saved = await session.get(Posting, application.posting_id) if application.posting_id else None
    company = await session.get(Company, saved.company_id) if saved and saved.company_id else None
    version = None
    if saved and saved.description_raw == posting.description_raw and saved.content_hash:
        version = await session.scalar(
            select(PostingVersion.version)
            .where(
                PostingVersion.posting_id == saved.id,
                PostingVersion.content_hash == saved.content_hash,
            )
            .order_by(PostingVersion.version.desc())
            .limit(1)
        )
    return {
        "id": str(saved.id) if saved else application.url,
        "version": version,
        "description": posting.description_raw,
        "role": posting.title,
        "location": posting.location,
        "company": posting.company or (company.name if company else None),
        "company_domain": company.domain if company else None,
    }


async def _posting_hash(session: AsyncSession, application: Application) -> str | None:
    """The stored posting's content hash, when the application names one.

    None for an application created straight from a URL, which never had a
    `Posting` row. That is uncacheable rather than an error — see
    `packages/tailor/cache.py` on why a missing hash must not be replaced by a
    weaker identifier.
    """
    if application.posting_id is None:
        return None
    posting = await session.get(Posting, application.posting_id)
    return posting.content_hash if posting is not None else None


async def _resume_path(
    session: AsyncSession, application: Application, profile: Profile
) -> str | None:
    path, _ = await _resume_upload(session, application, profile)
    return path


async def _resume_upload(
    session: AsyncSession, application: Application, profile: Profile
) -> tuple[str | None, Resume | None]:
    """Absolute path of the résumé to upload — the tailored one when there is one.

    The tailored document is the point of Phase 3. Uploading the base résumé
    instead means the guard ran, the projects were selected, the diff was
    rendered for review, and the employer received none of it.

    Falls back to the base résumé rather than to nothing. Tailoring is allowed
    to fail — `_tailor` returns None on a render failure or a refused rewrite,
    and §2.1 would rather send an honest untailored résumé than no résumé at
    all. What it must not do is fail silently, so the fallback is logged.
    """
    candidates: list[tuple[str, uuid.UUID]] = []
    if application.tailored_resume_id is not None:
        candidates.append(("tailored", application.tailored_resume_id))
    if profile.base_resume_id is not None:
        candidates.append(("base", profile.base_resume_id))

    for kind, resume_id in candidates:
        resume = await session.get(Resume, resume_id)
        if resume is None:
            continue
        path = get_storage().path_for(resume.storage_ref)
        if not path.is_file():
            log.warning("resume_file_missing", kind=kind, storage_ref=resume.storage_ref)
            continue
        if kind == "tailored":
            stamp = (resume.parsed_json or {}).get("verified_pdf_sha256")
            if stamp and hashlib.sha256(path.read_bytes()).hexdigest() != stamp:
                raise GroundingBlocked()
            if not stamp:
                pin = (application.review_json or {}).get("resume_pinned") or {}
                owner_edit = pin.get("source") == "owner_edit" and pin.get("resume_id") == str(
                    resume_id
                )
                if not owner_edit and resume_id != profile.base_resume_id:
                    raise GroundingBlocked()
        if kind == "base" and application.tailored_resume_id is not None:
            log.warning("uploading_base_resume_tailored_file_unusable")
        return str(path), resume

    return None, None


async def _prepared_resume(
    session: AsyncSession, application: Application, profile: Profile, cache_key: str | None
) -> Resume | None:
    """The résumé a batch already tailored for this posting, if there is one.

    Returns None rather than raising when the stored file has gone missing —
    the run then tailors normally, which is slower and correct.

    None as well for one prepared under the other tailoring mode. `TAILOR_MODE`
    says which kind of document a posting gets, and a row the batch wrote
    before the setting changed is not that kind.

    And None unless it was stored under `cache_key`, the key of what this job
    would get now: an edited prompt, a switched guard or another base résumé
    since that night makes it an old document. No key on either side is
    unknown, which is not a match.
    """
    if application.posting_id is None:
        return None

    match = await session.scalar(
        select(Match).where(
            Match.profile_id == profile.id,
            Match.posting_id == application.posting_id,
            Match.tailored_resume_id.is_not(None),
        )
    )
    if match is None or match.tailored_resume_id is None:
        return None

    resume = await session.get(Resume, match.tailored_resume_id)
    if resume is None:
        return None
    if not get_storage().path_for(resume.storage_ref).is_file():
        log.warning("prepared_resume_missing", storage_ref=resume.storage_ref)
        return None
    if mode_of(resume) is not TailorMode(get_settings().tailor_mode):
        log.info("prepared_resume_other_mode", prepared=mode_of(resume).value)
        return None
    if cache_key is None or resume.tailored_key != cache_key:
        log.info("prepared_resume_outdated", resume_id=str(resume.id))
        return None
    return resume


async def _projects_for(
    session: AsyncSession, candidate_id: uuid.UUID, posting_text: str
) -> list[Project]:
    """GitHub projects that evidence this posting, for the résumé being sent.

    The scorer has counted these all along — `matching.score.profile_text` is
    résumé *plus* projects, which is why a posting whose skills live in the
    owner's repositories still ranks and is never filtered out. The document
    did not agree: this call passed no projects, so the PDF the employer
    received omitted the very evidence that surfaced the job.
    """
    return await saved_projects_for(
        session, candidate_id, posting_text, embedder_factory=get_embedder
    )


def _answered_by(provider: Any | None) -> str | None:
    """Which model actually answered — read *after* the call, never before.

    `FallbackProvider` resets `answered_by` to the primary at the top of every
    call and rewrites it only once the primary has failed, so a value read
    ahead of time names the model that did not answer. That is precisely the
    case worth surfacing: a document produced by llama3.1 after the remote
    allowance ran out is not the document Gemini would have produced, and the
    owner approving it should be able to tell.

    None when no provider was ever built, which is honest — an unrecorded model
    is not a guessed one.
    """
    if provider is None:
        return None
    return getattr(provider, "answered_by", None) or getattr(provider, "name", None)


async def _base_resume_id(
    session: AsyncSession,
    application: Application,
    profile: Profile,
    posting: Any,
) -> Any | None:
    """Which of the owner's résumés this application starts from.

    Every path used to read `profile.base_resume_id` and nothing else, so a
    candidate with a backend résumé, a data one and an ML one had two of them
    unreachable. Nothing failed and nothing was logged — the tailorer did its
    whole job on the wrong document, and the employer got a competent ML
    résumé for a backend role.

    **The choice is recorded and then reused**, which is the half that is easy
    to leave out. Approving a parked application re-enters the pipeline from
    the top, so re-deciding here would let an upload between the two runs
    silently swap the document the owner reviewed — the same defect as
    `resume_pinned`, one screen earlier.
    """
    recorded = (application.review_json or {}).get("base_resume")
    if isinstance(recorded, dict) and recorded.get("resume_id"):
        return uuid.UUID(str(recorded["resume_id"]))

    # `posting` is a parsed page here, not a stored row — the parameter is
    # `Any` for that reason — so the text is assembled where that is known
    # rather than inside the selector.
    title = getattr(posting, "title", None) or None
    haystack = f"{title or ''}\n{posting.description_raw or ''}"
    choice = await choose_base_resume(session, profile, haystack, title=title)
    if choice is None:
        return profile.base_resume_id

    application.review_json = {
        **(application.review_json or {}),
        "base_resume": choice.as_dict(),
    }
    log.info(
        "base_resume_selected",
        version=choice.version,
        reason=choice.reason,
        considered=len(choice.considered),
    )
    return choice.resume_id


@keeps_guard
async def _tailor(
    session: AsyncSession,
    application: Application,
    profile: Profile,
    posting: Any,
) -> dict[str, Any] | None:
    """Tailor the base résumé for this posting, render it, and return the diff.

    Phase 3 built the rewriter, the fabrication guard, and the diff, and
    nothing ever called them — tailored_resume_id was always null, so the
    review screen had nothing to show. This is the call that makes a diff
    exist.

    Rendering happens here, off the same `TailorResult` the diff is computed
    from, because those two must not be able to disagree. Tailoring twice
    would be non-deterministic on any real provider, and the owner would be
    reading one document and uploading another.

    §2.1 is enforced inside tailor_bullets: every rewrite is guard-checked
    against the source, and one that introduces an unsupported entity falls
    back to the original line. `rejected` counts those, and the review screen
    shows it — a guard that silently substituted would be indistinguishable
    from a guard that never fired.

    Returns None when there is nothing to tailor. A failure here must not stop
    the application: the untailored résumé is still a correct résumé.
    """
    # An owner's choice at review outranks anything this function would compute.
    #
    # Approving a parked application resumes the pipeline from the top, so this
    # runs a second time — and every path below assigns `tailored_resume_id`.
    # That silently discarded two decisions the owner had already made on the
    # review screen: a hand-edit of the attached résumé, and a pick from the
    # model comparison. The screen showed the chosen document, the employer
    # received the re-tailored one, and nothing anywhere reported the swap. It
    # is the §15 defect exactly — a review screen describing a file that is not
    # the file being uploaded.
    #
    # The pin is checked against `tailored_resume_id` rather than trusted on its
    # own: if the row no longer points where the pin says, something else moved
    # it and re-tailoring is the safer answer.
    pinned = (application.review_json or {}).get("resume_pinned") or {}
    pinned_id = pinned.get("resume_id")
    if pinned_id and str(application.tailored_resume_id) == str(pinned_id):
        row = await session.get(Resume, application.tailored_resume_id)
        log.info("tailoring_skipped_owner_pinned", source=pinned.get("source"))
        # The stored diff is kept rather than recomputed — it still describes
        # what tailoring did to the document this one came from, which is the
        # honest account. `owner_pinned` is what tells the review screen the
        # diff no longer describes the file being sent.
        stored = dict((application.review_json or {}).get("resume_diff") or {})
        stored["owner_pinned"] = pinned.get("source") or "owner_edit"
        stored["reused"] = True
        if row is not None and row.tailored_by:
            stored.setdefault("answered_by", row.tailored_by)
        return stored

    posting_text = posting.description_raw or ""
    base_id = await _base_resume_id(session, application, profile, posting)
    if base_id is None or not posting_text.strip():
        return None

    mode = TailorMode(get_settings().tailor_mode)

    resume = await session.get(Resume, base_id)
    if resume is None or not resume.parsed_json:
        return None

    try:
        from packages.tailor.diff import summarize
        from packages.tailor.dispatch import HEURISTIC_NOTICE, hold_to_pdf, tailor
        from packages.tailor.evidence import evidence_digest, linked_evidence
        from packages.tailor.guard import SourceCorpus
        from packages.tailor.parse import ParsedResume
        from packages.tailor.project_order import wanted as order_wanted
        from packages.tailor.publish import apply_rewrites, publish_tailored, reshapes_untouched
        from packages.tailor.summary import wanted as summary_wanted
        from packages.tailor.targeted import NO_GAIN, classify

        parsed = ParsedResume.model_validate(resume.parsed_json)
        _, bullets = tailorable_bullets(parsed)
        if not bullets:
            return None

        # from_resume, not from_texts: the guard has to be able to tell one
        # employer's entry from another's, or a rewrite can move a metric
        # between them and still trace to "the résumé". Repositories the owner
        # linked to a project are evidence for that project (§2.1).
        linked = await linked_evidence(session, resume.candidate_id)
        corpus = SourceCorpus.from_resume(parsed, linked=linked)

        # Chosen before the key rather than inside the publish call, because
        # which projects get attached changes the document and so has to be
        # part of what identifies it.
        projects = await _projects_for(session, resume.candidate_id, posting_text)

        # A targeted run sorts the posting's terms first, which asks no model.
        # With no bullet to revise and no project to add, the document would
        # be the base résumé under another version number. So nothing is
        # attached, no provider is built, and `_resume_path` uploads the base.
        # Unless publishing reshapes it: the compact layout sets it on one
        # page with the posting's skills in bold, and asks no model to. Or
        # unless the summary is to be written for the posting (`summary.py`),
        # or its projects put in the posting's order (`project_order.py`).
        plan = None
        if mode is TailorMode.TARGETED:
            plan = classify(parsed, posting_text, projects=projects, linked=linked)
            if (
                not plan.targets
                and not projects
                and not reshapes_untouched()
                and not summary_wanted(parsed)
                and not order_wanted(parsed)
            ):
                application.tailored_resume_id = None
                log.info("tailoring_no_gain")
                return {
                    "mode": mode.value,
                    "changed": 0,
                    "unchanged": len(bullets),
                    "rejected": 0,
                    "provider_failures": 0,
                    "gained": [],
                    "refusals": [],
                    "message": NO_GAIN,
                    "answered_by": None,
                    "attached": False,
                    "fallback_reason": f"{NO_GAIN}; base résumé used",
                    "pdf_check": None,
                    "heuristic_notice": HEURISTIC_NOTICE,
                    "ats": None,
                    "recruiter": None,
                    "unified": "",
                    "changes": [],
                }

        provider = llm_router.tailor_resume()
        # From the stored row, not from `posting`: the adapter hands this
        # function a `ParsedPosting`, which carries no content hash.
        cache_key = tailoring_key(
            source_resume_id=resume.id,
            content_hash=await _posting_hash(session, application),
            projects=projects,
            provider=getattr(provider, "name", "unknown"),
            model=getattr(provider, "model", None),
            mode=mode,
            evidence=evidence_digest(linked),
        )

        # A batch run may already have tailored this posting overnight
        # (packages/tailor/batch.py). Reusing it is the whole point: it takes
        # the slowest step out of the critical path. Only while it is what
        # this job would get now, which its key says.
        #
        # A targeted run does not take this door. One prepared under today's
        # key is found by the lookup below.
        prepared = (
            await _prepared_resume(session, application, profile, cache_key)
            if mode is TailorMode.REWRITE
            else None
        )
        if prepared is not None:
            application.tailored_resume_id = prepared.id
            # No model is asked on this path, so its name has to come off the
            # row the batch wrote. A reused résumé that cannot name its model
            # is the case this whole field exists for.
            return {
                "reused": True,
                "answered_by": prepared.tailored_by,
                **(
                    {"grounding": grounding}
                    if (grounding := (prepared.parsed_json or {}).get("grounding"))
                    else {}
                ),
                **order_told(prepared),
            }

        cached = await find_cached(session, candidate_id=resume.candidate_id, key=cache_key)
        if cached is not None:
            # Re-applying to a posting already tailored for sends nothing to a
            # provider. §2.8 asks that the upload be minimal as well as
            # audited, and the cheapest upload is the one not made.
            application.tailored_resume_id = cached.id
            log.info("tailored_resume_reused", resume_id=str(cached.id))
            return {
                "changed": 0,
                "unchanged": 0,
                "rejected": 0,
                "reused": True,
                # Same reasoning as the batch path above: the call that wrote
                # this document happened in another run, so the row is the only
                # source for which model answered it.
                "answered_by": cached.tailored_by,
                "grounding": (cached.parsed_json or {}).get("grounding", []),
                # So is what was done with the projects' order, or why not.
                **order_told(cached),
            }

        with capture_usage() as usage:
            tailored = await tailor(
                lambda: provider,
                parsed,
                posting_text,
                projects=projects,
                corpus=corpus,
                mode=mode,
                plan=plan,
                linked=linked,
            )
        result = tailored.result
        # After the rewrites, never before — see `_answered_by`. And nobody,
        # when no call was answered or a targeted run had no bullet to send:
        # the document below is then the base with its Projects section
        # rebuilt, and no model wrote a word of it.
        answered_by = _answered_by(provider) if tailored.answered else None

        # Scored against the same posting, before and after, so the review
        # screen can say what tailoring bought rather than only what it
        # changed. `apply_rewrites` is called here anyway — `publish_tailored`
        # below does the same thing internally — and the duplicate is cheap
        # next to re-deriving it on the screen from two stored documents.
        summary = summarize(
            result,
            source=parsed,
            tailored=apply_rewrites(parsed, result, posting_text=posting_text),
            job_description=posting_text,
        )

        # The file the owner uploads. Rendered even when every rewrite was
        # rejected: that document is the source résumé with the current
        # Projects section rebuilt into it, which is still the right thing to
        # send and is not what sits in storage as the base.
        published = await publish_tailored(
            session,
            candidate_id=resume.candidate_id,
            source_resume_id=resume.id,
            parsed=parsed,
            result=result,
            projects=projects,
            posting_text=posting_text,
            tailored_key=cache_key,
            answered_by=answered_by,
            # From the application, not from `posting`: the adapter's
            # ParsedPosting is read off the page and has no row id.
            posting_id=application.posting_id,
            # A stored row names its company through `posting_id`, not a field.
            job=JobName(
                company=getattr(posting, "company", None),
                position=getattr(posting, "title", None),
            ),
            mode=mode,
            order_note=tailored.order_note,
            usage=usage,
            profile_id=profile.id,
        )

        # A targeted document is read back from its PDF before it is attached.
        # One that lacks a term the revision added, a figure or a listed
        # technology is not the file to send: the base goes instead, the way
        # a missing tailored file is handled, and the review screen says why.
        attached = published is not None
        fallback_reason = None
        pdf_check = None
        if published is not None and mode is TailorMode.TARGETED:
            verdict = hold_to_pdf(published, parsed, result, posting_text, tailored.gained)
            pdf_check = verdict.as_dict()
            if not verdict.ok:
                attached = False
                fallback_reason = f"{verdict.reason}; base résumé used"
        if published is not None:
            application.tailored_resume_id = published.id if attached else None

        # Off the document that will be uploaded, as a later run that reuses it
        # reads it. The base résumé has the owner's own order and no note.
        order = order_told(published) if published is not None and attached else {}

        return {
            # Which of the two ways this was tailored, and for a targeted run
            # what it gained and what it was refused. Named here one by one
            # for the reason the comment below gives.
            "mode": mode.value,
            "gained": list(tailored.gained),
            "refusals": list(tailored.refusals),
            "message": tailored.message,
            "attached": attached,
            "fallback_reason": fallback_reason,
            "pdf_check": pdf_check,
            "grounding": (published.parsed_json or {}).get("grounding", []) if published else [],
            "heuristic_notice": HEURISTIC_NOTICE,
            "changed": summary.changed,
            "unchanged": summary.unchanged,
            # Rewrites the guard refused. Surfaced, not swallowed.
            "rejected": summary.rejected,
            # And separately, bullets the model never answered at all. Folding
            # these into `rejected` would report a provider outage as the guard
            # doing its job.
            "provider_failures": summary.provider_failures,
            # Changed lines kept with claims the guard would have refused,
            # when TAILOR_FABRICATION_GUARD=false. Each line in `changes`
            # names its own.
            "unverified": summary.unverified,
            "project_order": order.get("project_order", []),
            "project_order_note": order.get("project_order_note"),
            "answered_by": answered_by,
            # The ATS score before and after this run. Hand-copied like every
            # other field here, and that is exactly how it was missed the first
            # time: `summarize` computed it, `DiffSummary` carried it, and this
            # dict — which is what actually becomes `review_json["resume_diff"]`
            # — listed the fields by name and did not list this one. The screen
            # rendered nothing and reported no error, because there was none.
            # §15's defect in miniature, so `tests/test_apply_review_payload.py`
            # asserts the payload rather than the model.
            "ats": summary.ats.model_dump() if summary.ats else None,
            # Added second, to the same list, for the same reason — and this
            # comment is the whole point of the one above it. A field computed
            # by `summarize`, carried on `DiffSummary`, typed on the client and
            # rendered by a component still never arrives unless it is named
            # here.
            "recruiter": summary.recruiter.model_dump() if summary.recruiter else None,
            "unified": summary.unified,
            "changes": [change.model_dump() for change in summary.changes],
        }
    except GroundingBlocked:
        raise
    except Exception as exc:  # noqa: BLE001 - tailoring is an enhancement
        log.warning("tailoring_failed", error=type(exc).__name__)
        return None


def _stored_letter(application: Application) -> dict[str, Any] | None:
    """The letter this application already has, if it still has one.

    A resumed run — the owner approved at review and the pipeline replays —
    must send the letter that was approved, not a second one written from the
    same prompt. Any real provider returns different prose the second time, so
    without this the owner reviews one letter and the employer reads another.
    That is the tailored-résumé defect exactly, and the check is cheap.
    """
    previous = (application.review_json or {}).get("cover_letter") or {}
    if not previous.get("accepted") or not previous.get("text"):
        return None
    ref = application.cover_letter_ref
    if not ref or not get_storage().path_for(ref).is_file():
        return None
    return dict(previous)


async def _cover_letter(
    session: AsyncSession,
    application: Application,
    profile: Profile,
    posting: Any,
    questions: list[Question],
) -> dict[str, Any] | None:
    """Write the letter this posting asks for, vet it, store it.

    §9 Phase 3 lists a cover letter and `packages/tailor/cover.py` writes one:
    it sifts the sentences that do not trace to the résumé, vets the remainder
    through the fabrication guard, and returns nothing rather than falling
    back. Until now nothing called it, `Application.cover_letter_ref` was
    written by nobody, and no application carried a letter.

    Three refusals, in order of how much they cost:

    - **The form never asked.** Most do not. Writing a letter no field can
      hold is a provider call spent on a document that goes nowhere, so the
      questions are read first and the model is not reached at all.
    - **There is nothing to write from.** No base résumé, or a posting whose
      description never parsed — a letter about a job we did not read is
      exactly the invention §2.1 forbids.
    - **The guard refused it.** Returned with the reason, and no file. A
      letter has no original to fall back to, so the alternative to a bad one
      is none; recording *why* is what keeps that different from never trying.

    Returns the record the review screen shows, or None when no letter was
    called for. Never raises: a failure here leaves an application with a
    filled form and an empty optional field, which is a worse application and
    still an application.
    """
    if not any(asks_for_cover_letter(question) for question in questions):
        return None

    reused = _stored_letter(application)
    if reused is not None:
        log.info("cover_letter_reused", ref=application.cover_letter_ref)
        return {**reused, "reused": True}

    posting_text = posting.description_raw or ""
    base_id = await _base_resume_id(session, application, profile, posting)
    if base_id is None or not posting_text.strip():
        return None

    # The same document the résumé was tailored from. A letter written off a
    # different résumé than the one attached would contradict it.
    resume = await session.get(Resume, base_id)
    if resume is None or not resume.parsed_json:
        return None

    # Bound before the try so the failure path can still say which provider was
    # being asked, and say nothing when the failure was building it.
    provider: Any | None = None
    try:
        from packages.tailor.cover import source_text, write
        from packages.tailor.guard import SourceCorpus
        from packages.tailor.parse import ParsedResume
        from packages.tailor.publish import publish_cover_letter

        parsed = ParsedResume.model_validate(resume.parsed_json)
        # The base résumé, not the tailored one. Every fact in a tailored
        # résumé traces to the base by construction — the guard enforces it —
        # so the base corpus is the wider of the two nowhere and the safer of
        # the two here, and it does not depend on tailoring having succeeded.
        provider = llm_router.write_cover_letter()
        letter = await write(
            provider,
            resume_text=source_text(parsed),
            job_description=posting_text,
            corpus=SourceCorpus.from_resume(parsed),
            # The one thing outside the résumé the letter may name.
            company=posting.company,
        )
    except Exception as exc:  # noqa: BLE001 - a letter is an enhancement
        log.warning("cover_letter_failed", error=type(exc).__name__)
        return {
            "accepted": False,
            "rejected_reason": f"error: {type(exc).__name__}",
            "answered_by": _answered_by(provider),
        }

    outcome: dict[str, Any] = {
        "accepted": letter.usable,
        "rejected_reason": letter.rejected_reason,
        "word_count": letter.word_count,
        "entities_checked": letter.entities_checked,
        # A letter that survived only because most of it was deleted is worth
        # seeing on the review screen, not just in the accept/refuse bit.
        "sentences_dropped": letter.sentences_dropped,
        # §7's fallback applies to `write_cover_letter` exactly as it does to
        # tailoring, so a letter written by the local model after the allowance
        # ran out has to be distinguishable from one written by the cloud one.
        # The résumé records this on its own row; a letter has no row, so it
        # rides in the review record beside the text it describes.
        "answered_by": _answered_by(provider),
    }

    if not letter.usable:
        # Never the letter itself — §10 keeps résumé-derived text out of logs.
        log.info("cover_letter_refused", reason=letter.rejected_reason)
        return outcome

    ref = await asyncio.to_thread(
        publish_cover_letter,
        letter.text,
        application_id=str(application.id),
        contact=parsed.contact,
    )
    if ref is None:
        # Storage failed, so there is no file to attach. The text would still
        # fill a textarea, but then an approved letter would exist in one
        # shape and not the other depending on the employer's form — refuse
        # both rather than ship the inconsistency.
        return {**outcome, "accepted": False, "rejected_reason": "letter could not be stored"}

    application.cover_letter_ref = ref
    # Kept alongside the ref because the review screen has to show the letter
    # the owner is approving, and a PDF is not readable back as text.
    return {**outcome, "ref": ref, "text": letter.text}


def _reply_to(candidate: Candidate, application: Application) -> str | None:
    """The address to apply with — this application's alias, or None.

    None means the candidate's own address, which is `email_mode == "self"`
    and the shipped default.

    Managed mode is what makes recruiter mail routable. `route.py` concludes an
    outcome only from an exact alias, and an alias is exact only because the
    employer was handed it here; without this call the tag never leaves the
    machine, every reply falls to the inference path, and nothing an employer
    sends can move an application. Gate 6 passed throughout, because its
    fixture builds the alias the product never did.

    A managed candidate with no mailbox to build from applies with their own
    address and says so by name. Failing the application over a configuration
    gap would cost more than the routing does.
    """
    settings = get_settings()
    base = candidate.managed_alias or settings.inbox_alias_base
    try:
        return reply_address(
            email_mode=candidate.email_mode,
            base_address=base,
            application_id=application.id,
        )
    except AliasError as exc:
        log.warning(
            "applying_with_the_candidate_address_no_usable_alias",
            application_id=str(application.id),
            reason=str(exc),
        )
        return None


def _letter_path(application: Application) -> str | None:
    """The stored letter as a path, for a field that wants a file upload."""
    ref = application.cover_letter_ref
    if not ref:
        return None
    path = get_storage().path_for(ref)
    if not path.is_file():
        log.warning("cover_letter_file_missing", storage_ref=ref)
        return None
    return str(path)


async def _capture(page: Any, application: Application, name: str) -> str | None:
    """Screenshot into storage. A failed capture must not fail the run.

    A full-page shot of a long posting can be very large, so an oversized one
    is retried at viewport size rather than discarded — a smaller receipt is
    worth more than none.
    """
    try:
        key = receipt_key(str(application.id), name)
        storage = get_storage()
        target = storage.path_for(key)
        target.parent.mkdir(parents=True, exist_ok=True)

        await page.screenshot(path=str(target), full_page=True)

        enforce = getattr(storage, "enforce_limit", None)
        if enforce is not None and not enforce(key):
            log.warning("screenshot_over_limit_retrying_viewport", key=key)
            await page.screenshot(path=str(target), full_page=False)
            if not enforce(key):
                log.warning("screenshot_still_over_limit_discarded", key=key)
                return None

        return key
    except Exception as exc:  # noqa: BLE001 - the audit artifact is best-effort
        log.warning("screenshot_failed", error=type(exc).__name__)
        return None


async def _readiness(
    session: AsyncSession,
    application: Application,
    profile: Profile,
    report: FillReport,
    resume_diff: dict[str, Any] | None,
    screening: ScreenReport | None,
) -> dict[str, Any]:
    """Compose the §53 readiness assessment from what this run already computed.

    Nothing here measures anything. Every number was produced by the module
    that owns it — the rubric by `matching/rubric.py`, the ATS and recruiter
    levels by the tailoring run that wrote `resume_diff`, the fill rate by the
    adapter — and a second opinion computed here would drift against all three.
    CLAUDE.md §15 records that happening once already, with two definitions of
    "remote" disagreeing about whether a job was reachable.

    A missing input stays None and `readiness.assess` reports it as unmeasured.
    Substituting a default here is the one thing that would make the composite
    lie, because the screen cannot tell a real 0.0 from a filled-in one.
    """
    ats = (resume_diff or {}).get("ats") or {}
    recruiter = (resume_diff or {}).get("recruiter") or {}

    rubric_overall: float | None = None
    excluded_by: list[str] = []
    if application.posting_id is not None:
        reasons = await session.scalar(
            select(Match.reasons_json).where(
                Match.profile_id == application.profile_id,
                Match.posting_id == application.posting_id,
            )
        )
        if reasons:
            rubric = reasons.get("rubric") or {}
            raw = rubric.get("overall")
            if isinstance(raw, int | float):
                rubric_overall = float(raw)
            excluded_by = [str(r) for r in reasons.get("excluded_by") or []]

    assessment = assess(
        rubric_overall=rubric_overall,
        # `parse_after` and `keywords_after` describe the document being sent.
        # The `_before` halves belong to the diff, which is about the rewrite.
        ats_parse=ats.get("parse_after"),
        ats_keywords=ats.get("keywords_after") if ats else None,
        recruiter_overall=recruiter.get("after"),
        recruiter_shortlist=recruiter.get("shortlist_after"),
        fill_rate=report.fill_rate,
        unanswered_required=[q.question for q in report.unanswered if q.required],
        knock_outs=[q.label for q in (screening.knock_outs if screening else [])],
        excluded_by=excluded_by,
        has_resume=application.tailored_resume_id is not None or profile.base_resume_id is not None,
    )
    return assessment.as_dict()


def _field_labels(report: FillReport) -> dict[str, str]:
    """The form's own wording for each field this run came to."""
    return {
        **{filled.key: filled.label for filled in report.filled},
        **{skipped.key: skipped.label for skipped in report.skipped},
        **{question.key: question.question for question in report.unanswered},
    }


async def _decide(
    session: AsyncSession,
    application: Application,
    profile: Profile,
    report: FillReport,
    adapter: Any,
    page: Any,
    resume_diff: dict[str, Any] | None = None,
    screening: ScreenReport | None = None,
    cover_letter: dict[str, Any] | None = None,
    submission_sources: dict[str, Any] | None = None,
    packet: dict[str, Any] | None = None,
    changed_answers: Callable[[], Awaitable[list[str]]] | None = None,
) -> None:
    """Submit a complete, approved packet or enforce the unattended-submit rules."""
    settings = get_settings()

    application.review_json = {
        **(application.review_json or {}),
        "fill_rate": round(report.fill_rate, 3),
        "filled": [f.model_dump() for f in report.filled],
        "skipped": [s.model_dump() for s in report.skipped],
        # The exact question text, preserved for the owner.
        "unanswered": [q.model_dump() for q in report.unanswered],
        "screenshot_ref": report.screenshot_ref,
        "resume_diff": resume_diff,
        # Read off the form before anything was answered.
        "screening": screening.as_dict() if screening else None,
        # The letter itself, or the guard's reason there is not one — not just
        # a reference to it. §2.3 asks the owner to approve what gets sent, and
        # a letter they cannot read before approving is one they are taking on
        # trust. A refusal has to be visible for the mirror reason: a form that
        # asked and got none looks identical to a form that never asked, and
        # writing it by hand is the owner's call.
        "cover_letter": cover_letter,
        "packet": packet,
        # §25/§44/§53 — the composite the owner reads before approving, the
        # band that makes the float legible, and the list of things stopping
        # this from being sendable. Written here rather than computed by the
        # screen because it is a property of *this run*: the same application
        # re-read a week later would score against whatever the modules do
        # then, and the owner approved what they were shown.
        "readiness": await _readiness(
            session, application, profile, report, resume_diff, screening
        ),
    }

    review = application.review_json
    ask_again = (
        why_approve_again(
            packet,
            review.get("approved_packet") or {},
            _field_labels(report),
        )
        if review.get("owner_approved") and packet is not None
        else None
    )
    if ask_again:
        review = {**review, "owner_approved": False, "approved_packet": None}

    if ask_again or not report.is_complete:
        reason = ask_again or "required questions could not be answered"
        application.review_json = {**review, "reason": reason}
        await transition(
            session,
            application,
            ApplicationStatus.NEEDS_REVIEW,
            payload={
                "reason": reason,
                "questions": [q.question for q in report.unanswered if q.required],
            },
        )
        return

    # The owner already looked at this form and said yes. That approval *is*
    # the authorization CLAUDE.md §2.3 asks for, so it stands on its own —
    # AUTO_SUBMIT and the score threshold govern submitting *without* a human,
    # and re-applying them here would park an approved application forever.
    if (application.review_json or {}).get("owner_approved"):
        await _submit(
            session,
            application,
            adapter,
            page,
            submission_sources=submission_sources,
            changed_answers=changed_answers,
        )
        return

    uploaded = (submission_sources or {}).get("resume", {}).get("parsed") or {}
    if MODE_STAMP in uploaded and uploaded.get(UNVERIFIED_STAMP) != 0:
        reason = (
            "the résumé contains unverified rewrites"
            if uploaded.get(UNVERIFIED_STAMP)
            else "the tailored résumé has no recorded verification result"
        )
        application.review_json = {**review, "reason": reason}
        await transition(
            session, application, ApplicationStatus.NEEDS_REVIEW, payload={"reason": reason}
        )
        return

    # A knock-out is a question whose honest answer from this profile likely
    # disqualifies. Sending anyway costs the owner nothing and a recruiter
    # their time, which is the spray behaviour this project exists not to do.
    # So it parks — but only on the unattended path. The owner having already
    # approved this form outranks it, and that branch is above.
    if screening is not None and screening.knock_outs:
        await transition(
            session,
            application,
            ApplicationStatus.NEEDS_REVIEW,
            payload={
                "reason": "the form asks a question this profile likely fails",
                "questions": [q.label for q in screening.knock_outs],
            },
        )
        return

    if settings.auto_submit:
        # Read again: the owner may have switched it off while the form was filled.
        await session.refresh(profile, ["auto_submit", "min_match_score"])
    if not (settings.auto_submit and profile.auto_submit):
        await transition(
            session,
            application,
            ApplicationStatus.NEEDS_REVIEW,
            payload={"reason": "awaiting owner approval before submit"},
        )
        return

    if await _park_unchecked_lead(session, application):
        return

    # §2.3 makes the threshold part of the opt-in, not advice: auto-submit is
    # permitted "above a match-score threshold you choose". A profile carrying
    # min_match_score=0.9 must not submit to something scored 0.2 — and must
    # not submit to something never scored at all, which is every application
    # until matching lands in Phase 5. No score is not a passing score.
    score = await _match_score(session, application)
    if score is None or score < profile.min_match_score:
        await transition(
            session,
            application,
            ApplicationStatus.NEEDS_REVIEW,
            payload={
                "reason": (
                    "auto-submit is on but this posting has no match score yet"
                    if score is None
                    else "match score is below the profile's threshold"
                ),
                "score": score,
                "min_match_score": profile.min_match_score,
            },
        )
        return

    await _submit(
        session,
        application,
        adapter,
        page,
        submission_sources=submission_sources,
        changed_answers=changed_answers,
    )


def _uncertain_message(attempt_time: str) -> str:
    return (
        f"A previous submission was attempted at {attempt_time}. "
        "The employer may already have received it. "
        "Check the employer's site and your email, then choose "
        "“It was sent” or “It was not sent”."
    )


async def park_uncertain(
    session: AsyncSession, application: Application, fence: AppliedPosting
) -> None:
    """Leave an attempt nobody can vouch for where the owner can settle it."""
    fence.state = "uncertain"
    attempt_time = (fence.attempted_at or datetime.now(UTC)).isoformat()
    message = _uncertain_message(attempt_time)
    application.review_json = {
        **(application.review_json or {}),
        "submission_uncertain": True,
        "attempted_at": attempt_time,
        "reason": message,
    }
    await transition(
        session,
        application,
        ApplicationStatus.NEEDS_REVIEW,
        payload={
            "reason": message,
            "submission_uncertain": True,
            "attempted_at": attempt_time,
        },
    )


async def _run_again_or_park(
    session: AsyncSession, application: Application, changed: list[str]
) -> None:
    """An answer changed after the form was filled, so this form is not sent.

    Run it again from the form, once for each approval: the new answer is filled
    in, and an approval of the old one then parks and says which changed. An
    answer that changes again is one the owner is still editing, so it parks.
    """
    review = application.review_json or {}
    log.info("answers_changed_before_click", application_id=str(application.id))
    if not review.get(RERUN_KEY):
        application.review_json = {**review, RERUN_KEY: True}
        await enqueue(session, APPLY_TASK_KIND, {"application_id": str(application.id)})
        return
    names = ", ".join(f"the answer to “{label}”" for label in changed)
    reason = f"changed while the form was being filled: {names}; review it again"
    application.review_json = {
        **review,
        "owner_approved": False,
        "approved_packet": None,
        "reason": reason,
    }
    await transition(
        session, application, ApplicationStatus.NEEDS_REVIEW, payload={"reason": reason}
    )


async def _wait_for_sending(session: AsyncSession, application: Application) -> None:
    """The owner paused sending while this form was filled, so it is not sent.

    The approval stays. A new run waits in the queue, where no worker takes it
    until sending continues, and then fills the form again and sends it once.
    """
    log.info("sending_paused_before_click", application_id=str(application.id))
    await enqueue(session, APPLY_TASK_KIND, {"application_id": str(application.id)})


async def _submit(
    session: AsyncSession,
    application: Application,
    adapter: Any,
    page: Any,
    *,
    submission_sources: dict[str, Any] | None = None,
    changed_answers: Callable[[], Awaitable[list[str]]] | None = None,
) -> None:
    """Send the form and record the receipt. The only path that submits.

    Commits first: filling the form wrote to the application, so this session
    holds its row, and the owner's routes hold the candidate and want the row.

    Order of operations for the submission ledger (defect #16):
    1. Lock candidate and re-read application FOR UPDATE; return if not RUNNING.
    2. Check existing fence for this candidate and job:
       - If fence is 'submitted': park at needs_review (already recorded as submitted).
       - If fence belongs to another application: park at needs_review with conflict keys.
       - If fence belongs to this application and is attempting/uncertain: park at needs_review
         with submission_uncertain=True and warning message.
    3. For automatic submits, lock the profile and enforce the daily limit.
       Read the work-authorization and salary answers again: if one changed since
       the fill, run once more or park, and return without a click.
       If the owner paused sending, queue a run for when it continues, and return.
       Make the fence durable as 'attempting' (or re-arm 'released') and COMMIT
       before the browser clicks.
    4. Call adapter.submit(page):
       - Pre-click refusals (ManualCompletionRequired, SiteError): restore fence
         to prior state ('released' or deleted), commit, and re-raise so
         application fails without submission_uncertain.
       - If submitted=True: set fence to 'submitted', store receipt_json, transition
         to SUBMITTED, and COMMIT immediately. Only then capture screenshot.
       - If other Exception raised or submitted=False: set fence to 'uncertain',
         park at needs_review, set submission_uncertain=True, COMMIT, and
         RETURN NORMALLY (no retry).
       - If BaseException (worker death): fence remains 'attempting' in Postgres,
         which step 2 detects on task retry.
    """
    await session.commit()
    # 1. Lock candidate advisory lock and re-read application FOR UPDATE
    await submissions.lock_candidate(session, application.candidate_id)
    app_locked = await session.get(
        Application, application.id, with_for_update=True, populate_existing=True
    )
    if app_locked is None:
        return
    application = app_locked
    # FOR UPDATE alone does not refresh SQLAlchemy's identity map. A worker
    # may still hold the RUNNING object from before the owner's rejection.
    if application.status != ApplicationStatus.RUNNING.value:
        return

    if await requires_manual_application(session, application.url, application.posting_id):
        raise ManualCompletionRequired(MANUAL_APPLICATION_MESSAGE)

    # 2. find_existing fence for this candidate and job
    fence = await submissions.find_existing(
        session,
        application.candidate_id,
        application.url,
        posting_id=application.posting_id,
        application_id=application.id,
    )
    if fence is not None:
        # A fence belonging to ANOTHER application, in any state: do not click.
        if fence.application_id != application.id:
            msg = (
                f"A submission for this job already exists in application {fence.application_id} "
                f"({fence.url}) with status '{fence.state}'."
            )
            review = dict(application.review_json or {})
            review["reason"] = msg
            review["submission_conflict_application_id"] = str(fence.application_id)
            review["submission_conflict_state"] = fence.state
            review["submission_conflict_by_canonical"] = submissions.through_group(
                fence, application.url
            )
            application.review_json = review
            await transition(
                session,
                application,
                ApplicationStatus.NEEDS_REVIEW,
                payload={
                    "reason": msg,
                    "conflicting_application_id": str(fence.application_id),
                    "conflicting_state": fence.state,
                },
            )
            await session.commit()
            return

        # This application's own fence in state attempting or uncertain: do not click.
        if fence.state in ("attempting", "uncertain"):
            await park_uncertain(session, application, fence)
            await session.commit()
            return

        # Its own row is `submitted` but it is not: the owner marked another
        # application for this job sent, and that confirmed this row. Name the
        # one sent, and say approving cannot help; the approve route refuses.
        if fence.state == "submitted":
            sent = await submissions.sent_through(session, fence)
            msg = (
                f"This job is already recorded as submitted, through application {sent} "
                f"(source: {fence.source}). Approving cannot send it again; "
                "reject this application."
            )
            review = dict(application.review_json or {})
            review["reason"] = msg
            review["submission_recorded_application_id"] = str(sent)
            application.review_json = review
            await transition(
                session,
                application,
                ApplicationStatus.NEEDS_REVIEW,
                payload={
                    "reason": msg,
                    "submitted_by_application_id": str(sent),
                    "source": fence.source,
                },
            )
            await session.commit()
            return

    # 3. Otherwise record this application's fence as 'attempting' and COMMIT,
    # before adapter.submit is called. If the application has a 'released' fence,
    # set that fence back to 'attempting' with a new attempted_at rather than adding a row.
    review = application.review_json or {}
    source = "worker_approved"
    if not review.get("owner_approved"):
        source = submissions.AUTOMATIC_SOURCE
        # FOR NO KEY UPDATE serializes automatic attempts without blocking profile FKs.
        await session.execute(
            select(Profile.id)
            .where(Profile.id == application.profile_id)
            .with_for_update(key_share=True)
        )
        attempted_at = datetime.now(UTC)
        midnight = attempted_at.astimezone(ZoneInfo(CALENDAR_TZ)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        limit = get_settings().auto_submit_daily_limit
        count = await session.scalar(
            select(func.count())
            .select_from(AppliedPosting)
            .join(Application, Application.id == AppliedPosting.application_id)
            .where(
                AppliedPosting.candidate_id == application.candidate_id,
                Application.profile_id == application.profile_id,
                AppliedPosting.attempted_at >= midnight,
                AppliedPosting.state.in_(("attempting", "uncertain", "submitted")),
                or_(
                    AppliedPosting.source == submissions.AUTOMATIC_SOURCE,
                    # Older worker fences kept approval only in the application review.
                    and_(
                        AppliedPosting.source == "worker",
                        Application.review_json["owner_approved"].as_boolean().is_not(True),
                    ),
                ),
            )
        )
        if count is not None and count >= limit:
            reason = f"today's limit of {limit} automatic submissions is reached"
            application.review_json = {**review, "reason": reason}
            await transition(
                session, application, ApplicationStatus.NEEDS_REVIEW, payload={"reason": reason}
            )
            await session.commit()
            return
    else:
        attempted_at = datetime.now(UTC)

    if changed_answers is not None and (changed := await changed_answers()):
        await _run_again_or_park(session, application, changed)
        await session.commit()
        return

    # Read last, so a pause pressed at any time up to here holds.
    if load_worker_controls().sending_paused:
        await _wait_for_sending(session, application)
        await session.commit()
        return

    released_attempt = None
    if fence is not None and fence.state == "released":
        released_attempt = (fence.source, fence.attempted_at)
        fence.state = "attempting"
        fence.source = source
    else:
        fence = await submissions.record(session, application, state="attempting", source=source)
    fence.attempted_at = attempted_at
    await session.commit()

    # 4. Call adapter.submit(page)
    try:
        receipt = await adapter.submit(page)
    except (ManualCompletionRequired, SiteError):
        # A refusal before the click means nothing was sent.
        # Put fence back to state before this attempt and re-raise so handle_apply
        # marks application as failed without submission_uncertain.
        if released_attempt is not None:
            fence.state = "released"
            fence.source, fence.attempted_at = released_attempt
        else:
            await session.delete(fence)
        await session.commit()
        raise
    except Exception as exc:
        log.warning("submit_failed_exception", error=type(exc).__name__)
        receipt = None

    if receipt is not None and not receipt.submitted:
        # Clicked, and the site showed no confirmation (packages/ats/form.py).
        log.warning("submit_unconfirmed", application_id=str(application.id), ats=receipt.ats)

    if receipt is not None and receipt.submitted:
        fence.state = "submitted"
        fence.confirmed_at = datetime.now(UTC)
        application.receipt_json = receipt.model_dump()
        application.submission_sources = submission_sources
        await transition(
            session,
            application,
            ApplicationStatus.SUBMITTED,
            payload={"confirmation": receipt.confirmation_text},
        )
        await session.commit()

        # Only then take the screenshot. A screenshot failure is logged and ignored.
        try:
            screenshot_ref = await _capture(page, application, "submitted.png")
            if screenshot_ref:
                receipt.screenshot_ref = screenshot_ref
                application.receipt_json = receipt.model_dump()
                await session.commit()
        except Exception as exc:  # noqa: BLE001
            log.warning("screenshot_failed", error=type(exc).__name__)
        return

    # It raises any Exception, or returns submitted=False:
    await park_uncertain(session, application, fence)
    await session.commit()


async def _fail(
    session: AsyncSession,
    application: Application,
    reason: FailureReason,
    message: str,
) -> None:
    await transition(
        session,
        application,
        ApplicationStatus.FAILED,
        failure_reason=reason,
        payload={"message": message[:500]},
    )
