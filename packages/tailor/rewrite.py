"""Résumé tailoring — rewrite bullets against a job description.

The model is not trusted. Every rewrite it returns is run through the
fabrication guard, and anything that does not trace to the source is
**discarded in favour of the original bullet**. A model that invents a metric
does not get its output softened or flagged for later; it is told why once, and
if the second answer does not pass the same checks, it gets ignored.

That fallback is what makes this safe to run with any provider, including a
local one the owner swaps in. The guard, not the prompt, is the guarantee —
prompts are advisory and models disregard them.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import replace
from functools import partial

import structlog
from pydantic import BaseModel, Field

from packages.core.timing import Step, step
from packages.llm.prompts import TAILOR_SYSTEM, TAILOR_UNGUARDED_SYSTEM
from packages.llm.provider import LLMProvider
from packages.llm.router import temperature_for
from packages.matching.skill_vocab import find_skills
from packages.tailor import facts, figures, guard_switch, placeholders, repair, second_opinion
from packages.tailor.guard import (
    _COMMON_WORDS,
    GuardReport,
    SourceCorpus,
    check,
    claim_strength_refusal,
    normalize,
    slash_members,
)
from packages.tailor.keywords import (
    TermReport,
    analyze,
    borrowed_terms,
    scoped_terms,
    split_terms,
)
from packages.tailor.listed import unknown_products
from packages.tailor.own_capitals import keep_own_capitals
from packages.tailor.recombination import find as find_recombinations
from packages.tailor.same_work import claims_more, entry_lines
from packages.tailor.technologies import dropped as dropped_technologies

log = structlog.get_logger(__name__)

#: Defined in packages/llm/prompts.py so the audit trail can name the
#: version that produced a given rewrite. Edit it there, and bump.
SYSTEM_PROMPT = TAILOR_SYSTEM.text

#: A rewrite far longer than its source is usually padding, and padding is
#: where invented detail hides.
MAX_GROWTH_RATIO = 2.0

#: How much of the original's vocabulary a rewrite must retain.
#:
#: This closes a gap the entity guard cannot: fabrication written entirely in
#: ordinary lowercase words carries no proper noun, acronym, number, or year,
#: so it traces to nothing and is flagged by nothing. A rewrite that keeps
#: almost none of the original's words is not a rewrite — it is a different
#: sentence, and §2.1 does not license replacing a bullet with a new claim.
#:
#: Set low because re-emphasis is explicitly allowed. The cost of rejecting a
#: legitimate rewrite is falling back to the source, which is always safe.
MIN_VOCABULARY_OVERLAP = 0.35


class BulletRewrite(BaseModel):
    """One bullet, before and after, with the reason if it was rejected."""

    original: str
    tailored: str
    changed: bool = False
    #: Set when the model's attempt was discarded.
    rejected_reason: str | None = None
    entities_checked: int = 0
    #: Figures the bullet states that the refused rewrite had dropped or
    #: changed, as the bullet wrote them. Empty for every other refusal.
    dropped_figures: list[str] = Field(default_factory=list)
    #: The model never answered — a transport error, an empty completion, a
    #: spent allowance.
    #:
    #: Separate from the guard refusing an answer, and the distinction is the
    #: whole point of reporting refusals at all. "The guard refused this" is a
    #: statement about what the model tried to write; "the provider failed" is a
    #: statement about the network. Counted together, a model that never spoke
    #: is indistinguishable from one that kept trying to invent — which is
    #: exactly backwards, and on a comparison screen it reads as a verdict on
    #: the wrong thing.
    provider_failed: bool = False
    #: What the fabrication guard found in a rewrite it was told not to
    #: refuse (`TAILOR_FABRICATION_GUARD=false`, §2.1 amended 2026-12-01).
    #: The line was kept; these are the claims nothing in the résumé backs,
    #: for the owner to read before approving. Empty while the guard enforces.
    unverified: list[str] = Field(default_factory=list)
    #: How many times the model was asked: 2 when the line had a second try.
    attempts: int = 1
    #: Why the second try was refused as well. `rejected_reason` stays the
    #: first refusal's.
    repair_refused_reason: str | None = None
    #: Why the guard refused this wording, when the second opinion kept it
    #: (`second_opinion.py`). Shown on the line at review.
    cleared_reason: str | None = None
    #: How many second opinions were asked for, each one a call.
    opinions: int = 0
    #: One was due and none came, so the guard decided alone.
    opinion_missing: bool = False

    @property
    def used_fallback(self) -> bool:
        """The original line was kept, for either reason."""
        return self.rejected_reason is not None

    @property
    def guard_refused(self) -> bool:
        """The model answered and the fabrication guard rejected the answer."""
        return self.rejected_reason is not None and not self.provider_failed


class TailorResult(BaseModel):
    bullets: list[BulletRewrite] = Field(default_factory=list)
    #: Rewrites the fabrication guard refused. Provider failures are *not* here.
    rejected: int = 0
    #: Bullets where the model never answered. See `BulletRewrite.provider_failed`.
    provider_failures: int = 0
    #: Rewrites kept with claims the guard would have refused. Always 0 while
    #: the guard enforces. See `BulletRewrite.unverified`.
    unverified: int = 0
    #: The summary, rewritten for the posting (`summary.py`). None when it was
    #: not asked for; its counts are in the three above.
    summary: BulletRewrite | None = None
    #: The résumé's projects in the order this posting should see them
    #: (`project_order.py`), as positions in the source. Empty when unchanged.
    project_order: list[int] = Field(default_factory=list)

    @property
    def tailored_lines(self) -> list[str]:
        return [b.tailored for b in self.bullets]

    @property
    def changed_count(self) -> int:
        return sum(1 for b in self.bullets if b.changed)


def system_prompt(enforced: bool) -> str:
    """The system prompt for a rewrite: the guard's own, or the one for it off."""
    return SYSTEM_PROMPT if enforced else TAILOR_UNGUARDED_SYSTEM.text


