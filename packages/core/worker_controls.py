"""Runtime crawler pause/resume state and worker task-kind / concurrency controls.

Persisted locally under `storage/worker-controls.json` (or the path in
`JOBRUNNER_WORKER_CONTROLS_FILE`) so the dashboard and background worker
processes share the owner's runtime choices without external state (CLAUDE.md §1).
"""

from __future__ import annotations

import json
import os
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path

from packages.core.careers import VERIFY_CAREERS_CORRECTION_TASK_KIND

ALL_WORKER_KINDS: tuple[str, ...] = (
    "rescore",
    "apply",
    "crawl",
    "crawl_company",
    "discover_company",
    "deep_dive_company",
    "discover",
    "inbox",
    "interview_prep",
)

CRAWLER_TASK_KINDS: frozenset[str] = frozenset(
    {
        "crawl",
        "crawl_company",
        "discover_company",
        "deep_dive_company",
        "discover",
    }
)

#: The kind that fills and sends applications. Pausing sending turns it off.
SENDING_KIND = "apply"

DEFAULT_CONTROLS_PATH = Path("storage/worker-controls.json")
_LOCK = threading.Lock()


@dataclass(frozen=True)
class WorkerControlsState:
    """Owner-selected crawler pause state, enabled worker kinds, and concurrency cap."""

    crawler_paused: bool = False
    enabled_kinds: list[str] = field(default_factory=lambda: list(ALL_WORKER_KINDS))
    max_workers: int = 1
    #: The stored file is there and could not be read.
    settings_unreadable: bool = False

    @property
    def sending_paused(self) -> bool:
        """No application starts, and none being filled is sent."""
        return SENDING_KIND not in self.enabled_kinds

    def active_kinds(
        self, available: list[str] | tuple[str, ...], *, has_network: bool = True
    ) -> list[str]:
        """Filter `available` handler kinds by `enabled_kinds` and `crawler_paused`.

        Without a network crawling waits as it does when paused: every board
        read then would be recorded as failed.
        """
        disabled = set(ALL_WORKER_KINDS) - set(self.enabled_kinds)
        out: list[str] = []
        for kind in available:
            # Careers verification shares discovery's persisted owner control.
            control_kind = (
                "discover_company" if kind == VERIFY_CAREERS_CORRECTION_TASK_KIND else kind
            )
            if control_kind in disabled:
                continue
            if (self.crawler_paused or not has_network) and control_kind in CRAWLER_TASK_KINDS:
                continue
            out.append(kind)
        return out


def _controls_path() -> Path:
    override = os.environ.get("JOBRUNNER_WORKER_CONTROLS_FILE", "").strip()
    test_dir = os.environ.get("JOBRUNNER_WORKER_CONTROLS_TEST_DIR")
    path = Path(override) if override else DEFAULT_CONTROLS_PATH
    if test_dir or "pytest" in sys.modules or os.environ.get("PYTEST_CURRENT_TEST"):
        if not override or not test_dir:
            raise RuntimeError("Configure an isolated file and directory for test worker controls")
        root = Path(test_dir).resolve()
        path = path.resolve()
        if (
            path == DEFAULT_CONTROLS_PATH.resolve()
            or not path.is_relative_to(root)
            or not path.with_suffix(".tmp").resolve().is_relative_to(root)
        ):
            raise RuntimeError("The file for test worker controls must stay in its test directory")
    return path


def _sanitize_kinds(kinds: list[str] | tuple[str, ...] | None) -> list[str]:
    if kinds is None:
        return list(ALL_WORKER_KINDS)
    valid = set(ALL_WORKER_KINDS)
    cleaned: list[str] = []
    for item in kinds:
        k = str(item).strip()
        if k in valid and k not in cleaned:
            cleaned.append(k)
    return cleaned


def _sanitize_max_workers(value: int | None) -> int:
    if value is None:
        return 1
    return max(1, min(8, int(value)))


def _unreadable_controls() -> WorkerControlsState:
    """The defaults, except that nothing is sent: the owner may have paused it."""
    return WorkerControlsState(
        enabled_kinds=[kind for kind in ALL_WORKER_KINDS if kind != SENDING_KIND],
        settings_unreadable=True,
    )


def load_worker_controls() -> WorkerControlsState:
    """Read current worker controls from disk.

    A missing file means they were never set, so the defaults hold. One that is
    there and cannot be read counts as sending paused.
    """
    with _LOCK:
        return _load_worker_controls(_controls_path())


def _load_worker_controls(path: Path) -> WorkerControlsState:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return WorkerControlsState()
    except (OSError, ValueError, TypeError):
        return _unreadable_controls()
    if not isinstance(raw, dict):
        return _unreadable_controls()
    raw_kinds = raw.get("enabled_kinds")
    if not isinstance(raw_kinds, list):
        return _unreadable_controls()
    try:
        max_workers = _sanitize_max_workers(int(raw.get("max_workers", 1)))
    except (ValueError, TypeError):
        max_workers = 1
    return WorkerControlsState(
        crawler_paused=bool(raw.get("crawler_paused", False)),
        enabled_kinds=_sanitize_kinds(raw_kinds),
        max_workers=max_workers,
    )


def save_worker_controls(
    *,
    crawler_paused: bool | None = None,
    enabled_kinds: list[str] | None = None,
    kind_updates: dict[str, bool] | None = None,
    max_workers: int | None = None,
    sending_paused: bool | None = None,
) -> WorkerControlsState:
    """Atomically update and persist worker controls on disk.

    `kind_updates` applies to the stored kinds or the supplied replacement list.
    `sending_paused` takes precedence for the sending kind.
    """
    path = _controls_path()
    with _LOCK:
        current = _load_worker_controls(path)
        kinds = current.enabled_kinds if enabled_kinds is None else _sanitize_kinds(enabled_kinds)
        if kind_updates:
            kinds = [kind for kind in kinds if kind_updates.get(kind, True)]
            kinds.extend(
                kind for kind in ALL_WORKER_KINDS if kind_updates.get(kind) and kind not in kinds
            )
        if sending_paused is not None:
            others = [kind for kind in kinds if kind != SENDING_KIND]
            kinds = others if sending_paused else [SENDING_KIND, *others]
        updated = WorkerControlsState(
            crawler_paused=(
                current.crawler_paused if crawler_paused is None else bool(crawler_paused)
            ),
            enabled_kinds=kinds,
            max_workers=(
                current.max_workers if max_workers is None else _sanitize_max_workers(max_workers)
            ),
        )
        payload = {
            "crawler_paused": updated.crawler_paused,
            "enabled_kinds": updated.enabled_kinds,
            "max_workers": updated.max_workers,
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            tmp.replace(path)
        except OSError:
            pass
    return updated
