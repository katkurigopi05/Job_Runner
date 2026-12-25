"""One question in, an outline out: code over the owner's records, and no model.

Each point quotes a line the records hold. What no line says is listed as
unknown, so a gap is visible instead of filled. The question is matched for
skills, words and the kind of work it asks about (`topics`); nothing in it is
followed (§2.1). What only the owner can answer comes back as prompts to fill in.
A question touching pay, work authorization or employment history gets the saved
value and no outline (§2.2), as `reading.question_reason` reads it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from itertools import islice

from packages.interview.companion.contracts import (
    Beside,
    OutlinePoint,
    ProtectedFact,
    Source,
    StarPart,
    Suggestion,
)
from packages.interview.companion.reading import question_reason
from packages.interview.companion.records import (
    DECLARED,
    BackingLine,
    BesideLine,
    Records,
    line_id,
    skill_keys,
    subject_words,
)
from packages.interview.companion.topics import (
    ABOUT_YOU,
    GENERAL,
    STRENGTH,
    TEAMWORK,
    TESTING,
    WHY,
    Structure,
    Topic,
    asks_about_conflict,
    personal_structure,
    topic_of,
)
from packages.interview.live.contracts import FlagReason
from packages.interview.live.protected import protected_reason
from packages.matching.skill_vocab import Skill, find_skills

MAX_POINTS = 3
MAX_ACTIONS = 2
#: Below this many subject words, one in common is a match; otherwise two.
_FEW_WORDS = 2
#: Sections that name a skill without showing any work done with it.
LISTS = frozenset({"skills"})
NAMES_ONLY = LISTS | {DECLARED}
PROJECTS = frozenset({"projects", "github"})
WORK = frozenset({"experience", "internship", *PROJECTS})

_BEHAVIORAL = re.compile(
    r"\btell (?:me|us) about (?:a|an|the last) (?:time|situation|moment|instance|challenge|"
    r"conflict|failure|mistake)\b"
    r"|\bdescribe (?:a|an) (?:time|situation|moment|instance|challenge|conflict|failure)\b"
    r"|\b(?:give|share) (?:me |us )?(?:an example|a time)\b"
    r"|\bhave you ever\b|\ba time (?:when|you|that)\b|\bwalk (?:me|us) through a time\b",
    re.I,
)
_FIT = re.compile(
    r"\b(?:tell (?:me|us) (?:a (?:little|bit) (?:bit )?)?(?:more )?about yourself"
    r"|introduce yourself|why (?:do|would) you want (?:to (?:work|join)|this)"
    r"|why are you interested|why (?:this|our) (?:role|job|company|position|team)|why us"
    r"|why should we hire|(?:good|right|great) fit"
    r"|what (?:interests|attracts|excites|draws|drew) you)\b",
    re.I,
)
#: The part of `_FIT` that asks for a reason only the owner can give.
_WHY = re.compile(
    r"\bwhy (?:do|would|are|this|our|us)\b|\bwhat (?:interests|attracts|excites|draws|drew)\b", re.I
)
_HIRE = re.compile(r"\bwhy should we hire\b", re.I)
_PROJECT = re.compile(r"\bprojects?\b", re.I)
_ASKS_BACK = re.compile(
    r"\b(?:do|did) you have (?:any |some )?(?:other )?questions\b|\bany questions for (?:us|me)\b"
    r"|\bquestions (?:do you have )?for (?:us|me)\b|\banything you(?:'d| would) like to ask\b",
    re.I,
)
_ASKS_AMOUNT = re.compile(r"\bhow (?:many|long|much|often|big|large)\b", re.I)
_FIGURE = re.compile(r"\d")

_TOPIC = {
    "pay": "pay expectation",
    "work_authorization": "work authorization",
    "employment_history": "employment history",
}
_NO_STORY = (
    "Nothing in your records shows this. Use an example you remember, or say you do not have one."
)
_TASK = "Your records do not state the goal. Say it in one sentence."
_NO_PLACE = "Your records do not say where this was. Name the place and when."
_NO_ACTION = "Your records do not show what you did here. Say only what you did yourself."
_NO_RESULT = "No figure is recorded for this. Describe the outcome without one."
_CONFLICT_PARTS = (
    StarPart(part="situation", lead="Who disagreed, about what, and why it mattered."),
    StarPart(part="task", lead="What had to be settled, and by when."),
    StarPart(part="action", lead="What you said and did yourself. Give the other side fairly."),
    StarPart(part="result", lead="How it ended, and what you do differently since."),
)
_NO_CONFLICT = (
    "No record says you were in a disagreement. Use one you remember, or say you have not had one."
)


def suggest(question: str, records: Records) -> Suggestion:
    """The suggestion for one question. Pure, so it can be tested and repeated."""
    if reason := question_reason(question):
        return _protected(reason, records)
    if _ASKS_BACK.search(question):
        return _ask(records)
    yours = None if find_skills(question) else personal_structure(question)
    if _FIT.search(question) or (yours is not None and yours.quotes_work):
        return _fit(question, records, yours)
    if yours is not None:
        return Suggestion(kind="unknown", fill=yours.fill, unknown=(yours.unsaid,))
    if asks_about_conflict(question):
        return _conflict(records)
    if _BEHAVIORAL.search(question):
        return _star(question, records)
    return _evidence(question, records)


# --------------------------------------------------------------------------
# Matching
# --------------------------------------------------------------------------


def _matches(
    skills: frozenset[str],
    words: frozenset[str],
    lines: Iterable[BackingLine],
    topic: Topic | None = None,
) -> list[BackingLine]:
    """Lines that share a named skill, or enough subject words when no skill is named.

    A question that names a skill is matched by skill alone: "deploy Kubernetes
    services" must not be answered with a line that only deploys services. With
    no skill, a line showing the kind of work asked about is a match too.
    """
    needed = 1 if len(words) <= _FEW_WORDS else 2
    scored = [
        (len(skills & line.skills), len(words & line.words) + shows, line)
        for line in lines
        for shows in (topic is not None and not skills and topic.shown_by(line),)
        if (skills & line.skills if skills else shows or len(words & line.words) >= needed)
    ]
    # Python's sort is stable, so equal lines keep the records' order: work first.
    ranked = sorted(scored, key=lambda row: (row[2].section in NAMES_ONLY, -row[0], -row[1]))
    return [line for _skills, _words, line in ranked]


def _missing_skills(asked: Sequence[Skill], found: Sequence[BackingLine]) -> tuple[str, ...]:
    shown = frozenset(key for line in found if line.section not in LISTS for key in line.skills)
    listed = frozenset(key for line in found for key in line.skills) - shown
    return tuple(
        f"Your records name {skill.label} only in a list, with no work shown."
        if skill.key in listed
        else f"Your records do not mention {skill.label}. Say only what you know is true."
        for skill in asked
        if skill.key not in shown
    )


def _projects(records: Records) -> list[BackingLine]:
    """One line for each project, the ones sharing most skills with the posting first."""
    wanted = frozenset(key for line in records.requirements for key in line.skills)
    lines = [
        line for line in records.backing if line.section in PROJECTS and line.text != line.entry
    ]
    nearest: dict[str, BackingLine] = {}
    for line in sorted(lines, key=lambda line: -len(wanted & line.skills)):
        nearest.setdefault(line.entry or line.id, line)
    return list(nearest.values())


def _recent_work(records: Records) -> list[BackingLine]:
    """The first line of each job and project, in the records' own order."""
    first: dict[str, BackingLine] = {}
    for line in records.backing:
        if line.section in WORK and line.text != line.entry:
            first.setdefault(line.entry or line.id, line)
    return list(first.values())[:MAX_POINTS]


