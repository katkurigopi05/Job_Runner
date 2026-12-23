"""What to put first for one posting, before any word of the résumé changes.

Pure: no model, no network, no database. Every question about whether the
résumé backs a term is answered by the code that already answers it:
`targeted.classify` sorts the terms, `ats.posting_skills` names them and
`insights._source_for` finds the line to cite.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from packages.core.models import Project
from packages.matching.requirements import Requirement, SkillMention, extract
from packages.matching.skill_vocab import BY_KEY
from packages.tailor import figures, practices, recruiter
from packages.tailor.ats import SkillAsk, posting_skills
from packages.tailor.bullets import rewritable_indices, tailorable_sections
from packages.tailor.evidence import project_source_text
from packages.tailor.guard import _ATTRIBUTED_SECTIONS, SourceCorpus, entry_name, line_key
from packages.tailor.insights import InsightSource, _excerpt, _has, _source_for
from packages.tailor.parse import ParsedResume
from packages.tailor.plan_contract import TOP_NEEDS, DocumentPlan, Need, PlacedLine
from packages.tailor.studio import RoleTrack
from packages.tailor.targeted import Plan, Said, Status, Term

MAX_LEAD_LINES = 5
_MAX_EXCERPT = 200
_NO_ITEMS = SourceCorpus.from_texts()


@dataclass(frozen=True)
class _Ask:
    """A skill the posting asks for, with the clause that asks for it."""

    skill: SkillAsk
    #: One of several choices ("Python or Go"), so its absence is not a miss.
    option: bool


def build_plan(
    resume: ParsedResume,
    corpus: SourceCorpus,
    job_description: str,
    *,
    classified: Plan,
    resume_id: uuid.UUID,
    track: RoleTrack,
    posting_id: uuid.UUID | None = None,
    projects: Sequence[Project] = (),
) -> DocumentPlan:
    """What the posting most asks for, what backs it, and which lines go first.

    `classified` is `targeted.classify` of the same résumé and posting, and
    `corpus` and `projects` are what it was given.

    **Top needs.** The skills the posting asks for by name: every required one
    before any preferred one, and within each, the order in which the posting
    asks for them. A skill it names without asking for it is an unknown.

    **Lead lines.** Bullets that themselves say a top need. Most required
    needs served first, then most needs, then a line with a figure, then the
    résumé's own order. A line serves a need by its own words only, so a
    project, a linked repository or the skills list never lends one to an
    employer's line.
    """
    mentions = {mention.skill: mention for mention in extract(job_description).skills}
    asks = _in_posting_order(job_description, mentions)
    needs = [_need(ask.skill, resume, corpus, classified, projects) for ask in asks]
    top = tuple(needs[:TOP_NEEDS])
    lead = _lead_lines(resume, top)
    return DocumentPlan(
        resume_id=resume_id,
        posting_id=posting_id,
        posting_sha256=hashlib.sha256(job_description.strip().encode()).hexdigest(),
        track=track,
        top_needs=top,
        concerns=_concerns(resume, job_description),
        lead_with=lead,
        gaps=tuple(
            _gap(ask) for ask, need in zip(asks, needs, strict=True) if need.status is Status.GAP
        ),
        unknowns=_unknowns(resume, top, mentions.values()),
    )


def _in_posting_order(job_description: str, mentions: dict[str, SkillMention]) -> list[_Ask]:
    """`posting_skills`, required first, then by where the asking clause stands."""
    text = " ".join(job_description.split())

    def place(skill: SkillAsk) -> int:
        quote = mentions[skill.key].quote.removesuffix("…")
        start = max(text.find(quote), 0)
        found = BY_KEY[skill.key].pattern.search(text, start)
        return found.start() if found else start

    asked = sorted(posting_skills(job_description), key=lambda s: (not s.required, place(s)))
    return [_Ask(skill, mentions[skill.key].option) for skill in asked]


def _need(
    skill: SkillAsk,
    resume: ParsedResume,
    corpus: SourceCorpus,
    classified: Plan,
    projects: Sequence[Project],
) -> Need:
    """`skill` with its evidence. One that nothing can be cited for is a gap."""
    folded = skill.term.lower()
    term = next((term for term in classified.terms if term.term.lower() == folded), None)
    if term is None:
        # `posting_terms` leaves out a skill that shares a word with a practice
        # it read whole, so the same source lookup is asked directly.
        term = Term(skill.term, Status.COVERED)
        cited = _source_for(skill.term, resume, corpus, None, None, {})
        sources = tuple(source for source in (cited,) if source is not None)
    else:
        sources = _sources(term, resume, corpus, projects)
    return Need(
        term=skill.term,
        required=skill.required,
        status=term.status if sources else Status.GAP,
        sources=sources,
    )


def _sources(
    term: Term, resume: ParsedResume, corpus: SourceCorpus, projects: Sequence[Project]
) -> tuple[InsightSource, ...]:
    """Each place `classify` found `term`, as the review screen cites it."""
    found = (_cite(ref, term, resume, corpus, projects) for ref in term.sources)
    return tuple(source for source in found if source is not None)


def _cite(
    ref: str, term: Term, resume: ParsedResume, corpus: SourceCorpus, projects: Sequence[Project]
) -> InsightSource | None:
    if ref == "shared":
        return _shared_source(term.via or term.term, resume)
    if ref.startswith("github-link:"):
        return _linked_source(term.term, ref.removeprefix("github-link:"), corpus)
    if ref.startswith("github:"):
        name = ref.removeprefix("github:")
        text = next((project_source_text(p) for p in projects if p.name == name), "")
        return _repository_source(term.term, name, text)
    item = next((item for item in corpus.items if item.ref == ref), None)
    if item is None:
        return None
    form = term.via or term.term
    source = _source_for(form, resume, corpus, item, None, {})
    if source is not None and source.ref == ref:
        return source
    # `classify` also reads word stems, which the excerpt lookup does not.
    return InsightSource(kind="resume_entry", ref=ref, excerpt=item.text[:_MAX_EXCERPT])


def _shared_source(form: str, resume: ParsedResume) -> InsightSource | None:
    """The unattributed section that says `form`: Skills, Summary, Certifications."""
    shared = {
        name: lines for name, lines in resume.sections.items() if name not in _ATTRIBUTED_SECTIONS
    }
    if resume.preamble:
        shared = {**shared, "preamble": list(resume.preamble)}
    source = resume.model_copy(update={"sections": shared})
    cited = _source_for(form, source, _NO_ITEMS, None, None, {})
    if cited is not None:
        return cited
    for name, lines in shared.items():
        if (line := _saying(form, lines)) is not None:
            return InsightSource(kind="shared_section", ref=name, excerpt=line)
    return None


def _linked_source(term: str, entry: str, corpus: SourceCorpus) -> InsightSource | None:
    """What backs an entry from outside its words: a repository, or confirmed tools."""
    item = next((i for i in corpus.items if i.entry == entry and i.evidence_text), None)
    if item is None:
        return None
    # The first line under a project's entry is its title.
    source = _repository_source(term, entry_name(item.text.split("\n", 1)[0]), item.evidence_text)
    if source is None or item.evidence_kind == "github_repo":
        return source
    return InsightSource(kind="resume_entry", ref=item.ref, excerpt=source.excerpt)


def _repository_source(term: str, name: str, text: str) -> InsightSource | None:
    lines = text.splitlines()
    excerpt = _excerpt(term, lines) or _saying(term, lines)
    return InsightSource(kind="project_metadata", ref=name, excerpt=excerpt) if excerpt else None


def _saying(form: str, lines: Iterable[str]) -> str | None:
    """The first line that says `form` by its stem, as `classify` reads one.

    One line at a time: words that only meet across a line break say nothing.
    """
    return next((line[:_MAX_EXCERPT] for line in lines if Said(line).says(form)), None)


def _lead_lines(resume: ParsedResume, needs: Sequence[Need]) -> tuple[PlacedLine, ...]:
    required = {need.term for need in needs if need.required}
    backed = [need.term for need in needs if need.status is not Status.GAP]
    lines: dict[str, PlacedLine] = {}
    for section in tailorable_sections(resume):
        written = resume.section(section)
        for index in rewritable_indices(written):
            text = written[index]
            serves = tuple(term for term in backed if _says(term, text))
            if serves:
                placed = PlacedLine(
                    line_id=f"{section}:{index}", section=section, text=text, serves=serves
                )
                lines.setdefault(line_key(text), placed)

    def rank(line: PlacedLine) -> tuple[int, int, bool]:
        return (
            -len(required & set(line.serves)),
            -len(line.serves),
            not figures.read(line.text),
        )

    return tuple(sorted(lines.values(), key=rank)[:MAX_LEAD_LINES])


def _says(term: str, line: str) -> bool:
    return (
        _has(term, line) or Said(line).says(term) or practices.affirmed_in(term, line) is not None
    )


def _concerns(resume: ParsedResume, job_description: str) -> tuple[str, ...]:
    findings = recruiter.score(resume, job_description).findings
    return tuple(dict.fromkeys(f"{f.detail}: “{f.line}”" if f.line else f.detail for f in findings))


def _gap(ask: _Ask) -> str:
    term = ask.skill.term
    if ask.option:
        asks = f"names {term} as one of several choices"
    else:
        asks = f"requires {term}" if ask.skill.required else f"prefers {term}"
    return f"The posting {asks}. Your résumé does not say it."


def _unknowns(
    resume: ParsedResume, needs: Sequence[Need], mentions: Iterable[SkillMention]
) -> tuple[str, ...]:
    said: list[str] = []
    if not needs:
        said.append("The posting does not name a skill it requires or prefers.")
    named = [m.label for m in mentions if m.requirement is Requirement.UNCLASSIFIED]
    if named:
        said.append(f"The posting names these without asking for them: {', '.join(named)}")
    if not any(rewritable_indices(resume.section(s)) for s in tailorable_sections(resume)):
        said.append("No bullet was found under Experience or Projects in your résumé.")
    return tuple(said)
