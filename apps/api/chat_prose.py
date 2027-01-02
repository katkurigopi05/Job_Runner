"""One sentence per chosen job, written by the owner's Kaggle model and checked here.

The model picks the jobs first (`chat_selection.py`); this asks it what each one
says about the question. Code prints the title, the company and the citation. A
sentence is shown only when every tool, number and name in it is in that job's
own text and it does not turn a preference, an alternative or a "not needed"
into a demand. A job whose sentence fails is named without one, and every job's
text is under the answer either way.

Owner, 2027-01-01: "fix the chat page", after a question asking for a sentence
on each of two jobs came back as counts and eight raw excerpts.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

import structlog
from pydantic import BaseModel, ConfigDict, ValidationError

from apps.api.chat_budget import BudgetExceeded, PromptBudget, pack
from packages.llm.prompts import CHAT_PROSE_SYSTEM
from packages.llm.provider import LLMError, LLMProvider
from packages.matching.answer_shape import NUMBER_WORDS
from packages.matching.embed import tokenize
from packages.matching.experience import Demand, heading_kind
from packages.matching.requirements import Requirement, SkillMention, extract
from packages.matching.retrieve import subject_words
from packages.matching.skill_vocab import find_skills

log = structlog.get_logger(__name__)

NOTE = "The short answer could not be checked, so the jobs' own text is shown."
NOT_CHECKED = "Left without a sentence, because the one written did not match the job's text:"
NOT_SAID = "Close, but their text does not answer this:"

ANSWER_TOKENS = 700
#: What is read of the chosen jobs together, and of any one of them. Reading is
#: most of the wait: 10,000 characters took the notebook about ten seconds.
TEXT_ROOM = 10_000
MAX_JOB_TEXT = 2_500
MAX_SENTENCE = 400
#: Of a sentence's words, how many its job's text has to hold, by their first
#: letters, not counting the words any such sentence is built from.
MIN_SHARED_WORDS = 0.6
_STEM = 5
_OWN_WORDS = frozenset(
    tokenize(
        "need needs require requires required requirement requirements ask asks asking want wants "
        "look looks looking seek seeks expect expects job role position candidate candidates "
        "someone person experience skill skills knowledge use uses using plus prefer prefers "
        "preferred"
    )
)

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_WORD = re.compile(r"[A-Za-z][\w.+#'’-]*")
#: A posting's line, or a sentence of one stored without line breaks.
_LINE = re.compile(r"\n|(?<=[.!?])\s+(?=[A-Z])")
_ENDING = re.compile(r"(?:['’]s)?[.'’-]*$")
#: "CS" where the source says "Computer Science".
_INITIALS = re.compile(r"[A-Z]{2,4}")
#: The model's way of saying the text does not answer, asked for as "".
_SAYS_NOTHING = re.compile(
    r"(?:no|does not|doesn['’]t|the text)\b[^.;]*"
    r"\b(?:listed|stated?|specif(?:y|ied)|given|mentioned|say|described)\b",
    re.IGNORECASE,
)
_BULLET = re.compile(r"[-–—*•·▪]|\d+[.)]\s")
_MARKUP = re.compile(r"[`\[\]<>|*]|https?:|\n")
_CLAUSE = re.compile(r"[;!?\n]|\.(?=\s|$)|\bbut\b", re.IGNORECASE)
_NEGATIVE = re.compile(r"\b(?:no|not|never|without|cannot)\b|n['’]t\b", re.IGNORECASE)
_MUST = re.compile(r"\b(?:need|require|must|mandatory|demand)", re.IGNORECASE)
_PREFERENCE = re.compile(
    r"\b(?:prefer|plus\b|bonus|nice|ideal|helpful|optional|advantage|desir|welcome)", re.IGNORECASE
)
_EITHER = re.compile(r"\b(?:or|such as|like|including|e\.g\.)(?:\b|(?<=\.))", re.IGNORECASE)
_ASKS_NEEDS = re.compile(
    r"\b(?:need|requir|qualif|skill|experience|must|ask(?:s|ing)?\s+for|look(?:s|ing)?\s+for)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ChosenJob:
    """One job the model picked, as code knows it."""

    label: str
    title: str
    company: str | None
    location: str | None
    text: str


class _Line(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    id: str
    says: str


class _Written(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    jobs: list[_Line]


def relevant_part(text: str, question: str, room: int, title: str = "") -> str:
    """`text`, or the lines of it that bear on the question, in their own order.

    Lines that name what was asked come first, then the requirements when those
    are asked about, then the start of the posting. Cut by position instead,
    seven of eight jobs found for dbt said nothing about it (2027-01-01).
    """
    if len(text) <= room:
        return text
    lines = [line.strip() for line in _LINE.split(text) if line.strip()]
    asked = {word[:_STEM] for word in subject_words(question)} - _stems(title)
    asks_needs = bool(_ASKS_NEEDS.search(question))
    heading, ranks = None, []
    for line in lines:
        if not _BULLET.match(line):  # "- Rust" is short enough to read as a heading
            heading = heading_kind(line) or heading
        needed = asks_needs and heading in (Demand.MANDATORY, Demand.PREFERRED)
        ranks.append(0 if asked & _stems(line) else 1 if needed else 2)
    kept: set[int] = set()
    left = room
    for index in sorted(range(len(lines)), key=lambda index: (ranks[index], index)):
        if len(lines[index]) < left:
            kept.add(index)
            left -= len(lines[index]) + 1
    return "\n".join(line for index, line in enumerate(lines) if index in kept) or text[:room]


def _numbers(text: str) -> set[str]:
    written = {
        str(value)
        for word, value in NUMBER_WORDS.items()
        if value > 1 and re.search(rf"\b{word}\b", text, re.IGNORECASE)
    }
    return written | {found.replace(",", "") for found in _NUMBER.findall(text)}


def _listed(text: str) -> list[str]:
    """Each word of `text` as written, without what only joins it to the next."""
    return [_ENDING.sub("", word) for word in _WORD.findall(text.replace("/", " "))]


def _unknown_names(sentence: str, source: str) -> bool:
    """A word written like a name that the source has neither in full nor as initials.

    The first word is a name only if a letter after its first is a capital.
    """
    words = [word.casefold() for word in _listed(source)]
    initials = "".join(word[0] for word in words)
    names = [
        word
        for index, word in enumerate(_listed(sentence))
        if any(letter.isupper() for letter in (word[1:] if index == 0 else word))
    ]
    return any(
        name.casefold() not in words
        and not (_INITIALS.fullmatch(name) and name.casefold() in initials)
        for name in names
    )


def _stems(text: str) -> set[str]:
    return {word[:_STEM] for word in tokenize(text) if word not in _OWN_WORDS}


def _has_unnamed_tool(sentence: str, source: str) -> bool:
    """A tool the source does not name. Spelled the same way in it also counts:
    the vocabulary reads "Go" only where it cannot be the verb."""
    named = {skill.key for skill in find_skills(source)}
    return any(
        skill.key not in named
        and (found := skill.pattern.search(sentence)) is not None
        and not re.search(rf"(?<!\w){re.escape(found.group(0))}(?!\w)", source)
        for skill in find_skills(sentence)
    )


def _only_denied(skill_key: str, clauses: Sequence[str]) -> bool:
    naming = [c for c in clauses if any(skill.key == skill_key for skill in find_skills(c))]
    return bool(naming) and all(_NEGATIVE.search(clause) for clause in naming)


def _overstates(sentence: str, mentions: Sequence[SkillMention]) -> bool:
    """A preference told as a demand, or one of several told as the only one."""
    if not _MUST.search(sentence):
        return False
    said = {skill.key for skill in find_skills(sentence)}
    asked = [mention for mention in mentions if mention.skill in said]
    hedged, either = _PREFERENCE.search(sentence), _EITHER.search(sentence)
    return any(
        (mention.requirement is Requirement.PREFERRED and not hedged)
        or (mention.option and not either)
        for mention in asked
    )


def why_unsupported(sentence: str, job: ChosenJob) -> str | None:
    """What in `sentence` the job's text does not bear out, or None when it all is."""
    source = "\n".join(part for part in (job.title, job.company, job.location, job.text) if part)
    if not sentence or len(sentence) > MAX_SENTENCE or _MARKUP.search(sentence):
        return "shape"
    if _numbers(sentence) - _numbers(source):
        return "number"
    if _has_unnamed_tool(sentence, source):
        return "tool"
    if _unknown_names(sentence, source):
        return "name"
    clauses = [clause for clause in _CLAUSE.split(source) if clause.strip()]
    stems = _stems(sentence)
    if _NEGATIVE.search(sentence):
        if not any(_NEGATIVE.search(c) and len(stems & _stems(c)) >= 2 for c in clauses):
            return "negation"
    elif any(_only_denied(skill.key, clauses) for skill in find_skills(sentence)):
        return "negation"
    if _overstates(sentence, extract(job.text).skills):
        return "strength"
    if stems and len(stems & _stems(source)) / len(stems) < MIN_SHARED_WORDS:
        return "wording"
    return None


