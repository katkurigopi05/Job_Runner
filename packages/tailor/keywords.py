"""What a job description asks for, and which of it the résumé already supports.

§2.1 permits injecting keywords "that are already supported by the source
résumé". Nothing computed that set — the whole description was handed to the
model with an instruction not to invent, and the instruction was the only
safeguard. Prompts are advisory; models disregard them.

This computes the intersection instead. The model is told which of the job's
terms the résumé genuinely backs, so the keywords it is invited to emphasize
are safe by construction rather than by request. Terms the résumé does not
support are named too, as the things it must not reach for.

That does not replace the guard. It narrows what the model is likely to do
wrong; the guard is what catches it when it does anyway.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache

# Aliased: this module has its own `_TOKEN_RE` with a different pattern, and
# `borrowed_terms` has to tokenize the way the guard does to agree with it.
from packages.tailor.guard import _TOKEN_RE as _GUARD_TOKEN_RE
from packages.tailor.guard import CorpusItem, SourceCorpus, normalize, singular, stem
from packages.tailor.listed import is_only_listed

#: Grammatical words and posting boilerplate.
#:
#: Deliberately *not* the guard's `_COMMON_WORDS`. That list answers "is this
#: token too ordinary to be evidence of fabrication", and it contains
#: `reliability`, `services`, `backend`, `engineer` — exactly the terms this
#: module exists to find. Reusing it reported a résumé that says "backend
#: services" and "reliability" as supporting none of a posting that asks for
#: all three. Two questions, two lists.
_STOPWORDS_TEXT = """
the a an and or but if then than that this these those with without within
for from into onto over under about across after before during while
you your our we us they them their his her its it is are was were be been
being have has had do does did will would shall should can could may might
must not no yes all any both each few more most other some such only own
same so too very just as at by in of on to up out off down
job role position candidate applicant company team work working experience
years year skills ability able strong excellent good great required requirement
requirements responsibilities responsible qualifications preferred plus nice
opportunity looking seeking join help including etc
"""

_VERBS_TEXT = """
build building
improve improved improving increase increased increasing
scale scaled scaling manage managed managing lead led leading
support supported supporting create created creating
design designed designing develop developed developing
deliver delivered delivering
"""
# The verbs above arrived from PR #32. They are the ordinary vocabulary of any
# engineering posting, and leaving them in the "missing" set meant a rewrite
# that said "improved" was rejected for taking a term from the posting — the
# guard firing on grammar rather than on a claim.

_STOPWORDS: frozenset[str] = frozenset(_STOPWORDS_TEXT.split()) | frozenset(_VERBS_TEXT.split())

#: The stems of those verbs, so their nouns are grammar too.
#:
#: Listing `developed` was not enough, because `borrowed_terms` compares
#: stems and this list was matched word for word. A posting that said
#: "development" put that noun on the off-limits list, and every rewrite
#: opening "Developed ..." borrowed it. On 2026-10-24, 12 of 15 refusals in
#: one tailoring run were that one word. `management`, `improvement`,
#: `creation`, `supports` and `builds` fold the same way. Role nouns do not
#: (`developer`, `manager`, `designer`), and neither does `scalability`.
#: Whether a verb overstates the work is `guard.claim_strength_refusal`'s
#: question, not this list's.
_VERB_STEMS: frozenset[str] = frozenset(stem(word) for word in _VERBS_TEXT.split())

#: Words naming the role rather than the work.
#:
#: These are "supported" in the literal sense — the résumé says "Senior
#: Engineer" — so an earlier version offered them as terms to work in, and the
#: model stuffed the job title into the bullets: "Built backend services in
#: Python" became "Senior Backend Engineer in Python, built services". The
#: guard accepted it, because nothing was fabricated. It was still ruined.
#:
#: A bullet describes what was done. The title belongs in the header, and
#: matching on it is not evidence of fit either — every backend posting
#: contains the word "engineer".
_ROLE_WORDS_TEXT = """
senior sr junior jr staff principal lead leader director manager head chief
engineer engineering developer analyst architect scientist specialist
consultant intern internship apprentice apprenticeship trainee associate
officer president vice
"""

_ROLE_WORDS: frozenset[str] = frozenset(_ROLE_WORDS_TEXT.split())

_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9+#./_-]{1,}")


@dataclass(frozen=True)
class TermReport:
    """The job's vocabulary, split by whether the résumé backs it."""

    #: Terms the résumé supports. Safe to emphasize — §2.1's "already supported".
    supported: list[str] = field(default_factory=list)
    #: Terms the job asks for that the résumé does not contain. Naming these is
    #: the point: they are exactly what a model reaches for when it invents.
    missing: list[str] = field(default_factory=list)

    @property
    def coverage(self) -> float:
        """Share of the job's salient terms the résumé already covers.

        Not a match score — it counts vocabulary, not meaning. Useful as a
        blunt read on whether tailoring has anything to work with.
        """
        total = len(self.supported) + len(self.missing)
        return round(len(self.supported) / total, 3) if total else 0.0


