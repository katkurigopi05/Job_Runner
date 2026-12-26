"""The folder on disk: written once, never over another, and checked when read.

Nothing here reads the database, so the terminal command uses it as it is.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

REQUIRED = frozenset({"README.md", "job.md", "decision.md", "history.json"})
DOCUMENTS = frozenset({"resume.pdf", "resume.docx", "cover-letter.pdf", "cover-letter.docx"})
OPTIONAL = DOCUMENTS | {"resume.txt", "cover-letter.txt", "answers.json"}
MANIFEST = "sources.json"

#: What an unfinished write is called, beside the place it is meant for.
_UNFINISHED = ".jobrunner-"
#: Links that macOS itself makes, to `/private/tmp` and `/private/var`.
_SYSTEM_LINKS = (Path("/tmp"), Path("/var"))


class UnfinishedWrite(OSError):
    """A write failed, and so did cleaning up after it. The error is the write's own."""

    def __init__(self, code: int | None, reason: str | None, left: Path) -> None:
        super().__init__(code, reason)
        self.left = left


def canonical_json(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _has_expected_names(names: set[str]) -> bool:
    required = REQUIRED | {MANIFEST}
    return required <= names <= required | OPTIONAL


def _past_system_link(path: Path) -> Path:
    for link in _SYSTEM_LINKS:
        real = Path("/private") / link.name
        if path.is_relative_to(link) and link.resolve() == real:
            return real / path.relative_to(link)
    return path


def linked_parent(path: Path) -> Path | None:
    """The first folder on the way to `path`, as it was given, that is a link."""
    parents = reversed(_past_system_link(path).parents)
    return next((parent for parent in parents if parent.is_symlink()), None)


def _refuse_linked_parent(path: Path) -> None:
    if (link := linked_parent(path)) is not None:
        raise ValueError(f"{link} is a link")


def _write_new(path: Path, data: bytes) -> None:
    with path.open("xb") as stream:
        stream.write(data)


def _discard(unfinished: Path, error: BaseException) -> None:
    """Remove what a failed write made. If that fails too, say what is left."""
    if unfinished.is_dir():
        shutil.rmtree(unfinished, ignore_errors=True)
    else:
        # One that could not be removed is still there, so it is named below.
        with suppress(OSError):
            unfinished.unlink(missing_ok=True)
    if os.path.lexists(unfinished) and isinstance(error, OSError):
        raise UnfinishedWrite(error.errno, error.strerror, unfinished) from error


def write_files(files: Mapping[str, bytes], path: Path) -> Path:
    """Write a new folder. The names are checked: they can come from a response."""
    if not _has_expected_names(set(files)):
        raise ValueError("These are not the files of an export")
    _refuse_linked_parent(path)
    if os.path.lexists(path):
        raise FileExistsError(path)
    # Only the owner can open it, and it keeps that under its own name.
    unfinished = Path(tempfile.mkdtemp(prefix=_UNFINISHED, dir=path.parent))
    try:
        for name, data in files.items():
            _write_new(unfinished / name, data)
        unfinished.rename(path)
    except BaseException as error:
        _discard(unfinished, error)
        raise
    return path


def _place_new(unfinished: Path, path: Path) -> None:
    """Fails if the file was made since the owner's command began."""
    path.touch(exist_ok=False)
    try:
        unfinished.replace(path)
    except BaseException as error:
        _discard(path, error)
        raise


def write_file(data: bytes, path: Path, *, replace: bool) -> None:
    """Write one file, or leave what was there. A link is never written through."""
    _refuse_linked_parent(path)
    if path.is_symlink():
        raise ValueError(f"{path} is a link")
    unfinished = path.parent / f"{_UNFINISHED}{uuid4().hex}"
    try:
        _write_new(unfinished, data)
        if replace and path.exists():
            shutil.copymode(path, unfinished)
        if replace:
            unfinished.replace(path)
        else:
            _place_new(unfinished, path)
    except BaseException as error:
        _discard(unfinished, error)
        raise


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