def _softer(text: str) -> dict[str, list[str]]:
    """The tools the text only prefers, and those it gives as examples or choices."""
    skills = extract(text).skills
    found = {
        "preferred": [m.label for m in skills if m.requirement is Requirement.PREFERRED],
        "examples": [m.label for m in skills if m.option],
    }
    return {name: labels for name, labels in found.items() if labels}


def _prompt(question: str, jobs: Sequence[ChosenJob], labels: frozenset[str]) -> str:
    return "EVIDENCE_PROSE\n" + json.dumps(
        {
            "question": question,
            "jobs": [
                {"id": job.label, "title": job.title, "company": job.company}
                | _softer(job.text)
                | {"text": job.text}
                for job in jobs
                if job.label in labels
            ],
        },
        ensure_ascii=False,
    )


def _read(raw: str, jobs: Sequence[ChosenJob]) -> Mapping[str, str] | None:
    """Each job's sentence, or None when the answer is not the shape asked for."""
    try:
        written = _Written.model_validate_json(raw.strip())
    except ValidationError:
        return None
    lines = {line.id: " ".join(line.says.split()) for line in written.jobs}
    known = {job.label for job in jobs}
    return lines if len(lines) == len(written.jobs) and set(lines) <= known else None


def _name(job: ChosenJob) -> str:
    at = f" at {job.company}" if job.company else ""
    return f"{' '.join(f'{job.title}{at}'.split())} [{job.label}]"


