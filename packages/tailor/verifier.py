"""Deterministic checks on exactly the source facts cited by a rewrite.

No posting, generated explanation, previous approval or model verdict supplies
evidence. The checks run even when the interactive guard is set to warn.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import replace

from pydantic import BaseModel, ConfigDict

from packages.tailor import figures
from packages.tailor.aliases import ALIAS_GROUPS
from packages.tailor.guard import (
    _NUMBER_WORDS,
    _SCOPE_CLAIMS,
    CorpusItem,
    SourceCorpus,
    claim_strength_refusal,
)
from packages.tailor.ledger import FactEntry, ProfileLedger, TailoredBullet, build_ledger
from packages.tailor.parse import _PHONE_RE, _URL_RE, ParsedResume
from packages.tailor.rewrite import TailorResult, _unbacked_skills, vet
from packages.tailor.same_work import claims_more
from packages.tailor.scope import _unshared

__all__ = ["BulletVerification", "TailoredBullet", "Violation", "verify_bullet", "verify_result"]


class Violation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    code: str
    message: str


class BulletVerification(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    original_text: str
    tailored_text: str
    source_fact_ids: tuple[str, ...]
    role_id: str
    violations: tuple[Violation, ...]

    @property
    def ok(self) -> bool:
        return not self.violations


# Keep spelling changes from looking like entirely new wording on short lines.
_ALIASES = tuple(
    re.compile(
        r"(?<!\w)(?:" + "|".join(map(re.escape, sorted(group, key=len, reverse=True))) + r")(?!\w)",
        re.I,
    )
    for group in ALIAS_GROUPS
)


def _as_written(original: str, candidate: str) -> str:
    for pattern in _ALIASES:
        match = pattern.search(original)
        if match:
            candidate = pattern.sub(match.group(), candidate)
    return candidate


_SENSITIVE = re.compile(
    r"\b(?:work[ _-]?auth(?:ori[sz]ation)?|authori[sz]ed to work|sponsorship|visa|"
    r"citizenship|salary|compensation|employment history|date of birth|social security|"
    r"disability|veteran status|ethnicity|gender|religion|clearance)\b|"
    r"\b[\w.+-]{1,64}@[\w.-]+|\b\d{3}-\d{2}-\d{4}\b",
    re.I,
)
_QUANTIFIER = re.compile(
    r"\b(?:doubl(?:e[ds]?|ing)|tripl(?:e[ds]?|ing)|quadrupl(?:e[ds]?|ing)|"
    r"halv(?:e[ds]?|ing)|half|twice|thrice|[a-z]+fold|dozens?|hundreds|thousands|"
    r"millions|billions|trillions|several|numerous|multiple|many|countless|thirteen|fourteen|"
    r"sixteen|seventeen|eighteen|nineteen|sixty|seventy|eighty|ninety|hundred|billion|trillion)\b",
    re.I,
)
_NUMBER_WORD = re.compile(
    r"\b(?:" + "|".join(word for word in _NUMBER_WORDS if int(_NUMBER_WORDS[word]) < 100) + r")\b",
    re.I,
)
_LIMIT = re.compile(
    r"(?:\b(?:up to|at most|at least|more than|less than|fewer than|over|under|almost|"
    r"nearly|about|around|roughly|approximately|approx\.?)|[≈~<>≤≥+-]=?)\s*$",
    re.I,
)
_UNIT = re.compile(
    r"\s*(milliseconds?|ms|seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h|days?|"
    r"weeks?|months?|years?|yrs?|[kmgt]i?b|[kmgt]?bps|rps|qps|x|×|usd|eur|gbp|"
    r"percentage points?|basis points?|bps|(?:per\s+|/)\w+)(?!\w)",
    re.I,
)
_UNITS = {
    "millisecond": "ms",
    "second": "s",
    "sec": "s",
    "minute": "min",
    "hour": "h",
    "hr": "h",
    "yr": "year",
    "×": "x",
}


def _measurements(text: str) -> tuple[str, Counter[tuple[object, ...]]]:
    """Preserve multiplicity, scale, percentages, signed bounds, currency and units.

    Return comparable spellings for the lexical checks as well. A 500ms to
    500 ms edit must not look like a new technology or a new number.
    """
    text = _NUMBER_WORD.sub(lambda match: _NUMBER_WORDS[match[0].lower()], text)
    metrics: Counter[tuple[object, ...]] = Counter()
    for year in re.findall(r"\b(?:19|20)\d{2}\b", text):
        metrics[("year", year)] += 1
    normalized = text
    for figure, start, end in reversed(figures._placed(text)):
        before = text[max(0, start - 32) : start].rstrip()
        currency = before[-1:] if before.endswith(("$", "€", "£", "¥")) else ""
        bound = _LIMIT.search(before.removesuffix(currency))
        # Read the unit after the number whether or not there is a space.
        attached = re.search(r"(?<=\d)[a-zA-Z]+$", figure.text)
        if attached and not figures._MAGNITUDE_SUFFIX.fullmatch(attached[0]):
            end -= len(attached[0])
        unit = _UNIT.match(text, end)
        raw = unit[1].lower() if unit else ""
        if len(raw) > 3:
            raw = raw.removesuffix("s")
        label = _UNITS.get(raw, raw)
        if unit:
            end = unit.end()
        metrics[
            (
                figure.key,
                currency,
                bound[0].strip().lower() if bound else "",
                text[end:].startswith("+"),
                label,
            )
        ] += 1
        token = format(figure.value, "f") + ("%" if figure.percent else "")
        if label:
            token += " " + label
        normalized = normalized[:start] + token + normalized[end:]
    return normalized, metrics


def _claims(facts: list[FactEntry], original: str, candidate: str) -> list[Violation]:
    errors: list[Violation] = []
    if any(
        pattern.search(line)
        for pattern in (_SENSITIVE, _PHONE_RE, _URL_RE)
        for line in (candidate, original)
    ):
        errors.append(Violation(code="SENSITIVE_FIELD", message="Protected information is locked."))
    others = [fact.text for fact in facts if fact.text != original]
    candidate = _as_written(original, candidate)
    original, before = _measurements(original)
    candidate, after = _measurements(candidate)
    if (
        before != after
        or Counter(_QUANTIFIER.findall(candidate.lower()))
        != Counter(_QUANTIFIER.findall(original.lower()))
        or figures.moved(original, candidate)
    ):
        errors.append(
            Violation(code="FABRICATED_NUMBER", message="A quantity, unit or bound changed.")
        )

    # Only these cited facts are in scope. Additional facts cannot license a
    # different metric, a promotion, or taking sole credit for shared work.
    evidence = "\n".join(f.evidence for f in facts if f.evidence)
    corpus = SourceCorpus.from_texts(original, *others, evidence)
    scope = CorpusItem(
        ref=facts[0].fact_id,
        text=original,
        section="projects" if evidence else "experience",
        tokens=frozenset(SourceCorpus.from_texts(original).tokens),
        evidence=frozenset(SourceCorpus.from_texts(evidence).tokens),
        evidence_text=evidence,
        evidence_kind="github_repo" if evidence else "resume",
    )
    corpus = replace(corpus, items=(scope,))
    accepted, _, _ = vet(original, candidate, corpus, fabrication_guard=True)
    # Ownership is local to the action, even if a second cited fact says "led".
    new_words = set(re.findall(r"\w+", candidate.lower())) - set(
        re.findall(r"\w+", original.lower())
    )
    if (
        claim_strength_refusal(original, candidate)
        or _unshared(original, candidate)
        or new_words & _SCOPE_CLAIMS
    ):
        errors.append(
            Violation(code="VERB_INFLATION", message="Unsupported ownership or completion.")
        )
    if _unbacked_skills(original, candidate, corpus, section=scope.section):
        errors.append(Violation(code="UNGROUNDED_SKILL", message="A skill lacks cited evidence."))
    if not errors and (not accepted or claims_more(original, candidate, corpus, scope)):
        errors.append(Violation(code="UNSUPPORTED_CLAIM", message="The claim exceeds its source."))
    return errors


def verify_bullet(
    ledger: ProfileLedger,
    *,
    original_text: str,
    tailored_text: str,
    source_fact_ids: Sequence[str],
    role_id: str,
) -> BulletVerification:
    """Resolve every ID before judging text. Mixed valid/invalid citations fail."""
    ids = (source_fact_ids,) if isinstance(source_fact_ids, str) else tuple(source_fact_ids)
    lookup = {fact.fact_id: fact for fact in ledger.facts}
    facts = [lookup[key] for key in ids if key in lookup]
    errors: list[Violation] = []
    if not ids or len(facts) != len(ids):
        errors.append(Violation(code="ORPHAN_FACT", message="Missing or unknown source fact ID."))
    if any(fact.role_id != role_id for fact in facts):
        errors.append(Violation(code="CROSS_ROLE", message="Source belongs to a different role."))
    if facts and not any(fact.text == original_text for fact in facts):
        errors.append(
            Violation(code="SOURCE_MISMATCH", message="Original differs from the cited source.")
        )
    if not tailored_text.strip() or len(tailored_text.splitlines()) != 1:
        errors.append(Violation(code="UNSUPPORTED_CLAIM", message="Expected one nonempty line."))
    if not errors and original_text != tailored_text:
        errors.extend(_claims(facts, original_text, tailored_text))
    return BulletVerification(
        original_text=original_text,
        tailored_text=tailored_text,
        source_fact_ids=ids,
        role_id=role_id,
        violations=tuple(errors),
    )


def verify_result(
    parsed: ParsedResume, result: TailorResult, *, linked: Mapping[str, str] | None = None
) -> tuple[BulletVerification, ...]:
    """Check the actual substitutions, even if a model claimed they were unchanged."""
    ledger = build_ledger(parsed, linked=linked)
    lines = [fact for fact in ledger.facts if fact.role_id != "summary"]
    records: list[BulletVerification] = []
    for index, bullet in enumerate(result.bullets):
        fact = lines[index] if index < len(lines) else None
        if fact and not bullet.changed and fact.text == bullet.original == bullet.tailored:
            continue
        records.append(
            verify_bullet(
                ledger,
                original_text=bullet.original,
                tailored_text=bullet.tailored,
                source_fact_ids=(fact.fact_id,) if fact else (),
                role_id=fact.role_id if fact else "",
            )
        )
    summary = result.summary
    if summary and summary.changed:
        records.append(
            verify_bullet(
                ledger,
                original_text=summary.original,
                tailored_text=summary.tailored,
                source_fact_ids=("summary:0",),
                role_id="summary",
            )
        )
    return tuple(records)
