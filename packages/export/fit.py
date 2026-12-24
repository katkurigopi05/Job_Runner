"""What was already found about a job's fit, in the words the Matches page uses.

Nothing is judged here. The score and its reasons are the saved match's, and the
work authorization and years findings come from the same readers as the page.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from packages.core.models import Match, Posting
from packages.export.redaction import RedactedFields
from packages.matching.filters import eligibility_of, experience_of
from packages.matching.legitimacy import Tier, Weight
from packages.tailor.bullets import without_mark

NO_MATCH = "No match is saved for this job, so there is no score."
_NOT_FOR_SHARING = (
    "This copy leaves out any reason that rests on your work authorization or pay answers. "
    "The Matches page shows them all."
)
#: Filter reasons that tell nothing private. Any other wording stays out of a
#: shared copy: "the profile needs sponsorship" gives an answer away.
_SHAREABLE_REASONS = ("posting is closed", "posting requires ", "location ", "seniority mismatch")
_PRIVATE_DIMENSIONS = {"eligibility", "salary"}
_LIVE_DOUBTS = {
    Tier.SUSPICIOUS.value: (
        "Several ghost-job signals — worth checking before you spend time on it"
    ),
}
_NO_DOUBT = {Tier.HIGH_CONFIDENCE.value, Tier.UNREAD.value}
_MIXED_SIGNALS = "Mixed signals on whether this posting is live"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Finding(_Frozen):
    """What the posting says about one question, and where it says it."""

    label: str
    said: str
    #: False when the posting leaves the question open.
    is_known: bool = True
    #: Word for word from the posting.
    quotes: tuple[str, ...] = Field(default=(), repr=False)
    #: From elsewhere, such as what a job board lists.
    notes: tuple[str, ...] = ()


class ScoredPart(_Frozen):
    name: str
    score: float
    finding: str

    @property
    def label(self) -> str:
        return self.name.replace("_", " ")


class SavedMatch(_Frozen):
    score: float
    is_above_threshold: bool
    #: The posting's text is not the one this score was made from.
    is_outdated: bool
    title_similarity: float
    body_similarity: float
    missing_terms: tuple[str, ...] = ()
    excluded_by: tuple[str, ...] = Field(default=(), repr=False)
    held_back_by: str | None = Field(default=None, repr=False)
    parts: tuple[ScoredPart, ...] = Field(default=(), repr=False)
    #: Why the posting may not be live: a headline, then what was seen.
    live_doubts: tuple[str, ...] = ()

    @classmethod
    def of(cls, match: Match, *, posting_hash: str | None, threshold: float) -> SavedMatch:
        reasons = match.reasons_json or {}
        rubric = reasons.get("rubric") or {}
        return cls(
            score=match.score,
            is_above_threshold=match.score >= threshold,
            is_outdated=bool(
                match.content_hash and posting_hash and match.content_hash != posting_hash
            ),
            title_similarity=reasons.get("title_similarity") or 0.0,
            body_similarity=reasons.get("body_similarity") or 0.0,
            missing_terms=tuple(reasons.get("missing_terms") or ()),
            excluded_by=tuple(reasons.get("excluded_by") or ()),
            held_back_by=rubric.get("weakest"),
            parts=tuple(
                ScoredPart(name=part["name"], score=part["score"], finding=part["finding"])
                for part in rubric.get("dimensions") or ()
                if part["weight"] > 0
            ),
            live_doubts=tuple(_live_doubts(reasons.get("legitimacy") or {})),
        )

    def headline(self) -> str:
        above = ", above your threshold" if self.is_above_threshold else ""
        return f"{_percent(self.score)} similar{above}."


def _percent(value: float) -> str:
    # Halves go up, as the page rounds them.
    return f"{math.floor(value * 100 + 0.5)}%"


def _live_doubts(legitimacy: Mapping[str, Any]) -> Iterator[str]:
    tier = legitimacy.get("tier")
    # A doubt with nothing seen behind it is no doubt: a job not read yet, or
    # one open for ten weeks.
    seen = [*_seen(legitimacy)]
    if not tier or tier in _NO_DOUBT or not seen:
        return
    yield _LIVE_DOUBTS.get(tier, _MIXED_SIGNALS)
    yield from seen


def _seen(legitimacy: Mapping[str, Any]) -> Iterator[str]:
    for signal in legitimacy.get("signals") or ():
        if signal["weight"] == Weight.CONCERNING.value:
            yield f"{signal['name'].replace('_', ' ')}: {signal['finding']}"
    for signal in legitimacy.get("advisories") or ():
        yield signal["finding"]


def posting_findings(posting: Posting) -> tuple[Finding, ...]:
    """Work authorization and years, as the Matches page reads them."""
    text = " ".join((posting.description_raw or "").split())
    authorization = eligibility_of(posting)
    stated = tuple(dict.fromkeys(item.quote for item in authorization.evidence))
    quotes = tuple(quote for quote in stated if quote.removesuffix("…") in text)
    years = experience_of(posting)
    summary = years.summary()
    is_optional = years.stated and years.mandatory_minimum is None
    return (
        Finding(
            label="Work authorization",
            said=authorization.summary(),
            is_known=authorization.certain,
            quotes=quotes,
            notes=tuple(item for item in stated if item not in quotes),
        ),
        Finding(
            label="Experience",
            said=summary or "the posting states no number of years.",
            quotes=tuple(dict.fromkeys(demand.evidence.quote for demand in years.demands)),
            notes=(
                ("stated as preferred rather than required, so it is not filtered on",)
                if is_optional
                else ()
            ),
        ),
    )


def fit_lines(
    match: SavedMatch | None,
    findings: tuple[Finding, ...],
    redact: RedactedFields,
    *,
    include_private: bool,
) -> list[str]:
    """The whole answer, for `decision.md`."""
    lines = _match_lines(match, redact, include_private=include_private) if match else [NO_MATCH]
    for finding in findings:
        lines += ["", f"{finding.label}: {redact.text(finding.said)}"]
        lines += [f"- “{redact.text(without_mark(quote))}”" for quote in finding.quotes]
        lines += [f"- {redact.text(note)}" for note in finding.notes]
    return lines


def short_fit_lines(
    match: SavedMatch | None, findings: tuple[Finding, ...], redact: RedactedFields
) -> list[str]:
    """The same answer in a line each, for `README.md`."""
    return [
        f"Fit: {match.headline() if match else NO_MATCH}",
        *(f"{finding.label}: {redact.text(finding.said)}" for finding in findings),
    ]


def _match_lines(match: SavedMatch, redact: RedactedFields, *, include_private: bool) -> list[str]:
    def is_shown(part: str) -> bool:
        return include_private or part not in _PRIVATE_DIMENSIONS

    reasons = [
        reason
        for reason in match.excluded_by
        if include_private or reason.startswith(_SHAREABLE_REASONS)
    ]
    lines = [f"{match.headline()} It orders the feed; it is not a grade out of 100.", ""]
    if match.is_outdated:
        lines += ["The posting has changed since it was scored.", ""]
    lines += [
        f"- Title match: {_percent(match.title_similarity)}",
        f"- Body match: {_percent(match.body_similarity)}",
    ]
    if match.held_back_by and is_shown(match.held_back_by):
        lines.append(f"- Held back by: {redact.text(match.held_back_by.replace('_', ' '))}")
    lines += [
        f"- {redact.text(part.label)} {part.score:.1f} out of 5: {redact.text(part.finding)}"
        for part in match.parts
        if is_shown(part.name)
    ]
    if match.missing_terms:
        terms = redact.text(", ".join(match.missing_terms))
        lines.append(f"- Worth adding, if any of it is true of you: {terms}")
    if reasons:
        ruled_out = redact.text(", ".join(reasons))
        lines += ["", f"Ruled out by {ruled_out} — a hard filter, not a low score."]
    if match.live_doubts:
        headline, *seen = match.live_doubts
        lines += ["", headline, *(f"- {redact.text(item)}" for item in seen)]
    if not include_private:
        # Always said, so the line itself tells nothing.
        lines += ["", _NOT_FOR_SHARING]
    return lines
