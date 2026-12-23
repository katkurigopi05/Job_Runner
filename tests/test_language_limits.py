"""Known limits, not wishes: `docs/LANGUAGE_AND_MARKET.md` says each of these.

If one fails because a language was added, update that page.
"""

from __future__ import annotations

import re
from pathlib import Path

from packages.matching import eligibility, experience
from packages.tailor.ats import requirement_terms, requirements_text
from packages.tailor.cover import _DEAD_OPENERS
from packages.tailor.dates import contains_date
from packages.tailor.parse import parse_text

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "docs/LANGUAGE_AND_MARKET.md"

# The same made-up posting and résumé, in German and in English.
GERMAN_POSTING = """Über uns
Wir bauen Software.

Anforderungen
- Mindestens 5 Jahre Erfahrung mit Python
- Docker

Wir können kein Visum sponsern. EU-Staatsbürgerschaft erforderlich."""

ENGLISH_POSTING = """About us
We build software.

Requirements
- At least 5 years of experience with Python
- Docker

We cannot sponsor a visa. US citizenship required."""

GERMAN_RESUME = """Max Muster

Berufserfahrung
Entwickler, Beispiel GmbH
März 2021 – Dezember 2023
- Baute Berichte in Python.
"""

ENGLISH_RESUME = """Max Sample

Experience
Developer, Example Inc
Mar 2021 – Dec 2023
- Built reports in Python.
"""


def test_resume_headings() -> None:
    assert not parse_text(GERMAN_RESUME).sections
    assert "experience" in parse_text(ENGLISH_RESUME).sections


def test_dates() -> None:
    assert not contains_date("März 2021")
    assert contains_date("Mar 2021")


def test_without_a_known_heading_the_whole_posting_is_the_requirements() -> None:
    assert "Wir bauen Software." in requirements_text(GERMAN_POSTING)
    assert "We build software." not in requirements_text(ENGLISH_POSTING)


def test_a_word_is_cut_at_an_accented_letter() -> None:
    terms = requirement_terms(GERMAN_POSTING)

    assert "ber" in terms
    assert "Über" not in terms


def test_years_of_experience() -> None:
    assert experience.read_posting(GERMAN_POSTING).demands == ()
    assert experience.read_posting(ENGLISH_POSTING).mandatory_minimum == 5


def test_a_refusal_to_sponsor_is_unstated_never_a_yes() -> None:
    german = eligibility.read_posting(GERMAN_POSTING)
    english = eligibility.read_posting(ENGLISH_POSTING)

    assert (german.sponsorship.value, german.citizenship.value) == ("unstated", "unstated")
    assert (english.sponsorship.value, english.citizenship.value) == (
        "unavailable",
        "citizens_only",
    )


def test_a_stock_letter_opening() -> None:
    assert not _DEAD_OPENERS.search("Hiermit bewerbe ich mich")
    assert _DEAD_OPENERS.search("I am writing to apply")


def test_the_page_names_code_that_exists() -> None:
    rows = re.findall(r"^\|[^|]+\| `(packages/[^`]+)`: ([^|]+)\|", PAGE.read_text(), re.M)

    assert len(rows) == 7
    for file, names in rows:
        source = (ROOT / file).read_text(encoding="utf-8")
        for name in re.findall(r"`([^`]+)`", names):
            assert re.search(rf"\b{re.escape(name)}\b", source), f"{name} is not in {file}"
