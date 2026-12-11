"""The posting-role mirror behind Grafana's Role filter.

Grafana reads only the `telemetry` schema and never a posting's title, so a
role reaches it as a label `make grafana-sync` stores per posting. These tests
hold three things: the label is the résumé picker's own reading of the title,
the sync replaces the whole mirror, and every Search Trends panel over postings,
matches, applications or grades obeys the Role filter.
"""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

from packages.analytics import posting_roles as pr
from packages.core import grafana_telemetry as gt
from packages.core.models import Posting
from packages.matching.nearest_role import nearest_roles
from tests.conftest import REQUIRE_DB

SEARCH_TRENDS = (
    Path(__file__).resolve().parent.parent
    / "apps"
    / "grafana"
    / "provisioning"
    / "dashboards"
    / "json"
    / "search-trends.json"
)
#: Views that carry `role_label`; every panel reading one must filter on it.
ROLE_VIEWS = ("postings_facts", "matches_facts", "applications_facts", "posting_labels_facts")
ROLE_FILTER_RE = re.compile(
    r"\('__ALL__' IN \(\$\{role:sqlstring\}\) OR (\w+\.)?role_label IN \(\$\{role:sqlstring\}\)\)"
)


@pytest.mark.parametrize(
    ("title", "label", "role", "group"),
    [
        ("Senior Data Engineer", "Data engineer", "data_engineer", "data_ai"),
        ("(USA) Staff, Data Engineer", "Data engineer", "data_engineer", "data_ai"),
        ("AI Engineer", "AI / ML engineer", "machine_learning_engineer", "data_ai"),
        ("Site Reliability Engineer", "DevOps engineer", "devops_engineer", "cloud_infra"),
        (
            "Product Manager, Payments",
            "Other product and program management",
            None,
            "product_program",
        ),
        ("Security Analyst", "Other security", None, "security"),
        ("Registered Nurse", pr.NOT_IT, None, None),
        ("Mechanical Engineer", pr.NOT_IT, None, None),
        ("   ", pr.NO_TITLE, None, None),
        (None, pr.NO_TITLE, None, None),
    ],
)
def test_a_title_is_labelled_by_role_then_group(
    title: str | None, label: str, role: str | None, group: str | None
) -> None:
    assert pr.role_of(title) == pr.PostingRole(label=label, role=role, group=group)


@pytest.mark.parametrize(
    "title",
    ["Senior Data Engineer", "(USA) Staff, Data Engineer", "Software Engineer II", "AI Engineer"],
)
def test_the_role_is_the_one_the_resume_picker_reads(title: str) -> None:
    first = nearest_roles(title)[0]

    assert first.basis in {"title", "named"}
    assert pr.role_of(title).role == first.roles[0]


def test_a_role_the_picker_only_reaches_by_group_is_not_claimed() -> None:
    """The picker gives "Product Manager" the business analyst's base by group,
    which is a stand-in, not what the posting is: the label says the group."""
    assert nearest_roles("Product Manager, Payments")[0].basis == "group"

    assert pr.role_of("Product Manager, Payments").role is None


def test_every_search_trends_panel_over_a_role_view_obeys_the_role_filter() -> None:
    dashboard = json.loads(SEARCH_TRENDS.read_text(encoding="utf-8"))
    variables = {var["name"]: var for var in dashboard["templating"]["list"]}

    role = variables["role"]
    assert role["query"] == "SELECT DISTINCT role_label FROM telemetry.posting_roles ORDER BY 1"
    assert (role["multi"], role["includeAll"], role["allValue"]) == (True, True, "__ALL__")

    checked = 0
    for panel in dashboard["panels"]:
        for target in panel.get("targets", []):
            sql = target["rawSql"]
            if not any(f"telemetry.{view}" in sql for view in ROLE_VIEWS):
                continue
            assert ROLE_FILTER_RE.search(sql), f"{panel['title']!r} ignores the Role filter"
            checked += 1
    assert checked >= 15


def test_the_role_panels_exist() -> None:
    dashboard = json.loads(SEARCH_TRENDS.read_text(encoding="utf-8"))
    titles = {panel["title"] for panel in dashboard["panels"]}

    assert {"Open Postings by Role", "Your Feed by Role"} <= titles


@pytest.mark.skipif(not REQUIRE_DB, reason="requires the isolated PostgreSQL test database")
async def test_the_sync_rebuilds_the_mirror_and_the_views_carry_the_label(db_session) -> None:
    connection = await db_session.connection()
    for statement in gt._table_ddl():
        await connection.execute(text(statement))
    for statement in gt._view_ddl(pg_stat_statements_ready=False).values():
        await connection.execute(text(statement))

    async def posting(title: str) -> Posting:
        suffix = uuid.uuid4().hex
        row = Posting(
            url=f"https://example.com/jobs/{suffix[:8]}",
            title=title,
            description_raw="",
            content_hash=suffix,
        )
        db_session.add(row)
        await db_session.flush()
        return row

    engineer = await posting("Senior Data Engineer")
    nurse = await posting("Registered Nurse")

    first = await pr.sync_posting_roles_on_connection(connection)

    labels = dict(
        (
            await connection.execute(
                text("SELECT id, role_label FROM telemetry.postings_facts WHERE id = ANY(:ids)"),
                {"ids": [engineer.id, nurse.id]},
            )
        ).all()
    )
    assert labels == {engineer.id: "Data engineer", nurse.id: pr.NOT_IT}
    assert first.postings >= 2

    engineer.title = "AI Engineer"
    await db_session.delete(nurse)
    await db_session.flush()

    await pr.sync_posting_roles_on_connection(connection)

    mirrored = dict(
        (
            await connection.execute(
                text("SELECT posting_id, role_label FROM telemetry.posting_roles")
            )
        ).all()
    )
    assert mirrored[engineer.id] == "AI / ML engineer"
    assert nurse.id not in mirrored


@pytest.mark.skipif(not REQUIRE_DB, reason="requires the isolated PostgreSQL test database")
async def test_a_sync_before_setup_says_to_run_setup(db_session) -> None:
    connection = await db_session.connection()
    await connection.execute(text(f"DROP SCHEMA IF EXISTS {gt.TELEMETRY_SCHEMA} CASCADE"))

    with pytest.raises(gt.TelemetryProvisionError, match="make grafana-setup"):
        await pr.sync_posting_roles_on_connection(connection)
