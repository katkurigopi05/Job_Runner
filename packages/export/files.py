"""The folder on disk: written once, never over another, and checked when read.

Nothing here reads the database, so the terminal command uses it as it is.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path

REQUIRED = frozenset({"README.md", "job.md", "decision.md", "history.json"})
DOCUMENTS = frozenset({"resume.pdf", "resume.docx", "cover-letter.pdf", "cover-letter.docx"})
OPTIONAL = DOCUMENTS | {"resume.txt", "cover-letter.txt"}
MANIFEST = "sources.json"

#: A folder can hold the owner's private details, so only the owner can open it.
_OWNER_ONLY = 0o700


def canonical_json(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _has_expected_names(names: set[str]) -> bool:
    required = REQUIRED | {MANIFEST}
    return required <= names <= required | OPTIONAL


def write_files(files: Mapping[str, bytes], path: Path) -> Path:
    """Write a new folder. The names are checked: they can come from a response."""
    if not _has_expected_names(set(files)):
        raise ValueError("These are not the files of an export")
    path.mkdir(mode=_OWNER_ONLY)
    created: list[Path] = []
    try:
        for name, data in files.items():
            target = path / name
            with target.open("xb") as stream:
                created.append(target)
                stream.write(data)
    except OSError:
        for target in created:
            target.unlink(missing_ok=True)
        path.rmdir()
        raise
    return path


def _read_regular(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected a regular file at {path.name}")
    return path.read_bytes()


def summary(path: Path) -> str:
    """Read the README after verifying every file in the folder."""
    raw = _read_regular(path / MANIFEST)
    manifest = json.loads(raw)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("sha256"), dict):
        raise ValueError("Invalid SHA-256 manifest")
    checksums = manifest["sha256"]
    names = set(checksums)
    if not _has_expected_names(names) or names != {entry.name for entry in path.iterdir()}:
        raise ValueError("Export files do not match the SHA-256 manifest")
    others = {name: digest for name, digest in checksums.items() if name != MANIFEST}
    if (
        sha256(canonical_json({**manifest, "sha256": others})) != checksums[MANIFEST]
        or canonical_json(manifest) != raw
    ):
        raise ValueError("SHA-256 mismatch for sources.json")
    contents = {name: _read_regular(path / name) for name in others}
    for name, expected in others.items():
        if sha256(contents[name]) != expected:
            raise ValueError(f"SHA-256 mismatch for {name}")
    return contents["README.md"].decode()
