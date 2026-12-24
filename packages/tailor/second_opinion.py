"""Qwen4 reads a rewrite against the owner's lines, beside the guard (§2.1).

The guard matches words, so with it on it refuses "Proofread the poster" for
"Checked the poster for typing errors", and passes two true facts put together
untruly. On 200 edits nobody had tuned against, the guard kept 66 of 100
honest ones and 11 of 100 false ones; with this beside it, 87 and 1
(2026-12-24, owner's decision the same day).

- A line the guard keeps is kept only if this says the same facts.
- A line the guard refuses over its wording alone is kept if this does. A
  figure, a tool, a dropped fact, a raised claim or a blank is never its call
  (`_is_wording`).
- With no answer, or a model whose card does not say it may
  (`checks_rewrites`), the guard decides alone.

Only the owner's own lines go to the model, and to the one that wrote the
rewrite. Its words are shown on the review screen and never logged.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace

import structlog
from pydantic import BaseModel, Field

from packages.core.timing import Step, step
from packages.llm.cards import CARDS
from packages.llm.prompts import TAILOR_SECOND_OPINION
from packages.llm.provider import LLMProvider
from packages.llm.structured import complete_structured
from packages.matching.skill_vocab import find_skills
from packages.tailor import figures
from packages.tailor.guard import EntityKind, extract_entities
from packages.tailor.names import written_as_names
from packages.tailor.repair import Checked

log = structlog.get_logger(__name__)

#: Lines of the entry the model is shown, this one first.
_MAX_LINES = 14
#: The refusals that are about how a line is worded. First words of a reason,
#: as `rewrite.vet` and `scope.enlarges` write it.
_WORDING = re.compile(
    r"\d+ unsupported: (?!.*(?:scope|number|year) ')(?!.*\+\d+ more\))|combines .+ — each appears"
    r"|adds .+, which your line does not say$|says .+, which your line does not say you did$"
)
#: What a line refused here is told, and what a second try reads.
REASON = "says something your line does not: "


class Opinion(BaseModel):
    """`difference` comes first, so the model looks before it decides."""

    difference: str = Field(max_length=400)
    same_facts: bool


def gives_opinions(provider: str | None, model: str | None) -> bool:
    """Whether this model was measured doing it. The cache key asks as well."""
    card = CARDS.get(model or "")
    return provider == "kaggle" and card is not None and card.checks_rewrites


async def settle(
    provider: LLMProvider, line: str, checked: Checked, marks: Sequence[str], entry: Sequence[str]
) -> Checked:
    """`checked`, once the second opinion has been heard.

    `marks` is what the guard would only have marked if it were off, and empty
    when it would have refused the line even then.
    """
    asks = gives_opinions(getattr(provider, "name", None), getattr(provider, "model", None))
    if not checked.substantive or not asks:
        return checked
    if checked.refused is not None and not _is_wording(line, checked.candidate, marks):
        return checked
    opinion = await _ask(provider, line, checked.candidate, entry)
    heard = replace(checked, opinions=checked.opinions + 1)
    if opinion is None:
        return replace(heard, opinion_missing=True)
    if opinion.same_facts:
        return replace(heard, refused=None, findings=(), cleared=checked.refused)
    if checked.refused is not None:
        return heard
    reason = REASON + " ".join(opinion.difference.split())
    return replace(heard, refused=reason, findings=(reason,))


def _is_wording(line: str, candidate: str, marks: Sequence[str]) -> bool:
    """Whether every reason is about words, and the rewrite adds no figure, name or rank."""
    if not marks or not all(_WORDING.match(mark) for mark in marks):
        return False
    if figures.stated(candidate) != figures.stated(line) or _ranks(candidate) - _ranks(line):
        return False
    had = {skill.key for skill in find_skills(line)}
    if any(skill.key not in had for skill in find_skills(candidate)):
        return False
    said = line.lower()
    # Letters in capitals may be the line's own words cut short: "HTML" for
    # "HyperText Markup Language". Whether they are is what is asked.
    return all(name.lower() in said or name.isupper() for name in written_as_names(candidate))


def _ranks(text: str) -> set[str]:
    """The words of `text` that say who was in charge: "led", "owned"."""
    return {e.normalized for e in extract_entities(text) if e.kind is EntityKind.SCOPE}


async def _ask(
    provider: LLMProvider, line: str, candidate: str, entry: Sequence[str]
) -> Opinion | None:
    others = [own for own in entry if own.strip() and own.strip() != line.strip()]
    source = "\n".join(f"- {own.strip()}" for own in [line, *others][:_MAX_LINES])
    try:
        with step(Step.MODEL_CALLS):
            return await complete_structured(
                provider,
                f"Source lines:\n{source}\n\nLine: {line}\nRewrite: {candidate}",
                Opinion,
                system=TAILOR_SECOND_OPINION.text,
                max_retries=0,
            )
    except Exception as exc:  # noqa: BLE001 - no opinion leaves the guard's answer
        log.warning("second_opinion_failed", error=type(exc).__name__)
        return None
