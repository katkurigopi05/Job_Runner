"""The Qwen coding agent's settings: a long session compacts, and a busy slot is retried."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

SETTINGS = Path(__file__).parents[1] / "scripts" / "kaggle_agent_settings.json"


@pytest.fixture
def settings() -> dict:
    return json.loads(SETTINGS.read_text())


def test_it_compacts_while_what_it_holds_can_still_be_sent(settings):
    """At the default the compaction request itself was over the limit, and the session ended."""
    assert 0 < settings["context"]["autoCompactThreshold"] <= 0.5


def test_a_dropped_call_is_tried_again(settings):
    [model] = [m for models in settings["modelProviders"].values() for m in models]
    assert model["generationConfig"]["maxRetries"] >= 1
