"""`make api` never restarts itself, and `make api-dev` survives its own reload.

Until 2026-12-28 `make api` ran uvicorn with `--reload`. That evening it restarted
on files whose contents had not changed, only their metadata; the checkout is in a
folder iCloud syncs. A restart ends a running exam or practice interview, so only
`make api-dev` watches the files now.

The rest was found on 2026-10-06, mid-change, when `make api` still reloaded:
a reload asks the old worker to stop. Uvicorn then waits for open connections
to close, and the dashboard holds one that never does: the live status stream
(`GET /events/applications`, CLAUDE.md §17). So with any dashboard tab open,
the first saved file left the API accepting nothing: its event loop idle in
`kevent`, one connection on port 8000, `/health` timing out, and the reloader
waiting on a worker that was waiting on the browser. It looked like a hang in
whatever had just been edited, and was not.

A bounded wait ends it. Three seconds is enough for an ordinary request and
short enough that a save still feels like a reload.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

MAKEFILE = (Path(__file__).resolve().parents[1] / "Makefile").read_text()


def _recipe(target: str) -> str:
    found = re.search(rf"^{target}:.*\n((?:\t.*\n)+)", MAKEFILE, re.M)
    assert found is not None, f"no `{target}` target in the Makefile"
    return found.group(1)


def test_the_everyday_api_never_restarts_itself() -> None:
    """A restart ends a running exam, and a synced folder touches files nobody edited."""
    assert "--reload" not in _recipe("api")


def test_the_editing_api_reloads() -> None:
    assert "--reload" in _recipe("api-dev")


@pytest.mark.parametrize("target", ["api", "api-dev"])
def test_neither_api_waits_forever_for_the_status_stream(target: str) -> None:
    waited = re.search(r"--timeout-graceful-shutdown[ =](\d+)", _recipe(target))

    assert waited is not None, (
        "stopping waits for the dashboard's stream to close, which it never does"
    )
    assert 1 <= int(waited.group(1)) <= 10


@pytest.mark.parametrize("target", ["api", "api-dev"])
def test_both_apis_answer_on_this_machine_only(target: str) -> None:
    assert "--host 127.0.0.1" in _recipe(target)
