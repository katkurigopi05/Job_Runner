"""Local, read-only review of a tailored résumé against its source."""

from __future__ import annotations

import calendar
import re
import uuid
from collections.abc import Iterable, Mapping
from datetime import date, datetime
from difflib import SequenceMatcher
from typing import Literal, cast

from pydantic import BaseModel, Field

from packages.matching.experience import read_posting
from packages.matching.filters import detect_seniority
from packages.matching.requirements import Requirement, extract
from packages.tailor import facts, figures, guard, keywords, technologies
from packages.tailor.bullets import LineKind, classify
from packages.tailor.dates import MONTHS, YEAR, date_range
from packages.tailor.diff import LineChange
from packages.tailor.parse import ParsedResume
from packages.tailor.rewrite import _invention_reasons
from packages.tailor.transferable import TRANSFERABLE_SKILLS

INSIGHT_VERSION = 1
GuardMode = Literal["on", "off"]
Origin = Literal["rewrite", "owner_edit"]
Severity = Literal["blocking", "warning", "info"]
FindingKind = Literal[
    "fact_changed",
    "fact_dropped",
    "date_order",
    "date_overlap",
    "tenure_claim",
    "summary_unbacked",
    "profile_mismatch",
]
ChangeKind = Literal["rephrase", "reorder", "emphasis", "keyword"]
Level = Literal["intern", "junior", "mid", "senior", "staff", "principal", "unknown"]
Gap = Literal["meets", "below", "above", "unknown"]


class InsightSource(BaseModel):
    kind: Literal["resume_entry", "shared_section", "project_metadata", "repo_evidence"]
    ref: str
    excerpt: str


class ExplainedTerm(BaseModel):
    term: str
    status: Literal["backed", "unverified"]
    source: InsightSource | None = None
    message: str | None = None


class ChangeExplanationOut(BaseModel):
    line_id: str
    section: str
    before: str
    after: str
    kinds: list[ChangeKind]
    terms: list[ExplainedTerm]
    guard: GuardMode


class TransferableSkillOut(BaseModel):
    posting_term: str
    backed_skill: str
    source: InsightSource
    reason: str


class ContradictionOut(BaseModel):
    id: str
    kind: FindingKind
    severity: Severity
    origin: Origin
    refs: list[str]
    message: str
    acknowledged_at: datetime | None = None


class SeniorityOut(BaseModel):
    level: Level
    years_required: int | None
    years_dated: float | None
    titles: list[str]
    internships: list[str]
    academic_research: list[str]
    gap: Gap
    message: str
    raised_lines: list[str]


class ResumeInsightsOut(BaseModel):
    tailored_version_id: uuid.UUID
    insight_version: int = INSIGHT_VERSION
    guard: GuardMode
    explanations: list[ChangeExplanationOut]
    transferable: list[TransferableSkillOut]
    contradictions: list[ContradictionOut]
    seniority: SeniorityOut


class FindingAcknowledgmentIn(BaseModel):
    tailored_version_id: uuid.UUID
    finding_id: uuid.UUID


class ReviewBasis(BaseModel):
    """Provenance captured with the version by its existing publisher."""

    source_resume_id: uuid.UUID
    guard: GuardMode
    origin: Origin = "rewrite"
    rewrite_resume_id: uuid.UUID | None = None


class ProtectedAnswers(BaseModel):
    work_authorization: str | None = None
    sponsorship: bool | None = None
    employment_history: list[str] = Field(default_factory=list)


REVIEW_BASIS_KEY = "review_basis"


class _ChangedLine(BaseModel):
    ref: str
    section: str
    before: str
    after: str
    reordered: bool = False
    from_review: bool = False
    unverified: list[str] = Field(default_factory=list)


class _Role(BaseModel):
    ref: str
    title: str
    start: int | None
    end: int | None
    internship: bool
    research: bool
    full_time: bool
    invalid_dates: bool