def _user_prompt(
    bullet: str,
    job_description: str,
    terms: TermReport | None = None,
    *,
    enforced: bool = True,
) -> str:
    """The posting, plus which of its vocabulary the résumé actually backs.

    Naming the supported terms is what makes §2.1's "inject keywords already
    supported by the source" a computed set rather than a hope. Naming the
    unsupported ones matters too: they are precisely what a model reaches for
    when it invents, and a model told what not to say does it less often.

    With the guard off (§2.1, amended 2026-12-01) the unsupported ones are
    offered instead, and `vet` records each one used as `unverified`.
    """
    parts = [f"Job description:\n{job_description.strip()[:4000]}"]

    if terms is not None:
        if terms.supported:
            parts.append("SUPPORTED TERMS (safe to work in):\n" + ", ".join(terms.supported))
        if terms.missing:
            label = (
                "OFF-LIMITS TERMS (never use):"
                if enforced
                else "POSTING TERMS NOT ON THE RÉSUMÉ (use where they fit this bullet's work):"
            )
            parts.append(label + "\n" + ", ".join(terms.missing[:25]))

    parts.append(f"Original bullet:\n{bullet.strip()}")
    parts.append("Rewritten bullet:")
    return "\n\n".join(parts)


#: A short label the model put in front of its answer — `Analysis:`, `Note:`,
#: `Revised bullet:`. At most two words, because three already reaches a real
#: clause: `Built the parser: fast and small.` is a bullet, and an earlier
#: version of this stripped it down to `fast and small.`
_PREAMBLE_RE = re.compile(r"^([A-Z][A-Za-z]*(?: [A-Za-z]+)?):\s+")


def _clean(candidate: str, original: str = "") -> str:
    """Strip the wrappers models add despite being told not to.

    The fixed list was not enough. Running llama3.1 over the owner's own
    résumé, one rewrite came back as `Analysis: Designing a validated,
    reversible…` and another opened with `Note:` — which the guard then refused
    as a fabricated proper noun, so the bullet fell back to its original and
    the owner saw a refusal whose stated reason was a word the model had used
    as punctuation.

    Both symptoms are one cause, so this strips any short `Label: ` opening
    rather than growing the list.

    `original` is what keeps it from eating content. A label made of words the
    source bullet already uses is not a preamble — it is the bullet's own
    opening, and `Built the parser: fast and small.` must keep it. A preamble,
    by contrast, is a word the model reached for on its own and so is absent
    from the source.
    """
    text = candidate.strip()
    for prefix in ("Rewritten bullet:", "Bullet:", "-", "*", "•"):
        if text.startswith(prefix):
            text = text[len(prefix) :].strip()

    match = _PREAMBLE_RE.match(text)
    if match and not _echoes(match.group(1), original):
        text = text[match.end() :].strip()

    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    return text


