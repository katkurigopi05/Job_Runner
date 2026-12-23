"""Two figures of one bullet stay with the things they count (§2.1).

Both figures survive a swap, so nothing that asks whether a figure is still
there can see it.
"""

from __future__ import annotations

import pytest

from packages.tailor import figures
from packages.tailor.guard import SourceCorpus
from packages.tailor.parse import ParsedResume
from packages.tailor.rewrite import vet

SWAPS = [
    ("Maintained 4 dashboards and 8 pipelines", "Maintained 8 dashboards and 4 pipelines"),
    ("Cut costs by 40% and latency by 15%", "Cut latency by 40% and costs by 15%"),
    ("Cut costs 40% and latency 15%", "Cut costs 15% and latency 40%"),
    ("Trained 3 models on 12 datasets", "Trained 12 models on 3 datasets"),
    ("Grew users from 200 to 500", "Grew users from 500 to 200"),
    ("Ran 5 depots, 20 vans, and 90 routes", "Ran 5 depots, 90 vans, and 20 routes"),
]
KEPT = [
    ("Cut costs by 40% and latency by 15%", "Cut latency by 15% and costs by 40%"),
    ("Maintained 4 dashboards and 8 pipelines", "Maintained 8 pipelines and 4 dashboards"),
    ("Trained 3 models on 12 datasets", "Used 12 datasets to train 3 models"),
    ("Served 200 users across 5 depots", "Across 5 depots, served 200 users"),
    ("Served 1,000 users across 5 depots", "Served 1000 people in 5 depots"),
    ("Grew users from 200 to 500", "Grew the user base from 200 to 500"),
    ("Cut build time by 40%", "Reduced build time 40%"),
    ("Handled 3 releases and 3 audits", "Handled 3 audits and 3 releases"),
]


@pytest.mark.parametrize(("line", "reworded"), SWAPS)
@pytest.mark.parametrize("guard", [True, False])
def test_a_swap_is_refused_guard_on_or_off(line: str, reworded: str, guard: bool) -> None:
    source = SourceCorpus.from_resume(
        ParsedResume.model_validate({"sections": {"experience": ["Engineer, Fictional Co", line]}})
    )
    accepted, reason, _ = vet(line, reworded, source, fabrication_guard=guard)
    assert not accepted
    assert "swaps" in (reason or "")


@pytest.mark.parametrize(("line", "reworded"), KEPT)
def test_a_figure_that_stays_with_its_thing_is_no_swap(line: str, reworded: str) -> None:
    assert figures.moved(line, reworded) is None
