"""Which PDF an employer gets: the template's own, or one of the LaTeX looks.

Owner's request, 2027-01-01. The choice is made on the Résumés page and kept
like the fabrication guard's switch (`guard_switch.py`). What decides, in
order: `RESUME_PDF_STYLE` in the process's own environment, then the page,
then `.env`. A file that cannot be read counts as the standard style.

`pdf_finish.py` makes the file. This half imports nothing of the tailor, so the
guard's switch can keep both choices for one tailoring.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from packages.core.choice_file import read_choice, save_choice
from packages.core.config import get_settings
from packages.core.enums import PdfStyle

SETTING = "RESUME_PDF_STYLE"
CHOICE_FILE = "resume-pdf-style.json"
#: What a stored résumé records: the style its file is in, and why when it is
#: not the one that was chosen.
STYLE_STAMP = "resume_pdf_style"
FELL_BACK_STAMP = "resume_pdf_style_note"

_kept: ContextVar[PdfStyle | None] = ContextVar("pdf_style", default=None)


def choice_path() -> Path:
    return Path(get_settings().storage_root) / CHOICE_FILE


def is_fixed() -> bool:
    """Whether this process was started with the setting, which the page cannot change."""
    return SETTING in os.environ


def chosen() -> PdfStyle:
    """The style for the résumé being made, or the next one."""
    return _kept.get() or _chosen()


def _chosen() -> PdfStyle:
    setting = get_settings().resume_pdf_style
    if is_fixed():
        return setting
    try:
        saved = read_choice(choice_path())
        return setting if saved is None else PdfStyle(saved.get("style", ""))
    except (OSError, ValueError):
        return PdfStyle.STANDARD


def save(style: PdfStyle) -> None:
    save_choice(choice_path(), {"style": str(style)})


@contextmanager
def keeping() -> Iterator[None]:
    """One style from the cache key to the stored file, whatever is picked meanwhile."""
    token = _kept.set(chosen())
    try:
        yield
    finally:
        _kept.reset(token)


__all__ = [
    "CHOICE_FILE",
    "FELL_BACK_STAMP",
    "SETTING",
    "STYLE_STAMP",
    "choice_path",
    "chosen",
    "is_fixed",
    "keeping",
    "save",
]
