"""The only words a model note may hold: its category, its status and a vetted phrase.

Kaggle picks a phrase from these lists and never writes one (review 59). A
note is checked when the reply arrives (`review`, exact phrases only) and again
whenever it is read back (`read_back`, review 66): an older build stored an
excerpt of the answer after the phrase ("… Answer excerpt: “…”"), and a test,
scratch or restored database can still hold one. Reading back keeps the phrase
and drops everything after it, or drops a note that starts with none. Measured
and rules notes are this machine's own and pass unchanged.
"""

from __future__ import annotations

from collections.abc import Iterable

from packages.interview.live.contracts import EvaluationNote, SessionReport

# Kaggle makes the content judgments and selects advice from these.
DETAILS: dict[str, dict[str, tuple[str, ...]]] = {
    "depth": {
        "pass": ("The answer explains the reasoning behind the approach.",),
        "warn": (
            "Explain why the approach fit the constraints.",
            "Describe a trade-off and why the choice made sense.",
        ),
        "flag": ("Describe the key decision, the alternatives, and what happened.",),
    },
    "relevance": {
        "pass": ("The answer stays focused on the question.",),
        "warn": ("Lead with the part of the answer that directly addresses the question.",),
        "flag": ("Answer the question directly before giving an example.",),
    },
    "answered": {
        "pass": ("The answer addresses the question directly.",),
        "warn": (
            "State the outcome explicitly before adding more context.",
            "What specific result would make the outcome clearer?",
        ),
        "flag": ("Start with a direct answer, then explain what you did and what changed.",),
    },
}
#: An outline describes an answer's structure, never its facts; never "pass".
OUTLINES = (
    "State the result, with a figure if you have one.",
    "State the situation, explain your action, and end with the outcome.",
    "Name the constraint, explain the trade-off, and describe how you checked the result.",
    "Give the direct answer, then add one example and say what it demonstrates.",
)


def choices(category: str, status: str) -> tuple[str, ...]:
    """The phrases a note of this category and status may hold; none for an unknown one."""
    if category == "outline":
        return () if status == "pass" else OUTLINES
    return DETAILS.get(category, {}).get(status, ())


def _plain(text: str) -> str:
    return " ".join(text.split())


def phrase(category: str, status: str, detail: str) -> str | None:
    """`detail` when it is exactly one of the vetted phrases, else None. For a reply."""
    text = _plain(detail)
    return text if text in choices(category, status) else None


def read_back(note: EvaluationNote) -> EvaluationNote | None:
    """A stored note as it may be shown: a model note keeps its vetted phrase and nothing
    after it, or is dropped when it starts with none. Other notes pass unchanged."""
    if note.source != "model":
        return note
    text = _plain(note.detail)
    for kept in choices(note.category, note.status):
        if text == kept or text.startswith(kept + " "):
            return EvaluationNote(
                source="model", category=note.category, status=note.status, detail=kept
            )
    return None


def read_back_all(notes: Iterable[EvaluationNote]) -> tuple[EvaluationNote, ...]:
    kept = (read_back(note) for note in notes)
    return tuple(note for note in kept if note is not None)


def read_back_report(report: SessionReport) -> SessionReport:
    """The report with every note read back, so a caller can tell whether it changed."""
    return report.model_copy(
        update={
            "questions": tuple(
                q.model_copy(update={"notes": read_back_all(q.notes)}) for q in report.questions
            ),
            "next_steps": read_back_all(report.next_steps),
        }
    )
