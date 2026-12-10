"""Fingerprints for the form and values an owner reviews before submission."""

import hashlib
import json
from pathlib import Path
from typing import Any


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


def with_resume(review: dict[str, Any], path: Path) -> dict[str, Any]:
    """Record a résumé explicitly selected or edited on the review screen."""
    packet = review.get("packet")
    if packet is None:
        return review
    digest = file_fingerprint(path)
    answers = {**packet["answers"], **dict.fromkeys(packet["resume_fields"], digest)}
    return {**review, "packet": {**packet, "answers": answers}}