def job_terms(job_description: str, *, limit: int = 40) -> list[str]:
    """Salient terms from a posting, most frequent first.

    Frequency rather than anything cleverer: a posting repeats what it cares
    about, and a term appearing once is as likely to be boilerplate as a
    requirement.

    Known multi-word skills are emitted whole. Tokenizing "machine learning"
    into "machine" and "learning" asks the wrong question twice: neither word
    is a skill, a résumé saying "ML" backs neither of them, and the pair went
    onto the off-limits list — so the model was forbidden from writing the one
    phrase the posting cared about most, for a skill the owner had. The words a
    phrase consumed are not also emitted alone, or the same skill appears twice
    with opposite verdicts.
    """
    return list(_job_terms(job_description, limit))


@lru_cache(maxsize=16)
def _job_terms(job_description: str, limit: int) -> tuple[str, ...]:
    """Several projects can ask about one posting; keep the cached order immutable."""
    phrases, consumed = _known_phrases(job_description)

    counts: Counter[str] = Counter()
    surface: dict[str, str] = {}

    for raw in _TOKEN_RE.findall(job_description):
        key = normalize(raw)
        if not key or len(key) < 3:
            continue
        if key in _STOPWORDS or key in _ROLE_WORDS or stem(key) in _VERB_STEMS:
            continue
        if key in consumed:
            continue
        counts[key] += 1
        # Keep the first spelling seen, so "PostgreSQL" is not shown as
        # "postgresql" to a human reading the diff.
        surface.setdefault(key, raw.strip(".,;:"))

    singles = [surface[key] for key, _ in counts.most_common(limit)]
    # Phrases first: a posting that names one is naming a skill, and the
    # single tokens below it are the long tail.
    return tuple((phrases + singles)[:limit])


def _known_phrases(job_description: str) -> tuple[list[str], set[str]]:
    """Multi-word skills present in the posting, and the words they used up.

    Drawn from the alias table rather than a second list, because the phrases
    worth treating as one term are exactly the ones a résumé might write as an
    abbreviation — which is what that table already enumerates.
    """
    from packages.tailor.aliases import equivalents, known_phrases

    normalized = " ".join(normalize(raw) for raw in _TOKEN_RE.findall(job_description))
    found: list[str] = []
    consumed: set[str] = set()
    claimed: set[frozenset[str]] = set()
    for phrase in known_phrases():
        if phrase not in normalized:
            continue
        # One term per group. "data pipeline" and "data pipelines" are the same
        # skill written twice, and emitting both would ask the same question
        # twice and pad the list the model is handed.
        group = equivalents(phrase)
        if group in claimed:
            continue
        claimed.add(group)
        found.append(phrase)
        # Singular and plural both, or "data pipelines" consumes its own words
        # while "data pipeline tooling" elsewhere in the posting still leaks
        # "pipeline" out as a separate term — the same skill, asked twice.
        for word in phrase.split():
            consumed.add(word)
            consumed.add(singular(word))
    return found, consumed