_MONTHS = {
    name.lower(): month
    for month in range(1, 13)
    for name in (calendar.month_name[month], calendar.month_abbr[month])
}
_MONTHS["sept"] = 9
_MONTH_RE = re.compile(rf"\b(?:{MONTHS})\w*\b", re.I)
_YEAR_RE = re.compile(YEAR)
_SEASON_MONTH = {"spring": 3, "summer": 6, "fall": 9, "autumn": 9, "winter": 12}
_TENURE = re.compile(r"\b(\d{1,2})\+?\s+years?\s+(?:of|in|with)\s+([^.;,:]+)", re.I)
_INTERNSHIP = re.compile(r"\b(?:intern(?:ship)?|co[- ]?op|trainee)\b", re.I)
_RESEARCH = re.compile(r"\b(?:research (?:assistant|associate|fellow)|academic research)\b", re.I)
_NOT_FULL_TIME = re.compile(r"\b(?:part[- ]time|contract(?:or)?|freelance|volunteer)\b", re.I)
_SPONSORSHIP = re.compile(
    r"^(?:(?:needs?|requires?)\s+)?(?:visa\s+)?sponsorship\s*[:–-]\s*(yes|no)\b", re.I
)
_WORK_AUTH = re.compile(r"^work authori[sz]ation\s*[:–-]\s*(.+)$", re.I)


def _month(raw: str, *, end: bool, today: date) -> int:
    raw = raw.casefold().replace(".", "")
    if raw in {"present", "current", "now", "ongoing", "date"}:
        return today.year * 12 + today.month - 1
    year = _YEAR_RE.search(raw)
    if year is None:
        raise ValueError("a dated range endpoint has no year")
    month = _MONTH_RE.search(raw)
    if month is not None:
        number = _MONTHS[month.group()[:3]]
    else:
        number = _SEASON_MONTH.get(raw.split()[0], 12 if end else 1)
    return int(year.group()) * 12 + number - 1


