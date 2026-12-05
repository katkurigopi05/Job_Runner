"""Which roles a posting's base résumé may be chosen for, from its title alone.

Owner, 2026-12-04: "if any new role appears it should pick similar or nearest
role". `nearest_roles` reads the tiers; `pick_resume` takes the first with a
base on file (tests/test_pick_resume_role.py).
"""

from __future__ import annotations

import pytest

from packages.matching.it_titles import ADJACENT_GROUPS, IT_GROUPS
from packages.matching.nearest_role import GROUP_NAMES, GROUP_ROLES, RoleTier, nearest_roles
from packages.matching.roles import ROLE_ALIASES


def _tiers(title: str) -> list[tuple[str, tuple[str, ...]]]:
    return [(tier.basis, tier.roles) for tier in nearest_roles(title)]


def test_a_known_title_leads_with_its_own_role_then_related_ones() -> None:
    assert _tiers("Senior Backend Engineer")[:3] == [
        ("title", ("backend_engineer",)),
        ("related", ("software_engineer",)),
        ("related", ("fullstack_engineer",)),
    ]


def test_a_role_with_no_base_of_its_own_names_its_neighbours() -> None:
    tiers = nearest_roles("Site Reliability Engineer")
    assert tiers[0] == RoleTier("title", ("devops_engineer",))
    assert tiers[1] == RoleTier("related", ("backend_engineer",), via="devops_engineer")


@pytest.mark.parametrize(
    ("title", "named"),
    [
        ("(USA) Staff, Data Engineer", ("data_engineer",)),
        ("Full-stack Engineer 4", ("fullstack_engineer",)),
        ("Data Analyst / Data Scientist", ("data_scientist",)),
    ],
)
def test_a_role_named_past_the_qualifiers_is_read(title: str, named: tuple[str, ...]) -> None:
    assert ("named", named) in _tiers(title)


@pytest.mark.parametrize(
    ("title", "nearest"),
    [
        ("Senior Product Manager", ("business_analyst",)),
        ("Technical Program Manager", ("business_analyst",)),
        ("Technical Support Engineer", ("solutions_engineer",)),
        ("Solutions Consultant", ("solutions_engineer",)),
        ("Senior Product Designer", ("frontend_engineer", "fullstack_engineer")),
        ("Senior Security Engineer", ("backend_engineer", "software_engineer")),
        ("Network Engineer", ("devops_engineer", "backend_engineer")),
        ("Senior SAP ABAP Developer", ("business_analyst", "software_engineer")),
        ("Quantitative Researcher", GROUP_ROLES["data_ai"]),
        ("Senior ASIC Design Engineer", ("software_engineer",)),
        ("Engineering Manager", ("software_engineer",)),
    ],
)
def test_a_title_the_table_does_not_know_takes_its_groups_nearest_roles(
    title: str, nearest: tuple[str, ...]
) -> None:
    assert _tiers(title) == [("group", nearest)]


def test_the_group_tier_repeats_no_role_an_earlier_tier_named() -> None:
    roles = [role for tier in nearest_roles("Senior Backend Engineer") for role in tier.roles]
    assert len(roles) == len(set(roles))


@pytest.mark.parametrize("title", [None, "", "   ", "Registered Nurse", "Store Manager"])
def test_a_title_outside_it_names_nothing(title: str | None) -> None:
    assert nearest_roles(title) == ()


def test_every_group_maps_to_roles_the_table_has() -> None:
    assert set(GROUP_ROLES) == set(IT_GROUPS) | set(ADJACENT_GROUPS) == set(GROUP_NAMES)
    assert {role for roles in GROUP_ROLES.values() for role in roles} <= set(ROLE_ALIASES)
