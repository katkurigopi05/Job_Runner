"""The CV details file: the owner's own CV-only facts (CLAUDE.md §2.1, 2026-12-12).

A model never writes these. The file is where they come from, so a typo in a
key must be refused rather than silently dropping a section, and an error must
name where the problem is without quoting what the owner wrote (§10).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from packages.tailor.cv_details import CvDetails, CvDetailsError, load_cv_details

EXAMPLE = Path(__file__).resolve().parents[1] / "seeds" / "cv_details.example.yaml"


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "cv_details.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_a_missing_file_means_no_details(tmp_path: Path) -> None:
    assert load_cv_details(tmp_path / "absent.yaml") is None


def test_the_shipped_example_loads() -> None:
    details = load_cv_details(EXAMPLE)

    assert details is not None
    assert details.research
    assert details.publications


def test_an_empty_file_is_empty_details(tmp_path: Path) -> None:
    details = load_cv_details(_write(tmp_path, ""))

    assert details == CvDetails()
    assert details is not None and details.is_empty


def test_entries_and_lines_are_read(tmp_path: Path) -> None:
    details = load_cv_details(
        _write(
            tmp_path,
            """
research_interests:
  - Causal inference for operations
research:
  - title: Graduate Research Assistant
    organization: Example Lab
    dates: Jan 2025 - Present
    bullets:
      - Built a simulation of warehouse queues in Python.
publications:
  - "A. Author. A Title. Example Venue, 2025."
""",
        )
    )

    assert details is not None
    assert details.research_interests == ("Causal inference for operations",)
    assert details.research[0].title == "Graduate Research Assistant"
    assert details.research[0].bullets == ("Built a simulation of warehouse queues in Python.",)
    assert not details.is_empty


def test_a_misspelled_key_is_refused_and_named(tmp_path: Path) -> None:
    path = _write(tmp_path, "reserach:\n  - title: Assistant\n")

    with pytest.raises(CvDetailsError, match="reserach"):
        load_cv_details(path)


def test_an_entry_without_a_title_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "teaching:\n  - organization: Example University\n")

    with pytest.raises(CvDetailsError, match=r"teaching\.0\.title"):
        load_cv_details(path)


def test_a_blank_line_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "coursework:\n  - '   '\n")

    with pytest.raises(CvDetailsError, match=r"coursework\.0"):
        load_cv_details(path)


def test_text_that_is_not_yaml_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "research: [unclosed\n")

    with pytest.raises(CvDetailsError, match="not valid YAML"):
        load_cv_details(path)


def test_a_top_level_list_is_refused(tmp_path: Path) -> None:
    path = _write(tmp_path, "- one\n- two\n")

    with pytest.raises(CvDetailsError, match="mapping"):
        load_cv_details(path)


def test_an_error_never_quotes_what_the_owner_wrote(tmp_path: Path) -> None:
    secret = "Confidential Advisor Name 7731"
    path = _write(tmp_path, f"references:\n  - title: {secret}\n")

    with pytest.raises(CvDetailsError) as caught:
        load_cv_details(path)

    assert secret not in str(caught.value)
    assert "references.0.name" in str(caught.value)
