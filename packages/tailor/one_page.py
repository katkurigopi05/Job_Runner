"""What goes on a one-page compact résumé.

The owner's choice of 2026-12-10 (`RESUME_LAYOUT=compact`), from the résumé
prompt nine friends were placed with: one page, and a Skills block of at most
four rows written "Python (pandas, NumPy)". The owner's role résumés run 75 to
86 lines in the compact layout against about 61 on a page, so the layout alone
leaves every one at two pages. What fits has to be chosen.

Nothing here writes a word, so nothing here is a §2.1 question:

- **A Skills row is kept or left off whole.** The four kept are the ones the
  posting's asked skills fall in most, in the owner's order; with nothing
  asked, the owner's first four.
- **A Python-only library moves beside Python** and keeps its spelling. Only
  `PYTHON_LIBRARIES`, which exist for no other language, so "Python
  (pandas)" says nothing the résumé did not. Never one inside brackets.
- **A project is left off whole**, the one the posting draws on least first,
  the lowest on the page among equals, and never below `MIN_PROJECTS`.
  Experience is never cut.
- **What was left off is said** in the render's note, because cutting is the
  owner's call and the owner has to be able to see it was made.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from packages.core.models import Project
from packages.matching.skill_vocab import find_skills
from packages.tailor.assemble import AssemblyOptions
from packages.tailor.parse import ParsedResume
from packages.tailor.style import Rendered

#: The prompt's Skills block.
MAX_SKILL_ROWS = 4
#: The prompt's two projects. Fewer leaves a page with nothing on it to read.
MIN_PROJECTS = 2

#: Libraries that exist only for Python, written as the owner writes them.
PYTHON_LIBRARIES: frozenset[str] = frozenset(
    name.casefold()
    for name in (
        "pandas",
        "NumPy",
        "SciPy",
        "scikit-learn",
        "statsmodels",
        "Matplotlib",
        "Seaborn",
        "PyTorch",
        "pytest",
        "Pillow",
    )
)

Render = Callable[[ParsedResume, list[Project] | None, AssemblyOptions], Rendered]


@dataclass(frozen=True)
class OnePage:
    """The résumé as it goes on the page, and what was left off it."""

    resume: ParsedResume
    projects: list[Project]
    rendered: Rendered
    #: Projects left off, by title, in the order they were taken off.
    left_off: tuple[str, ...]


# --------------------------------------------------------------------------
# The Skills block
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class _Row:
    label: str
    gap: str
    #: None when the row's brackets do not balance and it cannot be read.
    items: tuple[str, ...] | None
    text: str

    @property
    def name(self) -> str:
        return self.label.strip().rstrip(":").strip() or self.text[:30]

    def with_items(self, items: Sequence[str]) -> _Row:
        return replace(self, items=tuple(items), text=self.label + self.gap + ", ".join(items))


def _row(line: str) -> _Row:
    from packages.tailor.skills import _split_label, _split_skills

    label, gap, body = _split_label(line.strip())
    items = _split_skills(body)
    return _Row(label, gap, tuple(items) if items is not None else None, line.strip())


def _with_python_libraries(rows: list[_Row]) -> list[_Row]:
    """Move every Python-only library to beside the first plain "Python"."""
    home = next(
        (
            (r, i)
            for r, row in enumerate(rows)
            for i, item in enumerate(row.items or ())
            if item.casefold() == "python"
        ),
        None,
    )
    if home is None:
        return rows
    libraries = [
        item for row in rows for item in row.items or () if item.casefold() in PYTHON_LIBRARIES
    ]
    if not libraries:
        return rows
    moved: list[_Row] = []
    for r, row in enumerate(rows):
        if row.items is None:
            moved.append(row)
            continue
        items = [item for item in row.items if item.casefold() not in PYTHON_LIBRARIES]
        if r == home[0]:
            items = [
                f"{item} ({', '.join(libraries)})" if item.casefold() == "python" else item
                for item in items
            ]
        if items == list(row.items):
            moved.append(row)
        elif items:
            moved.append(row.with_items(items))
    return moved


def compact_skills(lines: Sequence[str], asked: Sequence[str]) -> tuple[list[str], tuple[str, ...]]:
    """At most `MAX_SKILL_ROWS` rows, and the names of the rows left off.

    `asked` is the posting's skills as vocabulary keys. A row's weight is how
    many of them it names; ties keep the owner's order.
    """
    rows = _with_python_libraries([_row(line) for line in lines if line.strip()])
    if len(rows) <= MAX_SKILL_ROWS:
        return [row.text for row in rows], ()
    wanted = set(asked)

    def weight(row: _Row) -> int:
        return sum(1 for skill in find_skills(row.text) if skill.key in wanted)

    ranked = sorted(range(len(rows)), key=lambda r: (-weight(rows[r]), r))
    kept = set(ranked[:MAX_SKILL_ROWS])
    return (
        [row.text for r, row in enumerate(rows) if r in kept],
        tuple(row.name for r, row in enumerate(rows) if r not in kept),
    )


# --------------------------------------------------------------------------
# Projects
# --------------------------------------------------------------------------


def _entry_spans(lines: list[str], listed: frozenset[str]) -> list[tuple[int, int]]:
    """Where each entry of a section starts and ends, read as the page sets it."""
    from packages.tailor.assemble import _reads_as_supporting
    from packages.tailor.bullets import LineKind, classify

    starts = [
        index
        for index, line in enumerate(lines)
        if line.strip()
        and classify(line) is LineKind.ENTRY
        and not _reads_as_supporting(line, listed)
    ]
    ends = [*starts[1:], len(lines)]
    return list(zip(starts, ends, strict=True))


def _title(line: str) -> str:
    from packages.tailor.assemble import _LINK_TAG_RE

    return _LINK_TAG_RE.sub("", line).strip()


@dataclass(frozen=True)
class _Unit:
    """A project that can come off the page whole."""

    #: "github" for one of the generated set, "source" for an entry of the
    #: résumé's own Projects section.
    kind: str
    #: Its index in the GitHub set, or its span of Projects lines.
    index: int
    end: int
    title: str


def _github_set_on_page(
    resume: ParsedResume, projects: list[Project], options: AssemblyOptions
) -> bool:
    return (
        options.include_projects
        and bool(projects)
        and (options.replace_source_projects or not resume.section("projects"))
    )


def _source_on_page(
    resume: ParsedResume, projects: list[Project], options: AssemblyOptions
) -> bool:
    return bool(resume.section("projects")) and not (
        _github_set_on_page(resume, projects, options) and options.replace_source_projects
    )


def _removal_order(
    resume: ParsedResume,
    projects: list[Project],
    options: AssemblyOptions,
    asked: frozenset[str],
) -> list[_Unit]:
    """Which project comes off first: the GitHub set from its end, then the
    résumé's own entries the posting draws on least, the lowest among equals."""
    from packages.tailor.technologies import inventory

    units: list[_Unit] = []
    if _github_set_on_page(resume, projects, options):
        units.extend(
            _Unit("github", index, index, project.name)
            for index, project in reversed(list(enumerate(projects)))
        )
    if _source_on_page(resume, projects, options):
        lines = resume.section("projects")

        def weight(span: tuple[int, int]) -> int:
            text = "\n".join(lines[span[0] : span[1]])
            return sum(1 for skill in find_skills(text) if skill.key in asked)

        spans = _entry_spans(lines, inventory(resume))
        ranked = sorted(spans, key=lambda span: (weight(span), -span[0]))
        units.extend(_Unit("source", start, end, _title(lines[start])) for start, end in ranked)
    return units