def _supported(term: str, corpus: SourceCorpus) -> bool:
    """Whether the source material backs a term.

    Token match first, then a search of the text for the term as whole words
    — a multi-word term like "machine learning" is never a single token, and
    missing it would report the résumé as thinner than it is.

    Equivalent spellings count. A posting asking for "machine learning" is
    backed by a résumé that says "ML": the same claim, written shorter. Without
    this the term is reported unsupported, the model is forbidden from using
    the posting's own word for a skill the owner has, and the résumé loses the
    keyword an ATS is scanning for. `packages/tailor/aliases.py` holds the two
    rules that keep the table to true equivalences.
    """
    from packages.tailor.aliases import equivalents

    key = normalize(term)
    if not key:
        return False

    return any(
        form in corpus.tokens or _stands_in(form, corpus.text) for form in equivalents(key) or {key}
    )


def _stands_in(form: str, text: str) -> bool:
    """Whether `form` is in `text` as a word or words of its own.

    The second test above was `form in corpus.text`, which finds a term
    inside a longer word. On the owner's résumé that made "user experience"
    supported by the `ux` in "Linux", "RESTful APIs" by the `rest` in "Random
    Forest", and "code" by "cross-encoder". Supported terms are handed to the
    model as safe to work in and left off the list a rewrite may not take
    from the posting, so this was the guard's input and not only a score: a
    rewrite wrote "user experience" into a bullet about a command-line tool,
    and it was kept.

    A letter or a digit on either side makes it part of another word. A
    hyphen or a full stop does not, so "Kubernetes-based" still says
    Kubernetes and "node.js" is still found whole. Spacing within a line is
    folded on both sides first (`_fold_spaces`).
    """
    form, text = _fold_spaces(form), _fold_spaces(text)
    return re.search(rf"(?<![a-z0-9]){re.escape(form)}(?![a-z0-9])", text) is not None


# Horizontal whitespace: every character `str.isspace` accepts except the ones
# `str.splitlines` breaks on. A tab, a non-breaking space (U+00A0) or a thin
# space (U+2009, U+202F) from a PDF is a space; a line break is not.
_HORIZONTAL_SPACE_RE = re.compile(r"[^\S\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029]+")


def _fold_spaces(text: str) -> str:
    """Runs of horizontal whitespace as one space, so "Power  BI" reads as
    "Power BI". Only spacing changes: no word is joined, split or added, and
    lines stay apart, so the words of a phrase on two lines still do not back it.
    """
    return _HORIZONTAL_SPACE_RE.sub(" ", text)


def analyze(job_description: str, corpus: SourceCorpus, *, limit: int = 40) -> TermReport:
    """Split a posting's terms by whether the source material backs them."""
    return split_terms(job_terms(job_description, limit=limit), corpus)


def split_terms(terms: Sequence[str], corpus: SourceCorpus) -> TermReport:
    """Split terms someone else chose by whether the source material backs them.

    `ats.score` builds its own list, which starts with the skills a posting
    asks for by name. It asks the question here, of each term, so that there
    is still one answer to "does the résumé support this".
    """
    supported: list[str] = []
    missing: list[str] = []

    for term in terms:
        if _supported(term, corpus):
            supported.append(term)
        else:
            missing.append(term)

    return TermReport(supported=supported, missing=missing)


def scoped_terms(terms: TermReport, corpus: SourceCorpus, scope: CorpusItem | None) -> TermReport:
    """`terms` split again by what backs them for one bullet's entry (§2.1).

    `split_terms` asks whether the résumé backs a term anywhere. A rewrite of
    one bullet may only use what *its* entry backs: the entry's own text, its
    evidence where its kind may back the entry's section, and the shared lines
    eligible for that section, less what another entry claims
    (`SourceCorpus.supports`). Every other posting term moves to `missing`, so
    the prompt forbids it with the guard on, offers it with the guard off, and
    `vet` refuses or records it as unverified.

    Asked of the whole résumé, a phrase a project or an appended certification
    held dropped out of the check for an employer's bullet (review 157). With
    no scope (a flat corpus, a line no entry holds) the split is unchanged.
    """
    if scope is None:
        return terms
    supported: list[str] = []
    moved: list[str] = []
    for term in terms.supported:
        (supported if _supported_in(term, corpus, scope) else moved).append(term)
    return TermReport(supported=supported, missing=[*terms.missing, *moved])