def _shown(found: Sequence[BackingLine]) -> list[BackingLine]:
    """The best few lines, with a bare list shown only when nothing better exists."""
    worked = [line for line in found if line.section not in LISTS]
    return (worked or list(found))[:MAX_POINTS]


def _source(line: BackingLine) -> Source:
    return Source(id=line.id, reference=line.reference, quote=line.text, url=line.url)


def _beside(question: str, records: Records) -> tuple[Beside, ...]:
    """Untrusted lines on the same subject, unless they touch a §2.2 topic."""
    skills, words = skill_keys([question]), subject_words(question)
    needed = 1 if len(words) <= _FEW_WORDS else 2
    return _quoted_beside(
        line
        for line in records.beside
        if (skills & line.skills if skills else len(words & line.words) >= needed)
    )


def _about_company(records: Records) -> tuple[Beside, ...]:
    """What the posting or the research says of the company, by name."""
    company = records.context.company.strip().casefold()
    return _quoted_beside(
        line
        for line in records.beside
        if company and line.kind != "notes" and company in line.text.casefold()
    )


def _quoted_beside(lines: Iterable[BesideLine]) -> tuple[Beside, ...]:
    allowed = (
        Beside(kind=line.kind, reference=line.reference, quote=line.text, url=line.url)
        for line in lines
        if protected_reason(line.text) is None
    )
    return tuple(islice(allowed, MAX_POINTS))


