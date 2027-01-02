"""The mark for a test that runs LaTeX.

Skipped where TinyTeX is not installed, and run anyway under REQUIRE_LATEX,
which CI sets after `make latex`: a skip there would hide a broken install.
"""

from __future__ import annotations

import os

import pytest

from packages.tailor.latex_build import find_engine

needs_latex = pytest.mark.skipif(
    find_engine() is None and os.environ.get("REQUIRE_LATEX") != "1",
    reason="LaTeX is optional: make latex",
)
