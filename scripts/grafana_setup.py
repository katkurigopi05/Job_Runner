"""Provision Grafana's read-only PostgreSQL telemetry schema and sync its mirrors.

Usage:
    python -m scripts.grafana_setup              # provision schema/role + sync the mirrors
    python -m scripts.grafana_setup --sync-only  # refresh the mirrors only

The mirrors are the LLM audit/timing journals and each posting's role
(`packages/analytics/posting_roles.py`), which Grafana's Role filter reads.

Uses `MAINTENANCE_DATABASE_URL` when set (falling back to `DATABASE_URL`) so
provisioning stays aligned with `docs/DATABASE_ROLE_CUTOVER.md`. Reads
`GRAFANA_DB_USER` and `GRAFANA_DB_PASSWORD` from the process environment or the
selected `.env` file (`JOBRUNNER_ENV_FILE`), refusing to run without an explicit
password. Credentials are never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import os

from packages.analytics.posting_roles import sync_posting_roles
from packages.core.config import get_settings, settings_env_file
from packages.core.database_access import maintenance_database_url
from packages.core.grafana_telemetry import (
    DEFAULT_GRAFANA_ROLE,
    TelemetryProvisionError,
    provision_telemetry,
    sync_llm_telemetry,
)


def _env_or_file(key: str) -> str | None:
    direct = os.environ.get(key, "").strip()
    if direct:
        return direct
    env_path = settings_env_file()
    if not env_path.is_file():
        return None
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        if sep and name.strip() == key:
            cleaned = value.strip().strip('"').strip("'")
            return cleaned or None
    return None


def _grafana_role_credentials() -> tuple[str, str]:
    role = _env_or_file("GRAFANA_DB_USER") or DEFAULT_GRAFANA_ROLE
    password = _env_or_file("GRAFANA_DB_PASSWORD")
    if not password:
        raise ValueError(
            "GRAFANA_DB_PASSWORD must be set in your gitignored .env or environment "
            "before provisioning Grafana (e.g. generate one with: "
            "python3 -c 'import secrets; print(secrets.token_urlsafe(24))')."
        )
    return role, password


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sync-only",
        action="store_true",
        help="only refresh the LLM journal and posting-role mirrors in telemetry.*",
    )
    parser.add_argument(
        "--skip-sync",
        action="store_true",
        help="provision schema, views, and role without refreshing the mirrors",
    )
    args = parser.parse_args(argv)

    try:
        db_url = maintenance_database_url(get_settings().database_url)
    except ValueError as exc:
        parser.error(str(exc))

    try:
        if not args.sync_only:
            role, password = _grafana_role_credentials()
            report = asyncio.run(
                provision_telemetry(
                    db_url,
                    grafana_role=role,
                    grafana_password=password,
                )
            )
            print(
                f"telemetry ready: schema={report.schema} role={report.role} "
                f"database={report.database} views={report.views_created}"
            )
            stats_state = "enabled" if report.pg_stat_statements_enabled else "unavailable"
            grant_state = "granted" if report.pg_read_all_stats_granted else "skipped"
            print(f"pg_stat_statements={stats_state} pg_read_all_stats={grant_state}")
            if not report.pg_stat_statements_enabled:
                print(
                    "note: pg_stat_statements is not preloaded on this server; "
                    "slow-query panels will stay empty until Postgres restarts with "
                    "shared_preload_libraries=pg_stat_statements"
                )

        if not args.skip_sync:
            sync = asyncio.run(sync_llm_telemetry(db_url))
            print(
                f"llm telemetry synced: audit_events={sync.audit_events_total} "
                f"timing_events={sync.timing_events_total} "
                f"daily_remote_limit={sync.daily_remote_limit}"
            )
            roles = asyncio.run(sync_posting_roles(db_url))
            print(f"posting roles synced: postings={roles.postings} labels={roles.labels}")
    except (TelemetryProvisionError, ValueError) as exc:
        parser.error(str(exc))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
