"""One place that decides how a posting's résumé is tailored.

Apply (`apps/worker/apply_job.py`), the nightly batch (`batch.py`) and Compare
models (`compare.py`) each call `tailor` here, so they cannot disagree about
which document a posting gets. `TAILOR_MODE` picks:

- `rewrite`, the default: every tailorable bullet goes to the model
  (`rewrite.tailor_bullets`), as it always has.
- `targeted`, opt-in: only the bullets with a supported term to gain go
  (`targeted.revise`). A posting with nothing to gain asks no model, and no
  provider is built for it, which is why `tailor` takes a factory.

Both return one entry per bullet, and a bullet that was not sent or whose
revision was refused is the résumé's own.

A targeted document is read back from its PDF before anything attaches it
(`hold_to_pdf`). The plan is `docs/TARGETED_TAILORING_INTEGRATION.md`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import structlog

from packages.core.config import get_settings
from packages.core.enums import TailorMode
from packages.core.storage import get_storage
from packages.tailor.bullets import tailorable_bullets, tailorable_lines
from packages.tailor.guard import SourceCorpus
from packages.tailor.parse import ParsedResume
from packages.tailor.project_order import ProjectOrder, order_projects
from packages.tailor.project_order import wanted as order_wanted
from packages.tailor.publish import apply_rewrites, was_answered
from packages.tailor.repair import MAX_REPAIRS
from packages.tailor.rewrite import BulletRewrite, TailorResult, tailor_bullets
from packages.tailor.summary import tailor_summary
from packages.tailor.summary import wanted as summary_wanted
from packages.tailor.targeted import NO_GAIN, Plan, Revision, Said, classify, revise
from packages.tailor.verify import PdfCheck, check_pdf

if TYPE_CHECKING:
    from packages.core.models import Project, Resume
    from packages.llm.provider import LLMProvider

log = structlog.get_logger(__name__)

#: Shown wherever a score sits beside a tailored résumé. The scores count
#: matched text and read a layout. They are not a forecast.
HEURISTIC_NOTICE = (
    "Scores are heuristics about text matching and layout, not predictions of hiring success."
)


def active_mode(mode: str | None = None) -> TailorMode:
    """`mode` if the caller named one, else the setting. A typo raises."""
    return TailorMode(mode if mode is not None else get_settings().tailor_mode)


@dataclass(frozen=True)
class Tailored:
    """What one tailoring pass produced, in either mode."""

    result: TailorResult
    mode: TailorMode
    #: Targeted only. The sorting of the posting's terms, which costs no call.
    plan: Plan | None = None
    #: Targeted only, and None when nothing was asked of a model.
    revision: Revision | None = None
    #: Targeted only: the plan had no bullet to send.
    no_gain: bool = False
    gained: tuple[str, ...] = ()
    refusals: tuple[str, ...] = ()
    #: Why the projects are in the owner's order although another was asked for.
    order_note: str | None = None
    #: Calls actually made, answered or not: what the quota is charged.
    calls: int = 0
    #: Whether any call was answered. Without one no model wrote any of this
    #: document, so nothing may be recorded as having answered it.
    answered: bool = False

    @property
    def message(self) -> str:
        if self.revision is not None:
            return self.revision.message
        if self.no_gain and self.result.project_order:
            return "no bullet needed changing; projects put in this posting's order"
        if self.no_gain:
            return NO_GAIN
        return f"{self.result.changed_count} bullets rewritten"


def plan_needed_calls(
    parsed: ParsedResume,
    posting_text: str,
    *,
    projects: Sequence[Project] = (),
    mode: str | None = None,
    linked: Mapping[str, str] | None = None,
) -> int:
    """The most calls tailoring this posting can make, for a quota check.

    Rewriting sends every tailorable bullet, and a refused one once more
    (`repair.MAX_REPAIRS`). A targeted run sends only the bullets its plan
    names, each at most twice (`targeted.MAX_ATTEMPTS`), and working that out
    asks no model.

    Second opinions are not in it: only Kaggle gives them, and it has no
    daily allowance (`second_opinion.py`).
    """
    beside = int(summary_wanted(parsed)) + int(order_wanted(parsed))
    _, bullets = tailorable_bullets(parsed)
    if not bullets:
        return beside
    if active_mode(mode) is TailorMode.TARGETED:
        plan = classify(parsed, posting_text, projects=projects, linked=linked)
        return plan.calls_needed + beside
    return len(bullets) * (1 + MAX_REPAIRS) + beside


async def tailor(
    provider_factory: Callable[[], LLMProvider],
    parsed: ParsedResume,
    posting_text: str,
    *,
    projects: Sequence[Project] = (),
    corpus: SourceCorpus | None = None,
    mode: str | None = None,
    plan: Plan | None = None,
    linked: Mapping[str, str] | None = None,
) -> Tailored:
    """Tailor `parsed` for the posting, in the mode in force.

    `provider_factory` is called at most once, and not at all for a targeted
    run with nothing to gain and nothing below to ask. With `TAILOR_SUMMARY`
    on, the summary is one more call (`summary.py`), and with
    `TAILOR_PROJECT_ORDER` on so is the projects' order (`project_order.py`).
    `linked` is
    `evidence.linked_evidence`: the repositories the owner linked to the
    résumé's projects.
    """
    built: list[LLMProvider] = []

    def provider() -> LLMProvider:
        # Built once, and only when something is asked: a targeted run with
        # nothing to gain and no summary to write builds none.
        if not built:
            built.append(provider_factory())
        return built[0]

    tailored = await _tailor_bullets(
        provider,
        parsed,
        posting_text,
        projects=projects,
        corpus=corpus,
        mode=mode,
        plan=plan,
        linked=linked,
    )
    if summary_wanted(parsed):
        rewrite = await tailor_summary(
            provider(),
            parsed,
            posting_text,
            corpus or SourceCorpus.from_resume(parsed, linked=linked),
        )
        tailored = _with_summary(tailored, rewrite)
    if order_wanted(parsed):
        shown = apply_rewrites(parsed, tailored.result)
        chosen = await order_projects(provider(), parsed, posting_text, shown=shown)
        tailored = _with_order(tailored, chosen)
    return tailored


def _with_order(tailored: Tailored, chosen: ProjectOrder) -> Tailored:
    """`tailored` with the projects' order, and why there is none where it was refused.

    Not counted as a refused rewrite: the guard refused nothing, and no line
    was going to change.
    """
    result = tailored.result.model_copy(
        update={
            "project_order": chosen.order,
            "provider_failures": tailored.result.provider_failures + int(chosen.provider_failed),
        }
    )
    refusals = tailored.refusals
    if chosen.refused and not chosen.provider_failed:
        refusals = (*refusals, f"projects kept in your order: {chosen.refused}")
    note = "the model did not answer" if chosen.provider_failed else chosen.refused
    return replace(
        tailored,
        result=result,
        refusals=refusals,
        order_note=note,
        calls=tailored.calls + chosen.calls,
        answered=tailored.answered or not chosen.provider_failed,
    )


def _with_summary(tailored: Tailored, rewrite: BulletRewrite | None) -> Tailored:
    """`tailored` with the summary's rewrite, counted where a bullet's would be."""
    if rewrite is None:
        return tailored
    result = tailored.result.model_copy(
        update={
            "summary": rewrite,
            "rejected": tailored.result.rejected + int(rewrite.guard_refused),
            "provider_failures": tailored.result.provider_failures + int(rewrite.provider_failed),
            "unverified": tailored.result.unverified + int(bool(rewrite.unverified)),
        }
    )
    refusals = tailored.refusals
    if rewrite.guard_refused and rewrite.rejected_reason:
        refusals = (*refusals, rewrite.rejected_reason)
    return replace(
        tailored,
        result=result,
        refusals=refusals,
        calls=tailored.calls + 1,
        answered=tailored.answered or not rewrite.provider_failed,
    )


async def _tailor_bullets(
    provider: Callable[[], LLMProvider],
    parsed: ParsedResume,
    posting_text: str,
    *,
    projects: Sequence[Project],
    corpus: SourceCorpus | None,
    mode: str | None,
    plan: Plan | None,
    linked: Mapping[str, str] | None,
) -> Tailored:
    chosen = active_mode(mode)

    if chosen is TailorMode.TARGETED:
        plan = plan or classify(parsed, posting_text, projects=projects, linked=linked)
        if not plan.targets:
            log.info("targeted_tailor_no_gain")
            unchanged = [BulletRewrite(original=b, tailored=b) for b in plan.bullets]
            return Tailored(
                result=TailorResult(bullets=unchanged), mode=chosen, plan=plan, no_gain=True
            )

        revision = await revise(
            provider(), parsed, posting_text, projects=projects, plan=plan, linked=linked
        )
        return Tailored(
            result=revision.result,
            mode=chosen,
            plan=plan,
            revision=revision,
            gained=revision.gained,
            refusals=tuple(r for outcome in revision.outcomes for r in outcome.refusals),
            calls=revision.calls,
            answered=revision.was_answered,
        )

    lines = tailorable_lines(parsed)
    result = await tailor_bullets(
        provider(),
        [line for _, line in lines],
        posting_text,
        corpus or SourceCorpus.from_resume(parsed, linked=linked),
        [section for section, _ in lines],
    )
    calls = sum(bullet.attempts + bullet.opinions for bullet in result.bullets)
    return Tailored(result=result, mode=chosen, calls=calls, answered=was_answered(result))


@dataclass(frozen=True)
class PdfVerdict:
    """Whether a published PDF holds what its résumé says."""

    ok: bool
    #: Why not, in words for the review screen. None when it does.
    reason: str | None = None
    #: None when the file could not be read back at all.
    check: PdfCheck | None = None

    def as_dict(self) -> dict[str, Any]:
        """For the review payload. The owner's own screen, so it names what is missing."""
        check = self.check
        return {
            "ok": self.ok,
            "missing_terms": list(check.missing_terms) if check else [],
            "missing_figures": list(check.missing_figures) if check else [],
            "missing_technologies": list(check.missing_technologies) if check else [],
            "parse_findings": list(check.parse_findings) if check else [],
            "layout_findings": list(check.layout_findings) if check else [],
        }


