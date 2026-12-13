"""Structured requirements read out of a posting: pay, skills, education.

`Posting` held a title, a location and a description, so "at least $150k",
"requires Kubernetes" and "no degree needed" could only be answered by reading
the text — by a person, every time. This reads it once, at ingestion, and
keeps the sentence each value came from.

## Unknown stays unknown

Every value here can be absent, and absence is recorded rather than defaulted:

- **No pay stated** is `compensation: None`, never zero and never a guess.
  A figure with no stated period has `period: None`; it is not assumed annual.
  (`salary.py`, which the rubric uses, does assume annual for a figure over
  $10k. That is an opinion for a ranking dimension; this feeds hard filters,
  where a wrong assumption silently drops a job.)
- **A skill named outside any requirements heading** is `unclassified`, not
  preferred and not required. "We build with Go and React" in a company
  blurb is not a demand, and it is not proof the job does not demand them.
- **No education stated** is `education: None`.

The filters in `search.py` then refuse to treat any of these as satisfied —
a posting that does not state pay does not pass "at least $150k".

## Where required and preferred come from

The heading a line sits under and the line's own wording, through
`experience.heading_kind` and `experience.line_demand` — the same reading the
years-of-experience filter uses, so the two cannot disagree about which list
is the nice-to-have one.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from packages.matching import experience
from packages.matching.experience import Demand, heading_kind, inline_requirements, line_demand
from packages.matching.loosen import Unloosenable, loosened
from packages.matching.pattern_set import PatternSet
from packages.matching.skill_vocab import SKILLS, Skill, find_skills

#: Bump when extraction changes, so the backfill knows which rows to redo.
EXTRACTOR_VERSION = 8
#: Version history, because a bump re-reads every stored posting:
#:   1 — first reading.
#:   2 — found by sampling the live corpus: "€95.000" read as 95, benefit
#:       budgets ("annual L&D budget of €2000", "401(k) match up to
#:       $6,000/year") read as pay, and implausible figures ($0, $179M/year)
#:       accepted.
#:   3 — read Essential headings; prefer direct required evidence over an
#:       equally required alternative, including versioned framework options.
#:   4 — treat quantified framework/tool lists as alternatives, not a direct
#:       requirement for every named technology.
#:   5 — read "Python and/or Golang" as alternatives rather than requiring Python.
#:   6 — read a category's bracketed list ("cloud platforms (AWS, GCP, Azure)")
#:       and a list ending "or similar" as alternatives (`evidence.is_option`).
#:   7 — R is in the skill vocabulary, only where it cannot be a letter
#:       ("Python/R", "SQL, R, Python", "RStudio"): 155 of 14,083 open postings.
#:   8 — recognize compound, inline and icon-prefixed qualification headings.

#: Evidence is a quote for a person to check, not a copy of the posting.
MAX_QUOTE = 240


class Requirement(StrEnum):
    REQUIRED = "required"
    PREFERRED = "preferred"
    #: Named in the posting, under nothing that says whether it is asked for.
    UNCLASSIFIED = "unclassified"


_FROM_DEMAND = {
    Demand.MANDATORY: Requirement.REQUIRED,
    Demand.PREFERRED: Requirement.PREFERRED,
    Demand.AMBIGUOUS: Requirement.UNCLASSIFIED,
}

#: Stronger first: a skill required in one line and preferred in another is required.
_STRENGTH = {Requirement.REQUIRED: 0, Requirement.PREFERRED: 1, Requirement.UNCLASSIFIED: 2}
#: Such a line cannot upgrade an alternative into direct required evidence.
#: This protects quote selection; it is not a general negation classifier.
_NOT_REQUIRED = re.compile(
    r"\b(?:not|never)\s+(?:strictly\s+)?(?:required|needed|necessary|mandatory)\b"
    r"|\bno\s+[^.;!?\n]{0,100}\b(?:required|needed|necessary|mandatory)\b",
    re.I,
)
_CLAUSE_BREAK = re.compile(r"[;!?]|(?<!\be\.g)(?<!\bi\.e)\.(?=\s|$)|\bbut\b", re.I)

EDUCATION_LEVELS = ("high_school", "associate", "bachelor", "master", "phd")

PERIODS = ("hour", "day", "week", "month", "year")


def _quote(line: str) -> str:
    text = " ".join(line.split())
    return text if len(text) <= MAX_QUOTE else text[: MAX_QUOTE - 1] + "…"


# --------------------------------------------------------------------------
# Compensation
# --------------------------------------------------------------------------

_SYMBOLS = {"$": "USD", "£": "GBP", "€": "EUR", "₹": "INR"}
_CODES = ("USD", "CAD", "AUD", "NZD", "EUR", "GBP", "INR", "SGD", "CHF")
_CODE_RE = re.compile(rf"\b({'|'.join(_CODES)})\b")

_AMOUNT = (
    r"(?P<{name}>\d{{1,3}}(?:,\d{{3}})+(?:\.\d+)?|\d{{1,3}}(?:\.\d{{3}})+(?!\d)|\d+(?:\.\d+)?)"
    r"\s?(?P<{name}k>[kK]\b)?"
)
_MONEY_RE = re.compile(
    r"(?P<sym>[$£€₹])\s?"
    + _AMOUNT.format(name="low")
    + r"(?:\s*(?:-|–|—|to)\s*(?P<sym2>[$£€₹])?\s?"
    + _AMOUNT.format(name="high")
    + r")?"
)

_PERIOD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("hour", re.compile(r"per\s+hour|/\s?h(?:ou)?r\b|\bhourly\b|an\s+hour", re.I)),
    ("day", re.compile(r"per\s+day|/\s?day\b|\bdaily\s+rate\b", re.I)),
    ("week", re.compile(r"per\s+week|/\s?w(?:ee)?k\b|\bweekly\b", re.I)),
    ("month", re.compile(r"per\s+month|/\s?mo(?:nth)?\b|\bmonthly\b", re.I)),
    (
        "year",
        re.compile(
            r"per\s+(?:year|annum)|/\s?y(?:ea)?r\b|\bannual(?:ly|ized)?\b|\byearly\b|a\s+year|p\.a\.",
            re.I,
        ),
    ),
)

#: A figure that is not pay: money the company raised or earns.
_NOT_PAY = re.compile(
    r"\b(?:raised|funding|funded|valuation|revenue|series\s+[a-f]|investors?|arr|"
    r"million|billion)\b|\d\s?[MB]\b",
    re.I,
)
#: A benefit named just *before* a figure: "L&D budget of €2000", "401(k)
#: match up to $6,000/year", "signing bonus of $10,000". Checked only before
#: the figure, because "base $150k–$200k plus bonus and equity" is a salary
#: that happens to mention a bonus after it.
_BENEFIT_BEFORE = re.compile(
    r"\b(?:budget|stipend|allowance|reimburse\w*|401\s?\(?k\)?|match(?:ing)?|bonus|"
    r"relocation|wellness|learning|l&d|equipment|home\s+office|per\s+diem|referral|"
    r"childcare|gym|premiums?|deductible|donation)\b",
    re.I,
)
#: Wording that makes a *single* figure a salary rather than a price or a perk.
_SALARY_WORDS = re.compile(
    r"\b(?:salary|base\s+pay|compensation|wages?|pay\s+(?:rate|range)|hourly\s+rate|"
    r"ote|starting\s+pay|earn(?:ing)?s?)\b",
    re.I,
)

#: Inclusive bounds on the top of a range, per period. Outside them a figure is
#: a misread — a benefit, a typo, a count — not a salary worth filtering on.
_BOUNDS = {
    "hour": (5, 2_000),
    "day": (30, 10_000),
    "week": (150, 50_000),
    "month": (500, 1_000_000),
    "year": (10_000, 5_000_000),
    None: (1_000, 5_000_000),
}
#: Currencies whose figures run two orders of magnitude above the bounds.
_SCALED = {"INR": 100}
_PAY_CONTEXT = re.compile(
    r"\b(?:salary|compensation|pay|base|wage|rate|ote|earnings|range)\b", re.I
)


@dataclass(frozen=True)
class Compensation:
    minimum: float
    maximum: float
    currency: str | None
    #: `None` when the posting did not say. Never assumed.
    period: str | None
    quote: str

    def as_dict(self) -> dict[str, object]:
        return {
            "minimum": self.minimum,
            "maximum": self.maximum,
            "currency": self.currency,
            "period": self.period,
            "quote": self.quote,
        }


def _number(raw: str, thousands: bool) -> float:
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", raw):
        # "95.000" — a European thousands separator, not a decimal. Pay is not
        # written to three decimal places.
        value = float(raw.replace(".", ""))
    else:
        value = float(raw.replace(",", ""))
    return value * 1000 if thousands else value


def _plausible(low: float, high: float, period: str | None, currency: str | None) -> bool:
    floor, ceiling = _BOUNDS[period]
    scale = _SCALED.get(currency or "", 1)
    if low <= 0 or not floor * scale <= high <= ceiling * scale:
        return False
    # "$10 - $200,000" is two unrelated numbers, not a range.
    return low >= high / 10


def _period_near(window: str) -> str | None:
    for period, pattern in _PERIOD_PATTERNS:
        if pattern.search(window):
            return period
    return None


def read_compensation(text: str | None) -> Compensation | None:
    """The first stated pay figure or range, with its currency and period."""
    if not text:
        return None
    lines = [line.strip() for line in text.splitlines()]
    for index, line in enumerate(lines):
        if not line:
            continue
        for match in _MONEY_RE.finditer(line):
            around = line[max(0, match.start() - 60) : match.end() + 60]
            before = line[max(0, match.start() - 40) : match.start()]
            if (
                _NOT_PAY.search(line[match.start() : match.end() + 25])
                or _NOT_PAY.search(before)
                or _BENEFIT_BEFORE.search(before)
            ):
                continue
            low = _number(match.group("low"), bool(match.group("lowk")))
            has_high = match.group("high") is not None
            high = _number(match.group("high"), bool(match.group("highk"))) if has_high else low
            # "$120k - 160k": the suffix was written once for both ends.
            if has_high and bool(match.group("lowk")) != bool(match.group("highk")) and high < low:
                high *= 1000
            previous = lines[index - 1] if index > 0 else ""
            period = _period_near(around) or _period_near(previous)
            context = _PAY_CONTEXT.search(line) or _PAY_CONTEXT.search(previous)
            # A lone figure needs salary wording, not just a period: "$75 per
            # week" is as often a wellness stipend as a wage.
            if not has_high and not (_SALARY_WORDS.search(line) or _SALARY_WORDS.search(previous)):
                continue
            if not context and period is None:
                continue
            code = _CODE_RE.search(around)
            currency = code.group(1) if code else _SYMBOLS.get(match.group("sym"))
            low, high = min(low, high), max(low, high)
            if not _plausible(low, high, period, currency):
                continue
            return Compensation(
                minimum=low, maximum=high, currency=currency, period=period, quote=_quote(line)
            )
    return None


# --------------------------------------------------------------------------
# Education
# --------------------------------------------------------------------------

_EDUCATION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("phd", re.compile(r"\b(?:ph\.?\s?d\.?|doctorate|doctoral\s+degree)", re.I)),
    (
        "master",
        re.compile(
            r"\b(?:master['’]?s|masters|m\.?s\.?(?=\s*(?:/|or|in|degree))|msc|m\.sc\.?|mba|m\.eng)\b",
            re.I,
        ),
    ),
    (
        "bachelor",
        re.compile(
            r"\b(?:bachelor['’]?s|bachelors|b\.?s\.?(?=\s*(?:/|or|in|degree))|"
            r"b\.?a\.?(?=\s*(?:/|or|in|degree))|bsc|b\.sc\.?|undergraduate\s+degree|"
            r"(?:4|four)[- ]year\s+degree)",
            re.I,
        ),
    ),
    ("associate", re.compile(r"\bassociate['’]?s?\s+degree", re.I)),
    ("high_school", re.compile(r"\bhigh\s+school\s+diploma|\bGED\b", re.I)),
)
_EQUIVALENT = re.compile(
    r"\bor\s+equivalent|equivalent\s+(?:practical\s+|work\s+|professional\s+)?experience"
    r"|or\s+related\s+experience|in\s+lieu\s+of",
    re.I,
)


@dataclass(frozen=True)
class Education:
    #: The lowest level the posting accepts, from `EDUCATION_LEVELS`.
    level: str
    requirement: Requirement
    #: "or equivalent experience" — the degree is one route, not the only one.
    equivalent_experience: bool
    quote: str

    def as_dict(self) -> dict[str, object]:
        return {
            "level": self.level,
            "requirement": self.requirement.value,
            "equivalent_experience": self.equivalent_experience,
            "quote": self.quote,
        }


# --------------------------------------------------------------------------
# The whole reading
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class SkillMention:
    skill: str
    label: str
    requirement: Requirement
    quote: str
    option: bool = False

    def as_dict(self) -> dict[str, str | bool]:
        return {
            "skill": self.skill,
            "label": self.label,
            "quote": self.quote,
            "option": self.option,
        }


@dataclass(frozen=True)
class PostingRequirements:
    compensation: Compensation | None = None
    skills: tuple[SkillMention, ...] = field(default_factory=tuple)
    education: Education | None = None

    def skills_by(self, requirement: Requirement) -> list[SkillMention]:
        return [mention for mention in self.skills if mention.requirement is requirement]

    @property
    def unknown(self) -> list[str]:
        """What the posting did not state, named so a screen can say so."""
        missing = []
        if self.compensation is None:
            missing.append("compensation")
        elif self.compensation.period is None:
            missing.append("pay_period")
        if not self.skills:
            missing.append("skills")
        if self.education is None:
            missing.append("education")
        return missing

    def as_json(self) -> dict[str, object]:
        return {
            "version": EXTRACTOR_VERSION,
            "compensation": self.compensation.as_dict() if self.compensation else None,
            "skills": {
                requirement.value: [m.as_dict() for m in self.skills_by(requirement)]
                for requirement in Requirement
            },
            "education": self.education.as_dict() if self.education else None,
            "unknown": self.unknown,
        }


#: A list item. `experience.heading_kind` never had to rule these out — a years
#: line carries digits, which a heading may not — but "- Kubernetes" is short
#: and punctuation-free, and read as a heading it was skipped *and* reset the
#: required/preferred context for every line after it.
_BULLET_START = re.compile(r"^\s*(?:[-–—*•·▪]\s+|\d+[.)]\s+)")


def _line_screen() -> PatternSet | None:
    """Find possible rule matches on a line, including in any of its clauses.

    Widening removes assertions such as word boundaries, which can change when
    a clause is cut out of a line. The original patterns confirm each hit.
    """
    patterns = (
        *(pattern for _, pattern in _EDUCATION_PATTERNS),
        *(pattern for _, pattern in experience.DEMAND_PATTERNS),
        _NOT_REQUIRED,
    )
    try:
        screen = PatternSet([loosened(pattern) for pattern in patterns])
    except Unloosenable:
        return None
    return screen if screen.native else None


_LINE_SCREEN = _line_screen()
_EDUCATION_COUNT = len(_EDUCATION_PATTERNS)
_ALL_CANDIDATES = (True,) * (_EDUCATION_COUNT + len(experience.DEMAND_PATTERNS) + 1)


def extract(text: str | None, *, vocabulary: Sequence[Skill] = SKILLS) -> PostingRequirements:
    """Read pay, skills and education from a posting's text. Never guesses."""
    if not text:
        return PostingRequirements()

    # Imported when reading, so the evidence reader can also depend on the
    # stored-requirements schema without creating an initialization cycle.
    from packages.matching.evidence import is_option

    heading = Demand.AMBIGUOUS
    best: dict[str, SkillMention] = {}
    education: list[Education] = []

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        kind = None
        inline = inline_requirements(line)
        if inline is not None:
            heading, line = Demand.MANDATORY, inline
        elif not _BULLET_START.match(line):
            kind = heading_kind(line)
            if kind in (Demand.MANDATORY, Demand.PREFERRED):
                heading = kind
                continue

        candidates = _LINE_SCREEN.found(line) if _LINE_SCREEN is not None else _ALL_CANDIDATES
        levels = [
            level
            for (level, pattern), hit in zip(
                _EDUCATION_PATTERNS, candidates[:_EDUCATION_COUNT], strict=True
            )
            if hit and pattern.search(line)
        ]
        line_skills = None
        if kind is Demand.AMBIGUOUS and not levels:
            line_skills = find_skills(line, vocabulary)
            if not line_skills:
                heading = kind
                continue

        demand_possible = any(candidates[_EDUCATION_COUNT:-1])
        negated = candidates[-1]
        requirement = _FROM_DEMAND[line_demand(line, heading) if demand_possible else heading]
        # Demand/negation belongs to the clause naming this skill. A denied
        # Python demand must not erase required Kafka in the preceding clause.
        for clause in _CLAUSE_BREAK.split(line):
            skill_requirement = requirement
            if demand_possible and clause != line:
                skill_requirement = _FROM_DEMAND[line_demand(clause, heading)]
            if negated and _NOT_REQUIRED.search(clause):
                skill_requirement = Requirement.UNCLASSIFIED
            skills = (
                line_skills
                if line_skills is not None and clause == line
                else find_skills(clause, vocabulary)
            )
            for skill in skills:
                current = best.get(skill.key)
                option = is_option(clause, skill)
                direct_required = (
                    current is not None
                    and skill_requirement is Requirement.REQUIRED
                    and current.requirement is Requirement.REQUIRED
                    and current.option
                    and not option
                )
                if (
                    current is None
                    or _STRENGTH[skill_requirement] < _STRENGTH[current.requirement]
                    or direct_required
                ):
                    best[skill.key] = SkillMention(
                        skill.key, skill.label, skill_requirement, _quote(clause), option
                    )

        if levels:
            # "BS or MS" accepts the lower one.
            lowest = min(levels, key=EDUCATION_LEVELS.index)
            education.append(
                Education(lowest, requirement, bool(_EQUIVALENT.search(line)), _quote(line))
            )

    skill_order = {skill.key: index for index, skill in enumerate(vocabulary)}
    ordered = tuple(
        sorted(best.values(), key=lambda m: (_STRENGTH[m.requirement], skill_order[m.skill]))
    )
    return PostingRequirements(
        compensation=read_compensation(text),
        skills=ordered,
        education=_strongest_education(education),
    )


def _strongest_education(found: list[Education]) -> Education | None:
    """The firmest statement wins; among equals, the lowest level accepted."""
    if not found:
        return None
    return min(
        found,
        key=lambda e: (_STRENGTH[e.requirement], EDUCATION_LEVELS.index(e.level)),
    )


__all__ = [
    "EDUCATION_LEVELS",
    "EXTRACTOR_VERSION",
    "PERIODS",
    "Compensation",
    "Education",
    "PostingRequirements",
    "Requirement",
    "SkillMention",
    "extract",
    "read_compensation",
]