def _supported_in(term: str, corpus: SourceCorpus, scope: CorpusItem) -> bool:
    """`_supported`, asked of one entry and what it may draw on."""
    from packages.tailor.aliases import equivalents

    key = normalize(term)
    if not key or is_only_listed(term, corpus, scope):
        return False

    evidence_text = scope.evidence_text if scope.usable_evidence else ""
    own_text = f"{scope.text}\n{evidence_text}".lower()
    own = (
        scope.tokens
        | scope.usable_evidence
        | (corpus.shared_for(scope.section) - corpus.attributed)
    )
    shared_text = corpus.shared_text_for(scope.section)
    others = "\n".join(
        f"{item.text}\n{item.evidence_text}" for item in corpus.items if item is not scope
    ).lower()

    return any(
        form in own
        or _stands_in(form, own_text)
        or (_stands_in(form, shared_text) and not _stands_in(form, others))
        for form in equivalents(key) or {key}
    )


def borrowed_terms(original: str, candidate: str, forbidden: tuple[str, ...]) -> list[str]:
    """Posting terms the rewrite introduced that the source did not have.

    The complement of `analyze`: that names the terms the résumé cannot back,
    this catches the model reaching for one anyway. A term counts as borrowed
    only when every word of it is present now and was not present before —
    a partial overlap is ordinary vocabulary, not a claim.

    A term of several words also counts as borrowed when the rewrite puts
    its words together and the source had them only apart: "services ... for
    the web" rewritten to "web services" claims a phrase the source never
    made (review 170). Words on two lines of the source are apart.

    Lives here rather than in `rewrite.py` because both the bullet rewriter
    and the cover letter ask the same question of their output.
    """
    if not forbidden:
        return []

    had = _stems(original)
    has = _stems(candidate)

    borrowed = []
    for term in forbidden:
        term_stems = _stems(term)
        if not term_stems or not term_stems <= has:
            continue
        if not term_stems <= had or _formed_phrase(term, original, candidate):
            borrowed.append(term)
    return borrowed


def _formed_phrase(term: str, original: str, candidate: str) -> bool:
    """Whether `candidate` has `term`'s words in a row and `original` did not."""
    phrase = _stem_sequence(term)
    if len(phrase) < 2:
        return False
    return _holds(candidate, phrase) and not _holds(original, phrase)


def _holds(text: str, phrase: list[str]) -> bool:
    """Whether some line of `text` has the stems of `phrase` in a row."""
    size = len(phrase)
    for line in text.splitlines():
        words = _stem_sequence(line)
        if any(words[i : i + size] == phrase for i in range(len(words) - size + 1)):
            return True
    return False


def _stem_sequence(text: str) -> list[str]:
    """`_stems`, in order and with repeats: the words as they run."""
    return [
        stem(word) for word in (normalize(raw) for raw in _GUARD_TOKEN_RE.findall(text)) if word
    ]


def _stems(text: str) -> set[str]:
    """Every word of `text`, folded the way two spellings of it compare equal.

    Normalized before it is stemmed. The guard's token pattern keeps a full
    stop that follows a word, so the last word of a sentence arrived here as
    `payments.` and matched nothing: "Built backend services in Python for
    payments." did not borrow "payments", and the same sentence with one more
    word after it did. Found on 2026-10-13 by a targeted revision that ended
    on a term it had not been asked for.
    """
    return {
        stem(word) for word in (normalize(raw) for raw in _GUARD_TOKEN_RE.findall(text)) if word
    }
