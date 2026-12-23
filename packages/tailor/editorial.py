"""Editorial mode: reword up to eight bullets of a draft for clarity and impact.

Off unless the owner ticks it. The targeted pass changes a bullet only to add a
term it backs; this one may change a bullet that misses nothing. Each bullet is
one `line_edit` request, with the same prompt, checks, one call and one repair,
so what may be written here is what may be written there.

One rule is stricter than for a line the owner asked about. The guard, and so
`scope.enlarges`, refuses whatever the owner's setting says, because nobody
reads these proposals one at a time before the draft shows them.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field

import structlog

from packages.core.models import Project
from packages.core.timing import Step, step
from packages.llm.provider import LLMProvider
from packages.tailor.bullets import rewritable_indices, tailorable_sections
from packages.tailor.document_plan import build_plan
from packages.tailor.guard import SourceCorpus
from packages.tailor.keywords import analyze
from packages.tailor.line_edit import Tried, failure_reason, find_line, prepare
from packages.tailor.parse import ParsedResume
from packages.tailor.plan_contract import LineAsk
from packages.tailor.rewrite import BulletRewrite
from packages.tailor.studio import RoleTrack
from packages.tailor.targeted import Plan, run_rewrites

log = structlog.get_logger(__name__)

MAX_BULLETS = 8
_WANTED = "Make it clearer and stronger without enlarging what was done."


@dataclass(frozen=True)
class EditorialMode:
    """The owner's choice. The sample is style only: never stored, logged or evidence."""

    provider: Callable[[], LLMProvider]
    writing_sample: str = field(default="", repr=False)


@dataclass(frozen=True)
class EditorialPass:
    """What came of it: a rewrite for each bullet sent, by its place in the plan."""

    rewrites: Mapping[int, BulletRewrite]
    calls: int = 0
    model: LLMProvider | None = None


async def improve(
    mode: EditorialMode,
    resume: ParsedResume,
    corpus: SourceCorpus,
    job_description: str,
    plan: Plan,
    track: RoleTrack,
    *,
    locked: Collection[str] = (),
    asked: Collection[int] = (),
    projects: Sequence[Project] = (),
    model: LLMProvider | None = None,
) -> EditorialPass:
    """Reword the bullets that matter most to this posting. Every failure keeps its line.

    `resume` and `plan` are the draft's own. `asked` are the bullets another
    pass already sent, and `model` is what it sent them to. A provider is built
    only when there is a bullet to send.
    """
    with step(Step.PLANNING):
        chosen = _chosen(resume, corpus, job_description, plan, track, locked, asked, projects)
    if not chosen:
        return EditorialPass({})
    if model is None:
        try:
            model = mode.provider()
        except Exception as exc:  # noqa: BLE001 - no model keeps the lines
            log.warning("editorial_no_provider", error=type(exc).__name__)
            reason = failure_reason(exc)
            return EditorialPass(
                {
                    index: BulletRewrite(
                        original=ask.current,
                        tailored=ask.current,
                        rejected_reason=reason,
                        provider_failed=True,
                    )
                    for index, ask in chosen.items()
                }
            )
    terms = analyze(job_description, corpus)
    pending = [
        prepare(
            model,
            resume,
            corpus,
            terms,
            ask,
            find_line(resume, corpus, ask),
            enforced=True,
            wanted=_WANTED,
            writing_sample=mode.writing_sample,
        )
        for ask in chosen.values()
    ]
    tried = await run_rewrites(model, pending)
    return EditorialPass(
        {index: _rewrite(one) for index, one in zip(chosen, tried, strict=True)},
        calls=sum(one.calls for one in tried),
        model=model,
    )


def _chosen(
    resume: ParsedResume,
    corpus: SourceCorpus,
    job_description: str,
    plan: Plan,
    track: RoleTrack,
    locked: Collection[str],
    asked: Collection[int],
    projects: Sequence[Project],
) -> dict[int, LineAsk]:
    """The bullets to send by their place in the plan: its lead lines, then the rest in order."""
    lead = build_plan(
        resume,
        corpus,
        job_description,
        classified=plan,
        # Only the lead lines are read, and they do not depend on the version.
        resume_id=uuid.UUID(int=0),
        track=track,
        projects=projects,
    ).lead_with
    first = {line.line_id: place for place, line in enumerate(lead)}
    places = [
        (section, position)
        for section in tailorable_sections(resume)
        for position in rewritable_indices(resume.section(section))
    ]
    open_lines = [
        (index, f"{section}:{position}", resume.section(section)[position])
        for index, (section, position) in enumerate(places)
        if section not in locked and index not in asked
    ]
    ranked = sorted(open_lines, key=lambda row: first.get(row[1], len(first)))
    return {
        index: LineAsk(line_id=line_id, current=text, action="stronger")
        for index, line_id, text in ranked[:MAX_BULLETS]
    }


def _rewrite(tried: Tried) -> BulletRewrite:
    proposal = tried.proposal
    if proposal.proposed is None:
        return BulletRewrite(
            original=proposal.original,
            tailored=proposal.original,
            rejected_reason=proposal.reason,
            provider_failed=tried.has_failed,
        )
    return BulletRewrite(original=proposal.original, tailored=proposal.proposed, changed=True)