def _roles(resume: ParsedResume, today: date) -> list[_Role]:
    roles: list[_Role] = []
    for section in ("experience", "research", "internships"):
        for index, line in enumerate(resume.section(section)):
            dates = date_range(line)
            if classify(line) is LineKind.BULLET or (
                dates is None and classify(line) is not LineKind.ENTRY
            ):
                continue
            label = line[: dates.start()].strip(" ,|–—-") if dates else line
            ref = f"{section}:{index}"
            if (
                dates
                and not label
                and roles
                and roles[-1].start is None
                and roles[-1].ref.startswith(f"{section}:")
            ):
                previous = roles.pop()
                label, ref = previous.title, previous.ref
            if not label:
                continue
            internship = section == "internships" or bool(_INTERNSHIP.search(label))
            research = section == "research" or bool(_RESEARCH.search(label))
            start = _month(dates["start"], end=False, today=today) if dates else None
            end = _month(dates["end"], end=True, today=today) if dates else None
            now = today.year * 12 + today.month - 1
            invalid_dates = bool(
                dates
                and start is not None
                and end is not None
                and (
                    end < start
                    or start > now
                    or (end > now and (len(dates["end"]) != 4 or end // 12 > today.year))
                )
            )
            roles.append(
                _Role(
                    ref=ref,
                    title=label,
                    start=start,
                    end=min(end, now) if end is not None else None,
                    internship=internship,
                    research=research,
                    full_time=not (internship or research or _NOT_FULL_TIME.search(label)),
                    invalid_dates=invalid_dates,
                )
            )
    return roles


def _dated(roles: Iterable[_Role]) -> float | None:
    months: set[int] = set()
    for role in roles:
        if role.start is not None and role.end is not None and not role.invalid_dates:
            months.update(range(role.start, role.end + 1))
    return round(len(months) / 12, 2) if months else None


def _changes(
    source: ParsedResume,
    tailored: ParsedResume,
    stored: Iterable[LineChange],
) -> list[_ChangedLine]:
    stored_lines = list(stored)
    if stored_lines:
        sections = [
            (section, index, line)
            for section, lines in source.sections.items()
            for index, line in enumerate(lines)
        ]
        result = []
        for position, change in enumerate(stored_lines):
            section, index = next(
                ((section, index) for section, index, line in sections if line == change.original),
                (
                    "summary"
                    if position == 0 and change.original in " ".join(source.section("summary"))
                    else "unknown",
                    position,
                ),
            )
            result.append(
                _ChangedLine(
                    ref=f"{section}:{index}",
                    section=section,
                    before=change.original,
                    after=change.tailored,
                    from_review=True,
                    unverified=change.unverified,
                )
            )
        return result

    result = []
    for section in dict.fromkeys((*source.sections, *tailored.sections)):
        before, after = source.section(section), tailored.section(section)
        if before != after and sorted(before) == sorted(after):
            result.extend(
                _ChangedLine(
                    ref=f"{section}:{index}",
                    section=section,
                    before=line,
                    after=line,
                    reordered=True,
                )
                for index, line in enumerate(after)
                if line != before[index]
            )
            continue
        for operation, i, j, k, end in SequenceMatcher(
            None, before, after, autojunk=False
        ).get_opcodes():
            if operation == "equal":
                continue
            for offset in range(max(j - i, end - k)):
                result.append(
                    _ChangedLine(
                        ref=f"{section}:{i + offset}"
                        if i + offset < j
                        else f"{section}:new:{k + offset}",
                        section=section,
                        before=before[i + offset] if i + offset < j else "",
                        after=after[k + offset] if k + offset < end else "",
                    )
                )
    return result


def _has(term: str, line: str) -> bool:
    return bool(keywords.split_terms([term], guard.SourceCorpus.from_texts(line)).supported)


def _excerpt(term: str, lines: Iterable[str]) -> str | None:
    for line in lines:
        if _has(term, line):
            match = re.search(re.escape(term), line, re.I)
            start = max(0, match.start() - 80) if match else 0
            return line[start : start + 200]
    return None


def _source_for(
    term: str,
    source: ParsedResume,
    corpus: guard.SourceCorpus,
    scope: guard.CorpusItem | None,
    section: str | None,
    project_sources: Mapping[str, Mapping[str, InsightSource]],
) -> InsightSource | None:
    if scope is not None:
        if not (
            _has(term, scope.text)
            or _has(term, scope.evidence_text)
            or guard.normalize(term) not in corpus.attributed
        ):
            return None
        options: Iterable[guard.CorpusItem] = (scope,)
    else:
        options = corpus.items
    for item in options:
        if (
            item is not scope
            and section is not None
            and not guard.may_back(item.source_kind, section)
        ):
            continue
        excerpt = _excerpt(term, item.text.splitlines())
        if excerpt is not None:
            return InsightSource(kind="resume_entry", ref=item.ref, excerpt=excerpt)
        if item.usable_evidence and guard.may_back(item.evidence_kind, section or "projects"):
            for technology, evidence in project_sources.get(item.entry, {}).items():
                if _has(term, technology):
                    return evidence
    if scope is not None:
        entity = guard.Entity(
            text=term, normalized=guard.normalize(term), kind=guard.EntityKind.NOUN
        )
        if not corpus.supports(entity, scope):
            return None
    entry_sections = {item.section for item in corpus.items}
    for name, lines in source.sections.items():
        if name not in entry_sections and (excerpt := _excerpt(term, lines)) is not None:
            return InsightSource(kind="shared_section", ref=name, excerpt=excerpt)
    return None


def _finding(
    kind: FindingKind,
    severity: Severity,
    origin: Origin,
    refs: list[str],
    message: str,
) -> ContradictionOut:
    key = ":".join((kind, *refs))
    return ContradictionOut(
        id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"jobrunner:resume-insight:{key}")),
        kind=kind,
        severity=severity,
        origin=origin,
        refs=refs,
        message=message,
    )


def _normalized(text: str) -> str:
    return " ".join(text.casefold().split())


