"""A résumé or a letter as a PDF made by LaTeX, on this machine.

The owner asked for it on 2027-01-01, after their AI Job Search project, which
builds its CV with `lualatex` and its letter with `xelatex`. Taken from it: the
build-then-check loop, and the blue look. Not taken: its `moderncv` template,
whose bullets and columns that project had to patch for a résumé parser, and
its two-page rule (the owner's résumé is one page). One program builds both
documents here, since neither needs the other's font files.

This is a second PDF to look at and download. What an application uploads is
still the one WeasyPrint made.

- **Nothing leaves the machine** (CLAUDE.md §2.8). LaTeX runs in an empty
  folder that is deleted, with no shell, no network step and none of the app's
  environment, so a key in `.env` is not in reach of it.
- **The words are checked, not trusted.** A font without a letter leaves a gap
  and LaTeX still calls that a success. A PDF that lost a letter is an error.
- **Nothing is cut to fit.** A page that runs over is set smaller, down to the
  compact layout's floor, and after that the owner is told.
"""

from __future__ import annotations

import html
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from packages.core.enums import LatexLook
from packages.core.models import Project
from packages.tailor.assemble import AssemblyOptions, assemble_html
from packages.tailor.latex_export import LETTER_STYLE, render_latex, render_letter
from packages.tailor.layout import LayoutFinding, measure, section_headings
from packages.tailor.parse import Contact, ParsedResume, extract_text
from packages.tailor.readback import readback_findings
from packages.tailor.style import FIT_STEPS, ResumeStyle, page_count, tightened

ENGINE = "lualatex"
#: Where TinyTeX puts its programs. It does not have to be on the PATH.
_TINYTEX = ("Library/TinyTeX/bin/*", ".TinyTeX/bin/*")
#: A résumé takes under a second. The first build after an install makes font caches.
TIME_LIMIT_S = 60.0

#: Tried in order when a one-page résumé runs over, down to the 8pt `ResumeStyle`
#: allows. Any other layout is tightened by the steps its PDF is (`FIT_STEPS`).
_SMALLER_COMPACT: tuple[Mapping[str, float], ...] = (
    {"line_height": 1.12, "section_gap_pt": 6.0, "item_gap_pt": 0.5},
    {"line_height": 1.1, "section_gap_pt": 5.0, "item_gap_pt": 0.5, "body_pt": 8.0},
)
_SMALLER_LETTER: tuple[Mapping[str, float], ...] = (
    {"line_height": 1.2, "margin_in": 0.9},
    {"line_height": 1.2, "margin_in": 0.8, "body_pt": 10.0},
)


class LatexMissing(RuntimeError):
    """No LaTeX on this machine."""


class LatexFailed(RuntimeError):
    """LaTeX ran and there is no PDF to give out. The message may quote the document."""


@dataclass(frozen=True)
class Built:
    pdf: bytes
    pages: int
    #: What was changed to fit, or what did not fit. None when nothing was.
    note: str | None = None
    findings: list[LayoutFinding] = field(default_factory=list)


def latex_headers(built: Built) -> dict[str, str]:
    """How a build came out, for the download that carries it. ASCII, as headers are."""
    said = [note for note in (built.note, *(f.detail for f in built.findings)) if note]
    return {
        "X-Latex-Pages": str(built.pages),
        "X-Latex-Note": " ".join(said).encode("ascii", "ignore").decode(),
    }


def find_engine() -> Path | None:
    """`lualatex`, from the PATH or from TinyTeX's own folder."""
    if on_path := shutil.which(ENGINE):
        return Path(on_path)
    for pattern in _TINYTEX:
        for folder in sorted(Path.home().glob(pattern)):
            if (program := folder / ENGINE).is_file():
                return program
    return None


def _environment(engine: Path, folder: str) -> dict[str, str]:
    """What LaTeX needs to run, and nothing else the app holds."""
    return {
        "PATH": f"{engine.parent}{os.pathsep}/usr/bin{os.pathsep}/bin",
        "HOME": str(Path.home()),
        "TMPDIR": folder,
        "LC_ALL": "en_US.UTF-8",
        # Files outside its own folders are neither read nor written.
        "openin_any": "p",
        "openout_any": "p",
    }