def _what_is_missing(check: PdfCheck) -> str:
    found = []
    if check.extracted_chars == 0:
        found.append("no text could be read from it")
    if check.garbled:
        found.append("its text is garbled")
    if check.missing_terms:
        found.append(f"terms: {', '.join(check.missing_terms)}")
    if check.missing_figures:
        found.append(f"figures: {', '.join(check.missing_figures)}")
    if check.missing_technologies:
        found.append(f"technologies: {', '.join(check.missing_technologies)}")
    return "; ".join(found)


def _rendered_from(
    published: Resume, parsed: ParsedResume, result: TailorResult, posting_text: str
) -> ParsedResume:
    """The résumé `published` was rendered from.

    `publish_tailored` stores exactly that. In the compact layout it is the
    one page (`one_page.py`): held to the whole résumé, every project left off
    would read as lost figures and technologies, and nothing would ever be
    attached. A row with nothing stored is rebuilt from the rewrites.
    """
    stored = ParsedResume.model_validate(published.parsed_json or {})
    if any(stored.sections.values()):
        return stored
    return apply_rewrites(parsed, result, posting_text=posting_text)


def hold_to_pdf(
    published: Resume,
    parsed: ParsedResume,
    result: TailorResult,
    posting_text: str,
    gained: Sequence[str],
) -> PdfVerdict:
    """Read the PDF that was just published and hold it to its résumé.

    A document that fails is not to be attached, and it is taken out of the
    tailoring cache here: `publish_tailored` wrote its key before anything
    had read the file, and a later run for the same posting would otherwise
    be handed the refused document as a cache hit. The row and the file stay,
    attached to nothing, for the owner to look at.

    The log line carries counts. What is missing is a term, a figure or a
    technology off the résumé (§10); the verdict has them for the owner.
    """
    try:
        pdf = get_storage().get(published.storage_ref)
        page = _rendered_from(published, parsed, result, posting_text)
        on_page = Said(" ".join(line for lines in page.sections.values() for line in lines))
        check = check_pdf(pdf, page, terms=[term for term in gained if on_page.says(term)])
    except Exception as exc:  # noqa: BLE001 - unreadable is a failed check, not a crash
        published.tailored_key = None
        log.warning("tailored_pdf_unreadable", error=type(exc).__name__)
        return PdfVerdict(ok=False, reason="the tailored PDF could not be read back")

    if check.ok:
        return PdfVerdict(ok=True, check=check)

    published.tailored_key = None
    log.warning(
        "tailored_pdf_check_failed",
        missing_terms=len(check.missing_terms),
        missing_figures=len(check.missing_figures),
        missing_technologies=len(check.missing_technologies),
        extracted_chars=check.extracted_chars,
        garbled=check.garbled,
    )
    return PdfVerdict(
        ok=False,
        reason=f"PDF verification failed ({_what_is_missing(check)})",
        check=check,
    )


__all__ = [
    "HEURISTIC_NOTICE",
    "PdfVerdict",
    "Tailored",
    "active_mode",
    "hold_to_pdf",
    "plan_needed_calls",
    "tailor",
]