def _echoes(label: str, original: str) -> bool:
    """Whether a candidate label repeats a word the source bullet already uses."""
    if not original.strip():
        return False
    source = {word.strip(".,:;()").lower() for word in original.split()}
    return any(word.lower() in source for word in label.split())


#: Punctuation and spacing, which a rewrite may move without saying anything
#: different. Stripped from both sides before they are compared.
_COSMETIC_RE = re.compile(r"[^\w\s]+")


def _reduced(text: str) -> str:
    """`text` with punctuation dropped and spacing collapsed."""
    return " ".join(_COSMETIC_RE.sub("", text).split())


def is_substantive(original: str, candidate: str) -> bool:
    """Whether a rewrite differs in more than punctuation and spacing.

    The count on the review and comparison screens is what the owner judges
    two models by, and it was counting edits nobody can see. On the first real
    local-vs-cloud run, 3 of the cloud side's 12 reported rewrites were of this
    kind: `Core CS  Data Structures` gaining a colon, `Cloud Data Warehousing &
    BI Analytics   [GitHub]` losing two spaces. Nine were real. A screen whose
    whole purpose is comparing two models must not pad one side's total with
    whitespace.

    Case is deliberately *not* folded. Punctuation and spacing carry no claim;
    capitalization sometimes does — `python` and `Python` are the same skill,
    but the résumé writes technology names the way their vendors do, and a
    model quietly lowercasing them is a change worth showing.
    """
    return _reduced(original) != _reduced(candidate)


def _content_words(text: str) -> set[str]:
    """Meaning-bearing words, ignoring grammar."""
    # A slash compound counts as its members, so `CI/CD` and `CI, CD` share
    # their wording rather than reading as a wholesale replacement.
    words = {normalize(m) for w in text.split() for m in (slash_members(w) or [w])}
    return {w for w in words if w and w not in _COMMON_WORDS}


def vocabulary_overlap(original: str, candidate: str) -> float:
    """Share of the original's content words the candidate retains."""
    source_words = _content_words(original)
    if not source_words:
        return 1.0
    return len(source_words & _content_words(candidate)) / len(source_words)


def guard_enforced(explicit: bool | None = None) -> bool:
    """Whether the fabrication checks refuse a rewrite (§2.1, amended 2026-12-01)."""
    return guard_switch.is_on() if explicit is None else explicit


def _invention_reasons(
    original: str,
    candidate: str,
    corpus: SourceCorpus,
    forbidden: tuple[str, ...],
    report: GuardReport,
    *,
    section: str | None = None,
) -> Iterator[str]:
    """Why the rewrite says something the source does not, in `vet`'s order.

    A generator, so an enforcing `vet` stops at the first reason and runs
    exactly the checks it ran before the guard could be turned off.

    `section` is where `original` sits, so the entry is the bullet's own and
    not the first line that happens to contain it (`SourceCorpus.locate`).
    """
    borrowed = borrowed_terms(original, candidate, forbidden)
    if borrowed:
        yield (
            "takes " + ", ".join(repr(term) for term in borrowed) + " from the posting; "
            "the résumé does not support it"
        )
    if not report.ok:
        yield report.summary()

    # `check` verifies tokens, and a token-level check has no representation of
    # which words stood *next to* which — so a claim assembled entirely from
    # supported vocabulary passes it. "Kubernetes cluster administration" is
    # clean when the résumé has Kubernetes under one employer and cluster
    # administration under another, and the sentence asserts something it never
    # did. Gate 3 asks that every noun-phrase entity trace to the source;
    # without this, what runs answers a weaker question.
    #
    # packages/tailor/recombination.py was written for exactly this and nothing
    # called it. Measured before wiring, per §7: across 54 bullets tailored by
    # llama3.1 over Gate 3's own fixtures, 29 passed the token check and this
    # refused **none** of them. It is insurance with no observed cost, not a
    # tightening that trades acceptance for safety.
    #
    # Same scope as the check above, for the same reason: the question is
    # whether these words stood together *in this entry*.
    recombined = find_recombinations(
        candidate, corpus, scope=corpus.locate(original, section=section)
    )
    if recombined:
        joined = "; ".join(
            f"{r.first.normalized!r} and {r.second.normalized!r}" for r in recombined[:3]
        )
        yield f"combines {joined} — each appears in the source, never together"

    # Last, so what was refused before keeps its reason. The entity check reads
    # a lowercase "kafka" as an ordinary word, and only a posting that names it
    # put it on `forbidden`.
    named = " ".join([*borrowed, *(v.entity.text for v in report.violations)]).lower()
    unbacked = [
        term
        for term in _unbacked_skills(original, candidate, corpus, section=section)
        if not any(word in named for word in term.lower().split() if len(word) > 2)
    ]
    if unbacked:
        yield "names " + ", ".join(repr(term) for term in unbacked) + "; this entry does not"


