"""24 invented job adverts, used to show that the practice works for any kind of work."""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

import pytest

from packages.interview.anyjob.contracts import JobChoice
from packages.interview.anyjob.snapshot import freeze

FAMILIES = 12
LEVELS = ("entry", "senior")
FIELDS = {"family", "level", "title", "description", "only_here"}

ADVERTS = json.loads(
    (Path(__file__).parent / "fixtures" / "anyjob_families.json").read_text(encoding="utf-8")
)


def words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", text.lower()))


def test_every_family_has_both_levels():
    assert all(set(one) == FIELDS for one in ADVERTS)
    counted = Counter((one["family"], one["level"]) for one in ADVERTS)
    families = {family for family, _ in counted}
    assert len(families) == FAMILIES
    assert counted == Counter({(family, level): 1 for family in families for level in LEVELS})


@pytest.mark.parametrize("advert", ADVERTS, ids=lambda one: f"{one['family']}-{one['level']}")
def test_an_advert_is_about_its_own_work(advert):
    assert 50 <= len(advert["description"].split()) <= 130
    assert len(set(advert["only_here"])) == 5
    others = [one for one in ADVERTS if one["family"] != advert["family"]]
    for word in advert["only_here"]:
        assert word in words(advert["description"]), f"{word} is not in this description"
        used_by = [one["title"] for one in others if word in words(one["description"])]
        assert not used_by, f"{word} is also in {used_by}"


@pytest.mark.parametrize("advert", ADVERTS, ids=lambda one: f"{one['family']}-{one['level']}")
def test_an_advert_can_be_frozen_as_a_job(advert):
    text = advert["description"]
    job = JobChoice(title=advert["title"], level=advert["level"], description=text)

    snapshot = freeze(job, basis="pasted", description=text)

    assert snapshot.title == advert["title"]
    assert snapshot.passages
