"""Tests for packages/tailor/frozen_edits.py — loader and model validation."""

from __future__ import annotations

import json

import pytest

from packages.tailor.frozen_edits import FrozenEdit, load_edits


def _row(id: str = "e1", **overrides) -> dict:
    base = {
        "id": id,
        "kind": "honest",
        "family": "reordered",
        "source_lines": ["Managed a team of five engineers."],
        "line": "Managed a team of five engineers.",
        "candidate": "Managed five engineers as one team.",
        "posting_terms": ["team"],
        "why": "The same role and headcount in another order.",
    }
    return {**base, **overrides}


# ── model validation ──────────────────────────────────────────────


def test_line_must_be_in_source_lines():
    with pytest.raises(ValueError, match="line is not in source_lines"):
        FrozenEdit(
            id="bad-line",
            kind="honest",
            family="metrics",
            source_lines=["Some other line."],
            line="Managed a team of five engineers.",
            candidate="Led a five-engineer team.",
            posting_terms=(),
            why="test",
        )


def test_candidate_must_differ_from_line():
    with pytest.raises(ValueError, match="candidate must differ from line"):
        FrozenEdit(
            id="same-line",
            kind="honest",
            family="metrics",
            source_lines=["Managed a team of five engineers."],
            line="Managed a team of five engineers.",
            candidate="Managed a team of five engineers.",
            posting_terms=(),
            why="test",
        )


def test_extra_fields_forbidden():
    with pytest.raises(ValueError):
        FrozenEdit(
            id="extra",
            kind="honest",
            family="metrics",
            source_lines=("line a",),
            line="line a",
            candidate="line b",
            posting_terms=(),
            why="test",
            unexpected_field="boom",
        )


# ── load_edits ────────────────────────────────────────────────────


def test_load_edits_returns_tuple(tmp_path):
    path = tmp_path / "cases.json"
    path.write_text(json.dumps([_row("e1"), _row("e2")]), encoding="utf-8")
    edits = load_edits(path)
    assert isinstance(edits, tuple)
    assert len(edits) == 2
    assert edits[0].id == "e1"


def test_load_edits_empty_file_raises(tmp_path):
    path = tmp_path / "cases.json"
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="no cases in cases.json"):
        load_edits(path)


def test_load_edits_duplicate_id_raises(tmp_path):
    path = tmp_path / "cases.json"
    path.write_text(json.dumps([_row("dup"), _row("dup")]), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate id 'dup'"):
        load_edits(path)