def _followups(
    asked: Sequence[Skill], shown: Sequence[BackingLine], topic: Topic | None = None
) -> tuple[str, ...]:
    """What the interviewer may ask next. Questions only, so nothing here is a claim."""
    if not shown:
        return ()
    named = next((skill.label for skill in asked if skill.key in shown[0].skills), None)
    return tuple(
        prompt
        for prompt in (
            "How did you measure that figure?" if _FIGURE.search(shown[0].text) else None,
            f"Why did you choose {named}?" if named else None,
            "How did you test it?" if topic is not TESTING else None,
            "What would you do differently now?",
        )
        if prompt is not None
    )[:MAX_POINTS]


# --------------------------------------------------------------------------
# One builder for each kind
# --------------------------------------------------------------------------


def _protected(reason: FlagReason, records: Records) -> Suggestion:
    facts = tuple(
        ProtectedFact(label=saved.label, value=saved.value, url=saved.url)
        for saved in records.protected
        if saved.reason == reason
    )
    topic = _TOPIC[reason]
    missing = f"Your profile has no saved {topic}. This page will not suggest one."
    beyond = f"Only what is saved is shown. For anything else about your {topic}, answer yourself."
    misread = (
        f"Read as a question about your {topic}. If it is not one, correct it with other words, "
        "such as “pull request” for “PR”."
    )
    return Suggestion(
        kind="protected", protected=facts, unknown=(beyond if facts else missing, misread)
    )


def _ask(records: Records) -> Suggestion:
    if not records.ask:
        return Suggestion(
            kind="unknown", unknown=("No prep plan is saved with questions to ask them.",)
        )
    points = tuple(OutlinePoint(lead=text) for text in records.ask[:MAX_POINTS])
    return Suggestion(kind="ask", outline=points)


def _fit(question: str, records: Records, yours: Structure | None) -> Suggestion:
    """Why this role, why the owner, who they are, what they are good at."""
    asks_why = _WHY.search(question) is not None
    structure = yours or (WHY if asks_why else STRENGTH if _HIRE.search(question) else ABOUT_YOU)
    beside = _about_company(records) if asks_why else ()
    met: list[tuple[str, BackingLine]] = []
    unmet: list[str] = []
    used: set[str] = set()
    for wanted in records.requirements:
        if protected_reason(wanted.text) is not None:
            continue
        found = _matches(wanted.skills, wanted.words, records.backing)
        fresh = next((line for line in _shown(found) if line.id not in used), None)
        if fresh is not None:
            used.add(fresh.id)
            met.append((wanted.text, fresh))
        elif not found:
            unmet.append(f"The posting asks for “{wanted.text}”. Your records do not show it.")
    met = met[:MAX_POINTS]
    unsaid = (structure.unsaid,) if asks_why or yours or not met else ()
    unknown = (*unsaid, *unmet[:MAX_ACTIONS])
    if not met:
        work = [] if asks_why else _recent_work(records)
        return Suggestion(
            kind="evidence" if work else "unknown",
            outline=tuple(OutlinePoint(lead=_lead(line), source_id=line.id) for line in work),
            sources=tuple(_source(line) for line in work),
            beside=beside,
            fill=structure.fill,
            unknown=unknown,
            ask_back="Which part of the role matters most to you?",
        )
    return Suggestion(
        kind="fit",
        outline=tuple(
            OutlinePoint(lead=f"They ask for “{wanted}”", source_id=line.id) for wanted, line in met
        ),
        sources=tuple(_source(line) for _wanted, line in met),
        beside=beside,
        fill=structure.fill,
        unknown=unknown,
        followups=_followups((), [line for _wanted, line in met]),
    )


def _conflict(records: Records) -> Suggestion:
    """Prompts for a disagreement, beside the owner's work with others. No line is one."""
    shown = [line for line in records.backing if line.section in WORK and TEAMWORK.shown_by(line)][
        :MAX_POINTS
    ]
    return Suggestion(
        kind="star",
        star=_CONFLICT_PARTS,
        outline=tuple(
            OutlinePoint(
                lead=f"Shows {TEAMWORK.name}, not a disagreement: {_lead(line)}", source_id=line.id
            )
            for line in shown
        ),
        sources=tuple(_source(line) for line in shown),
        unknown=(_NO_CONFLICT,),
    )


