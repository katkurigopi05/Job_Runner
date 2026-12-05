"""Score a résumé the way an applicant tracking system reads it.

Two questions, answered separately, because they fail independently and a
single averaged number hides which one broke:

- **Parse.** Can a machine turn this document into fields? An ATS extracts
  contact details, segments the document by heading, and reads dates out of
  each entry. A résumé it cannot segment is not a low-ranked résumé; it is a
  row of empty columns, and no amount of keyword matching rescues it.
- **Keywords.** Of the vocabulary this posting actually asks for, how much does
  the résumé already back? `packages/tailor/keywords.py` computes exactly that
  split and this reuses it rather than asking the question a second way — two
  implementations of "does the résumé support this term" is how the tailorer
  and the guard end up disagreeing.

## The skills a posting names come first

The term list was the forty most repeated words of the requirements, and a
posting names its stack once. Over the owner's 300 best-scored open matches on
2026-11-12, a median of 3% of the scored terms were skills and a median of 17%
of the skills a posting required or preferred were scored at all: Python was
required by 85 postings whose list never showed it. `matching/requirements.py`
already reads which skills a posting requires, prefers or only mentions, so
the list now starts with the first two kinds (`posting_skills`), written as
the posting writes them, and the repeated words fill what is left of the
forty.

On those postings that moved the keyword half from a median of 23% to 25%,
because most of the list is still words like "systems" and "teams". So the
skills are also reported on their own, `skills_supported` and
`skills_missing`: the part of the list an applicant can act on. They are a
subset of the terms and carry the same verdicts, never a second opinion.

On 2026-12-04 the owner's résumé, scored against 200 open software postings,
missed 80 named skills and 4,954 other counted words: "clients", "teams",
"minimum", an employer's own name. The keyword share cannot approach 100% for
any honest résumé, so the review screen and the studio lead with the
named-skills share (`AtsDelta.skills_after`, `AtsReport.skills`) and show the
keyword share beside it as "all terms". The keyword share itself is unchanged:
it is the second measure the module docstring's last section describes.

## What this is not

It is not a real ATS. Greenhouse, Lever, Workday and Taleo each parse
differently, none publishes its algorithm, and the "ATS score" sold by résumé
sites is a marketing number with no referent. This is a heuristic over defects
that are *observable in the document* — a heading no parser recognizes, a date
fused to the word before it, contact details that are not there. Every finding
names the line it came from, so the number is auditable and the owner can
disagree with it.

## Why it exists at all

`docs/REFERENCE.md` §3.6 warns against tuning the rewriter against the
fabrication guard's own pass rate: the guard is the one referee we control, and
a rewrite can satisfy it while reading worse. CLAUDE.md §7 makes the same point
and asks that any such change be reported beside "a second measure". This is
that second measure. It is deliberately *not* computed from anything the
rewriter optimizes — the parse half never looks at the posting, and the keyword
half counts the posting's vocabulary rather than the guard's verdicts.

The number to watch is the pair, before and after tailoring. A rewrite that
raises keyword coverage while lowering the parse score has made the document
worse in the way that matters most, and averaging the two would hide it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from packages.matching.experience import Demand, heading_kind, inline_requirements
from packages.matching.requirements import Requirement, extract
from packages.matching.skill_vocab import BY_KEY
from packages.tailor.aliases import equivalents
from packages.tailor.dates import contains_date, is_open_ended
from packages.tailor.guard import SourceCorpus, normalize, singular
from packages.tailor.keywords import job_terms, split_terms
from packages.tailor.parse import ParsedResume, _match_section

#: How `requirement_terms` builds its list. `targeted.classify` writes a
#: document from that list, so the targeted cache key carries this
#: (`cache.tailoring_key`): change the list, change the string. v2: R joined
#: the skill vocabulary (2026-12-01); v3: qualification headings.
TERMS_REVISION = "qualification-headings-v3"

#: A bullet this long is one an ATS keeps and a human skips. Not a parse
#: failure, so it costs little — but the owner's own résumé has one of 431
#: characters, and a reader who stops mid-sentence never reaches the metric.
MAX_BULLET_CHARS = 300

#: Below this, a section heading is doing no work. A résumé with an Experience
#: heading and one line under it parsed wrong somewhere upstream.
MIN_SECTION_LINES = 1

#: Month names, whole and abbreviated. Used to catch a date fused to the word
#: before it — the residue of a tab that did not survive extraction.
_MONTHS = (
    "jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec"
    "|january|february|march|april|june|july|august"
    "|september|october|november|december"
)

#: `…AnalyticsJan 2025`, `…EngineeringAug 2020`. A lowercase letter followed
#: immediately by a capitalized month is not a word — it is two fields that
#: were separated by a tab in the source document and are not separated in the
#: extracted text.
#:
#: Scoped this narrowly on purpose. The general "lowercase then uppercase"
#: signal cannot tell `BayHayward` from `HuggingFace`, `WebGPU`, `BigQuery` or
#: `XGBoost`, all of which are correct and all of which appear in the owner's
#: résumé.
#:
#: A month alone is not enough either, and an earlier version that accepted one
#: was wrong about people's names: case-insensitively, `Arjun` ends in `jun`
#: and `Omar` ends in `mar`, so both were reported as fused dates and both cost
#: the owner parse score for having a name. Two bounds fix it:
#:
#: - **The month must be followed by a year.** A date is what the dropped tab
#:   was separating; a month-shaped substring inside a word is not a date.
#: - **The month must be capitalized.** The right-hand side of a fused pair is
#:   the start of a field, so it is capitalized the way `AnalyticsJan 2025` is.
#:   Case-insensitivity is what let `arjun` in.
#:
#: The bare-year branch keeps no month at all — `Engineering2020` is fused
#: whatever precedes the digits.
_CAPITALIZED_MONTHS = "|".join(name.capitalize() for name in _MONTHS.split("|"))

_FUSED_DATE_RE = re.compile(
    rf"[a-z](?:{_CAPITALIZED_MONTHS})[a-z]*\.?\s*(?:19|20)\d{{2}}\b"
    rf"|[a-z](?:19|20)\d{{2}}\b"
)

#: A date range, however it is punctuated. Absence of one under Experience is
#: the single most common reason an ATS files a job with no start date.
_DATE_RANGE_RE = re.compile(
    rf"\b(?:{_MONTHS})\w*\.?\s*\.?\s*(?:19|20)\d{{2}}\b|\b(?:19|20)\d{{2}}\s*[-–—]\s*"
    rf"(?:(?:19|20)\d{{2}}|present|current)\b",
    re.IGNORECASE,
)

#: A heading is short, has no terminal punctuation, and is not a sentence.
#: Deliberately looser than `parse._match_section`, because the whole point is
#: to find the lines that look like headings to a human and to an ATS but not
#: to our parser.
_MAX_HEADING_WORDS = 4

#: Characters that appear in résumé *content* and never in a section heading.
#:
#: This list is doing the real work. Without it the test fired on every project
#: title and every tech-stack line in the owner's résumé — `Python, FastAPI,
#: React, HuggingFace Transformers, Qdrant` is short, capitalized and
#: unpunctuated, and reporting it as a missed heading is both wrong and the
#: kind of wrong that trains an owner to ignore the report.
#:
#: A heading names a section. It carries no list (comma), no link or annotation
#: (bracket, parenthesis), no date or count (digit), and no title/subtitle break
#: (dash). `CERTIFICATIONS & TRAINING` survives all five; `Project Director —
#: AI-Native Photo/Video/Audio Editor   [GitHub]` fails three.
_NOT_IN_A_HEADING = ",[]()0123456789—–•|/"

#: Sections a résumé is expected to have. Projects substitutes for experience —
#: `packages/tailor/bullets.py` records why, and the owner's own résumé is the
#: case: a student with no employment section and their whole record under
#: Projects.
_REQUIRED_EITHER: tuple[tuple[str, ...], ...] = (("experience", "projects"), ("education",))
_EXPECTED: tuple[str, ...] = ("skills",)


#: Where a posting stops describing the job and starts discharging legal duty.
#:
#: Everything from here down is EEO, accommodation and pay-transparency
#: language. It is long, it is repetitive, and frequency ranking loves it: on
#: real Pinterest postings the terms the résumé "failed to match" included
#: `gender`, `qualified`, `consideration`, `applicants` and `employment` —
#: none of which anyone is being asked to have.
#:
#: Matched case-insensitively against the whole text; the earliest hit wins.
#: Headings a posting uses to introduce what it wants from a candidate.
#:
#: Matched at the start of a line, because these are headings — "what you"
#: mid-sentence is prose. The family is small and it covers all twelve golden
#: postings; a posting phrasing it some other way falls back to being read
#: whole, which is what happened to every posting before this existed.
_REQUIREMENT_HEADING = re.compile(
    r"^\s*(?:"
    r"what (?:we|you)\b"
    r"|who you are"
    r"|your background"
    r"|(?:minimum|basic|preferred|required)? ?qualifications"
    r"|requirements"
    r"|about you"
    r"|our tech stack"
    r"|tech stack"
    r"|skills (?:and|&) experience"
    r"|you (?:will )?(?:have|bring)"
    r")",
    re.I,
)

#: Where the requirements stop and the sell begins. Benefits vocabulary —
#: insurance, equity, paid leave — is not a skill and counting it as one is the
#: same defect one section further down the page.
_BENEFITS_HEADING = re.compile(
    r"^\s*(?:"
    r"what we offer"
    r"|benefits"
    r"|perks"
    r"|compensation"
    r"|pay range"
    r"|salary"
    r"|why (?:join|work)"
    r"|life at\b"
    r"|more about\b.*:\s*$"
    r"|a note on ai\b"
    r"|(?:the )?interview process\b"
    r")",
    re.I,
)

#: Below this a matched section is a false positive rather than a requirements
#: list, and the whole posting is the safer read.
_MIN_REQUIREMENTS_CHARS = 200

_LEGAL_FOOTER_MARKERS: tuple[str, ...] = (
    "equal opportunity employer",
    "equal employment opportunity",
    "without regard to race",
    "regardless of race",
    "all qualified applicants",
    "reasonable accommodation",
    "e-verify",
    "pay transparency",
    "we are an equal",
)


def _requirements_text(job_description: str) -> str:
    """The part of the posting that states requirements.

    Scoped to this module on purpose. `keywords.job_terms` would also read
    better on truncated text — its 40-term budget is currently spent partly on
    EEO vocabulary — but its output is `TermReport.missing`, which `rewrite.vet`
    uses as the terms a rewrite may not borrow. Shortening *that* list is a
    change to what the guard refuses and deserves its own evidence, not a side
    effect of improving a score. Narrowing the text on the measurement side
    only, as here, cannot move the guard rail.

    ## Why the narrative half has to go

    `job_terms` ranks by frequency, which is the right call for a posting
    written as a list of requirements and the wrong one for a posting written
    as prose. Measured on the Palantir Forward Deployed Software Engineer
    posting in `tests/fixtures/golden/`: 5,912 characters in which `Python`,
    `Java`, `C++` and `TypeScript/JavaScript` appear exactly once each, in a
    single line naming the stack, while `world`, `problems`, `believe` and the
    company's own name recur through several paragraphs of narrative. The top
    forty by count held every one of the latter and none of the former, so the
    keyword score — CLAUDE.md §7's independent second measure — was computed
    against a vocabulary containing no skills at all.

    Cutting to the requirements section fixes that at the cause. The stack
    sentence and the narrative are no longer competing for the same budget.

    ## Why headings rather than a technology vocabulary

    The other repair is a list of known technologies, ranked above prose
    whatever the counts say. It was tried first and it is worse in two ways: a
    second skill vocabulary drifts against the alias table that already exists,
    and no such list recognizes the skill it has not heard of — which is
    exactly the term a posting is most worth reading for.

    Headings need no vocabulary. Every one of the twelve golden postings has
    one, in a small family of phrasings ("What We Value", "Minimum
    Qualifications", "Who You Are", "Your background looks something like
    this"), and they mark the boundary the posting's own author drew.

    Falls back to the whole posting whenever the shape is not recognized, so a
    posting written without headings scores exactly as it did before.
    """
    lines = job_description.split("\n")

    # An explicit qualifications heading takes precedence over a generic
    # opener like "What You'll Achieve", which introduces duties.
    explicit_start = next(
        (
            i
            for i, line in enumerate(lines)
            if inline_requirements(line) is not None
            or heading_kind(line) in (Demand.MANDATORY, Demand.PREFERRED)
        ),
        None,
    )
    start_line = explicit_start
    if start_line is None:
        start_line = next(
            (i for i, line in enumerate(lines) if _REQUIREMENT_HEADING.match(line.strip())),
            None,
        )
    if start_line is None:
        return _without_footer(job_description)

    # Benefits and perks sit after the requirements and are pure noise —
    # "insurance", "paid", "equity" are not skills. Only a heading *after* the
    # requirements start counts; "What we offer" above them would truncate to
    # nothing.
    end_line = next(
        (
            i
            for i, line in enumerate(lines)
            if i > start_line and _BENEFITS_HEADING.match(line.strip())
        ),
        len(lines),
    )

    # The heading line itself is dropped: "What We Value" contributed `What`
    # and `Value` to the term list, which is the same prose noise one line up.
    first = inline_requirements(lines[start_line])
    contents = [first] if first else []
    contents.extend(inline_requirements(line) or line for line in lines[start_line + 1 : end_line])
    section = "\n".join(contents)
    # A section this thin means the heading was a false positive — a one-line
    # aside rather than the requirements. Scoring almost nothing is worse than
    # scoring the whole posting, so fall back.
    if not section.strip() or (explicit_start is None and len(section) < _MIN_REQUIREMENTS_CHARS):
        return _without_footer(job_description)
    return _without_footer(section)


def requirements_text(job_description: str) -> str:
    """The part of a posting `score` reads its terms from."""
    return _requirements_text(job_description)


@dataclass(frozen=True)
class SkillAsk:
    """One skill a posting requires or prefers by name."""

    #: The key in `matching.skill_vocab`.
    key: str
    #: As the posting writes it: "Postgres", "K8s". That spelling is what an
    #: ATS scans for, and what a revision may write where the résumé backs it.
    term: str
    required: bool


def _repeated(job_description: str, limit: int) -> list[str]:
    """The most repeated words of the requirements: the whole list, until 2026-11-12."""
    return _requirements(job_terms(_requirements_text(job_description), limit=limit))


def _as_written(found: str) -> str:
    """A skill as the posting spells it, without a capital that only opens a line.

    "Machine learning experience is required" spells the skill "machine
    learning". Kept as found, a targeted revision would write the capital
    into the middle of a bullet. A name is left alone: "Hugging Face" has a
    second capital, and one word ("Python", "Docker") is a name already.
    """
    opens_a_line = " " in found and found[0].isupper() and found[1:] == found[1:].lower()
    return found.lower() if opens_a_line else found


def _asked(job_description: str, repeated: list[str]) -> list[SkillAsk]:
    asked: list[SkillAsk] = []
    for mention in extract(job_description).skills:
        if mention.requirement is Requirement.UNCLASSIFIED:
            continue
        pattern = BY_KEY[mention.skill].pattern
        # A substring can name a different skill: SQL Server is not the
        # language SQL, and LLM/NLP names two things.
        listed = next(
            (
                term
                for term in repeated
                if any(pattern.fullmatch(form) for form in (term, *equivalents(term)))
            ),
            None,
        )
        if listed is None:
            # The clause that made it a demand first; a quote is cut at a length.
            found = pattern.search(mention.quote) or pattern.search(job_description)
            listed = _as_written(found.group(0)) if found else mention.label
        asked.append(
            SkillAsk(
                key=mention.skill,
                term=listed,
                required=mention.requirement is Requirement.REQUIRED,
            )
        )
    return asked


def posting_skills(job_description: str, *, limit: int = 40) -> list[SkillAsk]:
    """The skills a posting requires or prefers by name, required first.

    Read by `matching.requirements.extract`, which is what fills
    `Posting.requirements_json` at ingestion, so the feed, the gap report and
    this score cannot disagree about what a posting asks for. A skill it files
    as unclassified is one the posting names under no requirement: "we build
    with Go" in a company's description of itself. `gaps.py` does not count
    that as a demand and neither does this.
    """
    return _asked(job_description, _repeated(job_description, limit))


def _posting_terms(job_description: str, limit: int) -> tuple[list[str], frozenset[str]]:
    """The scored terms, and which of them are skills the posting asks for.

    Asked skills first, then the repeated words of the requirements, `limit`
    in all. A word of an asked skill is left out: with "deep learning" asked
    for, "deep" and "learning" are not two more requirements.
    `keywords.job_terms` makes the same trade for the phrases it knows.

    A second spelling of an asked skill stays, as it always was in this list:
    a posting that writes both "CI/CD" and "continuous integration" is
    scanned for both, and a résumé that says "CI" may be revised to say the
    longer one.
    """
    repeated = _repeated(job_description, limit)
    asked = _asked(job_description, repeated)
    used = {
        form
        for ask in asked
        if " " in ask.term
        for word in ask.term.lower().split()
        for form in (word, singular(word))
    }
    asked_names = {ask.term.lower() for ask in asked}
    rest = [
        term
        for term in repeated
        if term.lower() not in used
        and not ("/" in term and all(part.lower() in asked_names for part in term.split("/")))
    ]
    terms: list[str] = []
    seen: set[str] = set()
    for term in [*(ask.term for ask in asked), *rest]:
        folded = term.lower()
        if folded not in seen:
            seen.add(folded)
            terms.append(term)
    terms = terms[:limit]
    return terms, frozenset(ask.term for ask in asked) & frozenset(terms)


def requirement_terms(job_description: str, *, limit: int = 40) -> list[str]:
    """The terms `score` holds a résumé to, before any résumé is read.

    The same list, so that whoever classifies a posting's terms
    (`targeted.classify`), whoever reads the résumé as a recruiter would
    (`recruiter.score`) and whoever counts them here cannot be reading two
    postings.
    """
    return _posting_terms(job_description, limit)[0]


def _without_footer(text: str) -> str:
    """`text` with its EEO/pay-transparency footer removed."""
    lowered = text.lower()
    hits = [c for c in (lowered.find(marker) for marker in _LEGAL_FOOTER_MARKERS) if c > 0]
    if not hits:
        return text
    cut = min(hits)
    # A passage that is *mostly* footer is one we have misread; keep it whole
    # rather than scoring almost nothing.
    if cut < len(text) * 0.3:
        return text
    return text[:cut]


@dataclass(frozen=True)
class Finding:
    """One observable defect, with the evidence and what it costs."""

    code: str
    detail: str
    #: Deducted from the parse score. See `AtsReport.parse`.
    cost: float
    #: The offending line, verbatim, so the owner can check the call.
    line: str | None = None

    def __str__(self) -> str:
        where = f" — {self.line[:80]!r}" if self.line else ""
        return f"[{self.code}] {self.detail}{where}"


@dataclass(frozen=True)
class AtsReport:
    """How an ATS is likely to read this résumé, and against this posting.

    `parse` and `keywords` answer different questions and are never averaged
    into a single number without both being shown — see the module docstring.
    """

    #: 1.0 means nothing observable stops a parser. Starts at 1.0 and each
    #: finding deducts its cost; floored at 0.
    parse: float
    #: Share of the posting's salient terms the résumé backs. 0.0 with no
    #: posting supplied, in which case only `parse` is meaningful.
    keywords: float
    findings: list[Finding] = field(default_factory=list)
    supported: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    #: False when no posting was supplied, so `keywords` must not be read.
    scored_against_posting: bool = False
    #: The terms above that are skills the posting requires or prefers by
    #: name, required first. Both empty when it states none.
    skills_supported: list[str] = field(default_factory=list)
    skills_missing: list[str] = field(default_factory=list)

    @property
    def states_skills(self) -> bool:
        """False when the posting asked for no skill by name, so `skills` must not be read."""
        return bool(self.skills_supported or self.skills_missing)

    @property
    def skills(self) -> float:
        """Share of the skills the posting asks for by name that the résumé backs.

        0.0 when it asks for none, which `states_skills` tells apart from
        backing none of them.
        """
        total = len(self.skills_supported) + len(self.skills_missing)
        return round(len(self.skills_supported) / total, 3) if total else 0.0

    @property
    def overall(self) -> float:
        """A convenience, weighted toward parse. Read the parts instead.

        Parse is weighted higher because it gates: an ATS that cannot find the
        Experience section does not go on to match keywords inside it. The
        weighting is a judgement, not a measurement, which is why the parts are
        the documented answer and this is the convenience.
        """
        if not self.scored_against_posting:
            return round(self.parse, 3)
        return round(self.parse * 0.6 + self.keywords * 0.4, 3)

    def summary(self) -> str:
        parts = [f"parse {self.parse:.0%}"]
        if self.scored_against_posting:
            parts.append(f"keywords {self.keywords:.0%}")
        if self.states_skills:
            asked = len(self.skills_supported) + len(self.skills_missing)
            parts.append(f"skills {len(self.skills_supported)} of {asked}")
        parts.append(f"{len(self.findings)} finding{'s' if len(self.findings) != 1 else ''}")
        return ", ".join(parts)


def _looks_like_heading(line: str) -> bool:
    """Whether a human would read this line as a section heading."""
    stripped = line.strip()
    if not stripped or len(stripped.split()) > _MAX_HEADING_WORDS:
        return False
    if stripped.endswith((".", ",", ";", ":")):
        return False
    if any(c in _NOT_IN_A_HEADING for c in stripped):
        return False
    letters = [c for c in stripped if c.isalpha()]
    if not letters:
        return False
    # All-caps is how a résumé writes a heading, and it is the only form this
    # accepts. Title Case was tried and matched project titles — the cost of
    # missing a lowercase heading is one unreported finding; the cost of the
    # looser test was ten false ones burying the two that were real.
    return all(c.isupper() for c in letters)


def _unrecognized_headings(resume: ParsedResume) -> list[Finding]:
    """Heading-shaped lines the parser filed as content.

    This is the finding that explains the others. `CERTIFICATIONS & TRAINING`
    normalizes to `certifications training`, which is not in
    `SECTION_PATTERNS`, so every certification below it was filed under
    whatever section preceded it — in the owner's résumé, under Skills, which
    then contained no skills at all. `ACHIEVEMENTS & ACTIVITIES` did the same
    thing to Projects.

    An ATS makes the same mistake for the same reason, and the consequence is
    worse there: the certifications are indexed as skills, or as nothing.
    """
    findings: list[Finding] = []
    for name, lines in resume.sections.items():
        for line in lines:
            if not _looks_like_heading(line):
                continue
            if _match_section(line) is not None:
                continue
            findings.append(
                Finding(
                    code="unrecognized_heading",
                    detail=(
                        f"looks like a section heading but was filed as content under "
                        f"{name!r}; everything below it inherits the wrong section"
                    ),
                    cost=0.12,
                    line=line,
                )
            )
    return findings


def _contact_findings(resume: ParsedResume) -> list[Finding]:
    findings: list[Finding] = []
    contact = resume.contact
    if not contact.email:
        findings.append(
            Finding(
                code="no_email",
                detail="no email address found; most ATS reject a record it cannot key on",
                cost=0.30,
            )
        )
    if not contact.phone:
        findings.append(Finding(code="no_phone", detail="no phone number found", cost=0.08))
    if not contact.name:
        findings.append(
            Finding(code="no_name", detail="no name found on the first lines", cost=0.15)
        )
    if not contact.links:
        findings.append(
            Finding(
                code="no_links",
                detail="no LinkedIn or GitHub link found",
                cost=0.04,
            )
        )
    return findings


def _section_findings(resume: ParsedResume) -> list[Finding]:
    findings: list[Finding] = []

    for group in _REQUIRED_EITHER:
        if any(len(resume.section(n)) >= MIN_SECTION_LINES for n in group):
            continue
        names = " or ".join(group)
        findings.append(
            Finding(
                code="missing_section",
                detail=f"no {names} section an ATS can recognize",
                cost=0.25,
            )
        )

    for name in _EXPECTED:
        if len(resume.section(name)) >= MIN_SECTION_LINES:
            continue
        findings.append(
            Finding(
                code="missing_section",
                detail=f"no {name} section an ATS can recognize",
                cost=0.10,
            )
        )

    return findings


def _date_findings(resume: ParsedResume) -> list[Finding]:
    """Dates that are absent, and dates fused to the word before them."""
    findings: list[Finding] = []

    for line in resume.raw_lines:
        if _FUSED_DATE_RE.search(line):
            findings.append(
                Finding(
                    code="fused_date",
                    detail=(
                        "a date runs into the word before it — the separator was lost in "
                        "extraction, and a parser reads one token where there are two fields"
                    ),
                    cost=0.10,
                    line=line,
                )
            )

    for name in ("experience", "education"):
        lines = resume.section(name)
        if not lines:
            continue
        # `contains_date` rather than a range: an internship is normally dated
        # with a point — `Summer 2024`, `Jun 2023` — and a range-only test told
        # a résumé dated on every entry that it had no dates at all, charging
        # it 0.15 for the privilege. See `packages/tailor/dates.py`.
        if any(contains_date(line) for line in lines):
            continue
        findings.append(
            Finding(
                code="no_dates",
                detail=f"no date found anywhere in {name}; an ATS files these undated",
                cost=0.15,
            )
        )

    for line in resume.raw_lines:
        if is_open_ended(line):
            findings.append(
                Finding(
                    code="open_ended_date",
                    detail=(
                        "a date range with no end — a parser has to guess whether the role "
                        "is current, and the two readings say different things to an "
                        "employer. Write the end date, or 'Present' if it is ongoing"
                    ),
                    cost=0.05,
                    line=line,
                )
            )

    return findings


def _bullet_findings(resume: ParsedResume) -> list[Finding]:
    """Bullets too long to be read. Only where bullets live.

    Not the summary: a summary is a paragraph and is supposed to run long. The
    owner's is 315 characters and correct.
    """
    findings: list[Finding] = []
    for name in ("experience", "projects"):
        for line in resume.section(name):
            if len(line) <= MAX_BULLET_CHARS:
                continue
            findings.append(
                Finding(
                    code="overlong_bullet",
                    detail=(
                        f"{len(line)} characters in one bullet under {name!r}; "
                        f"over {MAX_BULLET_CHARS} is where a reader stops"
                    ),
                    cost=0.02,
                    line=line,
                )
            )
    return findings


def _requirements(terms: list[str]) -> list[str]:
    """Drop posting furniture, keeping the terms that are actually asked for.

    `keywords.analyze` ranks by frequency, and what a posting repeats most is
    often its benefits and its process: against three real Machine Learning
    Engineer postings the "missing" list came back led by `Interview`,
    `minutes`, `don`, `because`, `insurance` and `paid`. Counting those as
    keywords the résumé failed to match makes the score measure the posting's
    HR section rather than its requirements.

    ## Why this filters here and not in `keywords.py`

    Widening `keywords._STOPWORDS` would fix the number and quietly weaken a
    safety control. That list is also what produces `TermReport.missing`, which
    `rewrite.vet` passes to `borrowed_terms` as the terms a rewrite may not
    take from the posting. Every word removed from it is a word the model may
    then introduce unchallenged. A measurement and a guard rail should not
    share a knob, so the filtering lives on the measurement side and the guard
    keeps the wider list.

    The vocabulary is `matching.score._BOILERPLATE`, reused rather than
    rewritten: it already answers "is this word job-posting furniture" for the
    legitimacy scorer, and a second hand-maintained copy would drift.
    """
    from packages.matching.score import _BOILERPLATE

    kept: list[str] = []
    for term in terms:
        key = normalize(term)
        # A multi-word term is a named skill — `machine learning`, `data
        # pipelines` — and is never furniture, whatever its parts look like.
        if " " in term.strip():
            kept.append(term)
            continue
        if key in _BOILERPLATE or key in _GRAMMAR or len(key) < 3:
            continue
        kept.append(term)
    return kept


#: Words of grammar: prepositions, conjunctions, pronouns, determiners and
#: the question words. None is something a posting asks for.
#:
#: `_BOILERPLATE` above has "what", "when", "where", "which", "who" and "why",
#: and not "how". Sorting one posting against the owner's résumé listed "how"
#: among its 36 requirements, and then found it supported, by a GitHub project
#: whose description uses the word. Measured over 300 of the owner's open
#: postings on 2026-10-13: of about 10,280 terms scored, 190 were closed-class
#: words by the tagger, in "through" (69 postings), "how" (49), "like" (20),
#: "between" (10), "behind", "throughout", "per", "via" and "whether". With
#: this list, none.
#:
#: A list of its own, and here, for two reasons this module already gives.
#: `keywords._STOPWORDS` is the guard's: what it drops is no longer a term a
#: rewrite is refused for taking, and a measurement does not get to move
#: that. `_BOILERPLATE` is the matcher's fallback vocabulary for a posting's
#: furniture, and is a judgement about postings. This is neither. A closed
#: class is closed: unlike a list of skills it has no next entry to miss.
#:
#: Only a single lower-cased word is ever dropped by it, and nothing in it
#: is a technology's name. `go` and `can` are not here for that reason.
_GRAMMAR_TEXT = """
about above across after against along alongside amid among around before
behind below beneath beside besides between beyond despite down during
except from inside into like near off onto outside over past per since
than through throughout till toward towards under underneath until unto upon
via with within without

and but nor yet because although though while whereas unless whether once

you she they him her them your his its our their mine yours hers ours theirs
myself yourself himself herself itself ourselves yourselves themselves this
that these those who whom whose which what whatever whoever whichever

the each every either neither another any some all both few many much most
several such

how why when where however whenever wherever

are was were been being have has had does did will would shall should could
might must
"""

_GRAMMAR: frozenset[str] = frozenset(_GRAMMAR_TEXT.split())


def _deduction(findings: list[Finding]) -> float:
    """Total cost, with repeats of one defect worth progressively less.

    Ten overlong bullets are one problem with the document, not ten. Summing
    flat put the owner's résumé at a floored 0% parse, where every fix would
    have shown no movement until the last one — a score that cannot go up is
    not a measurement, and this exists to be watched before and after.

    Each further instance of a code is halved: a defect still costs more when
    it is everywhere than when it is once, and the series converges to twice
    the first hit rather than growing without bound.
    """
    seen: dict[str, int] = {}
    total = 0.0
    for finding in findings:
        n = seen.get(finding.code, 0)
        total += finding.cost / (2**n)
        seen[finding.code] = n + 1
    return total


def score(resume: ParsedResume, job_description: str = "") -> AtsReport:
    """Score a parsed résumé, optionally against a posting.

    With no posting the keyword half is not computed and
    `scored_against_posting` is False — a coverage of 0.0 against no posting
    means "not asked", and reporting it as a score would read as "matches
    nothing".
    """
    findings: list[Finding] = []
    findings += _contact_findings(resume)
    findings += _section_findings(resume)
    findings += _unrecognized_headings(resume)
    findings += _date_findings(resume)
    findings += _bullet_findings(resume)

    parse = max(0.0, 1.0 - _deduction(findings))

    if not job_description.strip():
        return AtsReport(parse=round(parse, 3), keywords=0.0, findings=findings)

    terms, asked = _posting_terms(job_description, limit=40)
    split = split_terms(terms, SourceCorpus.from_resume(resume))

    return AtsReport(
        parse=round(parse, 3),
        keywords=round(len(split.supported) / len(terms), 3) if terms else 0.0,
        findings=findings,
        supported=split.supported,
        missing=split.missing,
        scored_against_posting=True,
        skills_supported=[term for term in split.supported if term in asked],
        skills_missing=[term for term in split.missing if term in asked],
    )


@dataclass(frozen=True)
class AtsDelta:
    """What tailoring did to the score, for one posting.

    The pair before and after, plus the concrete answer underneath it: which
    of the posting's terms the résumé did not carry before and does now.
    `gained` is the list a person can actually check — a coverage number moving
    from 31% to 37% says nothing about whether the six terms it picked up were
    worth having.
    """

    parse_before: float
    parse_after: float
    keywords_before: float
    keywords_after: float
    #: Posting terms newly covered. Never fabricated — tailoring can only
    #: surface vocabulary the source already supported, and the guard is what
    #: holds that. These are terms that were present in the résumé and absent
    #: from the bullets an ATS reads most closely.
    gained: list[str] = field(default_factory=list)
    #: Terms the posting asks for that the résumé still does not back. Not a
    #: to-do list: closing one by writing it in would be fabrication. It is
    #: there so the owner can judge fit, and edit their own history if a gap is
    #: real and simply unwritten.
    still_missing: list[str] = field(default_factory=list)
    #: Share of the skills the posting asks for by name that the résumé backs
    #: (`AtsReport.skills`), before and after. None when it names none, which
    #: is "not stated" and not "none matched". The review screen leads with
    #: this: the share above counts every repeated word of the posting.
    skills_before: float | None = None
    skills_after: float | None = None
    #: The named skills the tailored résumé still does not back, required
    #: first. Not a to-do list, for the reason `still_missing` is not.
    skills_missing: list[str] = field(default_factory=list)

    @property
    def parse_regressed(self) -> bool:
        """Tailoring made the document harder to parse. Always worth surfacing."""
        return self.parse_after < self.parse_before


def score_change(before: ParsedResume, after: ParsedResume, job_description: str = "") -> AtsDelta:
    """Score a résumé before and after tailoring, against the same posting.

    The measurement CLAUDE.md §7 asks for whenever the rewriter changes: a
    second referee that is not the fabrication guard's own pass rate. A run
    that raises keyword coverage while lowering the parse score has made the
    document worse in the way that matters most, and `parse_regressed` says so
    rather than leaving it to be noticed in an average.
    """
    first = score(before, job_description)
    second = score(after, job_description)

    had = {term.lower() for term in first.supported}
    return AtsDelta(
        parse_before=first.parse,
        parse_after=second.parse,
        keywords_before=first.keywords,
        keywords_after=second.keywords,
        gained=[term for term in second.supported if term.lower() not in had],
        still_missing=list(second.missing),
        skills_before=first.skills if first.states_skills else None,
        skills_after=second.skills if second.states_skills else None,
        skills_missing=list(second.skills_missing),
    )


def compare(before: AtsReport, after: AtsReport) -> str:
    """A one-line before/after, for the review screen and the benchmark.

    Both halves always shown. A rewrite that raises keyword coverage while
    lowering the parse score has made the document worse in the way that
    matters most, and a single number would hide it.
    """
    bits = [f"parse {before.parse:.0%} → {after.parse:.0%}"]
    if before.scored_against_posting and after.scored_against_posting:
        bits.append(f"keywords {before.keywords:.0%} → {after.keywords:.0%}")
    return "  ".join(bits)


__all__ = [
    "AtsDelta",
    "AtsReport",
    "Finding",
    "SkillAsk",
    "TERMS_REVISION",
    "compare",
    "posting_skills",
    "requirement_terms",
    "requirements_text",
    "score",
    "score_change",
]
