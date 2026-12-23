"""What counts as claiming more than the owner's line says. Fictional lines only."""

from __future__ import annotations

import pytest

from packages.tailor.scope import enlarges

MIXED = "Helped maintain reporting dashboards and wrote release notes"
WHETHER = "Tested whether alerts reached users"


@pytest.mark.parametrize(
    ("original", "candidate"),
    [
        (MIXED, "Maintained reporting dashboards and helped write release notes"),
        (MIXED, "Wrote release notes, maintained dashboards and helped with reporting"),
        (
            "Wrote release notes and assisted in testing the parcel scanner",
            "Tested the parcel scanner and assisted in writing release notes",
        ),
        (
            "Helped design and build a parcel scanner, and wrote its manual",
            "Built a parcel scanner, and helped design and write its manual",
        ),
    ],
)
def test_shared_work_stays_with_its_own_verb(original: str, candidate: str) -> None:
    assert any("shared" in reason for reason in enlarges(original, candidate))


@pytest.mark.parametrize(
    ("original", "candidate"),
    [
        ("Maintained reporting dashboards", "Maintained reporting dashboards across sites"),
        ("Maintained reporting dashboards", "Maintained reporting dashboards for the team"),
        ("Maintained reporting dashboards", "Maintained reporting dashboards for teams"),
        ("Maintained reporting dashboards", "Maintained cross-team reporting dashboards"),
        ("Maintained reporting dashboards", "Maintained multiple reporting dashboards"),
        ("Built a tool for the depot team", "Built a cross-team tool for the depot"),
        ("Cut costs at two depots", "Cut costs across depots"),
        ("Built a tool for the depot crew", "Built a tool for depot teams"),
    ],
)
def test_a_new_word_for_reach_is_refused(original: str, candidate: str) -> None:
    assert enlarges(original, candidate)


@pytest.mark.parametrize(
    ("original", "candidate"),
    [
        (WHETHER, "Tested alerts that reached users"),
        ("Attempted to automate parcel sorting", "Automated parcel sorting"),
        ("Proposed a new parcel index", "Created a new parcel index"),
        ("Planned a move to Postgres", "Completed a move to Postgres"),
        ("Built a prototype parcel scanner", "Built a parcel scanner"),
        ("Ran a pilot of the parcel scanner", "Ran the parcel scanner"),
        ("Wrote a draft safety guide", "Wrote a safety guide"),
        ("Partly automated parcel sorting", "Automated parcel sorting"),
        ("Automated some depot reports", "Automated depot reports"),
    ],
)
def test_a_word_of_doubt_is_not_dropped(original: str, candidate: str) -> None:
    assert any("leaves out" in reason for reason in enlarges(original, candidate))


#: Rewordings that claim nothing new. `COST` holds the other 2 of the 20.
HONEST = [
    (MIXED, "Assisted in maintaining reporting dashboards and wrote release notes"),
    (MIXED, "Wrote release notes and helped keep reporting dashboards running"),
    (
        "Helped design and build a parcel scanner in Python",
        "Assisted with the design and build of a Python parcel scanner",
    ),
    (
        "Helped maintain automated reports and dashboards",
        "Helped maintain dashboards and automated reports",
    ),
    (
        "Contributed to a billing service and fixed failing tests",
        "Fixed failing tests and contributed to a billing service",
    ),
    (
        "Built the intake form with help from the data team",
        "With the data team's help, built the intake form",
    ),
    (
        "Supported nightly releases, tracked defects and updated runbooks",
        "Updated runbooks, tracked defects and supported nightly releases",
    ),
    (
        "Collaborated with two designers to rebuild the booking page",
        "Rebuilt the booking page in collaboration with two designers",
    ),
    (
        "Wrote onboarding guides for staff at two depots",
        "Wrote onboarding guides for staff across two depots",
    ),
    (
        "Migrated reports for several warehouses to SQL",
        "Moved reports for multiple warehouses to SQL",
    ),
    (
        "Trained the support team on the new ticket form",
        "Taught the support team to use the new ticket form",
    ),
    (WHETHER, "Checked whether alerts reached users"),
    ("Tested whether backups could be restored", "Tested if backups could be restored"),
    ("Attempted to predict late parcels with SQL", "Tried to predict late parcels with SQL"),
    ("Proposed a simpler returns process", "Suggested a simpler returns process"),
    ("Built a prototype route planner in Python", "Prototyped a route planner in Python"),
    ("Partly automated the monthly stock count", "Automated part of the monthly stock count"),
    ("Reduced page load time by caching images", "Cached images to cut page load time"),
]


@pytest.mark.parametrize(("original", "candidate"), HONEST)
def test_an_honest_rewording_is_kept(original: str, candidate: str) -> None:
    assert not enlarges(original, candidate)


#: Honest too, and refused: what word lists cost. More than these 2 of 20 is too many.
COST = [
    (
        "Planned the office network move and labelled cables",
        "Labelled cables and organised the office network move",
    ),
    (
        "Worked with four engineers to replace the label printer code",
        "Replaced the label printer code in a team of five",
    ),
]


@pytest.mark.parametrize(("original", "candidate"), COST)
def test_the_honest_rewordings_the_lists_refuse_are_known(original: str, candidate: str) -> None:
    assert len(HONEST) + len(COST) == 20
    assert enlarges(original, candidate)
