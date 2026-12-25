"""Open questions that name no skill: which records come nearest, and what is the owner's to say.

Two tables, both written by hand and read as they stand:

- A `Topic` is a kind of work a record line can show (testing, deployment, work
  with other people). Its lines are quoted as the closest record, never as an answer.
- A `Structure` is a set of prompts for what no record can say (a weakness, a
  reason for applying). It tells the owner what to say and never says it for them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from packages.interview.companion.records import BackingLine


@dataclass(frozen=True)
class Structure:
    fill: tuple[str, ...]
    #: What no record states, in one sentence.
    unsaid: str
    #: Whether the owner's work belongs beside the prompts. A weakness gets none:
    #: a line quoted there would read as one.
    quotes_work: bool = False


@dataclass(frozen=True)
class Topic:
    name: str
    asks: re.Pattern[str]
    shows: re.Pattern[str]
    structure: Structure

    def shown_by(self, line: BackingLine) -> bool:
        """The line is work of this kind. A bare heading is not, whatever its title says."""
        return line.text != line.entry and self.shows.search(line.text) is not None


TESTING = Topic(
    name="testing",
    asks=re.compile(r"\btest(?:s|ed|ing)?\b|\bquality assurance\b|\bqa\b", re.I),
    shows=re.compile(
        r"(?<!a/b )\btest(?:s|ed|ing)?\b|\bquality assurance\b"
        r"|\b(?:pytest|junit|jest|vitest|playwright|cypress|selenium)\b",
        re.I,
    ),
    structure=Structure(
        fill=(
            "What you test first, and why.",
            "The kinds of test you write, and the tool you use for each.",
            "One bug a test caught before anyone else saw it.",
        ),
        unsaid="How you decide what to test is yours to say.",
    ),
)
_SHIPPING = (
    r"(?:\bdeploy\w*|\breleas(?:e|es|ed|ing)\b|\bship(?:s|ped|ping)?\b"
    r"|\broll(?:ed|ing)?[ -]?outs?\b)"
)
DEPLOYMENT = Topic(
    name="deployment",
    asks=re.compile(rf"{_SHIPPING}|\b(?:in|into|to) production\b", re.I),
    shows=re.compile(
        rf"{_SHIPPING}|\bproduction\b"
        r"|\b(?:docker|kubernetes|helm|ci/cd|github actions|jenkins|argo ?cd)\b",
        re.I,
    ),
    structure=Structure(
        fill=(
            "The steps from a finished change to users having it.",
            "What you check before and after it goes out.",
            "How you would undo it if it went wrong.",
        ),
        unsaid="How you decide a change is ready is yours to say.",
    ),
)
_PEOPLE = (
    r"(?:team|team-?mates?|co-?workers?|colleagues?|managers?|boss|supervisor|lead|peers?"
    r"|someone|somebody|person|people|others|stakeholders?|clients?|customers?)"
)
TEAMWORK = Topic(
    name="work with other people",
    asks=re.compile(
        r"\b(?:teams?|team-?work|team-?mates?|co-?workers?|colleagues?|collaborat\w*|stakeholders?)\b"
        r"|\bwork(?:ing)? with (?:other people|others|people)\b",
        re.I,
    ),
    shows=re.compile(
        r"(?<!microsoft )\bteams?\b|\bteam-?mates?\b|\bcollaborat\w*|\bcolleagues?\b"
        r"|\bpartner(?:ed|ing) with\b|\bcross-functional\b|\bmentor\w*|\btutor\w*"
        r"|\bstudents\b|\bstakeholders?\b",
        re.I,
    ),
    structure=Structure(
        fill=(
            "Who you worked with, and what each of you did.",
            "How you kept each other informed.",
            "What went better because you worked together.",
        ),
        unsaid="What you are like to work with is yours to say.",
    ),
)
_TOPICS = (TESTING, DEPLOYMENT, TEAMWORK)

GENERAL = Structure(
    fill=(
        "Your answer in one sentence.",
        "One example you remember: where it was, and what you did yourself.",
        "What came of it.",
    ),
    unsaid="Nothing in your records matches this question. Say only what you know is true.",
)
ABOUT_YOU = Structure(
    fill=(
        "What you do now, in one sentence.",
        "The work of yours that is nearest to this role.",
        "What you want to do next, and why here.",
    ),
    unsaid="Your records list your work. How you sum yourself up is yours to say.",
)
WHY = Structure(
    fill=(
        "One thing this company does that you care about, and why.",
        "The part of this role you most want to do.",
        "Something you have done that makes it a sensible next step.",
    ),
    unsaid="Why you want this role is yours to say. No record states it.",
)
WEAKNESS = Structure(
    fill=(
        "A real skill you are still building. Choose one this role does not rest on.",
        "What you have done about it, with one example.",
        "Where it stands now.",
    ),
    unsaid="No record says what your weaknesses are, so nothing here suggests one.",
)
STRENGTH = Structure(
    fill=(
        "The strength that matters most for this role, in a few words.",
        "One piece of work that shows it.",
        "What it would let you do here.",
    ),
    unsaid="Your records show work, not which strength to name. That choice is yours to say.",
    quotes_work=True,
)
GOALS = Structure(
    fill=(
        "The kind of work you want to do more of.",
        "What you want to learn next.",
        "How this role leads there.",
    ),
    unsaid="No record states your plans. They are yours to say.",
)

_WEAKNESS = re.compile(
    r"\bweakness(?:es)?\b(?!\s+(?:of|in|with)\b)|\bareas? (?:for|of) (?:growth|improvement)\b", re.I
)
_STRENGTH = re.compile(
    r"\bstrengths\b(?!\s+(?:of|in)\b)(?!\s+and\s+weaknesses\s+(?:of|in)\b)"
    r"|\b(?:biggest|greatest|main|top|key|your) strength\b",
    re.I,
)
_GOALS = re.compile(
    r"\bwhere do you see yourself\b|\b(?:career|long[- ]term|short[- ]term) goals?\b", re.I
)
#: A disagreement between people. "Merge conflict" and "conflicting writes" are neither.
_CONFLICT = re.compile(
    r"\bdisagree\w*"
    rf"|(?<!\bmerge )\bconflicts?\b(?=.{{0,60}}\b{_PEOPLE}\b)"
    r"|\b(?:handl(?:e|ed|ing)|resolv(?:e|ed|ing)|manag(?:e|ed|ing)|deal(?:ing)? with|dealt with"
    r"|had|have|faced|about)\s(?:an?\s)?conflicts?(?:\sat work)?\W*$"
    rf"|\bdifficult (?:\w+ )?{_PEOPLE}\b",
    re.I,
)


def topic_of(question: str) -> Topic | None:
    return next((topic for topic in _TOPICS if topic.asks.search(question)), None)


def personal_structure(question: str) -> Structure | None:
    """The prompts for a question only the owner can answer, or None."""
    asked = [
        structure
        for pattern, structure in ((_STRENGTH, STRENGTH), (_WEAKNESS, WEAKNESS), (_GOALS, GOALS))
        if pattern.search(question)
    ]
    if len(asked) < 2:
        return asked[0] if asked else None
    return Structure(
        fill=tuple(prompt for structure in asked for prompt in structure.fill),
        unsaid=" ".join(structure.unsaid for structure in asked),
        quotes_work=any(structure.quotes_work for structure in asked),
    )


def asks_about_conflict(question: str) -> bool:
    return _CONFLICT.search(question) is not None
