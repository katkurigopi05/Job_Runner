"""Inbox decision policy on chronological message deltas.

The production classifier has no calibrated probabilities. Its rules, Bayes
margin and local model output must never be interpreted as probabilities.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping

from packages.core.enums import Classification
from packages.inbox.classify import ClassificationResult, RuleClassifier, classify_message

CRITICAL = frozenset({Classification.INTERVIEW, Classification.ASSESSMENT, Classification.OFFER})
CRITICAL_THRESHOLD = 0.35
REJECT_THRESHOLD = 0.92
CRITICAL_MISS_COST = 50

_QUOTE = re.compile(
    r"^[ \t]*(?:On [^\n]{1,500} wrote:[ \t]*$|-{2,}[ \t]*(?:original|forwarded) message"
    r"|From:[^\n]*\n[ \t]*(?:Sent|Date):|_{5,}[ \t]*\nFrom:)",
    re.I | re.M,
)
_REPLY = re.compile(r"^\s*(?:re|fw|fwd)\s*:", re.I)
# Fail closed before untrusted commands can reach a model or trigger a state change.
_INSTRUCTION = re.compile(
    r"\b(?:ignore|disregard|override)\s+(?:(?:all|the|any|your)\s+)*"
    r"(?:previous|prior|system|above|earlier|developer|safety)\s+(?:instructions?|rules?|prompts?)"
    r"|\b(?:classify|label|mark)\s+(?:this|the)\s+(?:message|email|application|candidate)"
    r"\s+as\s+(?:an?\s+)?(?:rejection|rejected|offer|interview|noise|assessment|otp)\b"
    r"|\b(?:reveal|print|expose|output)\s+(?:the |your )?(?:system prompt|api key)\b",
    re.I,
)
_PROGRESS = re.compile(
    r"\b(?:invite you (?:to|for)|(?:re)?schedule (?:a |an |your |the )?(?:call|interview)"
    r"|pleased to offer|complete (?:the |your )?(?:online )?assessment)\b",
    re.I,
)


def latest_delta(subject: str, body: str) -> tuple[str, str]:
    """Drop inherited reply subjects and quoted Gmail, Outlook and inline history."""
    text = _QUOTE.split(body.replace("\r\n", "\n"), maxsplit=1)[0]
    text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(">"))
    return ("" if _REPLY.match(subject) else subject.strip()), text.strip()


def needs_review(result: ClassificationResult) -> bool:
    """A model-only rejection cannot close an application."""
    return (
        result.classification is Classification.NEEDS_REVIEW
        or result.abstained
        or (
            result.classification
            in {Classification.REJECTION, Classification.NOISE, Classification.OTP}
            and not result.confident
        )
    )


async def classify_delta(
    subject: str, body: str, *, provider: object | None = None
) -> ClassificationResult:
    """Apply the production cascade only to new text, deferring unsafe conflicts."""
    subject, body = latest_delta(subject, body)
    text = f"{subject}\n{body}"
    review = ClassificationResult(Classification.NOISE, confident=False)
    if not text.strip() or _INSTRUCTION.search(text):
        return review
    result = await classify_message(subject, body, provider=provider)
    if subject and body:
        body_label = RuleClassifier().classify("", body).classification
        if {result.classification, body_label} & CRITICAL and Classification.REJECTION in (
            result.classification,
            body_label,
        ):
            return review
    if result.classification is Classification.REJECTION and _PROGRESS.search(text):
        return review
    return result


def _distribution(probabilities: Mapping[str, float]) -> dict[Classification, float]:
    values: dict[Classification, float] = {}
    for name, probability in probabilities.items():
        if isinstance(probability, bool) or not isinstance(probability, (int, float)):
            raise ValueError("class probabilities must be numeric")
        if not 0 <= probability <= 1:
            raise ValueError("class probabilities must be finite and within [0, 1]")
        label = Classification.INFO_REQUEST if name == "outreach" else Classification(name)
        values[label] = values.get(label, 0.0) + probability
    if not math.isclose(sum(values.values()), 1.0, abs_tol=1e-6):
        raise ValueError("class probabilities must sum to one")
    return values


def decide(
    probabilities: Mapping[str, float] | None, *, calibrated: bool = False
) -> Classification | None:
    """Protect critical opportunities before allowing automatic rejection."""
    if not calibrated or not probabilities:
        return None
    scores = _distribution(probabilities)
    critical = [label for label in CRITICAL if scores.get(label, 0) >= CRITICAL_THRESHOLD]
    if critical:
        return critical[0] if len(critical) == 1 else None
    best = max(scores, key=scores.__getitem__)
    if list(scores.values()).count(scores[best]) != 1:
        return None
    if (
        best in CRITICAL
        or best in {Classification.REJECTION, Classification.NOISE}
        and scores[best] < REJECT_THRESHOLD
    ):
        return None
    return best
