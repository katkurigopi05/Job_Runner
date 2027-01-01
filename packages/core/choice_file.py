"""One choice the owner made on the dashboard, kept in a small file under `storage/`.

The API that writes it and the workers that read it are separate processes, so
it is a file and not a variable: the next reader anywhere sees the new choice,
with nothing to restart.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

#: An honest file is about 20 bytes.
_MAX_BYTES = 4096


def read_choice(path: Path) -> dict[str, Any] | None:
    """What was saved, or None when nothing was. Raises `OSError` or `ValueError`
    for a file that cannot be read, which each caller answers in its own way."""
    try:
        with path.open(encoding="utf-8") as stream:
            saved = json.loads(stream.read(_MAX_BYTES))
    except FileNotFoundError:
        return None
    if not isinstance(saved, dict):
        raise ValueError(f"{path.name} does not hold a choice")
    return saved


def save_choice(path: Path, value: dict[str, Any]) -> None:
    """Replace the choice in one step, so a reader never sees half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(value))
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
