"""The dashboard's on/off switch for the fabrication guard (CLAUDE.md §2.1).

Owner's request, 2026-12-23. Kept in a file under `storage/`, because the API
that writes it and the workers that tailor are separate processes: the next
tailoring anywhere reads the new choice, with nothing to restart.

What decides, in order: `TAILOR_FABRICATION_GUARD` in the process's own
environment (a benchmark, the test suite), then the switch, then `.env`. A
switch file that cannot be read counts as on.
"""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from pathlib import Path

from packages.core.choice_file import read_choice, save_choice
from packages.core.config import get_settings
from packages.tailor import pdf_style

SETTING = "TAILOR_FABRICATION_GUARD"
SWITCH_FILE = "fabrication-guard.json"

_kept: ContextVar[bool | None] = ContextVar("fabrication_guard", default=None)


def switch_path() -> Path:
    return Path(get_settings().storage_root) / SWITCH_FILE


def is_fixed() -> bool:
    """Whether this process was started with the setting, which the switch cannot change."""
    return SETTING in os.environ


def is_on() -> bool:
    """Whether the guard refuses a rewrite, for the tailoring in progress or the next one."""
    kept = _kept.get()
    return _chosen() if kept is None else kept


def _chosen() -> bool:
    setting = get_settings().tailor_fabrication_guard
    if is_fixed():
        return setting
    try:
        saved = read_choice(switch_path())
    except (OSError, ValueError):
        return True
    return setting if saved is None else saved.get("on") is not False


def save(on: bool) -> None:
    """Replace the choice in one step, so a reader never sees half of it."""
    save_choice(switch_path(), {"on": on})


@contextmanager
def _keeping() -> Iterator[None]:
    token = _kept.set(is_on())
    try:
        yield
    finally:
        _kept.reset(token)


def keeps_guard[**P, T](function: Callable[P, Awaitable[T]]) -> Callable[P, Awaitable[T]]:
    """One setting from the cache key to the stored résumé, whatever is switched meanwhile.

    Without it a tailoring keyed as guarded could be finished unguarded, and
    later served to a posting tailored with the guard on. The PDF style is
    in the key too, and is kept with it.
    """

    @wraps(function)
    async def kept(*args: P.args, **kwargs: P.kwargs) -> T:
        with _keeping(), pdf_style.keeping():
            return await function(*args, **kwargs)

    return kept
