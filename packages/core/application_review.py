"""Fingerprints for the form and values an owner reviews before submission."""

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from packages.core.job_text import same_closing, without_counters

#: What an approval is for besides the answers, and how a change to it is named.
APPROVED_PARTS = {
    "profile": "the profile",
    "job_link": "the job's link",
    "job_text": "the job's text",
    "closing": "the closing date",
    "company": "the company",
    "form_address": "the form's address",
    "form": "the form's questions",
}

#: Set when a changed answer has had its one rerun. An approval clears it.
RERUN_KEY = "reran_for_changed_answers"

#: For an application parked before those parts were kept.
NOT_RECORDED = (
    "This application was filled in before Jobrunner kept a record of the job you approve. "
    "Look over the job and the answers, then approve it again. "
    "You will be asked this only once for this application."
)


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


def shown_fingerprint(review: Mapping[str, Any] | None, resume_id: object) -> str:
    """What the review screen shows of an application, for the approval to name.

    An approval carries it back, so a tab opened before the résumé, an answer
    or the job changed cannot approve what it never showed. The questions and
    the résumé are named beside the packet for an application parked by a
    version that kept no packet.
    """
    review = review or {}
    return fingerprint(
        {
            "packet": review.get("packet"),
            "questions": [
                [question.get("key"), question.get("question")]
                for question in review.get("unanswered") or []
            ],
            "resume": str(resume_id) if resume_id else None,
        }
    )


def job_text_fingerprint(*texts: str | None) -> str:
    """The job as the page words it, without its layout or its counters."""
    return fingerprint([without_counters(text or "") for text in texts])


def why_approve_again(
    packet: Mapping[str, Any], approved: Mapping[str, Any], labels: Mapping[str, str]
) -> str | None:
    """What this run would send that the owner did not approve, told to them.

    None when it is what they approved. An approval that never recorded a part
    does not cover it: the application was parked by a version that kept no
    record, so nobody can say what the owner saw.
    """
    changes = _changes(packet, approved, labels)
    if any(part not in approved for part in APPROVED_PARTS):
        also = f" Also changed since: {', '.join(changes)}." if changes else ""
        return NOT_RECORDED + also
    if changes:
        return f"changed since approval: {', '.join(changes)}; review it again"
    return None


def _changes(
    packet: Mapping[str, Any], approved: Mapping[str, Any], labels: Mapping[str, str]
) -> list[str]:
    changes = [
        words
        for part, words in APPROVED_PARTS.items()
        if part in approved and not _is_same(part, packet[part], approved[part])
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


def _is_same(part: str, now: Any, then: Any) -> bool:
    return same_closing(now, then) if part == "closing" else bool(now == then)


def with_resume(review: dict[str, Any], path: Path) -> dict[str, Any]:
    """Record a résumé explicitly selected or edited on the review screen."""
    packet = review.get("packet")
    if packet is None:
        return review
    digest = file_fingerprint(path)
    answers = {**packet["answers"], **dict.fromkeys(packet["resume_fields"], digest)}
    return {**review, "packet": {**packet, "answers": answers}}
