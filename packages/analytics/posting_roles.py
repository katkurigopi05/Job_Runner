"""Each posting's role, mirrored into `telemetry.posting_roles` for Grafana's Role filter.

Grafana reads only the `telemetry` schema and never a posting's title, so on
its own it cannot tell a data engineer's posting from a nurse's. `make
grafana-sync` reads the titles here, on the maintenance connection, and stores
one label per posting; the views join it and the dashboards filter on it. The
titles themselves never reach Grafana.

The label is the résumé picker's own reading of a title
(`nearest_role.nearest_roles`), so Grafana and the role résumé chosen for a
posting agree:

- the role the title is, or the one role it names past its qualifiers
  ("(USA) Staff, Data Engineer"): "Data engineer";
- else its IT group: "Other data and AI". A role the picker reaches only
  through the group is a stand-in for a missing base, not what the posting
  is, so it is not claimed;
- else "Not IT", and "No title" for an empty one.

The mirror is rebuilt whole on every sync, in one transaction: a change to the
role table relabels every posting, a deleted posting leaves no row, and
Grafana never reads a half-written mirror.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from packages.core.database_access import async_database_url
from packages.core.grafana_telemetry import TELEMETRY_SCHEMA, TelemetryProvisionError
from packages.matching.it_titles import it_group
from packages.matching.nearest_role import GROUP_NAMES, nearest_roles
from packages.matching.roles import alias_label, display_name

NOT_IT = "Not IT"
NO_TITLE = "No title"
#: Tiers that say what the posting is, rather than what stands in for it.
_OWN_ROLE_TIERS = frozenset({"title", "named"})

_MIRROR = f"{TELEMETRY_SCHEMA}.posting_roles"
_MIRROR_EXISTS = text("SELECT to_regclass(:name) IS NOT NULL")
_TITLES = text("SELECT id, title FROM public.postings")
_CLEAR = text(f"DELETE FROM {_MIRROR}")
_FILL = text(
    f"""
    INSERT INTO {_MIRROR} (posting_id, role, role_group, role_label, synced_at)
    SELECT posting_id, role, role_group, role_label, :synced_at
    FROM unnest(
        CAST(:ids AS uuid[]),
        CAST(:roles AS text[]),
        CAST(:groups AS text[]),
        CAST(:labels AS text[])
    ) AS mirrored(posting_id, role, role_group, role_label)
    """
)


@dataclass(frozen=True)
class PostingRole:
    """How Grafana files one posting."""

    label: str
    role: str | None = None
    group: str | None = None


@dataclass(frozen=True)
class PostingRolesSyncReport:
    postings: int
    labels: int
    synced_at: datetime


def role_of(title: str | None) -> PostingRole:
    """The role a posting's title names, else its IT group, else "Not IT"."""
    if not title or not title.strip():
        return PostingRole(NO_TITLE)
    group = it_group(title)
    role = _own_role(title)
    if role:
        return PostingRole(_heading(display_name(role)), role, group)
    if group:
        return PostingRole(f"Other {GROUP_NAMES[group]}", None, group)
    return PostingRole(NOT_IT)


def _own_role(title: str) -> str | None:
    tiers = nearest_roles(title)
    if not tiers or tiers[0].basis not in _OWN_ROLE_TIERS or len(tiers[0].roles) != 1:
        return None
    return tiers[0].roles[0]


def _heading(name: str) -> str:
    """ "devops engineer" reads "DevOps engineer"; "data engineer", "Data engineer"."""
    spelled = alias_label(name)
    return spelled[:1].upper() + spelled[1:]


def _labelled(rows: Iterable[tuple[object, str | None]]) -> list[tuple[object, PostingRole]]:
    pairs = list(rows)
    # Titles repeat across boards and cities; read each distinct one once.
    by_title = {title: role_of(title) for title in {title for _, title in pairs}}
    return [(posting_id, by_title[title]) for posting_id, title in pairs]


async def sync_posting_roles_on_connection(connection: AsyncConnection) -> PostingRolesSyncReport:
    """Replace `telemetry.posting_roles` with one label per posting."""
    if not await connection.scalar(_MIRROR_EXISTS, {"name": _MIRROR}):
        raise TelemetryProvisionError(f"{_MIRROR} is missing: run make grafana-setup first")
    rows = (await connection.execute(_TITLES)).all()
    labelled = _labelled((row[0], row[1]) for row in rows)
    synced_at = datetime.now(UTC)

    await connection.execute(_CLEAR)
    if labelled:
        await connection.execute(
            _FILL,
            {
                "ids": [posting_id for posting_id, _ in labelled],
                "roles": [found.role for _, found in labelled],
                "groups": [found.group for _, found in labelled],
                "labels": [found.label for _, found in labelled],
                "synced_at": synced_at,
            },
        )
    return PostingRolesSyncReport(
        postings=len(labelled),
        labels=len({found.label for _, found in labelled}),
        synced_at=synced_at,
    )


async def sync_posting_roles(database_url: str) -> PostingRolesSyncReport:
    """Connect with `database_url` and rebuild the posting-role mirror."""
    engine = create_async_engine(
        async_database_url(database_url), pool_pre_ping=True, hide_parameters=True
    )
    try:
        async with engine.begin() as connection:
            return await sync_posting_roles_on_connection(connection)
    except TelemetryProvisionError:
        raise
    except SQLAlchemyError as exc:
        raise TelemetryProvisionError(
            f"could not sync posting roles ({type(exc).__name__})"
        ) from None
    finally:
        await engine.dispose()
