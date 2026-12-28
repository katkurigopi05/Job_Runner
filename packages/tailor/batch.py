"""Tailor ahead of time, so the morning queue is already built.

Tailoring is the slowest thing in the apply pipeline and the only part that
spends a quota. Doing it inside `apply_job` means every application waits on a
model, and at fifty a day that is the difference between a queue that flows
and one that stalls on each card.

So it moves out of the critical path: run this overnight, and by morning every
posting worth applying to already has a rendered PDF attached to its `Match`.
The apply pipeline reuses it and never calls a model at all.

## What gets tailored, and why that gate matters

**Only postings the owner marked `interested`.** Not the whole match feed.
That is not a performance choice — it is what makes the quota arithmetic work.
The free tier this project targets cannot cover five bullets × every scored
posting, and it does not need to: the owner applies to the ones they picked.
Swiping is what turns "tailor everything" into "tailor thirty things".

## Stopping before the allowance is gone

A batch that spends the last of the day's calls halfway through leaves the
owner with a half-tailored queue and no way to tell which half. This reserves
a margin and stops cleanly while it can still report what it did, rather than
discovering the limit by hitting it.

## What it does not do

Retry a posting that failed. A provider error is recorded and the posting is
left untailored, which is a state the apply pipeline already handles by
sending the base résumé. Retrying inside a batch turns one bad night into a
quota spent entirely on failures.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.enums import TailorMode
from packages.core.models import Match, Posting, Profile, Project, Resume
from packages.github.select import required_skills, select_projects
from packages.llm import quota
from packages.llm.provider import LLMProvider
from packages.llm.timing import capture_usage
from packages.tailor.bullets import tailorable_bullets
from packages.tailor.cache import find_cached, tailoring_key
from packages.tailor.dispatch import active_mode, hold_to_pdf, plan_needed_calls, tailor
from packages.tailor.evidence import evidence_digest, linked_evidence, matched_job_terms
from packages.tailor.guard_switch import keeps_guard
from packages.tailor.parse import ParsedResume
from packages.tailor.project_selection import saved_projects_for
from packages.tailor.publish import publish_tailored, unanswered
from packages.tailor.targeted import NO_GAIN

log = structlog.get_logger(__name__)

#: Calls held back from the day's allowance. Enough for the owner to tailor a
#: couple of things by hand afterwards, and enough that the batch stops while
#: it can still report rather than while raising.
QUOTA_MARGIN = 20

#: Default ceiling on one run. A batch is meant to finish overnight, and an
#: unbounded one across a large feed will not.
DEFAULT_LIMIT = 50


@dataclass
class BatchResult:
    tailored: int = 0
    #: Served from an earlier tailoring of the same posting. Counted apart from
    #: `tailored` because the two cost different things: one spent model calls
    #: and uploaded a résumé, the other sent nothing.
    reused: int = 0
    skipped_existing: int = 0
    failed: int = 0
    #: Set when the run stopped early rather than finishing its list.
    stopped_reason: str | None = None
    calls_spent: int = 0
    per_posting: list[tuple[str, str]] = field(default_factory=list)

    def summary(self) -> str:
        base = (
            f"{self.tailored} tailored, {self.reused} reused, "
            f"{self.skipped_existing} already done, "
            f"{self.failed} failed, ~{self.calls_spent} calls"
        )
        return f"{base} — stopped: {self.stopped_reason}" if self.stopped_reason else base


async def pending(
    session: AsyncSession,
    profile_id: str | None = None,
    *,
    limit: int | None = DEFAULT_LIMIT,
) -> list[tuple[Match, Posting]]:
    """Matches the owner kept that have no tailored résumé yet.

    Highest score first, so a run cut short by the quota has spent it on the
    strongest matches rather than on whatever the database returned first.
    `limit=None` is all of them.
    """
    stmt = (
        select(Match, Posting)
        .join(Posting, Posting.id == Match.posting_id)
        .where(
            Match.decision == "interested",
            Match.tailored_resume_id.is_(None),
            Posting.closed_at.is_(None),
            Posting.description_raw.is_not(None),
        )
        .order_by(Match.score.desc())
        .limit(limit)
    )
    if profile_id is not None:
        stmt = stmt.where(Match.profile_id == profile_id)
    return [(match, posting) for match, posting in (await session.execute(stmt)).all()]


@keeps_guard
async def run(
    session: AsyncSession,
    provider: LLMProvider,
    *,
    profile_id: str | None = None,
    limit: int = DEFAULT_LIMIT,
) -> BatchResult:
    """Tailor everything pending, stopping before the allowance runs out."""
    result = BatchResult()
    mode = active_mode()
    # A posting with nothing to gain is passed over and stays pending, and
    # under `targeted` that is most of them. Held to the ceiling as well, the
    # same fifty would be read every night and nothing below them ever
    # reached. So a targeted run reads the whole list, which asks no model,
    # and counts towards the ceiling only the postings it had work for.
    work = await pending(session, profile_id, limit=None if mode is TailorMode.TARGETED else limit)
    if not work:
        return result

    provider_name = getattr(provider, "name", "unknown")
    worked = 0

    for match, posting in work:
        if worked >= limit:
            break

        profile = await session.get(Profile, match.profile_id)
        if profile is None or profile.base_resume_id is None:
            result.failed += 1
            continue

        resume = await session.get(Resume, profile.base_resume_id)
        if resume is None or not resume.parsed_json:
            result.failed += 1
            continue

        parsed = ParsedResume.model_validate(resume.parsed_json)
        _, bullets = tailorable_bullets(parsed)
        if not bullets:
            result.failed += 1
            continue

        posting_text = posting.description_raw or ""
        if required_skills(posting_text):
            relevant_projects = await saved_projects_for(
                session, profile.candidate_id, posting_text
            )
        else:
            # Preserve the batch's original salient-term fallback. Apply's
            # semantic fallback and Studio's role-preset fallback are separate.
            inventory = list(
                (
                    await session.scalars(
                        select(Project).where(Project.candidate_id == profile.candidate_id)
                    )
                ).all()
            )
            relevant_projects = [
                project
                for project in select_projects(inventory, posting_text)
                if project.pinned or matched_job_terms(project, posting_text)
            ]

        linked = await linked_evidence(session, profile.candidate_id)
        needed_calls = plan_needed_calls(
            parsed,
            posting.description_raw or "",
            projects=relevant_projects,
            mode=mode,
            linked=linked,
        )

        # Checked per posting rather than once: the count moves as the batch
        # spends it, and the point is to stop before the last call, not after.
        left = quota.remaining(provider_name)
        if left is not None and left <= QUOTA_MARGIN + needed_calls:
            result.stopped_reason = (
                f"{provider_name} has ~{left} calls left today; stopping with a margin "
                "rather than leaving the queue half-tailored"
            )
            break

        # A targeted run with no bullet to revise and no project to add would
        # store the base résumé under another version number. Passed over
        # instead: not a failure, no call, and still pending, so a later
        # night sorts it again in case the posting or the résumé has changed.
        if mode is TailorMode.TARGETED and needed_calls == 0 and not relevant_projects:
            result.per_posting.append((posting.title or str(posting.id), NO_GAIN))
            continue
        worked += 1

        # Before the model, not after: the point is to not make the call. §15
        # predicted this would start costing once tailoring went remote, and
        # the audit trail says it has.
        cache_key = tailoring_key(
            source_resume_id=resume.id,
            content_hash=posting.content_hash,
            projects=relevant_projects,
            provider=provider_name,
            model=getattr(provider, "model", None),
            mode=mode,
            evidence=evidence_digest(linked),
        )
        cached = await find_cached(session, candidate_id=profile.candidate_id, key=cache_key)
        if cached is not None:
            match.tailored_resume_id = cached.id
            result.reused += 1
            result.per_posting.append(
                (posting.title or str(posting.id), "reused an earlier tailoring")
            )
            await session.flush()
            continue

        try:
            with capture_usage() as usage:
                tailored = await tailor(
                    lambda: provider,
                    parsed,
                    posting.description_raw or "",
                    projects=relevant_projects,
                    mode=mode,
                    linked=linked,
                )
            rewrites = tailored.result
        except Exception as exc:  # noqa: BLE001 - one posting must not end the night
            log.warning("batch_tailor_failed", error=type(exc).__name__)
            result.failed += 1
            continue

        # Per posting, and after the call — not `provider_name` from the top of
        # the run. An overnight batch is the likeliest place to exhaust the
        # remote allowance partway, which leaves some of the night's résumés
        # written by Gemini and the rest by the local model. One name captured
        # once would label every one of them wrong from the exhaustion onward,
        # and the apply pipeline serves these rows straight to the review
        # screen without ever calling a provider again.
        #
        # And nobody, when a targeted run had no bullet to send: the document
        # is then the base with its projects added, and no model wrote it.
        answered_by = (
            getattr(provider, "answered_by", None) or provider_name if tailored.answered else None
        )

        result.calls_spent += tailored.calls

        unfinished = unanswered(rewrites)
        if unfinished:
            result.failed += 1
            result.per_posting.append(
                (
                    posting.title or str(posting.id),
                    f"{unfinished} provider failures; left pending for retry",
                )
            )
            continue

        # Every rewrite refused means the output is the source résumé. Storing
        # it would spend a row and a render to attach a document identical to
        # the one already on the profile, and would make the apply pipeline
        # report a tailored résumé that is not tailored.
        if all(rewrite.used_fallback for rewrite in rewrites.bullets) and not relevant_projects:
            result.failed += 1
            result.per_posting.append((posting.title or str(posting.id), "every rewrite refused"))
            continue

        from packages.tailor.publish import GroundingBlocked

        try:
            published = await publish_tailored(
                session,
                candidate_id=profile.candidate_id,
                source_resume_id=resume.id,
                parsed=parsed,
                result=rewrites,
                projects=relevant_projects,
                posting_text=posting.description_raw or "",
                tailored_key=cache_key,
                posting_id=posting.id,
                answered_by=answered_by,
                mode=mode,
                order_note=tailored.order_note,
                usage=usage,
                profile_id=profile.id,
            )
        except GroundingBlocked as exc:
            result.failed += 1
            result.per_posting.append((posting.title or str(posting.id), str(exc)))
            continue
        if published is None:
            result.failed += 1
            continue

        # A targeted document is read back from its PDF before it is attached
        # to the match, because apply reuses what was prepared here without
        # reading it again. One that fails is taken out of the cache too
        # (`hold_to_pdf`), so the posting stays pending and a later night
        # starts over.
        if mode is TailorMode.TARGETED:
            verdict = hold_to_pdf(
                published, parsed, rewrites, posting.description_raw or "", tailored.gained
            )
            if not verdict.ok:
                result.failed += 1
                result.per_posting.append(
                    (
                        posting.title or str(posting.id),
                        "the PDF did not hold what the résumé says; left pending",
                    )
                )
                await session.flush()
                continue

        match.tailored_resume_id = published.id
        result.tailored += 1
        project_label = (
            f", {len(relevant_projects)} GitHub "
            f"{'project' if len(relevant_projects) == 1 else 'projects'} added"
            if relevant_projects
            else ""
        )
        result.per_posting.append(
            (
                posting.title or str(posting.id),
                f"{rewrites.changed_count} bullets rewritten{project_label}",
            )
        )
        await session.flush()

    await session.commit()
    log.info("batch_tailor_complete", summary=result.summary())
    return result
