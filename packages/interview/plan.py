"""Conservative local prep and coverage from saved, attributable excerpts."""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime
from typing import Any
from uuid import UUID

from packages.interview.schema import (
    Coverage,
    Details,
    Evidence,
    Plan,
    PracticeBlock,
    Requirement,
    Snapshot,
    SourceKind,
    TopicPlan,
)
from packages.matching.experience import Demand, heading_kind
from packages.matching.requirements import extract
from packages.matching.skill_vocab import find_skills

CANDIDATE_KINDS = {"resume", "coursework", "internship", "project"}
RUBRIC = (
    "Relevance to the question",
    "Concrete evidence and your own contribution",
    "Reasoning, trade-offs, and validation",
)
ROLE_FOCUS = (
    (r"agentic|agent engineer", "Explain how you evaluate tool calls and handle a failed step."),
    (r"applied ai", "Explain an AI feature's evaluation and what you would measure with users."),
    (r"\b(ai|ml)\b|machine learning", "Walk through a baseline, error analysis, and monitoring."),
    (r"software|developer", "Explain an interface, its failure modes, and how you tested it."),
)
GENERAL_PRACTICE = "General practice suggestion."
PRODUCTION = re.compile(r"\b(production|at scale|on.call|commercial|professional)\b", re.I)
_EXPERIENCE_VERB = re.compile(
    r"\b(?:built|implemented|developed|tested|used|wrote|maintained|created|"
    r"operated|deployed|shipped|ran|supported|engineered)\b",
    re.I,
)
_CLAUSE_SPLIT_PUNCT = re.compile(
    r"[.;!?\n]+|,\s*(?=(?:while|whereas|but|though|although)\b)",
    re.I,
)
_COORD_VERB_SPLIT = re.compile(
    r",?\s+\b(?:and|but|while|whereas|though|although)\s+"
    r"(?=(?:(?:i|we|also|only|then|later)\s+)?"
    r"(?:built|implemented|developed|tested|used|wrote|maintained|created|"
    r"operated|deployed|shipped|ran|supported|engineered|prototyped|analyzed|worked)\b)",
    re.I,
)
_NEGATION_TOKEN = re.compile(
    r"\b(?:never|not|no|neither|nor|without|outside|instead\s+of|rather\s+than|"
    r"prior\s+to|before|non|pre|unreleased|didn't|did\s+not|wasn't|was\s+not|"
    r"weren't|were\s+not|hasn't|have\s+not|hadn't|had\s+not|cannot|can't|"
    r"couldn't|won't|wouldn't)\b",
    re.I,
)
_PREFIXED_NON_PROD = re.compile(r"\b(?:non|pre|sub)[- ]?(?:production|commercial)\b", re.I)
_PROTOTYPE_ONLY = re.compile(
    r"\b(?:for\s+a\s+(?:local\s+)?prototype|as\s+a\s+(?:local\s+)?prototype|"
    r"local\s+prototype|toy\s+prototype|local\s+analysis|local\s+script|"
    r"local\s+sandbox|proof\s+of\s+concept|\bpoc\b|personal\s+lab|"
    r"class\s+project|coursework|homework)\b",
    re.I,
)
_INTO_PRODUCTION = re.compile(r"\b(?:to|into)\s+production\b", re.I)
_PRONOUN_REF = re.compile(r"\b(?:it|them|this|that)\b", re.I)
# Preserve the two extra I forms accepted by the old case-insensitive heading regex.
_HEADING_CASE = str.maketrans("İı", "ii")


def key(*parts: str) -> str:
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()


def evidence(kind: SourceKind, reference: str, excerpt: str, **metadata: Any) -> Evidence:
    return Evidence(
        id=key(kind, reference, excerpt)[:24],
        kind=kind,
        reference=reference,
        excerpt=excerpt,
        **metadata,
    )


def invitation_key(application_id: UUID, subject: str, body: str) -> str:
    return key(str(application_id), " ".join(subject.split()), " ".join(body.split()))


def without_quoted_reply(text: str) -> str:
    """The text before the first line that opens a quoted reply, or all of it.

    A line opens one when, after its indent, it starts with ">", reads
    "On … wrote:", or reads "Original Message" between dashes. Read a line at a
    time rather than with one pattern: `^\\s*` and `[- ]*` both took spaces, and
    that pattern took 6.4 s on 40,000 characters (CodeQL alert #27).
    """
    offset = 0
    for line in text.split("\n"):
        if _opens_quoted_reply(line):
            return text[:offset]
        offset += len(line) + 1
    return text


def _opens_quoted_reply(line: str) -> bool:
    head = line.lstrip().lower()
    if head.startswith(">"):
        return True
    # "On " and at least one character before " wrote:", as "On .+ wrote:" asked.
    if head.startswith("on ") and head.find(" wrote:", 4) != -1:
        return True
    return head.lstrip("- ").startswith("original message")