def _employment_identity(line: str, today: date) -> tuple[str, int, int] | None:
    dates = date_range(line)
    if dates is None:
        return None
    header = _normalized(line[: dates.start()].strip(" ,|–—-"))
    if not header:
        return None
    return (
        header,
        _month(dates["start"], end=False, today=today),
        _month(dates["end"], end=True, today=today),
    )


def _protected_findings(
    tailored: ParsedResume,
    answers: ProtectedAnswers,
    origin: Origin,
    today: date,
) -> Iterable[ContradictionOut]:
    mismatches: set[str] = set()
    for lines in tailored.sections.values():
        for line in lines:
            if (
                answers.work_authorization
                and (auth := _WORK_AUTH.match(line.strip()))
                and _normalized(auth[1]) != _normalized(answers.work_authorization)
            ):
                mismatches.add("work_authorization")
            if (
                answers.sponsorship is not None
                and (sponsor := _SPONSORSHIP.match(line.strip()))
                and (sponsor[1].casefold() == "yes") != answers.sponsorship
            ):
                mismatches.add("sponsorship")
    expected = [
        identity
        for line in answers.employment_history
        if (identity := _employment_identity(line, today)) is not None
    ]
    for line in tailored.section("experience"):
        identity = _employment_identity(line, today)
        if identity is None or identity in expected:
            continue
        header, start, end = identity
        if any(
            header == expected_header or (start, end) == (expected_start, expected_end)
            for expected_header, expected_start, expected_end in expected
        ):
            mismatches.add("employment_history")
    for field in sorted(mismatches):
        yield _finding(
            "profile_mismatch",
            "blocking",
            origin,
            [f"profile:{field}"],
            f"The résumé and the profile disagree on {field.replace('_', ' ')}.",
        )


