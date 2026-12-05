"""The roles a posting's base résumé may be chosen for, nearest first, from its title.

The owner keeps one base résumé per role (`Resume.role`), and on 2026-12-04
asked: "if any new role appears it should pick similar or nearest role". A
title the role table knows has its own role. One it does not know still names
something, and this reads it in tiers, each tried only when no base is on file
for the one before:

1. **title**: the role the title is (`roles.canonical`).
2. **named**: a role named anywhere in it, past the qualifiers `canonical`
   stops at: "(USA) Staff, Data Engineer", "Full-stack Engineer 4".
3. **related**: the roles the table lists as related (`roles.related_to`),
   nearest first: a DevOps posting takes the backend base.
4. **group**: the nearest roles for the title's IT group
   (`it_titles.it_group`): a product manager takes the business analyst's, a
   support or implementation engineer the solutions engineer's.

Similarity cannot decide this alone. The role bases share their Skills section
and most of their projects, so a posting sits within a few thousandths of
every one of them. Measured on 171 postings with no base of their own,
similarity alone gave product and engineering managers the research
scientist's base and some SDE titles the solutions engineer's. With the tiers,
the same 171 were decided 140 by group, 17 by a named role and 14 by a related
one, none by similarity alone: product managers took the business analyst's
base, support engineers the solutions engineer's, designers the full-stack
one. Within a tier, similarity does decide (`pick_resume`), and past the last
tier the closest role base is taken.
"""

from __future__ import annotations

from dataclasses import dataclass

from packages.matching.it_titles import it_group
from packages.matching.roles import canonical, related_to, roles_in

#: The nearest of the table's roles for each IT title group, when a title
#: names no role the table knows. A group is broad, so similarity chooses
#: between the roles listed; a role with no base on file is passed over.
GROUP_ROLES: dict[str, tuple[str, ...]] = {
    "software": (
        "software_engineer",
        "backend_engineer",
        "fullstack_engineer",
        "frontend_engineer",
    ),
    "engineering": ("software_engineer",),
    "it_leadership": ("software_engineer",),
    "hardware": ("software_engineer",),
    "data_ai": ("data_scientist", "machine_learning_engineer", "data_engineer", "data_analyst"),
    "security": ("backend_engineer", "software_engineer"),
    "cloud_infra": ("devops_engineer", "backend_engineer"),
    "enterprise_apps": ("business_analyst", "software_engineer"),
    "product_program": ("business_analyst",),
    "tech_sales_consulting": ("solutions_engineer",),
    "it_support": ("solutions_engineer",),
    "ux_design": ("frontend_engineer", "fullstack_engineer"),
}

#: How each group reads in a reason.
GROUP_NAMES: dict[str, str] = {
    "software": "software",
    "engineering": "engineering",
    "it_leadership": "engineering leadership",
    "hardware": "hardware",
    "data_ai": "data and AI",
    "security": "security",
    "cloud_infra": "cloud and infrastructure",
    "enterprise_apps": "enterprise application",
    "product_program": "product and program management",
    "tech_sales_consulting": "technical sales and consulting",
    "it_support": "support and implementation",
    "ux_design": "design",
}


@dataclass(frozen=True)
class RoleTier:
    """Roles of equal standing for a posting, and why they were chosen."""

    basis: str
    roles: tuple[str, ...]
    #: The posting's own role, for "related"; its title group, for "group".
    via: str | None = None


def nearest_roles(title: str | None) -> tuple[RoleTier, ...]:
    """The tiers of roles a base may be chosen for, nearest first; empty without a title."""
    if not title or not title.strip():
        return ()
    own = canonical(title)
    named = tuple(sorted(roles_in(title) - {own}))
    tiers: list[RoleTier] = []
    if own:
        tiers.append(RoleTier("title", (own,)))
    if named:
        tiers.append(RoleTier("named", named))
    seen = {own, *named}
    for role in (own, *named):
        for neighbour in related_to(role) if role else ():
            if neighbour not in seen:
                seen.add(neighbour)
                tiers.append(RoleTier("related", (neighbour,), via=role))
    group = it_group(title)
    nearest = tuple(r for r in GROUP_ROLES.get(group or "", ()) if r not in seen)
    if nearest:
        tiers.append(RoleTier("group", nearest, via=group))
    return tuple(tiers)