def _topic_text(text: str) -> str:
    """Read an explicit topic heading without rescanning blank-line runs."""
    cursor = 0
    while cursor < len(text):
        while cursor < len(text) and text[cursor].isspace():
            cursor += 1
        for heading in ("topics", "topic", "focus", "covers"):
            if text[cursor : cursor + len(heading)].translate(_HEADING_CASE).casefold() != heading:
                continue
            colon = cursor + len(heading)
            while colon < len(text) and text[colon].isspace():
                colon += 1
            if colon == len(text) or text[colon] != ":":
                continue
            start = colon + 1
            while start < len(text) and text[start].isspace():
                start += 1
            end = text.find("\n", start)
            return text[start : end if end >= 0 else len(text)].strip()
        end = text.find("\n", cursor)
        if end < 0:
            break
        cursor = end + 1
    return ""


def suggest(text: str) -> Details:
    """Extract explicit tokens only. The owner confirms all suggestions."""

    def match(pattern: str) -> str:
        result = re.search(pattern, text, re.I | re.M)
        return result.group(1).strip() if result else ""

    # Skip quoted replies when their boundary is explicit. Ambiguous alternatives remain blank.
    text = without_quoted_reply(text)
    moved = re.search(r"\b(?:rescheduled|moved)\b[^\n]*?\bto\s+([^\n]+)", text, re.I)
    schedule = moved[1] if moved else text
    dates: set[date] = set()
    for day in re.findall(r"\b\d{4}-\d{2}-\d{2}\b", schedule):
        try:
            dates.add(date.fromisoformat(day))
        except ValueError:
            continue
    months = r"Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    months += r"Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?"
    for found in re.finditer(
        rf"\b({months})\s+(\d{{1,2}})(?:st|nd|rd|th)?[,]?\s+(\d{{4}})\b", schedule, re.I
    ):
        try:
            dates.add(datetime.strptime(f"{found[1][:3]} {found[2]} {found[3]}", "%b %d %Y").date())
        except ValueError:
            continue
    clocks = set()
    for clock in re.finditer(
        r"(?<![+\-0-9])\b([01]?\d|2[0-3])(?::([0-5]\d)\s*(AM|PM)?|\s*(AM|PM)\b)",
        schedule,
        re.I,
    ):
        hour = int(clock[1])
        half = clock[3] or clock[4]
        if half:
            if not 1 <= hour <= 12:
                continue
            hour = hour % 12 + (12 if half.upper() == "PM" else 0)
        clocks.add(f"{hour:02}:{clock[2] or '00'}")
    zones = set(
        re.findall(
            r"\b(?:UTC(?:[+-]\d{1,2}(?::\d{2})?)?|GMT|[EPCML][SD]T|IST|"
            r"(?:America|Europe|Asia|Africa|Australia|Pacific)/[A-Za-z_]+(?:/[A-Za-z_]+)?)\b",
            schedule,
        )
    )
    round_name = match(
        r"\b(round\s+[0-9]+|phone screen|technical screen|final (?:round|interview)|assessment)\b"
    )
    topics = _topic_text(text)
    duration = match(r"\b(\d{1,3})[- ]*(?:minutes?|mins?)\b")
    return Details(
        round=round_name,
        date=next(iter(dates)) if len(dates) == 1 else None,
        time=next(iter(clocks)) if len(clocks) == 1 else None,
        timezone=next(iter(zones)) if len(zones) == 1 else "",
        format=match(r"\b(phone screen|video call|video interview|onsite|in.person|Zoom|Teams)\b"),
        duration_minutes=int(duration) if duration and int(duration) else None,
        topics=[t.strip()[:120] for t in re.split(r"[,;]", topics) if t.strip()][:10],
    )


def requirements(description: str) -> list[Requirement]:
    parsed = extract(description)
    grouped: dict[str, Requirement] = {}
    for item in parsed.skills:
        req = grouped.setdefault(
            item.quote, Requirement(id=key(item.quote)[:24], topic=item.label, wording=item.quote)
        )
        req.skills.append(item.skill)
        if req.topic != item.label:
            req.topic += f" / {item.label}"
    if parsed.education and parsed.education.quote not in grouped:
        wording = parsed.education.quote
        grouped[wording] = Requirement(id=key(wording)[:24], wording=wording, topic="Education")

    def without_bullet(text: str) -> str:
        return text.strip().strip("-–—*•. ").casefold()

    represented = [without_bullet(item) for item in grouped]
    heading = None
    for raw in description.splitlines():
        wording = raw.strip().lstrip("-*• ")
        if not wording:
            continue
        kind = heading_kind(wording)
        if kind is not None:
            heading = kind
        elif not any(quote in without_bullet(wording) for quote in represented) and (
            heading in (Demand.MANDATORY, Demand.PREFERRED)
            or re.match(r"must |experience (?:with|in)|\d+\+? years|ability to ", wording, re.I)
        ):
            wording = wording[:600]
            grouped[wording] = Requirement(id=key(wording)[:24], wording=wording, topic=wording)
    return list(grouped.values())