#: Tools the vocabulary matches only with a capital, and that no bullet uses as
#: a lowercase word. "go", "react", "excel" and "spark" are words, so they are
#: left to the posting's own off-limits list.
LOWERCASE_NAMES = frozenset(
    [
        "airflow",
        "android",
        "angular",
        "azure",
        "datadog",
        "flask",
        "git",
        "ios",
        "looker",
        "scala",
        "snowflake",
        "vue",
    ]
)


_ETL = re.compile(r"\b(?:etl|elt|extract[, ]+transform)\b", re.IGNORECASE)
#: What an entry says when its pipeline changes the data it moves.
_TRANSFORMS = re.compile(
    r"\b(?:etl|elt|transform|clean(?:s|ed|ing)?\b|normali[sz]|aggregat|pars(?:e|ing)|enrich|"
    r"de-?dup|join(?:s|ed|ing)?\b|merg|convert|reshap|featur)",
    re.IGNORECASE,
)


#: "Without transforming them" shows no change.
_NOT_CHANGED = re.compile(r"\b(?:without|not|never|no)\s{1,4}[a-z]{1,30}", re.IGNORECASE)


def _unbacked_skills(
    original: str, candidate: str, corpus: SourceCorpus, *, section: str | None
) -> tuple[str, ...]:
    """Known skills the rewrite adds that the bullet's own entry does not back, as written."""
    had = {skill.key for skill in find_skills(original)}
    scope = corpus.locate(original, section=section)
    evidence = scope.usable_evidence_text if scope else ""
    entry = "\n".join((original, scope.text if scope else "", evidence))

    def backed(name: str) -> bool:
        if not scoped_terms(split_terms([name], corpus), corpus, scope).missing:
            return True
        # "CI and CD" backs "CI/CD", and "shell scripts" backs "shell scripting".
        words = candidate.replace("/", " ")
        return not any(borrowed_terms(entry, words, (part,)) for part in name.split("/"))

    # The label as well as the spelling: "continuous integration" is backed by
    # a line that says "cicd", which only the label's own spellings know.
    found = [
        (match.group(0), skill.label)
        for skill in find_skills(candidate)
        if skill.key not in had and (match := skill.pattern.search(candidate))
    ]
    lowercase = [(w, w) for w in re.findall(r"[a-z]+", candidate) if w in LOWERCASE_NAMES]
    unbacked = (
        name for name, label in (*found, *lowercase) if not backed(name) and not backed(label)
    )
    # "Data pipelines" is another name for ETL (`aliases`), which a pipeline
    # that only copies is not.
    etl = _ETL.search(candidate)
    changes = _NOT_CHANGED.sub(" ", entry)
    copied = [etl.group(0)] if etl and not _TRANSFORMS.search(changes) else []
    listed = unknown_products(original, candidate, corpus, scope)
    return tuple(dict.fromkeys((*unbacked, *listed, *copied)))