def build_insights(
    version_id: uuid.UUID,
    source: ParsedResume,
    tailored: ParsedResume,
    *,
    posting_title: str,
    posting_text: str,
    today: date,
    mode: GuardMode = "on",
    origin: Origin = "rewrite",
    stored_diff: Iterable[LineChange] = (),
    linked: Mapping[str, str] | None = None,
    project_sources: Mapping[str, Mapping[str, InsightSource]] | None = None,
    answers: ProtectedAnswers | None = None,
    original_rewrite: ParsedResume | None = None,
) -> ResumeInsightsOut:
    corpus = guard.SourceCorpus.from_resume(source, linked=linked)
    citations = project_sources or {}
    terms = keywords.job_terms(posting_text)
    split = keywords.split_terms(terms, corpus)
    explanations: list[ChangeExplanationOut] = []
    findings: list[ContradictionOut] = []
    raised: list[str] = []
    roles = _roles(tailored, today)
    base_roles = _roles(source, today)
    inherited = (
        {
            (change.section, change.before, change.after)
            for change in _changes(source, original_rewrite, ())
        }
        if original_rewrite is not None
        else set()
    )
    review_lines = _changes(source, tailored, stored_diff)
    review_keys = {(line.section, line.before, line.after) for line in review_lines}
    additional = [
        line
        for line in _changes(source, tailored, ())
        if (line.section, line.before, line.after) not in review_keys
    ]
    for index, line in enumerate([*review_lines, *additional]):
        key = line.section, line.before, line.after
        line_origin: Origin = "rewrite" if key in inherited else origin
        rewrite = line_origin == "rewrite"
        section = line.section if line.section != "unknown" else None
        # The line's own section picks its entry: the first line to contain
        # `before` elsewhere would lend it that line's scope (review 170).
        scope = corpus.locate(line.before, section=section) if section is not None else None
        explained: list[ExplainedTerm] = []
        for term in terms:
            if not _has(term, line.after) or (_has(term, line.before) and not line.reordered):
                continue
            attribution = (
                _source_for(term, source, corpus, scope, section, citations)
                if section is not None
                else None
            )
            if attribution is not None:
                explained.append(ExplainedTerm(term=term, status="backed", source=attribution))
        if mode == "off":
            unverified = line.unverified
            if not unverified and rewrite and line.before and line.after and not line.reordered:
                report = guard.check(line.after, corpus, scope=scope, section=section)
                unverified = list(
                    _invention_reasons(
                        line.before,
                        line.after,
                        corpus,
                        tuple(keywords.scoped_terms(split, corpus, scope).missing),
                        report,
                        section=section,
                    )
                )
                if strength := guard.claim_strength_refusal(line.before, line.after):
                    unverified.append(strength)
            for term in unverified:
                explained.append(ExplainedTerm(term=term, status="unverified", message=term))
        kinds: list[ChangeKind] = ["reorder"] if line.reordered else ["rephrase"]
        if explained:
            kinds.append("keyword")
        if line.before != line.after and re.sub(r"[*_]", "", line.before) == re.sub(
            r"[*_]", "", line.after
        ):
            kinds = ["emphasis"]
        if index < len(review_lines):
            explanations.append(
                ChangeExplanationOut(
                    line_id=line.ref,
                    section=line.section,
                    before=line.before,
                    after=line.after,
                    kinds=kinds,
                    terms=explained,
                    guard=mode,
                )
            )

        before_facts = {entity.normalized: entity for entity in guard.extract_entities(line.before)}
        after_facts = {entity.normalized: entity for entity in guard.extract_entities(line.after)}
        introduced = after_facts.keys() - before_facts.keys()
        unsupported = [
            entity
            for entity in after_facts.values()
            if entity.normalized in introduced
            and not corpus.supports(entity, scope, section=section)
        ]
        loss = figures.lost(line.before, line.after)
        heading = line.section in {"experience", "education", "certifications"} and (
            date_range(line.before)
            or date_range(line.after)
            or classify(line.before) is LineKind.ENTRY
        )
        raised_claim = guard.claim_strength_refusal(line.before, line.after)
        if rewrite and raised_claim:
            raised.append(line.ref)
        if line.before != line.after and (
            (loss is not None and loss.instead)
            or (heading and line.before and line.after)
            or (raised_claim and line.section != "summary")
        ):
            findings.append(
                _finding(
                    "fact_changed",
                    "blocking" if rewrite else "info",
                    line_origin,
                    [line.ref],
                    "A source fact changed on this line.",
                )
            )
        elif line.before and (
            loss is not None
            or facts.dropped(line.before, line.after)
            or technologies.dropped(line.before, line.after, corpus.technologies)
            or (heading and not line.after)
        ):
            findings.append(
                _finding(
                    "fact_dropped",
                    "blocking" if rewrite else "info",
                    line_origin,
                    [line.ref],
                    "A source fact is missing from this line.",
                )
            )
        elif unsupported and line.section != "summary" and line.before:
            findings.append(
                _finding(
                    "fact_changed",
                    "blocking" if rewrite else "info",
                    line_origin,
                    [line.ref],
                    "This line introduces a fact absent from its source.",
                )
            )

    summary = " ".join(tailored.section("summary"))
    summary_report = guard.check(summary, corpus, section="summary")
    summary_origin: Origin = (
        "rewrite"
        if (
            original_rewrite is not None
            and original_rewrite.section("summary") == tailored.section("summary")
        )
        else origin
    )
    if not summary_report.ok:
        severity: Severity = (
            "blocking" if mode == "on" and summary_origin == "rewrite" else "warning"
        )
        findings.append(
            _finding(
                "summary_unbacked",
                severity,
                summary_origin,
                ["summary"],
                "The summary contains a claim its sources do not back.",
            )
        )
    tenure_lines = [
        (section, index, text)
        for section in ("summary", "experience")
        for index, text in enumerate(tailored.section(section))
    ]
    for tenure_section, index, text in tenure_lines:
        tenure_origin: Origin = (
            "rewrite"
            if (original_rewrite is not None and text in original_rewrite.section(tenure_section))
            else origin
        )
        for claim_index, claim in enumerate(_TENURE.finditer(text)):
            skill = claim[2]
            supporting = []
            experience = source.section("experience")
            for role in base_roles:
                section, offset = role.ref.split(":")
                if section != "experience" or role.internship or role.research:
                    continue
                following = experience[int(offset) :]
                end = next(
                    (
                        i
                        for i, item in enumerate(following[1:], 1)
                        if date_range(item) or classify(item) is LineKind.ENTRY
                    ),
                    len(following),
                )
                if _has(skill, " ".join(following[:end])):
                    supporting.append(role)
            if int(claim[1]) > (_dated(supporting) or 0):
                findings.append(
                    _finding(
                        "tenure_claim",
                        "blocking" if tenure_origin == "rewrite" else "warning",
                        tenure_origin,
                        [f"{tenure_section}:{index}:tenure:{claim_index}"],
                        "A tenure claim exceeds the dated evidence for that skill.",
                    )
                )
    for index, role in enumerate(roles):
        if role.invalid_dates:
            findings.append(
                _finding(
                    "date_order",
                    "warning",
                    origin,
                    [role.ref],
                    "An experience date is in the future or ends before it starts.",
                )
            )
        if role.invalid_dates or not role.full_time or role.start is None or role.end is None:
            continue
        for earlier in roles[:index]:
            if (
                earlier.full_time
                and not earlier.invalid_dates
                and earlier.start is not None
                and earlier.end is not None
                and earlier.start <= role.end
                and role.start <= earlier.end
            ):
                findings.append(
                    _finding(
                        "date_overlap",
                        "info",
                        origin,
                        [earlier.ref, role.ref],
                        "Two full-time experience ranges overlap.",
                    )
                )
    if answers is not None:
        findings.extend(_protected_findings(tailored, answers, origin, today))

    # Plain text, not `from_resume`: that corpus has no text to search, so a
    # skill of several words ("Power BI") reads as missing from its own résumé.
    tailored_corpus = guard.SourceCorpus.from_texts(
        "\n".join(line for lines in tailored.sections.values() for line in lines)
    )
    required_labels = [
        skill.label
        for skill in extract(posting_text).skills_by(Requirement.REQUIRED)
        if not skill.option
    ]
    required = {
        guard.normalize(term)
        for term in keywords.split_terms(required_labels, tailored_corpus).missing
    }
    transferable = [
        TransferableSkillOut(posting_term=term, backed_skill=skill, source=evidence, reason=reason)
        for term, skill, reason in TRANSFERABLE_SKILLS
        if guard.normalize(term) in required
        and (evidence := _source_for(skill, source, corpus, None, None, citations)) is not None
    ]
    years = read_posting(posting_text).mandatory_minimum
    dated = _dated(role for role in roles if not role.internship and not role.research)
    raw_level = detect_seniority(posting_title)
    level: Level = "unknown"
    if raw_level in ("intern", "junior", "mid", "senior", "principal"):
        level = cast(Level, raw_level)
    if level == "senior" and re.search(r"\bstaff\b", posting_title, re.I):
        level = "staff"
    gap: Gap = "unknown"
    if years is not None and dated is not None:
        gap = "below" if dated < years else "above" if dated > years else "meets"
    messages = {
        "unknown": "There is no stated requirement or dated experience for a comparison.",
        "below": "Dated experience is below the stated minimum.",
        "above": "Dated experience is above the stated minimum.",
        "meets": "Dated experience meets the stated minimum.",
    }
    return ResumeInsightsOut(
        tailored_version_id=version_id,
        guard=mode,
        explanations=explanations,
        transferable=transferable,
        contradictions=list({finding.id: finding for finding in findings}.values()),
        seniority=SeniorityOut(
            level=level,
            years_required=years,
            years_dated=dated,
            titles=[
                re.split(r"\s+(?:\||[–—])\s+", role.title, maxsplit=1)[0]
                for role in roles
                if not role.internship and not role.research
            ],
            internships=[role.title for role in roles if role.internship],
            academic_research=[role.title for role in roles if role.research],
            gap=gap,
            message=messages[gap],
            raised_lines=raised,
        ),
    )