def _terms(text: str) -> set[str]:
    return set(re.findall(r"[a-z][a-z-]{2,}", text.casefold())) - {
        "experience",
        "required",
        "preferred",
        "ability",
        "with",
        "and",
        "the",
        "explain",
        "working",
        "using",
        "strong",
        "write",
        "develop",
        "knowledge",
    }


def _activity_clauses(excerpt: str) -> list[str]:
    """Split an excerpt into activity clauses without splitting shared verb phrases."""
    clauses: list[str] = []
    for sentence in _CLAUSE_SPLIT_PUNCT.split(excerpt):
        piece = sentence.strip()
        if not piece:
            continue
        cursor = 0
        for match in _COORD_VERB_SPLIT.finditer(piece):
            left = piece[cursor : match.start()].strip()
            verb = _EXPERIENCE_VERB.search(left)
            # Split only when the left side already has an object after its verb;
            # keep coordinated verbs like "deployed and operated a Python service" together.
            if verb and left[verb.end() :].strip():
                clauses.append(left)
                cursor = match.end()
        tail = piece[cursor:].strip()
        if tail:
            clauses.append(tail)
    return clauses or [excerpt]


def _clause_has_affirmative_production(clause: str) -> bool:
    """True when `clause` affirms production scope without negation or prototype-only scope."""
    cleaned = _PREFIXED_NON_PROD.sub(" ", clause)
    if _PROTOTYPE_ONLY.search(cleaned) and not _INTO_PRODUCTION.search(cleaned):
        return False
    for match in PRODUCTION.finditer(cleaned):
        prefix = cleaned[max(0, match.start() - 60) : match.start()]
        suffix = cleaned[match.end() : match.end() + 25]
        if _NEGATION_TOKEN.search(prefix) or re.search(
            r"^\s*(?:was|is|were)\s+(?:never|not)\b", suffix, re.I
        ):
            continue
        return True
    return False


def _clause_has_affirmative_action(clause: str, skill: str) -> bool:
    """True when `clause` applies an unnegated experience verb to `skill`."""
    verb = _EXPERIENCE_VERB.search(clause)
    if not verb:
        return False
    prefix = clause[max(0, verb.start() - 40) : verb.start()]
    if _NEGATION_TOKEN.search(prefix):
        return False
    for found in find_skills(clause):
        if found.key == skill:
            m = found.pattern.search(clause)
            if m and _NEGATION_TOKEN.search(clause[max(0, m.start() - 35) : m.start()]):
                return False
    return True


def _source_demonstrates(
    requirement: Requirement,
    source: Evidence,
    required: set[str],
    production: bool,
) -> bool:
    """Whether `source` substantiates the full requirement, including production scope per skill."""
    if not required or source.kind not in {"resume", "internship"}:
        return False
    if re.search(r"\d+\+?\s*years|\b(?:lead|manage|design)\b", requirement.wording, re.I):
        return False
    clauses = _activity_clauses(source.excerpt)
    clause_skills = [{s.key for s in find_skills(c)} for c in clauses]
    if not (required <= set().union(*clause_skills)):
        return False

    for skill in required:
        skill_proven = False
        for idx, clause in enumerate(clauses):
            skills_here = clause_skills[idx]
            if skill in skills_here:
                if not _clause_has_affirmative_action(clause, skill):
                    continue
                if not production or _clause_has_affirmative_production(clause):
                    skill_proven = True
                    break
                # Pronoun continuation in the next clause (e.g. "deployed it to production").
                if (
                    idx + 1 < len(clauses)
                    and not clause_skills[idx + 1]
                    and _PRONOUN_REF.search(clauses[idx + 1])
                    and not _PROTOTYPE_ONLY.search(clause)
                    and _clause_has_affirmative_action(clauses[idx + 1], skill)
                    and _clause_has_affirmative_production(clauses[idx + 1])
                ):
                    skill_proven = True
                    break
        if not skill_proven:
            return False
    return True