def vet(
    original: str,
    candidate: str,
    corpus: SourceCorpus,
    forbidden: tuple[str, ...] = (),
    *,
    fabrication_guard: bool | None = None,
    section: str | None = None,
) -> tuple[bool, str | None, GuardReport]:
    """Decide whether a rewrite may be used.

    Rejection reasons, in order of how often they matter: a term the posting
    asked for that the résumé does not support, fabricated content, a bullet
    replaced wholesale rather than rewritten, implausible growth, an empty
    answer, or a number the bullet states that the rewrite dropped or changed.

    `forbidden` is the posting's vocabulary the résumé does not back, computed
    by `packages/tailor/keywords.py`. It is checked *here* rather than only
    named in the prompt, because the prompt already named it and every model
    tested used the terms anyway:

        Built backend services in Python.
          -> Designed and developed high-throughput payment services in Python.

    "payment" is an ordinary lowercase word, so the entity check traces it to
    nothing and flags nothing — the résumé would claim payments experience its
    owner does not have. Prompts are advisory; this is the guarantee.

    The fabrication check is scoped to the entry the original bullet came
    from. Checking against the whole résumé would accept a rewrite that moved
    one employer's metric onto another employer's bullet — every fact true
    somewhere, the sentence false where it stands.

    `fabrication_guard` False (or `TAILOR_FABRICATION_GUARD=false` when it is
    None) keeps a rewrite the invention checks and the claim-strength check
    would refuse, and returns what they found as `report.waived`. Everything
    that reads what a rewrite *dropped*, the placeholder check and the length
    and overlap bounds still refuse: those protect what the résumé already
    says, and §2.1's amendment of 2026-12-01 did not reach them.
    """
    scope = corpus.locate(original, section=section)
    report = check(candidate, corpus, scope=scope)
    enforce = guard_enforced(fabrication_guard)

    if not candidate:
        return False, "model returned nothing", report

    # Before anything is traced: `[company]` is three ordinary lowercase
    # letters, so the entity check below has nothing to hold it to. A span the
    # line or the résumé already had (`[GitHub]`) is the owner's own.
    blank = placeholders.refusal(candidate, known=f"{original}\n{corpus.text}")
    if blank is not None:
        return False, blank, report

    waived: list[str] = []
    for reason in _invention_reasons(
        original, candidate, corpus, forbidden, report, section=section
    ):
        if enforce:
            return False, reason, report
        waived.append(reason)

    # Everything above asks whether the rewrite says something the source does
    # not. This asks the opposite question, and it is the only check here that
    # reads what is *missing*: a rewrite that quietly deletes a library the
    # résumé lists passes every test above — nothing was invented — and hands
    # the employer a document with fewer of the keywords an ATS scans for.
    # Both models tested dropped `(Pillow/Tkinter)` from the same bullet.
    #
    # An equivalent spelling is not a deletion: `technologies.dropped` decides
    # presence through the alias table, so expanding `CI` to `continuous
    # integration` keeps the term and is allowed.
    lost = dropped_technologies(original, candidate, corpus.technologies)
    if lost:
        return (
            False,
            "drops " + ", ".join(repr(term) for term in lost) + " — the résumé "
            "lists it and the rewrite does not mention it",
            report,
        )

    overlap = vocabulary_overlap(original, candidate)
    if overlap < MIN_VOCABULARY_OVERLAP:
        return (
            False,
            f"keeps only {overlap:.0%} of the original's wording; that is a "
            "replacement, not a rewrite",
            report,
        )

    if len(candidate) > max(len(original), 40) * MAX_GROWTH_RATIO:
        return False, "rewrite is disproportionately longer than the source", report

    # The second check that reads what is missing, and the last one on
    # purpose. Tailoring the owner's résumé for one posting, two of eight
    # accepted rewrites had lost a number: a test score and the span of its
    # data from one bullet, a count from another. The guard above refuses a
    # number the source does not have, and has nothing to say about the
    # source's number going away.
    #
    # Last, so that every rewrite refused before this existed is refused for
    # the reason it always was. This only refuses what used to be accepted.
    #
    # A year is not a figure here and a rewrite may leave one out; what a
    # figure is, and what two spellings of one share, is `figures.py`'s.
    loss = figures.lost(original, candidate)
    if loss is not None:
        report.dropped_figures = loss.dropped
        return False, loss.reason, report

    swapped = figures.moved(original, candidate)
    if swapped is not None:
        return (
            False,
            f"swaps {swapped[0]!r} and {swapped[1]!r} between the things the bullet counts",
            report,
        )

    stronger = claim_strength_refusal(original, candidate)
    if stronger is not None:
        if enforce:
            return False, stronger, report
        waived.append(stronger)

    # Names inside prose need not appear in Skills or a project stack. Keep
    # the older refusal reasons intact and check these bullet-local facts last.
    missing = facts.dropped(original, candidate)
    if missing:
        return (
            False,
            "drops "
            + ", ".join(repr(term) for term in missing)
            + " — the bullet states it and the rewrite does not",
            report,
        )

    if waived:
        return True, None, replace(report, waived=tuple(waived))
    return True, None, report


