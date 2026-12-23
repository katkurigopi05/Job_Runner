"""`decision.md`: what to do next, which posting it is about, and whether it fits."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from packages.export.fit import fit_lines, unmarked
from packages.export.redaction import RedactedFields
from packages.tailor.interview_prep import Prep, prepare
from packages.tailor.plan_contract import DocumentPlan, Need
from packages.tailor.targeted import Status

if TYPE_CHECKING:
    from packages.export.job_folder import JobFolder


def strings(value: object) -> Iterable[str]:
    """Every piece of text or number inside a stored value."""
    if isinstance(value, str):
        if value.strip():
            yield value.strip()
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from strings(item)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        yield str(value)


def render_decision(
    folder: JobFolder, redact: RedactedFields, *, job_sha256: str, include_private: bool
) -> str:
    """`job_sha256` is the digest of `job.md` as it is in the same folder."""
    fit = fit_lines(folder.match, folder.findings, redact, include_private=include_private)
    sections = {
        "Next action": [redact.text(folder.next_action)],
        "The posting this was read from": _posting(folder, redact, job_sha256),
        "Why it fits, or does not": fit,
    }
    if folder.plan is None:
        sections["Needs and gaps"] = ["No decision plan is available."]
        sections["Unknowns"] = _bullets(_open_questions(folder), redact)
    else:
        sections |= _plan_sections(folder, folder.plan, redact)
    parts = [f"## {heading}\n\n" + "\n".join(lines) for heading, lines in sections.items()]
    return "\n\n".join(["# Decision", *parts]) + "\n"


def plan_sources(plan: DocumentPlan | None, redact: RedactedFields) -> dict[str, object]:
    """Where each need and line came from, for the manifest."""
    if plan is None:
        return {}
    return {
        "resume_id": str(plan.resume_id),
        "needs": redact.json([need.model_dump(mode="json") for need in plan.top_needs]),
        "resume_lines": redact.json([line.model_dump(mode="json") for line in plan.lead_with]),
        "gaps_and_unknowns": "Comparison of the saved posting and the plan's source résumé",
    }


def _bullets(items: Iterable[str], redact: RedactedFields) -> list[str]:
    return [f"- {redact.text(unmarked(item))}" for item in items] or ["None recorded."]


def _posting(folder: JobFolder, redact: RedactedFields, job_sha256: str) -> list[str]:
    day = folder.read_at.date().isoformat() if folder.read_at else "Unavailable"
    lines = [
        f"- Link: {redact.text(folder.url)}",
        f"- Read: {day}",
        f"- SHA-256 of `job.md`, which holds its text: {job_sha256}",
    ]
    if folder.plan and folder.plan.posting_sha256 != _text_sha256(folder.posting_text):
        lines += [
            "",
            "The saved posting has changed since this plan was made. "
            "The needs and gaps below are from the older text.",
        ]
    return lines


def _text_sha256(posting_text: str) -> str:
    # As `build_plan` reads it: without the space around it.
    return hashlib.sha256(posting_text.strip().encode()).hexdigest()


def _open_questions(folder: JobFolder) -> list[str]:
    return [
        f"{finding.label}: {finding.said}" for finding in folder.findings if not finding.is_known
    ]


def _plan_sections(
    folder: JobFolder, plan: DocumentPlan, redact: RedactedFields
) -> dict[str, list[str]]:
    met = [need for need in plan.top_needs if need.status is not Status.GAP]
    return {
        **_later_fields(plan, redact),
        "Needs met": _needs(met, redact),
        "Gaps": _bullets(plan.gaps, redact),
        "Unknowns": _bullets([*_open_questions(folder), *plan.unknowns], redact),
        "Concerns": _bullets(plan.concerns, redact),
        "Résumé lines": _bullets([line.text for line in plan.lead_with], redact),
        "Interview preparation": _interviews(prepare(plan), redact),
    }


def _interviews(preps: Iterable[Prep], redact: RedactedFields) -> list[str]:
    parts = (
        [
            f"### {prep.audience}",
            "",
            "Likely to ask about:",
            "",
            *_bullets(prep.expect, redact),
            "",
            "Answer with:",
            "",
            *_bullets(prep.answer_with, redact),
        ]
        for prep in preps
    )
    return ["\n\n".join("\n".join(part) for part in parts)]


def _later_fields(plan: DocumentPlan, redact: RedactedFields) -> dict[str, list[str]]:
    """`role` and `projects`, once a plan has them."""
    stored = plan.model_dump(mode="json")
    found = {name: list(strings(stored.get(name))) for name in ("role", "projects")}
    return {name.capitalize(): _bullets(said, redact) for name, said in found.items() if said}


def _needs(needs: Sequence[Need], redact: RedactedFields) -> list[str]:
    lines = []
    for need in needs:
        priority = "required" if need.required else "preferred"
        label = f"- {redact.text(need.term)} ({priority}, {need.status})"
        if need.or_any:
            label += " · alternatives: " + redact.text(", ".join(need.or_any))
        lines.append(label)
        lines += [
            f"  - {redact.text(source.ref)}: {redact.text(unmarked(source.excerpt))}"
            for source in need.sources
        ]
    return lines or ["None recorded."]