def _answer(jobs: Sequence[ChosenJob], lines: Mapping[str, str]) -> str | None:
    """The checked sentences, then the jobs that have none, or None with no sentence."""
    said, silent, refused = [], [], []
    for job in jobs:
        says = lines.get(job.label)
        if says and _SAYS_NOTHING.match(says):
            says = ""
        reason = None if says == "" else why_unsupported(says or "", job)
        if reason is not None:
            log.info("chat_sentence_refused", reason=reason)
            refused.append(_name(job))
        elif says:
            said.append(f"- {_name(job)}: {says}")
        else:
            silent.append(_name(job))
    if not said:
        return None
    rest = [f"{NOT_SAID} {'; '.join(silent)}."] if silent else []
    rest += [f"{NOT_CHECKED} {'; '.join(refused)}."] if refused else []
    return "\n\n".join(["\n".join(said), *rest])


async def generate_prose(
    provider: LLMProvider,
    question: str,
    jobs: Sequence[ChosenJob],
    *,
    budget: PromptBudget | None = None,
) -> str | None:
    """A line per job, or None when no sentence could be used."""
    room = min(MAX_JOB_TEXT, TEXT_ROOM // max(len(jobs), 1))
    sent = [replace(job, text=relevant_part(job.text, question, room, job.title)) for job in jobs]
    labels = [job.label for job in sent]
    try:
        if budget is None:
            prompt = _prompt(question, sent, frozenset(labels))
        else:
            prompt, report = pack(
                system=CHAT_PROSE_SYSTEM.text,
                render=lambda kept: _prompt(question, sent, kept),
                labels=labels,
                budget=budget,
                answer_tokens=ANSWER_TOKENS,
            )
            if report.removed_excerpts:
                return None
        raw = await provider.complete(
            CHAT_PROSE_SYSTEM.text, prompt, max_tokens=ANSWER_TOKENS, temperature=0.0
        )
    except (LLMError, BudgetExceeded):
        return None
    lines = _read(raw, sent)
    if lines is None:
        log.info("chat_sentence_refused", reason="format")
        return None
    return _answer(sent, lines)
