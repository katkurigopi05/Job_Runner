"""The suite runs on what ships, whatever the owner's `.env` chose.

On 2026-12-04 the owner's `.env` held `TAILOR_MODE=targeted` and
`LLM_TASK_TAILOR=kaggle`. On their machine a review-payload test saw
"targeted" where CI sees "rewrite", and its tailoring call went to the Kaggle
notebook, failed, and fell back to the local Ollama model: §7 says no test
reaches a model. CI has no `.env`, so only the owner's runs showed it.
"""

from __future__ import annotations

import pytest

from packages.core.config import Settings, TailorMode, get_settings
from packages.llm.router import CHOOSABLE_TASKS


@pytest.mark.parametrize("setting", sorted(CHOOSABLE_TASKS.values()))
def test_every_per_task_route_is_its_shipped_default(setting: str) -> None:
    assert getattr(get_settings(), setting) == Settings.model_fields[setting].default


def test_tailoring_runs_in_the_shipped_mode() -> None:
    assert get_settings().tailor_mode == TailorMode.REWRITE


def test_the_fabrication_guard_is_on() -> None:
    assert get_settings().tailor_fabrication_guard is True