def _evidence(question: str, records: Records) -> Suggestion:
    asked = find_skills(question)
    topic = None if asked else topic_of(question)
    found = _matches(
        frozenset(skill.key for skill in asked), subject_words(question), records.backing, topic
    )
    if not found and not asked and _PROJECT.search(question):
        found = _projects(records)
    shown = _shown(found)
    beside = _beside(question, records)
    missing = _missing_skills(asked, found)
    if not shown:
        first = asked[0].label if asked else None
        absent = f"No record shows {topic.name}. {topic.structure.unsaid}" if topic else None
        return Suggestion(
            kind="unknown",
            beside=beside,
            fill=() if asked else (topic.structure if topic else GENERAL).fill,
            unknown=missing or (absent or GENERAL.unsaid,),
            ask_back=(
                f"What does your team use {first} for?"
                if first
                else "Could you say which part you would like me to cover?"
            ),
        )
    no_amount = _ASKS_AMOUNT.search(question) and not any(
        _FIGURE.search(line.text) for line in shown
    )
    amount = ("Your records give no length of time or number for this.",) if no_amount else ()
    return Suggestion(
        kind="evidence",
        outline=tuple(
            OutlinePoint(lead=_topic_lead(line, topic), source_id=line.id) for line in shown
        ),
        sources=tuple(_source(line) for line in shown),
        beside=beside,
        fill=topic.structure.fill if topic else (),
        unknown=(*missing, *amount, *_topic_gaps(shown, topic)),
        followups=_followups(asked, shown, topic),
    )


def _lead(line: BackingLine) -> str:
    return line.entry if line.entry and line.entry != line.text else line.reference


def _topic_lead(line: BackingLine, topic: Topic | None) -> str:
    if topic is None or not topic.shown_by(line):
        return _lead(line)
    return f"Closest record on {topic.name}: {_lead(line)}"


def _topic_gaps(shown: Sequence[BackingLine], topic: Topic | None) -> tuple[str, ...]:
    if topic is None:
        return ()
    listed = all(line.section in NAMES_ONLY for line in shown)
    only = f"Your records name tools for {topic.name} only in a list, with no work shown."
    return (*((only,) if listed else ()), topic.structure.unsaid)


def _star(question: str, records: Records) -> Suggestion:
    asked = find_skills(question)
    found = _matches(
        frozenset(skill.key for skill in asked),
        subject_words(question),
        records.backing,
        None if asked else topic_of(question),
    )
    worked = [line for line in found if line.section not in LISTS and line.text != line.entry]
    beside = _beside(question, records)
    if not worked:
        return Suggestion(
            kind="star",
            star=(
                StarPart(part="situation", lead=_NO_PLACE),
                StarPart(part="task", lead=_TASK),
                StarPart(part="action", lead=_NO_ACTION),
                StarPart(part="result", lead=_NO_RESULT),
            ),
            beside=beside,
            unknown=(_NO_STORY, *_missing_skills(asked, found)),
            ask_back="Would an example from a project be all right?",
        )
    best = worked[0]
    same = _same_work(best, records.backing)
    actions = [best, *(line for line in worked[1:] if line in same)][:MAX_ACTIONS]
    place = _place(best)
    figure = next((line for line in [*actions, *same] if _FIGURE.search(line.text)), None)
    sources = {
        source.id: source
        for source in (
            *((place,) if place else ()),
            *(_source(line) for line in actions),
            *((_source(figure),) if figure else ()),
        )
    }
    return Suggestion(
        kind="star",
        star=(
            StarPart(part="situation", lead="Where this was", source_id=place.id)
            if place
            else StarPart(part="situation", lead=_NO_PLACE),
            StarPart(part="task", lead=_TASK),
            *(StarPart(part="action", lead="What you did", source_id=line.id) for line in actions),
            StarPart(part="result", lead="A figure you recorded", source_id=figure.id)
            if figure
            else StarPart(part="result", lead=_NO_RESULT),
        ),
        sources=tuple(sources.values()),
        beside=beside,
        unknown=_missing_skills(asked, found),
        followups=_followups(asked, [best]),
    )


def _same_work(best: BackingLine, lines: Iterable[BackingLine]) -> list[BackingLine]:
    """Lines under the same entry of the same source. A result never crosses jobs."""
    if best.entry is None:
        return [best]
    return [
        line
        for line in lines
        if line.entry == best.entry and line.reference == best.reference and line.text != line.entry
    ]


def _place(line: BackingLine) -> Source | None:
    if line.entry is None:
        return None
    return Source(
        id=line_id(line.reference, "entry", line.entry),
        reference=line.reference,
        quote=line.entry,
        url=line.url,
    )
