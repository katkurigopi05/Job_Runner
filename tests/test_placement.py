"""Where a changed bullet may stand in a saved draft. Fictional data only."""

from __future__ import annotations

import pytest

from packages.tailor.parse import ParsedResume
from packages.tailor.placement import misplaced

ACME = "Data Analyst, Sample Studio  Jan 2024 - May 2025"
OTHER = "Data Analyst, Example Works  Jan 2021 - Dec 2023"
LINE = "Maintained reporting dashboards for internal reviews."
CHANGED = "Maintained reporting dashboards used for internal reviews."
NOTES = "Wrote release notes for the billing service."
PARCELS = "Tested the parcel scanner at two depots."
EDIT = ("experience:1", LINE, CHANGED)
RESUME = ParsedResume.model_validate(
    {
        "contact": {"name": "Fixture Owner"},
        "sections": {
            "experience": [ACME, LINE, NOTES, OTHER, PARCELS],
            "projects": ["Parcel Stream", "Built a parcel index in SQL."],
        },
    }
)


def found(
    experience: list[str],
    *,
    projects: list[str] | None = None,
    line_edits: tuple[tuple[str, str, str], ...] = (EDIT,),
    rewrites: tuple[tuple[str, str], ...] = (),
    owner_edits: tuple[str, ...] = (),
) -> list[str]:
    sections = {"experience": experience, "projects": projects or RESUME.section("projects")}
    return misplaced(
        RESUME, sections, line_edits=line_edits, rewrites=rewrites, owner_edits=owner_edits
    )


@pytest.mark.parametrize(
    "experience",
    [
        [ACME, CHANGED, NOTES, OTHER, PARCELS],
        [ACME, NOTES, CHANGED, OTHER, PARCELS],
        [OTHER, PARCELS, ACME, CHANGED, NOTES],
        [ACME, CHANGED],
        [ACME, LINE, NOTES, OTHER, PARCELS],
    ],
    ids=["in place", "within its entry", "with its entry", "others removed", "undone"],
)
def test_a_change_may_stand_anywhere_under_its_own_employer(experience: list[str]) -> None:
    assert found(experience) == []


@pytest.mark.parametrize("sent_as", ["line edit", "rewrite"])
@pytest.mark.parametrize(
    "experience",
    [
        [ACME, NOTES, OTHER, PARCELS, CHANGED],
        [ACME, CHANGED, NOTES, OTHER, PARCELS, CHANGED],
        [ACME, CHANGED, CHANGED, NOTES, OTHER, PARCELS],
        [CHANGED, ACME, NOTES, OTHER, PARCELS],
        [OTHER, CHANGED, PARCELS],
    ],
    ids=["moved", "under both", "twice under one", "above every employer", "employer removed"],
)
def test_a_moved_or_repeated_change_is_refused(experience: list[str], sent_as: str) -> None:
    sent = (
        {"line_edits": (EDIT,)}
        if sent_as == "line edit"
        else {"line_edits": (), "rewrites": ((LINE, CHANGED),)}
    )
    assert found(experience, **sent) == [CHANGED]


def test_a_change_moved_to_a_project_is_refused() -> None:
    projects = [*RESUME.section("projects"), CHANGED]
    assert found([ACME, NOTES], projects=projects) == [CHANGED]


def test_the_same_edit_sent_twice_still_allows_one_place() -> None:
    twice = [ACME, CHANGED, CHANGED, NOTES]
    assert found(twice, line_edits=(EDIT, EDIT), rewrites=((LINE, CHANGED),)) == [CHANGED]


def test_an_employer_line_the_owner_retyped_is_still_that_employer() -> None:
    retyped = ACME.replace("Sample Studio", "Sample Studios Ltd")
    assert found([retyped, CHANGED, NOTES, OTHER, PARCELS], owner_edits=(retyped,)) == []


def test_unchanged_and_typed_lines_are_not_judged_here() -> None:
    assert found([ACME, NOTES, OTHER, PARCELS, LINE, LINE]) == []
    assert found([ACME, NOTES, OTHER, CHANGED], owner_edits=(CHANGED,)) == []