def _without(
    resume: ParsedResume, projects: list[Project], off: Sequence[_Unit]
) -> tuple[ParsedResume, list[Project]]:
    """`resume` and `projects` with the units in `off` taken out. Neither is changed."""
    github = {unit.index for unit in off if unit.kind == "github"}
    cut = [(unit.index, unit.end) for unit in off if unit.kind == "source"]
    kept_projects = [project for index, project in enumerate(projects) if index not in github]
    if not cut:
        return resume, kept_projects
    lines = resume.section("projects")
    kept_lines = [
        line
        for index, line in enumerate(lines)
        if not any(start <= index < end for start, end in cut)
    ]
    sections = {**resume.sections, "projects": kept_lines}
    return resume.model_copy(update={"sections": sections}), kept_projects


# --------------------------------------------------------------------------
# The page
# --------------------------------------------------------------------------


def _note(rendered: Rendered, left_off: Sequence[str], rows_left_off: Sequence[str]) -> str | None:
    said = []
    if left_off:
        said.append(f"Left off to fit one page: {'; '.join(left_off)}.")
    if rows_left_off:
        said.append(f"Skills rows left off: {', '.join(rows_left_off)}.")
    if rendered.note:
        said.append(rendered.note)
    return " ".join(said) or None


def select_for_one_page(
    resume: ParsedResume,
    projects: list[Project] | None,
    options: AssemblyOptions,
    *,
    asked: Sequence[str],
    render: Render,
) -> OnePage:
    """Render `resume` on one page, leaving off what the posting needs least.

    Projects come off one at a time in `_removal_order` until the page fits,
    never below `MIN_PROJECTS`; then each one taken off before the last is
    tried back in, so a large project leaving does not strand a page with room
    for a small one. `render` is the caller's, so a test that replaces
    `publish.render_resume` replaces it here too. The input is not changed.
    """
    skills, rows_left_off = compact_skills(resume.section("skills"), asked)
    if resume.section("skills"):
        resume = resume.model_copy(update={"sections": {**resume.sections, "skills": skills}})
    every = list(projects or [])
    order = _removal_order(resume, every, options, frozenset(asked))

    off: list[_Unit] = []
    rendered = render(resume, every, options)
    for unit in order:
        if rendered.pages <= 1 or len(order) - len(off) <= MIN_PROJECTS:
            break
        off.append(unit)
        rendered = render(*_without(resume, every, off), options)

    if rendered.pages <= 1:
        for unit in reversed(off[:-1]):
            trial = [kept for kept in off if kept is not unit]
            attempt = render(*_without(resume, every, trial), options)
            if attempt.pages <= 1:
                off, rendered = trial, attempt

    page_resume, page_projects = _without(resume, every, off)
    titles = tuple(unit.title for unit in off)
    rendered = replace(rendered, note=_note(rendered, titles, rows_left_off))
    return OnePage(resume=page_resume, projects=page_projects, rendered=rendered, left_off=titles)


__all__ = [
    "MAX_SKILL_ROWS",
    "MIN_PROJECTS",
    "PYTHON_LIBRARIES",
    "OnePage",
    "compact_skills",
    "select_for_one_page",
]
