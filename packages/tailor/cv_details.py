"""The CV details file: the owner's own CV-only facts.

An academic CV carries sections a résumé does not: research interests, a
thesis, coursework, research and teaching appointments, publications, talks,
service and references. Under CLAUDE.md §2.1 no model may write any of them,
so they come from here, a YAML file the owner fills in (owner's decision,
2026-12-12). `packages/tailor/cv.py` copies them into the CV as written.

The file is PII and lives under `storage/` (`CV_DETAILS_PATH`), never in the
repository. `seeds/cv_details.example.yaml` is the template.

Two rules hold the loader:

- **A misspelled key is refused**, never ignored. `extra="forbid"`
  everywhere, because a section silently dropped is a CV quietly shorter than
  the owner believes it is.
- **An error names where, never what.** Pydantic quotes the offending input in
  its messages, and the input is the owner's CV. `_describe` keeps the field
  path and the reason and drops the value (§10).
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

#: A line of the owner's text: stripped, and never blank.
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CvEntry(_Strict):
    """A research, teaching or service appointment."""

    #: The role, as the owner would print it: "Graduate Research Assistant".
    title: Text
    organization: Text | None = None
    location: Text | None = None
    #: As the owner writes them: "Jan 2025 - Present".
    dates: Text | None = None
    #: What the work was. Rewritten for a posting under the guard, like a
    #: résumé bullet, and backed only by this entry and the shared sections.
    bullets: tuple[Text, ...] = ()


class Thesis(_Strict):
    title: Text
    degree: Text | None = None
    institution: Text | None = None
    advisor: Text | None = None
    year: Text | None = None
    #: Printed as written. A thesis is never rewritten.
    bullets: tuple[Text, ...] = ()


class Reference(_Strict):
    name: Text
    title: Text | None = None
    organization: Text | None = None
    #: An email or phone number, printed only because the owner put it here.
    contact: Text | None = None


class CvDetails(_Strict):
    research_interests: tuple[Text, ...] = ()
    thesis: Thesis | None = None
    coursework: tuple[Text, ...] = ()
    research: tuple[CvEntry, ...] = ()
    teaching: tuple[CvEntry, ...] = ()
    #: Each one a full citation, printed character for character.
    publications: tuple[Text, ...] = ()
    talks: tuple[Text, ...] = ()
    service: tuple[CvEntry, ...] = ()
    awards: tuple[Text, ...] = ()
    references: tuple[Reference, ...] = ()

    @property
    def is_empty(self) -> bool:
        return self == CvDetails()


class CvDetailsError(ValueError):
    """The details file could not be read. The message is safe to print."""


def load_cv_details(path: Path) -> CvDetails | None:
    """The owner's CV details, or None when there is no file.

    None is not a failure: a CV can still be built from the résumé and the
    repositories alone. A file that exists and cannot be read is a failure,
    and says where.
    """
    if not path.is_file():
        return None
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}" if mark is not None else ""
        raise CvDetailsError(f"{path.name} is not valid YAML{where}") from None
    if raw is None:
        return CvDetails()
    if not isinstance(raw, dict):
        raise CvDetailsError(f"{path.name} must be a mapping of section names to entries")
    try:
        return CvDetails.model_validate(raw)
    except ValidationError as exc:
        raise CvDetailsError(f"{path.name}: {_describe(exc)}") from None


def _describe(exc: ValidationError) -> str:
    """Each problem as `field.path: reason`, without the value that caused it."""
    problems = []
    for error in exc.errors(include_input=False, include_url=False):
        where = ".".join(str(part) for part in error["loc"]) or "(top level)"
        if error["type"] == "extra_forbidden":
            problems.append(f"{where}: not a known section or field")
        else:
            problems.append(f"{where}: {error['msg']}")
    return "; ".join(problems)
