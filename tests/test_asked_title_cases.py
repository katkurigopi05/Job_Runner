"""Cases for `asked_title` and `has_title`, written without sight of their code.

A plain role, or a skill beside one ("React developer"), is a search and not an
exact title, so those questions expect None. Extra words in a posting's title
are allowed; a missing one is not.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from packages.matching.asked_title import asked_title, has_title

FIXTURES = Path(__file__).parent / "fixtures" / "asked_titles.json"
DATA = json.loads(FIXTURES.read_text())


@pytest.mark.parametrize(
    ("question", "expected"),
    [(item["question"], item["asked"]) for item in DATA["questions"]],
    ids=[item["question"] for item in DATA["questions"]],
)
def test_asked_title(question: str, expected: str | None) -> None:
    """asked_title extracts the exact job title or returns None."""
    result = asked_title(question)
    if expected is None:
        assert result is None, f"expected None for {question!r}, got {result!r}"
    else:
        assert result is not None, f"expected {expected!r} for {question!r}, got None"
        assert result.lower() == expected.lower(), (
            f"expected {expected!r} (case-insensitive) for {question!r}, got {result!r}"
        )


@pytest.mark.parametrize(
    ("asked", "title", "same", "why"),
    [(item["asked"], item["title"], item["same"], item["why"]) for item in DATA["titles"]],
    ids=[f"{item['asked']} vs {item['title']}: {item['why']}" for item in DATA["titles"]],
)
def test_has_title(asked: str, title: str, same: bool, why: str) -> None:
    """has_title returns True when the posting title covers the asked title."""
    result = has_title(asked, title)
    if same:
        assert result is True, f"expected True ({why}): {asked!r} vs {title!r}, got False"
    else:
        assert result is False, f"expected False ({why}): {asked!r} vs {title!r}, got True"
