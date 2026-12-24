"""Qwen4 reads a rewrite against the owner's lines, beside the guard (§2.1).

The guard matches words, so with it on it refuses "Proofread the poster" for
"Checked the poster for typing errors", and passes two true facts put together
untruly. On 200 edits nobody had tuned against, the guard kept 60 of 100
honest ones and 10 of 100 false ones; with this beside it, 79 and none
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
from collections.abc import Callable, Sequence
from dataclasses import replace

import structlog
from pydantic import BaseModel, Field

from packages.core.timing import Step, step
from packages.llm.cards import CARDS
from packages.llm.prompts import TAILOR_SECOND_OPINION
from packages.llm.provider import LLMProvider
from packages.llm.structured import extract_json
from packages.matching.skill_vocab import find_skills
from packages.tailor import figures
from packages.tailor.guard import EntityKind, extract_entities
from packages.tailor.names import written_as_names
from packages.tailor.repair import Checked
from packages.tailor.scope import content_words
from packages.tailor.short_names import spelled_out

log = structlog.get_logger(__name__)

#: Lines of the entry the model is shown, this one first.
_MAX_LINES = 14
#: Room for 25 words and the JSON around them.
_MAX_ANSWER_TOKENS = 200
#: The refusals that are about how a line is worded. First words of a reason,
#: as `rewrite.vet` and `scope.enlarges` write it.
_WORDING = re.compile(
    r"\d+ unsupported: (?!.*(?:scope|number|year) ')(?!.*\+\d+ more\))|combines .+ — each appears"
    r"|adds .+, which your line does not say$|says .+, which your line does not say you did$"
)
_QUOTED = re.compile(r"'([^']+)'")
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
    provider: LLMProvider,
    line: str,
    checked: Checked,
    unguarded: Callable[[str], Checked],
    entry: Sequence[str],
) -> Checked:
    """`checked`, once the second opinion has been heard.

    `unguarded` runs the same checks as if the guard were off. What it still
    refuses is never asked about, and what it marks says why the guard did.
    """
    asks = gives_opinions(getattr(provider, "name", None), getattr(provider, "model", None))
    if not checked.substantive or not asks:
        return checked
    if checked.refused is not None and not _is_wording(line, checked.candidate, unguarded, entry):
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


def _is_wording(
    line: str, candidate: str, unguarded: Callable[[str], Checked], entry: Sequence[str]
) -> bool:
    """Whether every reason is about words, and the rewrite adds no figure, name or rank.

    Words the guard refused that another line of the entry says are a claim:
    that this work was done like the other. They are not its call.
    """
    with step(Step.CHECKS):
        candidate = spelled_out(line, candidate)
        left = unguarded(candidate)
    if left.refused is not None or not all(_WORDING.match(mark) for mark in left.findings):
        return False
    refused = {word for mark in left.findings for word in _QUOTED.findall(mark.lower())}
    if refused & {word.lower() for own in entry if own != line for word in content_words(own)}:
        return False
    if figures.stated(candidate) != figures.stated(line) or _ranks(candidate) - _ranks(line):
        return False
    had = {skill.key for skill in find_skills(line)}
    if any(skill.key not in had for skill in find_skills(candidate)):
        return False
    said = line.lower()
    return all(name.lower() in said for name in written_as_names(candidate))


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
            # The registered words and nothing added, so the audit trail names
            # the call and the entry test's block applies to it.
            answer = await provider.complete(
                TAILOR_SECOND_OPINION.text,
                f"Source lines:\n{source}\n\nRewrite of the first line: {candidate}",
                max_tokens=_MAX_ANSWER_TOKENS,
                temperature=0.0,
            )
        return Opinion.model_validate(extract_json(answer))
    except Exception as exc:  # noqa: BLE001 - no opinion leaves the guard's answer
        log.warning("second_opinion_failed", error=type(exc).__name__)
        return None
