"""The academic CV: the résumé, the owner's CV details and every repository.

Owner's decision, 2026-12-12: a long CV beside the one-page résumé, sent when
a posting asks for a CV or is a research role, and tailored the way the résumé
is. The CV is a `ParsedResume` with more sections, so the rewriter, the guard,
the summary and the renderer all work on it unchanged.

`build_cv` writes nothing of its own. Every line it returns is one of:

- the résumé's own line, section for section;
- a line of the owner's CV details file, as written (`cv_details.py`);
- a line assembled from the details file's fields, joined with commas and
  nothing added ("Graduate Research Assistant, Example Lab, Jan 2025 -
  Present").

Repositories are not lines here. They reach the CV as `Project` records the
renderer prints from their own fields, like the résumé's Projects section
(§2.1's source list).

What keeps a CV-only fact where it belongs is the guard: the details file's
sections are attributed (`guard._ATTRIBUTED_SECTIONS`), so a research
interest, a course or a publication title never backs a rewritten bullet
elsewhere on the page.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from typing import Any

from packages.tailor.assemble import AssemblyOptions
from packages.tailor.bullets import LineKind, classify
from packages.tailor.cv_details import CvDetails, CvEntry, Reference, Thesis
from packages.tailor.dates import trailing_date
from packages.tailor.parse import ParsedResume
from packages.tailor.style import ResumeStyle

#: The CV's order: research first, then the résumé's sections, then the rest.
#: A section not named here is still printed, after these (`assemble_html`).
CV_SECTIONS: tuple[str, ...] = (
    "summary",
    "research_interests",
    "education",
    "thesis",
    "coursework",
    "research",
    "experience",
    "teaching",
    "projects",
    "publications",
    "talks",
    "skills",
    "certifications",
    "awards",
    "service",
    "languages",
    "references",
)

#: The heading over the repositories the résumé's own Projects do not name.
REPOSITORIES_HEADING = "Other Repositories"


def build_cv(resume: ParsedResume, details: CvDetails | None) -> ParsedResume:
    """The CV as a parsed document: the résumé's sections plus the owner's details.

    With no details, the résumé comes back as it is: the CV is then the
    résumé with every repository listed, which is still longer and still true.
    """
    if details is None or details.is_empty:
        return resume.model_copy(deep=True)

    sections = {name: list(lines) for name, lines in resume.sections.items()}
    added: dict[str, list[str]] = {
        "research_interests": list(details.research_interests),
        "thesis": _thesis_lines(details.thesis),
        "coursework": [", ".join(details.coursework)] if details.coursework else [],
        "research": _entries(details.research),
        "teaching": _entries(details.teaching),
        "publications": list(details.publications),
        "talks": list(details.talks),
        "service": _entries(details.service),
        "references": [_reference_line(ref) for ref in details.references],
    }
    for name, lines in added.items():
        if lines:
            sections[name] = lines

    awards = list(dict.fromkeys([*resume.section("awards"), *details.awards]))
    if awards:
        sections["awards"] = awards

    new_lines = [line for lines in added.values() for line in lines]
    new_lines += [award for award in details.awards if award not in resume.section("awards")]
    return resume.model_copy(
        update={"sections": sections, "raw_lines": [*resume.raw_lines, *new_lines]},
        deep=True,
    )


def cv_options(style: ResumeStyle | None = None) -> AssemblyOptions:
    """How a CV is set: the house face, every section, nothing cut to fit.

    The owner's résumé projects come first under their own heading, and the
    repositories they do not name follow under `REPOSITORIES_HEADING`. Never
    the compact layout and never a page limit: a CV is as long as it is.
    """
    return AssemblyOptions(
        style=style or ResumeStyle(),
        sections=CV_SECTIONS,
        include_projects=True,
        replace_source_projects=False,
        projects_heading=REPOSITORIES_HEADING,
        repositories_after_source=True,
        fit=False,
        max_pages=None,
        select_to_fit=False,
    )


def other_repositories(projects: Iterable[Any], cv: ParsedResume) -> list[Any]:
    """Repositories to list beside the CV's own projects, in the order given.

    Left off: a fork (not the owner's work, §2.1), a private repository (its
    link opens for nobody), one the owner excluded (`Project.include` false),
    and one the résumé's Projects section already names, so no project is
    printed twice.
    """
    named = _project_names(cv)
    kept = []
    for project in projects:
        if project.is_fork or project.is_private or project.include is False:
            continue
        if _names_project(_squash(project.name), named):
            continue
        kept.append(project)
    return kept


def order_repositories(projects: Sequence[Any], ranked: Sequence[Any]) -> list[Any]:
    """Every repository once: the ones `ranked` for a posting first, in its order.

    `ranked` is the résumé's own project selection for the posting
    (`project_selection.saved_projects_for`), which stops at a limit. A CV
    lists every repository, so the rest follow it: pinned first, then the
    most recently pushed, then by name.
    """
    seen: set[Any] = set()
    ordered: list[Any] = []
    for project in ranked:
        if project.id not in seen:
            seen.add(project.id)
            ordered.append(project)
    rest = sorted(
        (project for project in projects if project.id not in seen),
        key=lambda project: (
            not project.pinned,
            -project.pushed_at.timestamp() if project.pushed_at else float("inf"),
            project.name.casefold(),
        ),
    )
    return [*ordered, *rest]


def layout_warnings(details: CvDetails) -> tuple[str, ...]:
    """Lines in the details file the layout will read as the wrong kind.

    An entry's title read as a sentence would be offered to the model for
    rewriting, and a bullet read as a title would be printed in bold and never
    tailored. Neither is refused: each is listed by where it is, never by what
    it says (§10), so the owner can reword it.
    """
    found: list[str] = []
    for section, entries in (
        ("research", details.research),
        ("teaching", details.teaching),
        ("service", details.service),
    ):
        for index, entry in enumerate(entries):
            if classify(_entry_line(entry)) is LineKind.BULLET:
                found.append(
                    f"{section}.{index}.title reads as a sentence, so it would be rewritten"
                )
            for position, bullet in enumerate(entry.bullets):
                if classify(bullet) is not LineKind.BULLET:
                    found.append(
                        f"{section}.{index}.bullets.{position} reads as a title, so it would be"
                        " printed in bold and never tailored; start it with a verb"
                    )
    return tuple(found)


def _entries(entries: Sequence[CvEntry]) -> list[str]:
    lines: list[str] = []
    for entry in entries:
        lines.append(_entry_line(entry))
        lines.extend(entry.bullets)
    return lines


def _entry_line(entry: CvEntry) -> str:
    """`Title, Organization, Location Jan 2025 - Present`.

    The dates follow a space, not a comma, when the renderer can read them as
    dates: it sets them apart and keeps everything before them as the name,
    separator and all, so a comma there was printed dangling. Dates it cannot
    read stay after a comma, where they are still part of the line.
    """
    head = ", ".join(part for part in (entry.title, entry.organization, entry.location) if part)
    if not entry.dates:
        return head
    spaced = f"{head} {entry.dates}"
    return spaced if trailing_date(spaced) else f"{head}, {entry.dates}"


def _thesis_lines(thesis: Thesis | None) -> list[str]:
    """The title, then one line of where and with whom, then the owner's lines.

    The advisor shares the degree's line: alone, `Advisor: Dr. X` read as an
    entry and was set in bold like a second title.
    """
    if thesis is None:
        return []
    lines = [thesis.title]
    where = ", ".join(part for part in (thesis.degree, thesis.institution, thesis.year) if part)
    advisor = f"Advisor: {thesis.advisor}" if thesis.advisor else ""
    detail = "; ".join(part for part in (where, advisor) if part)
    if detail:
        lines.append(detail)
    lines.extend(thesis.bullets)
    return lines


def _reference_line(reference: Reference) -> str:
    parts = (reference.name, reference.title, reference.organization, reference.contact)
    return ", ".join(part for part in parts if part)


#: Annotations a project title carries that are not its name.
_ANNOTATION_RE = re.compile(r"\[[^\]]*\]|\([^)]*\)")
#: Where a project's name ends and its tagline starts.
_TAGLINE_RE = re.compile(r"\s+[—–-]\s+|\s*[|:]\s*")
#: A name this short is too common to find inside another title.
_MIN_CONTAINED_NAME = 6


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _project_names(cv: ParsedResume) -> tuple[tuple[str, str], ...]:
    """Each résumé project's name and whole title, squashed for comparing."""
    names = []
    for line in cv.section("projects"):
        if classify(line) is not LineKind.ENTRY:
            continue
        title = _ANNOTATION_RE.sub("", line)
        name = _TAGLINE_RE.split(title, maxsplit=1)[0]
        names.append((_squash(name), _squash(title)))
    return tuple(names)


def _names_project(repository: str, named: tuple[tuple[str, str], ...]) -> bool:
    if not repository:
        return False
    for name, title in named:
        if repository == name:
            return True
        if len(repository) >= _MIN_CONTAINED_NAME and repository in title:
            return True
    return False