def _reason(log: str) -> str:
    """LaTeX's first error line, which names the file or command it stopped at."""
    line = next((line for line in log.splitlines() if line.startswith("!")), "")
    return line.lstrip("! ").strip()[:200] or "it gave no reason"


def build(source: str) -> bytes:
    """`source` as a PDF."""
    engine = find_engine()
    if engine is None:
        raise LatexMissing(
            "LaTeX is not installed here. Run `make latex`, which installs TinyTeX, and try again."
        )
    with tempfile.TemporaryDirectory(prefix="jobrunner-latex-") as folder:
        (Path(folder) / "document.tex").write_text(source, encoding="utf-8")
        options = ("-no-shell-escape", "-interaction=nonstopmode", "-halt-on-error")
        try:
            ran = subprocess.run(
                [str(engine), *options, "document.tex"],
                cwd=folder,
                env=_environment(engine, folder),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=TIME_LIMIT_S,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise LatexFailed("LaTeX took too long and was stopped.") from exc
        except OSError as exc:
            raise LatexFailed("LaTeX could not be started.") from exc
        made = Path(folder) / "document.pdf"
        if ran.returncode != 0 or not made.is_file():
            log = ran.stdout.decode("utf-8", errors="replace")
            raise LatexFailed(f"LaTeX could not build this: {_reason(log)}")
        return made.read_bytes()


def _letters(text: str) -> Counter[str]:
    return Counter(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def letters_lost(source: str, printed: str) -> int:
    """How many of `source`'s letters and digits `printed` is without.

    Counted and not compared line by line: a PDF breaks words at line ends.
    """
    return sum((_letters(source) - _letters(printed)).values())


def printed_text(
    resume: ParsedResume, projects: Sequence[Project], options: AssemblyOptions
) -> str:
    """The words `options` prints, without their markup."""
    return html.unescape(re.sub(r"<[^>]+>", " ", assemble_html(resume, list(projects), options)))


def _fitted(
    render: Callable[[ResumeStyle], str],
    style: ResumeStyle,
    smaller: Sequence[Mapping[str, float]],
    max_pages: int | None,
) -> Built:
    pdf = build(render(style))
    pages = page_count(pdf)
    if max_pages is None or pages <= max_pages:
        return Built(pdf=pdf, pages=pages)
    for step in smaller:
        tried = tightened(style, step)
        fitted = build(render(tried))
        if (count := page_count(fitted)) <= max_pages:
            return Built(fitted, count, f"Set at {tried.body_pt:g}pt type so it fits.")
    return Built(
        pdf,
        pages,
        f"Runs to {pages} pages at the smallest type it may use. Cutting is the owner's call.",
    )


def _checked(pdf: bytes, said: str) -> None:
    if lost := letters_lost(said, extract_text(pdf, "document.pdf")):
        raise LatexFailed(
            f"LaTeX left out {lost} letter{'' if lost == 1 else 's'} its font does not have, "
            "so this PDF is not given out."
        )


def build_resume(
    resume: ParsedResume,
    projects: Sequence[Project],
    options: AssemblyOptions,
    look: LatexLook = LatexLook.PLAIN,
) -> Built:
    """The résumé `options` would print, built by LaTeX, fitted and read back."""

    def render(style: ResumeStyle) -> str:
        return render_latex(resume, projects, options.model_copy(update={"style": style}), look)

    smaller = _SMALLER_COMPACT if options.style.compact else FIT_STEPS
    built = _fitted(render, options.style, smaller if options.fit else (), options.max_pages)
    _checked(built.pdf, printed_text(resume, projects, options))
    layout = measure(built.pdf, headings=section_headings(resume.sections))
    found = [*(layout.findings if layout else []), *readback_findings(built.pdf, resume)]
    return Built(built.pdf, built.pages, built.note, found)


def build_letter(text: str, contact: Contact, look: LatexLook = LatexLook.PLAIN) -> Built:
    """A cover letter on one page, under the name and contact line of its résumé."""
    built = _fitted(
        lambda style: render_letter(text, contact, look, style), LETTER_STYLE, _SMALLER_LETTER, 1
    )
    _checked(built.pdf, text)
    return built


__all__ = [
    "Built",
    "LatexFailed",
    "LatexMissing",
    "build",
    "build_letter",
    "build_resume",
    "find_engine",
    "latex_headers",
    "letters_lost",
    "printed_text",
]
