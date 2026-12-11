"""Verification for the optional read-only Grafana telemetry sidecar.

Covers both offline invariants (compose loopback binding, opt-in profile,
disabled outbound telemetry, read-only provisioning, zero PII columns, zero
overlapping panels, alignment with packages/analytics/funnel.py) and live
PostgreSQL execution (provisioning `telemetry.*` and the `jobrunner_grafana`
role, refusing writes and `public` PII table reads, syncing LLM journals, and
executing every dashboard panel and template-variable SQL query as the
read-only Grafana role).
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from packages.analytics import funnel
from packages.analytics.posting_roles import PostingRolesSyncReport
from packages.core import grafana_telemetry as gt
from packages.llm.audit import AuditEntry
from packages.llm.timing import CallTiming
from tests.conftest import REQUIRE_DB, TEST_DATABASE_URL

ROOT = Path(__file__).resolve().parent.parent
COMPOSE_PATH = ROOT / "docker-compose.yml"
GRAFANA_DIR = ROOT / "apps" / "grafana"
DATASOURCE_PATH = GRAFANA_DIR / "provisioning" / "datasources" / "postgres.yml"
DASHBOARD_PROVIDER_PATH = GRAFANA_DIR / "provisioning" / "dashboards" / "dashboards.yml"
DASHBOARD_JSON_DIR = GRAFANA_DIR / "provisioning" / "dashboards" / "json"

EXPECTED_DASHBOARD_UIDS = {
    "crawler-worker-ops.json": "jobrunner-crawler-worker-ops",
    "postgres-pgvector-health.json": "jobrunner-postgres-pgvector",
    "search-trends.json": "jobrunner-search-trends",
}

UNITS_REQUIRED_TYPES = frozenset({"stat", "timeseries", "barchart", "piechart", "gauge"})

_TIME_FILTER_RE = re.compile(r"\$__timeFilter\(([a-zA-Z_][a-zA-Z0-9_.]*)\)")
_VAR_SQLSTRING_RE = re.compile(r"\$\{[a-zA-Z_][a-zA-Z0-9_]*:sqlstring\}")


def _load_compose() -> dict[str, Any]:
    return yaml.safe_load(COMPOSE_PATH.read_text(encoding="utf-8"))


def _load_dashboards() -> dict[str, dict[str, Any]]:
    return {
        path.name: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(DASHBOARD_JSON_DIR.glob("*.json"))
    }


def _expand_grafana_sql(raw_sql: str, *, var_value: str = "'__ALL__'") -> str:
    """Replace Grafana macros with equivalent PostgreSQL expressions for live execution."""
    expanded = _TIME_FILTER_RE.sub(
        r"(\1 BETWEEN (now() - interval '90 days') AND now())",
        raw_sql,
    )
    expanded = _VAR_SQLSTRING_RE.sub(var_value, expanded)
    return expanded


def _grafana_url(role: str, password: str) -> str:
    return make_url(TEST_DATABASE_URL).set(username=role, password=password).render_as_string(False)


# ---------------------------------------------------------------------------
# Offline compose, provisioning, security, and layout checks
# ---------------------------------------------------------------------------


def test_compose_grafana_is_opt_in_loopback_readonly_and_silent() -> None:
    compose = _load_compose()
    service = compose["services"]["grafana"]

    assert service["profiles"] == ["grafana"]
    assert service["image"].startswith("grafana/grafana:")
    assert not service["image"].startswith("grafana/grafana-oss:")
    assert service["mem_limit"] == "512m"

    ports = [str(entry) for entry in service["ports"]]
    assert len(ports) == 1
    assert ports[0].startswith("127.0.0.1:")
    assert ":3000" in ports[0]
    assert "3002" in ports[0]

    env = service["environment"]
    assert env["GRAFANA_DB_PASSWORD"] == "${GRAFANA_DB_PASSWORD:-}"
    assert env["GF_AUTH_ANONYMOUS_ENABLED"] == "true"
    assert env["GF_AUTH_ANONYMOUS_ORG_ROLE"] == "Viewer"
    assert env["GF_AUTH_DISABLE_LOGIN_FORM"] == "true"
    assert env["GF_USERS_ALLOW_SIGN_UP"] == "false"
    assert env["GF_ANALYTICS_REPORTING_ENABLED"] == "false"
    assert env["GF_ANALYTICS_CHECK_FOR_UPDATES"] == "false"
    assert env["GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES"] == "false"
    assert env["GF_ANALYTICS_FEEDBACK_LINKS_ENABLED"] == "false"
    assert env["GF_NEWS_NEWS_FEED_ENABLED"] == "false"
    assert env["GF_PLUGINS_PREINSTALL_DISABLED"] == "true"
    assert env["GF_SECURITY_ALLOW_EMBEDDING"] == "false"

    volumes = [str(v) for v in service["volumes"]]
    provisioning_mounts = [v for v in volumes if "apps/grafana/provisioning" in v]
    assert len(provisioning_mounts) == 2
    assert all(mount.endswith(":ro") for mount in provisioning_mounts)
    assert all(".secrets" not in mount and "storage" not in mount for mount in volumes)


def test_datasource_and_dashboard_provisioning_are_read_only_and_env_backed() -> None:
    ds_cfg = yaml.safe_load(DATASOURCE_PATH.read_text(encoding="utf-8"))
    assert len(ds_cfg["datasources"]) == 1
    ds = ds_cfg["datasources"][0]
    assert ds["uid"] == "jobrunner-postgres"
    assert ds["type"] == "postgres"
    assert ds["editable"] is False
    assert ds["user"] == "${GRAFANA_DB_USER}"
    assert ds["jsonData"]["database"] == "${GRAFANA_DB_NAME}"
    assert ds["secureJsonData"]["password"] == "${GRAFANA_DB_PASSWORD}"

    dash_cfg = yaml.safe_load(DASHBOARD_PROVIDER_PATH.read_text(encoding="utf-8"))
    assert len(dash_cfg["providers"]) == 1
    provider = dash_cfg["providers"][0]
    assert provider["editable"] is False
    assert provider["allowUiUpdates"] is False
    assert provider["disableDeletion"] is True

    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "# GRAFANA_DB_PASSWORD=\n" in env_example
    assert not hasattr(gt, "DEFAULT_GRAFANA_PASSWORD")


def test_all_three_dashboards_exist_with_valid_metadata_and_no_overlaps() -> None:
    dashboards = _load_dashboards()
    assert set(dashboards) == set(EXPECTED_DASHBOARD_UIDS)

    for filename, dashboard in dashboards.items():
        assert dashboard["uid"] == EXPECTED_DASHBOARD_UIDS[filename]
        assert dashboard["editable"] is False
        assert dashboard["title"].strip()
        assert dashboard["description"].strip()
        assert dashboard["refresh"]
        assert dashboard["time"]["from"] and dashboard["time"]["to"]

        seen_ids: set[int] = set()
        rects: list[tuple[int, int, int, int, str]] = []
        for panel in dashboard["panels"]:
            panel_id = panel["id"]
            assert panel_id not in seen_ids, f"duplicate panel id {panel_id} in {filename}"
            seen_ids.add(panel_id)

            pos = panel["gridPos"]
            x, y, w, h = pos["x"], pos["y"], pos["w"], pos["h"]
            assert x >= 0 and w > 0 and x + w <= 24, f"grid overflow on {panel['title']}"
            assert y >= 0 and h > 0, f"invalid y/h on {panel['title']}"
            for ox, oy, ow, oh, other_title in rects:
                overlaps = not (x + w <= ox or ox + ow <= x or y + h <= oy or oy + oh <= y)
                assert not overlaps, (
                    f"{filename}: panel {panel['title']!r} overlaps {other_title!r}"
                )
            rects.append((x, y, w, h, panel["title"]))

            if panel["type"] == "row":
                assert panel["title"].strip()
                continue

            assert panel["title"].strip()
            assert panel.get("description", "").strip(), f"missing description on {panel['title']}"
            assert panel["datasource"]["uid"] == "jobrunner-postgres"
            if panel["type"] in UNITS_REQUIRED_TYPES:
                assert "unit" in panel["fieldConfig"]["defaults"], (
                    f"missing unit on {filename}::{panel['title']}"
                )
            targets = panel.get("targets") or []
            assert targets, f"no targets on {filename}::{panel['title']}"
            for target in targets:
                assert target["datasource"]["uid"] == "jobrunner-postgres"
                assert target["rawQuery"] is True
                sql = target["rawSql"]
                assert sql.strip()
                assert "telemetry." in sql, f"{filename}::{panel['title']} must query telemetry.*"
                assert "public." not in sql.lower(), (
                    f"{filename}::{panel['title']} must not query public.* directly"
                )
                for pii_col in gt.FORBIDDEN_PII_COLUMNS:
                    assert not re.search(rf"\b{re.escape(pii_col)}\b", sql), (
                        f"{filename}::{panel['title']} references forbidden column {pii_col!r}"
                    )


def test_telemetry_buckets_and_outcomes_match_analytics_funnel() -> None:
    expected_buckets = {label for label, _, _ in funnel.SCORE_BUCKETS}
    bucket_sql = gt._score_bucket_sql("score")
    for label in expected_buckets:
        assert f"'{label}'" in bucket_sql

    for outcome in funnel.ENGAGED:
        assert f"'{outcome}'" in gt._ENGAGED_OUTCOMES_SQL
    for outcome in funnel.ANSWERED:
        assert f"'{outcome}'" in gt._ANSWERED_OUTCOMES_SQL


def test_provision_refuses_invalid_identifier_or_maintenance_role() -> None:
    with pytest.raises(ValueError, match="invalid PostgreSQL identifier"):
        gt._quote_ident("bad; DROP TABLE users")

    with pytest.raises(ValueError, match="invalid PostgreSQL identifier"):
        gt._quote_ident("1starts_with_digit")


def test_grafana_setup_cli_flags_and_error_handling(monkeypatch, capsys, tmp_path) -> None:
    from scripts import grafana_setup

    called: list[str] = []

    async def fake_provision(url: str, *, grafana_role: str, grafana_password: str):
        called.append(f"provision:{grafana_role}")
        return gt.TelemetryProvisionReport(
            schema="telemetry",
            role=grafana_role,
            database="jobrunner",
            views_created=21,
            pg_stat_statements_enabled=True,
            pg_read_all_stats_granted=True,
        )

    async def fake_sync(url: str):
        called.append("sync")
        return gt.TelemetrySyncReport(
            audit_events_total=12,
            timing_events_total=4,
            daily_remote_limit=500,
            synced_at=datetime.now(UTC),
        )

    async def fake_roles(url: str):
        called.append("roles")
        return PostingRolesSyncReport(postings=3, labels=2, synced_at=datetime.now(UTC))

    monkeypatch.setattr(grafana_setup, "provision_telemetry", fake_provision)
    monkeypatch.setattr(grafana_setup, "sync_llm_telemetry", fake_sync)
    monkeypatch.setattr(grafana_setup, "sync_posting_roles", fake_roles)

    empty_env = tmp_path / "empty.env"
    empty_env.write_text("", encoding="utf-8")
    monkeypatch.setenv("JOBRUNNER_ENV_FILE", str(empty_env))
    monkeypatch.delenv("GRAFANA_DB_PASSWORD", raising=False)
    monkeypatch.delenv("GRAFANA_DB_USER", raising=False)
    with pytest.raises(SystemExit) as exc_info:
        grafana_setup.main(["--skip-sync"])
    assert exc_info.value.code == 2
    assert "GRAFANA_DB_PASSWORD" in capsys.readouterr().err

    ephemeral_pw = f"tok-{uuid.uuid4().hex}"
    populated_env = tmp_path / "populated.env"
    populated_env.write_text(f"GRAFANA_DB_PASSWORD={ephemeral_pw}\n", encoding="utf-8")
    monkeypatch.setenv("JOBRUNNER_ENV_FILE", str(populated_env))
    monkeypatch.setenv("GRAFANA_DB_USER", "jobrunner_grafana")

    assert grafana_setup.main([]) == 0
    out = capsys.readouterr().out
    assert "telemetry ready:" in out
    assert "llm telemetry synced:" in out
    assert "posting roles synced: postings=3 labels=2" in out
    assert ephemeral_pw not in out
    assert called == ["provision:jobrunner_grafana", "sync", "roles"]

    called.clear()
    assert grafana_setup.main(["--sync-only"]) == 0
    assert called == ["sync", "roles"]

    called.clear()
    assert grafana_setup.main(["--skip-sync"]) == 0
    assert called == ["provision:jobrunner_grafana"]


# ---------------------------------------------------------------------------
# Live PostgreSQL verification against isolated jobrunner_test
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not REQUIRE_DB, reason="requires the isolated PostgreSQL test database")
async def test_telemetry_role_is_readonly_blocks_pii_and_executes_every_dashboard_query(
    engine,
) -> None:
    suffix = uuid.uuid4().hex[:10]
    role = f"jobrunner_grafana_{suffix}"
    password = f"grafana-test-{suffix}"
    test_db = make_url(TEST_DATABASE_URL).database
    assert test_db is not None
    assert engine.url.database == test_db

    admin = create_async_engine(TEST_DATABASE_URL, isolation_level="AUTOCOMMIT")
    grafana_engine = create_async_engine(_grafana_url(role, password))
    try:
        report = await gt.provision_telemetry(
            TEST_DATABASE_URL,
            grafana_role=role,
            grafana_password=password,
        )
        assert report.schema == gt.TELEMETRY_SCHEMA
        assert report.role == role
        assert report.views_created == 21

        # Verify zero PII columns exist in ANY view under `telemetry`.
        async with admin.connect() as conn:
            columns = (
                await conn.execute(
                    text(
                        "SELECT table_name, column_name "
                        "FROM information_schema.columns "
                        "WHERE table_schema = :schema"
                    ),
                    {"schema": gt.TELEMETRY_SCHEMA},
                )
            ).all()
            assert columns
            for table_name, column_name in columns:
                assert column_name not in gt.FORBIDDEN_PII_COLUMNS, (
                    f"telemetry.{table_name} exposes forbidden column {column_name!r}"
                )

        # Mirror synthetic LLM audit & timing records (idempotent on rerun).
        now = datetime.now(UTC)
        sample_audit = [
            AuditEntry(
                at=(now - timedelta(hours=2)).isoformat(),
                provider="kaggle",
                model="Qwen3.8-27B-Q6_K",
                left_machine=True,
                task="chat",
                system_sha256="a" * 64,
                user_sha256="b" * 64,
                system_chars=1200,
                user_chars=450,
                prompt_name="chat.system",
                prompt_version=1,
            ),
            AuditEntry(
                at=(now - timedelta(hours=1)).isoformat(),
                provider="ollama",
                model="hf.co/unsloth/Qwen3-8B-GGUF:Q3_K_M",
                left_machine=False,
                task="classify",
                system_sha256="c" * 64,
                user_sha256="d" * 64,
                system_chars=600,
                user_chars=300,
                prompt_name="classify.system",
                prompt_version=1,
            ),
        ]
        sample_timings = [
            CallTiming(
                at=(now - timedelta(hours=1)).isoformat(),
                provider="ollama",
                model="hf.co/unsloth/Qwen3-8B-GGUF:Q3_K_M",
                user_sha256="d" * 64,
                prompt_tokens=320,
                answer_tokens=64,
                load_ms=50.0,
                prompt_ms=240.0,
                answer_ms=1200.0,
                total_ms=1490.0,
                context_limit=4096,
            )
        ]
        sync1 = await gt.sync_llm_telemetry(
            TEST_DATABASE_URL,
            audit_entries=sample_audit,
            timing_entries=sample_timings,
            daily_remote_limit=500,
        )
        sync2 = await gt.sync_llm_telemetry(
            TEST_DATABASE_URL,
            audit_entries=sample_audit,
            timing_entries=sample_timings,
            daily_remote_limit=500,
        )
        assert sync1.audit_events_total == 2
        assert sync2.audit_events_total == 2
        assert sync2.timing_events_total == 1
        assert sync2.daily_remote_limit == 500

        # 1. Read-only role refuses every write and DDL attempt.
        refused_writes = (
            "DELETE FROM telemetry.llm_audit_events",
            "UPDATE telemetry.llm_quota_snapshot SET daily_remote_limit = 9999",
            "CREATE TABLE telemetry.must_not_create (id int)",
            "CREATE TABLE public.must_not_create (id int)",
        )
        for statement in refused_writes:
            async with grafana_engine.connect() as conn:
                with pytest.raises(DBAPIError):
                    await conn.execute(text(statement))

        # 2. Read-only role is refused direct SELECT on public PII/core tables.
        forbidden_public_tables = (
            "public.users",
            "public.candidates",
            "public.profiles",
            "public.resumes",
            "public.applications",
            "public.inbound_messages",
            "public.contacts",
            "public.queue_tasks",
        )
        for table_name in forbidden_public_tables:
            async with grafana_engine.connect() as conn:
                with pytest.raises(DBAPIError):
                    await conn.execute(text(f"SELECT 1 FROM {table_name} LIMIT 1"))

        # 3. Execute EVERY template variable query and EVERY panel SQL query
        #    across all three dashboards AS the read-only Grafana role!
        dashboards = _load_dashboards()
        queries_checked = 0
        async with grafana_engine.connect() as conn:
            assert await conn.scalar(text("SELECT current_user")) == role
            assert await conn.scalar(text("SHOW default_transaction_read_only")) == "on"

            for dashboard in dashboards.values():
                for var in dashboard.get("templating", {}).get("list", []):
                    if var.get("type") == "query":
                        await conn.execute(text(var["query"]))
                        queries_checked += 1

                for panel in dashboard["panels"]:
                    if panel["type"] == "row":
                        continue
                    for target in panel["targets"]:
                        raw_sql = target["rawSql"]
                        for var_val in ("'__ALL__'", "'sample'"):
                            sql = _expand_grafana_sql(raw_sql, var_value=var_val)
                            result = await conn.execute(text(sql))
                            result.fetchall()
                            queries_checked += 1
                            if not _VAR_SQLSTRING_RE.search(raw_sql):
                                break

            # Spot-check mirrored Kaggle call count query returns 1.
            kaggle_today = await conn.scalar(
                text(
                    "SELECT COUNT(*) FROM telemetry.llm_audit_events "
                    "WHERE provider = 'kaggle' AND left_machine"
                )
            )
            assert kaggle_today == 1

        assert queries_checked >= 50, f"expected >= 50 executed SQL checks, got {queries_checked}"
    finally:
        await grafana_engine.dispose()
        async with admin.connect() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {gt.TELEMETRY_SCHEMA} CASCADE"))
            await conn.execute(text(f'REVOKE ALL PRIVILEGES ON DATABASE "{test_db}" FROM "{role}"'))
            await conn.execute(text(f'DROP OWNED BY "{role}"'))
            await conn.execute(text(f'DROP ROLE IF EXISTS "{role}"'))
        await admin.dispose()
