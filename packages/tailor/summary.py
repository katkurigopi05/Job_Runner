"""The summary at the top of a résumé, written for one posting.

The owner's choice of 2026-12-10, from the résumé prompt nine friends were
placed with: a two-to-three line summary that leads with what the posting
asks for. Asked for as "built only from résumé facts, reviewed like any
bullet". On with `TAILOR_SUMMARY=true`; one call per posting.

`rewrite.vet` judges it, and two things differ from a bullet:

- **The guard switch does not reach the facts.** §2.1's switch (amended
  2026-12-01) lets a *bullet* keep a posting term the résumé does not back.
  A summary keeps none: a posting term the résumé does not back, a name no
  source has and a raised claim are refused with the guard off too, and the
  prompt lists the posting's unbacked terms as off limits either way.
- **Joining facts is a summary's job.** The recombination check refuses two
  of the résumé's facts set side by side; on the owner's own summary it
  refused a reorder of its words, across a full stop. With the guard off a
  join is kept and listed as unverified on the review diff, like any waived
  check. With the guard on it is refused, like a bullet's.

What the summary states is never dropped (`vet`'s dropped-technology, figure
and fact checks), and it grows by at most `MAX_SUMMARY_GROWTH`, because a
compact page has no room for more.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import structlog

from packages.core.config import Settings, get_settings
from packages.llm.prompts import TAILOR_SUMMARY_SYSTEM
from packages.llm.router import temperature_for
from packages.tailor.guard import SourceCorpus, claim_strength_refusal
from packages.tailor.keywords import TermReport, analyze, borrowed_terms
from packages.tailor.parse import ParsedResume
from packages.tailor.rewrite import BulletRewrite, _clean, guard_enforced, is_substantive, vet

if TYPE_CHECKING:
    from packages.llm.provider import LLMProvider

log = structlog.get_logger(__name__)

SUMMARY_SECTION = "summary"

#: How much longer the summary may come back. The owner's run three lines in
#: the compact layout, the prompt's two to three.
MAX_SUMMARY_GROWTH = 1.1


def summary_of(parsed: ParsedResume) -> str | None:
    """The résumé's summary as one paragraph, or None when it has none."""
    text = " ".join(line.strip() for line in parsed.section(SUMMARY_SECTION) if line.strip())
    return text or None


def wanted(parsed: ParsedResume, settings: Settings | None = None) -> bool:
    """Whether tailoring writes this résumé's summary for the posting."""
    return (settings or get_settings()).tailor_summary and summary_of(parsed) is not None


def vet_summary(
    original: str,
    candidate: str,
    corpus: SourceCorpus,
    forbidden: tuple[str, ...],
    *,
    enforced: bool,
) -> tuple[bool, str | None, list[str]]:
    """Whether a summary rewrite may be used, why not, and what is unverified."""
    accepted, reason, report = vet(
        original, candidate, corpus, forbidden, fabrication_guard=enforced
    )
    if not accepted:
        return False, reason, []
    if len(candidate) > len(original) * MAX_SUMMARY_GROWTH:
        return False, "longer than the summary it replaces; the page has no room for it", []
    if not report.waived:
        return True, None, []
    # The guard is off and waived something. Only a join may stay waived.
    borrowed = borrowed_terms(original, candidate, forbidden)
    if borrowed:
        terms = ", ".join(repr(term) for term in borrowed)
        return False, f"takes {terms} from the posting; the résumé does not support it", []
    if not report.ok:
        return False, report.summary(), []
    stronger = claim_strength_refusal(original, candidate)
    if stronger is not None:
        return False, stronger, []
    return True, None, list(report.waived)


def _user_prompt(summary: str, job_description: str, terms: TermReport) -> str:
    parts = [f"Job description:\n{job_description.strip()[:4000]}"]
    if terms.supported:
        parts.append("SUPPORTED TERMS (safe to work in):\n" + ", ".join(terms.supported))
    if terms.missing:
        parts.append("OFF-LIMITS TERMS (never use):\n" + ", ".join(terms.missing[:25]))
    parts.append(f"Original summary:\n{summary}")
    parts.append("Rewritten summary:")
    return "\n\n".join(parts)


async def tailor_summary(
    provider: LLMProvider,
    parsed: ParsedResume,
    job_description: str,
    corpus: SourceCorpus,
    *,
    terms: TermReport | None = None,
    enforced: bool | None = None,
) -> BulletRewrite | None:
    """The summary rewritten for the posting, or the owner's when refused.

    None, and no call, when the résumé has no summary.
    """
    original = summary_of(parsed)
    if original is None:
        return None
    terms = terms or analyze(job_description, corpus)
    try:
        raw = await provider.complete(
            TAILOR_SUMMARY_SYSTEM.text,
            _user_prompt(original, job_description, terms),
            max_tokens=400,
            temperature=temperature_for("tailor_resume"),
        )
    except Exception as exc:  # noqa: BLE001 - a provider failure keeps the owner's
        log.warning("tailor_summary_provider_failed", error=type(exc).__name__)
        return BulletRewrite(
            original=original,
            tailored=original,
            rejected_reason=f"provider error: {type(exc).__name__}",
            provider_failed=True,
        )

    candidate = _clean(raw, original)
    accepted, reason, unverified = vet_summary(
        original,
        candidate,
        corpus,
        tuple(terms.missing),
        enforced=guard_enforced(enforced),
    )
    if not accepted:
        # The reason only: the candidate is résumé content (§10).
        log.info("tailor_summary_rejected", reason=reason)
        return BulletRewrite(original=original, tailored=original, rejected_reason=reason)
    if not is_substantive(original, candidate):
        return BulletRewrite(original=original, tailored=original)
    if unverified:
        log.info("tailor_summary_unverified_kept", reasons=len(unverified))
    return BulletRewrite(original=original, tailored=candidate, changed=True, unverified=unverified)


__all__ = [
    "MAX_SUMMARY_GROWTH",
    "SUMMARY_SECTION",
    "summary_of",
    "tailor_summary",
    "vet_summary",
    "wanted",
]