def coverage_for(requirement: Requirement, sources: list[Evidence]) -> Coverage:
    required = set(requirement.skills)
    production = bool(PRODUCTION.search(requirement.wording))
    matches: list[tuple[bool, int, Evidence]] = []
    terms = _terms(requirement.wording)
    for source in sources:
        if source.superseded or source.kind not in CANDIDATE_KINDS:
            continue
        overlap = required & {s.key for s in find_skills(source.excerpt)}
        if overlap:
            full = len(overlap) == len(required) and _source_demonstrates(
                requirement, source, required, production
            )
            matches.append((full, len(overlap), source))
        elif not required and len(terms & _terms(source.excerpt)) >= 2:
            matches.append((False, 0, source))
    matches.sort(
        key=lambda item: (
            not item[0],
            -item[1],
            -len(terms & _terms(item[2].excerpt)),
            item[2].kind == "project",
            item[2].kind == "coursework",
            item[2].id,
        )
    )
    best = matches[0][2] if matches else None
    demonstrated = bool(matches and matches[0][0])
    if demonstrated:
        action = "Practice explaining your contribution and how you verified the result."
    elif best:
        action = (
            "Identify what the excerpt demonstrates and name the parts you cannot substantiate."
        )
        if production:
            action = (
                "Find a verified production example or explain the limits of the project evidence."
            )
    else:
        action = (
            "Find a cited example or practice a small exercise and disclose the experience gap."
        )
    return Coverage(
        requirement=requirement,
        status="demonstrated" if demonstrated else "partial" if best else "missing",
        evidence_ids=[source.id for _, _, source in matches[:3]],
        next_action=action,
    )


def build_plan(inputs: Snapshot, sources: list[Evidence]) -> Plan:
    coverage = [coverage_for(req, sources) for req in requirements(inputs.posting_description)]
    confirmed = next((s.id for s in sources if s.kind == "recruiter-confirmed"), None)
    topics = [
        TopicPlan(
            topic=t, why="Confirmed interview topic.", evidence_ids=[confirmed] if confirmed else []
        )
        for t in inputs.details.topics[:3]
    ]
    posting = {s.excerpt: s.id for s in sources if s.kind == "posting"}
    for row in coverage:
        req = row.requirement
        if len(topics) < 3 and not any(t.topic.casefold() in req.topic.casefold() for t in topics):
            topics.append(
                TopicPlan(
                    topic=req.topic,
                    why="The posting names this requirement.",
                    evidence_ids=[posting[req.wording]] if req.wording in posting else [],
                )
            )
    guidance = [
        s
        for s in sources
        if s.kind in {"official employer guidance", "firsthand report"} and not s.caveat
    ]
    topics = [
        topic.model_copy(
            update={
                "evidence_ids": [
                    *topic.evidence_ids,
                    *[
                        item.id
                        for item in guidance
                        if len(topic.topic) >= 3
                        and topic.topic.casefold() in item.excerpt.casefold()
                    ][:2],
                ],
            }
        )
        for topic in topics
    ]
    for fallback in (
        "Explain a relevant project",
        "Validate a solution with edge cases",
        "Explain a technical trade-off",
    ):
        if len(topics) >= 3:
            break
        topics.append(TopicPlan(topic=fallback, why=GENERAL_PRACTICE, evidence_ids=[]))
    minutes = min(inputs.prep_minutes, 60)
    focus = next(
        (prompt for pattern, prompt in ROLE_FOCUS if re.search(pattern, inputs.role, re.I)),
        "Describe a relevant piece of work and how you checked it.",
    )
    primary = topics[0].topic
    questions = [f"How would you approach a problem involving {primary}?", focus]
    later = []
    if inputs.prep_minutes > minutes:
        later.append(
            PracticeBlock(
                minutes=inputs.prep_minutes - minutes,
                exercise="Repeat a timed mock and work through uncovered requirements.",
            )
        )
    caveats = [s.caveat for s in sources if s.caveat and s.kind not in CANDIDATE_KINDS]
    if not any(
        s.kind in {"official employer guidance", "firsthand report"} and not s.caveat
        for s in sources
    ):
        caveats.append("Company-specific interview guidance is unconfirmed.")
    rehearsal = "Rehearse one cited experience aloud."
    if any(source.kind == "round notes" for source in sources):
        rehearsal = (
            "Rehearse a cited example, then revisit one question recorded in an earlier round."
        )
    return Plan(
        topics=topics,
        next_hour=[
            PracticeBlock(minutes=minutes // 2, exercise=f"Work a timed example on {primary}."),
            PracticeBlock(minutes=minutes // 3, exercise=rehearsal),
            PracticeBlock(
                minutes=minutes - minutes // 2 - minutes // 3,
                exercise="Answer a mock question and review the rubric.",
            ),
        ],
        later=later,
        coverage=coverage,
        questions=questions,
        followups=["What trade-off did you make, and how would you test your decision?"],
        ask=["What does success look like for this role in the first three months?"],
        caveats=list(dict.fromkeys(caveats)),
    )