def judge(
    original: str,
    candidate: str,
    corpus: SourceCorpus,
    *,
    fabrication_guard: bool | None = None,
) -> tuple[str | None, list[str]]:
    """What `tailor_bullet` would do with `candidate`: why it is refused, or None,
    and what a kept one is marked unverified for.

    `fabrication_guard` is `vet`'s: None follows the owner's setting.
    """
    accepted, reason, report = vet(original, candidate, corpus, fabrication_guard=fabrication_guard)
    if not accepted:
        return reason or "it could not be used", []
    scope = corpus.locate(original)
    wider = claims_more(original, candidate, corpus, scope)
    if wider and guard_enforced(fabrication_guard):
        return wider[0], []
    return None, [*report.waived, *wider]


def refusal(original: str, candidate: str, corpus: SourceCorpus) -> str | None:
    """Why `tailor_bullet` would not have given `candidate` for `original`, or None.

    For a rewrite that comes back to be saved: the two checks it passed when it
    was made, so a claim the first one cannot see is refused here as well.
    """
    return judge(original, candidate, corpus)[0]


def _check_answer(
    raw: str,
    bullet: str,
    corpus: SourceCorpus,
    forbidden: tuple[str, ...],
    *,
    enforced: bool,
    section: str | None,
) -> repair.Checked:
    """Every check an answer must pass. The first and the second try both run this."""
    candidate = keep_own_capitals(_clean(raw, bullet), bullet)
    accepted, reason, report = vet(
        bullet, candidate, corpus, forbidden, fabrication_guard=enforced, section=section
    )
    substantive = is_substantive(bullet, candidate)
    if not accepted:
        reason = reason or "it could not be used"
        # The line itself handed back: asking again has nothing to correct.
        return repair.Checked(
            candidate, report, substantive, reason, (reason,) if substantive else ()
        )
    if not substantive:
        return repair.Checked(candidate, report, substantive)

    # `vet` traces tools, names and figures. "Ensuring system reliability" is
    # none of those, and Qwen4 added a claim like it to 22 of 35 changed lines
    # with the guard on (2026-12-22). The line editor's own check reads it.
    scope = corpus.locate(bullet, section=section)
    wider = claims_more(bullet, candidate, corpus, scope)
    if wider and enforced:
        return repair.Checked(candidate, report, substantive, wider[0], wider)
    offered = frozenset(borrowed_terms(bullet, candidate, forbidden))
    return repair.Checked(candidate, report, substantive, None, (*report.waived, *wider), offered)


def _as_rewrite(bullet: str, checked: repair.Checked) -> BulletRewrite:
    """The line this answer leaves in the document: itself, or the source."""
    report = checked.report
    if checked.refused is not None:
        return BulletRewrite(
            original=bullet,
            tailored=bullet,
            rejected_reason=checked.refused,
            entities_checked=report.checked,
            dropped_figures=list(report.dropped_figures),
        )
    if not checked.substantive:
        # Vetted, but it says the same thing. Keep the source line so the
        # document and the count agree: reporting a rewrite that a reader
        # cannot see is the same defect as reporting none that they can.
        return BulletRewrite(original=bullet, tailored=bullet, entities_checked=report.checked)
    return BulletRewrite(
        original=bullet,
        tailored=checked.candidate,
        changed=True,
        entities_checked=report.checked,
        unverified=list(checked.findings),
        cleared_reason=checked.cleared,
    )


def _log_outcome(rewrite: BulletRewrite, checked: repair.Checked) -> None:
    """Counts only: the line, the answer and the reasons are résumé content (§10)."""
    if rewrite.guard_refused:
        log.info(
            "tailor_rejected",
            attempts=rewrite.attempts,
            reasons=len(checked.findings),
            violations=len(checked.report.violations),
            figures=len(rewrite.dropped_figures),
        )
    elif rewrite.unverified:
        log.info(
            "tailor_unverified_kept", attempts=rewrite.attempts, reasons=len(rewrite.unverified)
        )
    elif rewrite.changed and rewrite.attempts > 1:
        log.info("tailor_repaired", attempts=rewrite.attempts)


async def _ask(provider: LLMProvider, system: str, user: str) -> tuple[str, str | None]:
    """The model's answer, or the name of the error it failed with."""
    try:
        with step(Step.MODEL_CALLS):
            answer = await provider.complete(
                system, user, max_tokens=300, temperature=temperature_for("tailor_resume")
            )
    except Exception as exc:  # noqa: BLE001 - a provider failure is a fallback
        log.warning("tailor_provider_failed", error=type(exc).__name__)
        return "", type(exc).__name__
    return answer, None


