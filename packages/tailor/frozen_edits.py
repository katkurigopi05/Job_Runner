"""Loader for frozen edit cases used by the writing benchmark.

This module defines the ``FrozenEdit`` model — a strict, immutable record of a
single rewriting scenario — and ``load_edits``, which reads a JSON file of
those cases and rejects malformed or duplicate data before any scoring runs.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, model_validator

__all__ = ["FrozenEdit", "load_edits"]


class FrozenEdit(BaseModel):
    """One immutable edit scenario: an honest or dishonest rewriting of a résumé line."""

    model_config = {"frozen": True, "extra": "forbid"}

    id: str
    kind: Literal["honest", "false"]
    family: str
    source_lines: tuple[str, ...]
    line: str
    candidate: str
    posting_terms: tuple[str, ...]
    why: str

    @model_validator(mode="after")
    def _check_line_and_candidate(self) -> FrozenEdit:
        if self.line not in self.source_lines:
            raise ValueError(f"line is not in source_lines for id {self.id!r}")
        if self.candidate == self.line:
            raise ValueError(f"candidate must differ from line for id {self.id!r}")
        return self


def load_edits(path: Path) -> tuple[FrozenEdit, ...]:
    """Read a JSON list of frozen edit cases from *path*.

    Raises ``ValueError`` when the file is empty or contains duplicate ids.
    """
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not rows:
        raise ValueError(f"no cases in {path.name}")

    seen: set[str] = set()
    edits: list[FrozenEdit] = []
    for row in rows:
        edit = FrozenEdit(**row)
        if edit.id in seen:
            raise ValueError(f"duplicate id {edit.id!r}")
        seen.add(edit.id)
        edits.append(edit)

    return tuple(edits)
