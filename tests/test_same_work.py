"""What the owner's own lines let a rewrite add, and the near misses they do not (§2.1)."""

from __future__ import annotations

import pytest

from packages.tailor.guard import SourceCorpus
from packages.tailor.parse import ParsedResume
from packages.tailor.rewrite import judge, refusal


def _refusal(line: str, candidate: str, *others: str) -> str | None:
    corpus = SourceCorpus.from_texts(line, *others)
    return judge(line, candidate, corpus, fabrication_guard=True)[0]


@pytest.mark.parametrize(
    ("line", "other", "candidate"),
    [
        (
            "Plotted sensor readings for a model bridge.",
            "Used Matplotlib to plot the model bridge sensor readings.",
            "Plotted sensor readings for a model bridge in Matplotlib.",
        ),
        (
            "Trimmed interview clips for the class archive.",
            "Used Audacity to trim class archive interview clips.",
            "Trimmed interview clips for the class archive in Audacity.",
        ),
        (
            "Programmed a cue timer for a rehearsal booth.",
            "Wrote the rehearsal booth cue timer in Lua.",
            "Programmed a cue timer for a rehearsal booth in Lua.",
        ),
    ],
)
def test_a_tool_the_same_entry_gives_to_the_same_work(
    line: str, other: str, candidate: str
) -> None:
    assert _refusal(line, candidate, other) is None
    assert _refusal(line, candidate) is not None


@pytest.mark.parametrize(
    ("line", "other", "candidate"),
    [
        # Another gate.
        (
            "Logged readings from the model sluice's manual gate.",
            "Logged readings from the model sluice's powered gate in Krita.",
            "Logged readings from the model sluice's manual gate in Krita.",
        ),
        # Another thing was done to it.
        (
            "Drew the site map for the museum.",
            "Printed the museum site map in Acrobat.",
            "Drew the site map for the museum in Acrobat.",
        ),
        (
            "Designed the orders import job.",
            "Tested the orders import job in Postman.",
            "Designed the orders import job in Postman.",
        ),
        # Too little in common to be the same work.
        (
            "Built a dashboard for weekly supply counts and late deliveries.",
            "Built a dashboard in Scribus.",
            "Built a dashboard in Scribus for weekly supply counts and late deliveries.",
        ),
        # A detail, not a name.
        (
            "Built the orders import job.",
            "Built the orders import job during the pressure trial.",
            "Built the orders import job during the pressure trial.",
        ),
        # A name only the other line's extra words explain.
        (
            "Built the orders import job.",
            "Built the orders import job for returns in Zig.",
            "Built the orders import job in Zig.",
        ),
    ],
)
def test_a_line_about_something_else_backs_nothing(line: str, other: str, candidate: str) -> None:
    """Names no skill list knows. A known tool of the entry may go on any of its lines (§2.1)."""
    assert _refusal(line, candidate, other) is not None


@pytest.mark.parametrize(
    ("line", "candidate"),
    [
        (
            "Exported meeting notes as Portable Document Format files.",
            "Exported meeting notes as PDF files.",
        ),
        (
            "Tagged rack positions with radio-frequency identification labels.",
            "Tagged rack positions with RFID labels.",
        ),
        (
            "Entered contact records in a comma-separated values file.",
            "Entered contact records in a CSV file.",
        ),
    ],
)
def test_a_short_name_for_the_words_the_line_spells_out(line: str, candidate: str) -> None:
    assert _refusal(line, candidate) is None


@pytest.mark.parametrize(
    ("line", "candidate"),
    [
        # These letters already mean something else to a reader.
        ("Prepared annual inventory reports for the store.", "Prepared AI reports for the store."),
        ("Kept a sample quality log for the lab.", "Kept a SQL for the lab."),
        ("Sorted machine logs by shift for the plant.", "Sorted ML by shift for the plant."),
        ("Drew assembly work schedules for the crew.", "Drew AWS for the crew."),
        # Letters the words do not spell, in order.
        ("Exported meeting notes as portable files.", "Exported meeting notes as PDF files."),
        ("Saved notes in a format for each document.", "Saved notes in a PDF."),
        # The words are still there, so the short name is a second claim.
        (
            "Exported notes as Portable Document Format files.",
            "Exported notes as Portable Document Format files and PDF forms.",
        ),
    ],
)
def test_letters_that_could_mean_something_else_are_refused(line: str, candidate: str) -> None:
    assert _refusal(line, candidate) is not None


def test_words_parted_by_a_comma_are_not_one_phrase() -> None:
    line = "Retested the red indicator after reseating the connector."
    assert _refusal(line, "After reseating the connector, retested the red indicator.") is None


def test_only_the_same_project_backs_a_tool() -> None:
    """A real résumé: the other project's line about the same thing lends nothing."""
    line = "Built the orders import job"
    resume = ParsedResume(
        sections={
            "projects": [
                "Shop [GitHub]",
                f"• {line}",
                "• Wrote the orders import job in Rust",
                "Depot [GitHub]",
                "• Built the parts import job",
                "• Wrote the parts import job in Kotlin",
            ]
        }
    )
    corpus = SourceCorpus.from_resume(resume)
    assert refusal(line, f"{line} in Rust", corpus) is None
    assert refusal(line, f"{line} in Kotlin", corpus) is not None
    assert refusal("Built the parts import job", "Built the parts import job in Rust", corpus)
