"""The file an employer gets, in the PDF style the owner picked (`pdf_style.py`).

**An application never waits on LaTeX.** The standard PDF is made first, every
time. The LaTeX one takes its place only when it was built, kept every letter
and is no longer than the standard one. Otherwise the standard one is used and
the résumé says so.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import structlog

from packages.core.enums import PdfStyle
from packages.core.models import Project
from packages.tailor.assemble import AssemblyOptions, render_resume
from packages.tailor.latex_build import LatexFailed, LatexMissing, build_letter, build_resume
from packages.tailor.parse import Contact, ParsedResume
from packages.tailor.pdf_style import FELL_BACK_STAMP, STYLE_STAMP, chosen
from packages.tailor.style import Rendered

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Finished:
    """The file to store, and how it was made."""

    pdf: bytes
    pages: int
    style: PdfStyle
    #: Why the file is not in the style that was chosen. None when it is.
    fell_back: str | None = None

    def stamps(self) -> dict[str, object]:
        note = {FELL_BACK_STAMP: self.fell_back} if self.fell_back else {}
        return {STYLE_STAMP: str(self.style), **note}


def finish(
    resume: ParsedResume,
    projects: Sequence[Project] | None,
    options: AssemblyOptions,
    rendered: Rendered,
) -> Finished:
    """`rendered`, or the same résumé in the chosen LaTeX look when that came out right."""
    standard = Finished(rendered.pdf, rendered.pages, PdfStyle.STANDARD)
    style = chosen()
    if style.look is None:
        return standard
    within = options.model_copy(update={"max_pages": rendered.pages})
    try:
        built = build_resume(resume, list(projects or []), within, style.look)
    except (LatexMissing, LatexFailed) as exc:
        # The message can quote the document, so the log gets the kind alone.
        log.warning("latex_style_unavailable", style=str(style), error=type(exc).__name__)
        return _fell_back(standard, style, str(exc))
    if built.pages > rendered.pages:
        return _fell_back(standard, style, f"It would run to {built.pages} pages.")
    return Finished(built.pdf, built.pages, style)


def _fell_back(standard: Finished, style: PdfStyle, why: str) -> Finished:
    return Finished(
        standard.pdf,
        standard.pages,
        standard.style,
        f"This file is in the standard style, not {style.label}. {why}",
    )


def render_finished(
    resume: ParsedResume, projects: Sequence[Project] | None, options: AssemblyOptions
) -> Finished:
    """A résumé set by `options`, in the chosen style."""
    return finish(resume, projects, options, render_resume(resume, list(projects or []), options))


def letter_in_style(text: str, contact: Contact | None) -> bytes | None:
    """A cover letter in the chosen LaTeX look, or None to set it the standard way."""
    look = chosen().look
    if look is None or contact is None:
        return None
    try:
        built = build_letter(text, contact, look)
    except (LatexMissing, LatexFailed) as exc:
        log.warning("latex_letter_unavailable", look=str(look), error=type(exc).__name__)
        return None
    return built.pdf if built.pages == 1 else None


__all__ = ["Finished", "finish", "letter_in_style", "render_finished"]
