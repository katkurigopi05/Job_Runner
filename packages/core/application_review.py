"""Fingerprints for the form and values an owner reviews before submission."""

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

#: What an approval is for besides the answers, and how a change to it is named.
APPROVED_PARTS = {
    "profile": "the profile",
    "job_link": "the job's link",
    "job_text": "the job's text",
    "form": "the form's questions",
}


def fingerprint(value: Any) -> str:
    data = json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(data).hexdigest()


def file_fingerprint(path: str | Path) -> str | None:
    try:
        file_path = Path(path)
        if not file_path.is_file():
            return None
        with file_path.open("rb") as source:
            return hashlib.file_digest(source, "sha256").hexdigest()
    except (OSError, ValueError):
        return None


def job_text_fingerprint(*texts: str | None) -> str:
    """The job as the page words it. Spacing is the page's layout, not its text."""
    return fingerprint([" ".join((text or "").split()) for text in texts])


def changes_since_approval(
    packet: Mapping[str, Any], approved: Mapping[str, Any], labels: Mapping[str, str]
) -> list[str]:
    """What this run would send that the owner did not approve, in words.

    A part the approval never recorded counts as changed: it was parked by a
    version that did not keep it, so nobody can say what the owner saw.
    """
    changes = [
        words if part in approved else f"{words} (not recorded at that review)"
        for part, words in APPROVED_PARTS.items()
        if packet[part] != approved.get(part)
    ]
    if packet["form"] != approved.get("form"):
        # Other questions drop the owner's answers, so each would be named too.
        return changes
    now, then = packet["answers"], approved.get("answers") or {}
    for key in sorted(now.keys() | then.keys()):
        if now.get(key) != then.get(key):
            what = "file for" if key in packet["file_fields"] else "answer to"
            changes.append(f"the {what} “{labels.get(key, key)}”")
    return changes


def with_resume(review: dict[str, Any], path: Path) -> dict[str, Any]:
    """Record a résumé explicitly selected or edited on the review screen."""
    packet = review.get("packet")
    if packet is None:
        return review
    digest = file_fingerprint(path)
    answers = {**packet["answers"], **dict.fromkeys(packet["resume_fields"], digest)}
    return {**review, "packet": {**packet, "answers": answers}}
