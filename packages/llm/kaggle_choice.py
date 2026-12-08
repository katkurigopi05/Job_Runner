"""Which Kaggle model the owner loaded from the dashboard; Kaggle calls answer with it.

Owner's decision, 2026-12-07: the dashboard chooses between Qwen3.8 27B and
Qwen4 35B-A3B, and Jobrunner's Kaggle calls use the one chosen. It replaces the
2026-11-05 rule that Auto is always 27B. Setup saves a choice only after that
model reported ready, and nothing else writes it: Jobrunner never switches by
itself. Without a saved choice `kaggle.DEFAULT_MODEL` is the one asked for:
Qwen4 35B-A3B since 2026-12-08, 27B before.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from packages.llm.provider import LLMError

CHOICE_FILE = "kaggle-model.json"
#: An honest file is about 60 bytes; anything far past that is not one.
MAX_BYTES = 4096


def choice_path() -> Path:
    """Beside the session link, so the API and `make kaggle-setup` share it."""
    from packages.llm.kaggle import connection_path

    return connection_path().with_name(CHOICE_FILE)


def read_choice(path: Path | None = None) -> str:
    """The saved model, or the default when there is none or it cannot be read."""
    from packages.llm.kaggle import DEFAULT_MODEL, LOADABLE

    try:
        with (path or choice_path()).open(encoding="utf-8") as stream:
            model = json.loads(stream.read(MAX_BYTES)).get("model")
    except (OSError, ValueError, AttributeError):
        return DEFAULT_MODEL
    return model if isinstance(model, str) and model in LOADABLE else DEFAULT_MODEL


def save_choice(model: str, path: Path | None = None) -> None:
    """Atomic, owner-private replacement; only a model the dashboard can load."""
    from packages.llm.kaggle import LOADABLE

    if model not in LOADABLE:
        raise LLMError("Only a model the dashboard can load can be chosen.")
    destination = path or choice_path()
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(dir=destination.parent, prefix=".kaggle-model-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(json.dumps({"model": model}))
        os.replace(temporary, destination)
    finally:
        Path(temporary).unlink(missing_ok=True)