async def tailor_bullet(
    provider: LLMProvider,
    bullet: str,
    job_description: str,
    corpus: SourceCorpus,
    terms: TermReport | None = None,
    *,
    section: str | None = None,
) -> BulletRewrite:
    """Rewrite one bullet, falling back to the original if it does not vet.

    A refused answer is asked for once more with the reason (`repair.py`), and
    so is one kept with marks while the guard is off. If the second does no
    better, the result is the first's.

    `section` is the section `bullet` sits in, when the caller knows it. The
    prompt's term split and `vet` then use that section's entry, so the same
    words in another section never lend the bullet their scope (review 170).
    """
    enforced = guard_enforced()
    # Held to what this bullet's own entry backs, not the whole résumé: a
    # phrase only a project or a certification holds is still off-limits here
    # (`scoped_terms`; with the guard off it is offered and kept unverified).
    scope = corpus.locate(bullet, section=section)
    own_terms = scoped_terms(terms, corpus, scope) if terms is not None else None
    forbidden = tuple(own_terms.missing) if own_terms is not None else ()
    prompt = _user_prompt(bullet, job_description, own_terms, enforced=enforced)

    raw, error = await _ask(provider, system_prompt(enforced), prompt)
    if error is not None:
        return BulletRewrite(
            original=bullet,
            tailored=bullet,
            rejected_reason=f"provider error: {error}",
            provider_failed=True,
        )

    async def judged(answer: str) -> repair.Checked:
        check = partial(
            _check_answer, bullet=bullet, corpus=corpus, forbidden=forbidden, section=section
        )
        with step(Step.CHECKS):
            checked = check(answer, enforced=enforced)
        if not enforced:
            return checked
        unguarded = partial(check, enforced=False)
        entry = entry_lines(corpus, scope)
        return await second_opinion.settle(provider, bullet, checked, unguarded, entry)

    latest = await judged(raw)
    best, attempts, tries, refused_again = latest, 1, [latest], None
    while attempts <= repair.MAX_REPAIRS:
        request = repair.request(prompt, latest.candidate, latest.to_correct)
        if request is None:
            break
        attempts += 1
        raw, error = await _ask(provider, repair.system_prompt(enforced), request)
        if error is not None:
            break
        latest = await judged(raw)
        tries.append(latest)
        if repair.is_better(latest, best):
            best = latest
        elif best.refused is not None:
            refused_again = latest.refused

    rewrite = _as_rewrite(bullet, best).model_copy(
        update={
            "attempts": attempts,
            "opinions": sum(checked.opinions for checked in tries),
            "opinion_missing": any(checked.opinion_missing for checked in tries),
            "repair_refused_reason": refused_again if best.refused is not None else None,
        }
    )
    _log_outcome(rewrite, best)
    return rewrite


async def tailor_bullets(
    provider: LLMProvider,
    bullets: list[str],
    job_description: str,
    corpus: SourceCorpus,
    sections: Sequence[str | None] | None = None,
) -> TailorResult:
    """Rewrite a list of bullets. Every output is guard-checked.

    `sections` names the section each bullet sits in, one per bullet, when
    the caller knows it (`bullets.tailorable_lines`). Each bullet's prompt and
    vet then use its own section's entry, so identical text in Experience and
    Projects is judged by its own scope whichever comes first (review 181).
    """
    if sections is not None and len(sections) != len(bullets):
        raise ValueError(
            f"one section per bullet: {len(sections)} sections for {len(bullets)} bullets"
        )
    # Computed once for the whole posting rather than per bullet: the split is
    # a property of the résumé and the job, not of any one line.
    terms = analyze(job_description, corpus)
    placed = zip(bullets, sections if sections is not None else [None] * len(bullets), strict=True)
    rewrites = [
        await tailor_bullet(provider, bullet, job_description, corpus, terms, section=section)
        for bullet, section in placed
        if bullet.strip()
    ]
    return TailorResult(
        bullets=rewrites,
        rejected=sum(1 for r in rewrites if r.guard_refused),
        provider_failures=sum(1 for r in rewrites if r.provider_failed),
        unverified=sum(1 for r in rewrites if r.changed and r.unverified),
    )
