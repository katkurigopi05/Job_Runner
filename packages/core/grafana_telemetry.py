"""Read-only PostgreSQL telemetry schema, role, and LLM journal mirror for Grafana.

Grafana runs as an optional localhost sidecar (`docker compose --profile grafana up -d`).
Rather than handing Grafana the application superuser or exposing PII tables directly,
this module provisions:

- a dedicated `telemetry` schema (outside Alembic's `public` target metadata),
- curated read-only views over operational, database, and search-trend tables that
  strictly omit PII and secret columns (CLAUDE.md §2.7, §2.8, §10),
- disposable derived mirror tables for `packages/llm/audit.py` and
  `packages/llm/timing.py` metadata (no prompt or résumé text), and
- a least-privilege login role (`jobrunner_grafana` by default) with
  `default_transaction_read_only = on`, a 15-second statement timeout, and zero
  `SELECT` privileges on `public` tables.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

from packages.core.config import get_settings
from packages.core.database_access import async_database_url
from packages.core.enums import Classification, Outcome
from packages.core.heartbeat import STALE_AFTER_S
from packages.llm import audit, timing

TELEMETRY_SCHEMA = "telemetry"
DEFAULT_GRAFANA_ROLE = "jobrunner_grafana"
GRAFANA_STATEMENT_TIMEOUT = "15s"
#: A posting's `role_label` before `make grafana-sync` has filed it
#: (`packages/analytics/posting_roles.py` fills `telemetry.posting_roles`).
UNSYNCED_ROLE_LABEL = "Not synced yet"

#: PII, secret, and free-text columns that must never appear in `telemetry` views.
FORBIDDEN_PII_COLUMNS: frozenset[str] = frozenset(
    {
        "email",
        "managed_alias",
        "phone",
        "work_auth",
        "secrets_ref",
        "links_json",
        "salary_expectation",
        "answers_kv_json",
        "citizenship_status",
        "parsed_json",
        "storage_ref",
        "description_raw",
        "review_json",
        "receipt_json",
        "submission_sources",
        "cover_letter_ref",
        "from_addr",
        "subject",
        "body",
        "message_id",
        "notes",
        "decision_note",
        "payload_json",
        "findings",
    }
)

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")

_ENGAGED_OUTCOMES_SQL = ", ".join(
    f"'{outcome.value}'"
    for outcome in (
        Outcome.INTERVIEW,
        Outcome.OFFER,
        Outcome.INFO_REQUESTED,
        Outcome.ASSESSMENT,
    )
)
_ANSWERED_OUTCOMES_SQL = ", ".join(
    f"'{outcome.value}'"
    for outcome in (
        Outcome.INTERVIEW,
        Outcome.OFFER,
        Outcome.INFO_REQUESTED,
        Outcome.ASSESSMENT,
        Outcome.REJECTED,
    )
)
_ENGAGING_CLASSIFICATIONS_SQL = ", ".join(
    f"'{classification.value}'"
    for classification in (
        Classification.INTERVIEW,
        Classification.OFFER,
        Classification.INFO_REQUEST,
        Classification.ASSESSMENT,
    )
)


class TelemetryProvisionError(RuntimeError):
    """Telemetry schema, role, or mirror provisioning failed safely."""


@dataclass(frozen=True)
class TelemetryProvisionReport:
    schema: str
    role: str
    database: str
    views_created: int
    pg_stat_statements_enabled: bool
    pg_read_all_stats_granted: bool


@dataclass(frozen=True)
class TelemetrySyncReport:
    audit_events_total: int
    timing_events_total: int
    daily_remote_limit: int
    synced_at: datetime


def _quote_ident(name: str) -> str:
    if not _IDENTIFIER_RE.match(name):
        raise ValueError(f"invalid PostgreSQL identifier: {name!r}")
    return '"' + name.replace('"', '""') + '"'


def _table_ddl() -> tuple[str, ...]:
    return (
        f"CREATE SCHEMA IF NOT EXISTS {TELEMETRY_SCHEMA}",
        f"""
        CREATE TABLE IF NOT EXISTS {TELEMETRY_SCHEMA}.llm_audit_events (
            event_key VARCHAR(64) PRIMARY KEY,
            at TIMESTAMPTZ NOT NULL,
            provider VARCHAR(64) NOT NULL,
            model VARCHAR(200),
            left_machine BOOLEAN NOT NULL,
            task VARCHAR(80) NOT NULL,
            prompt_name VARCHAR(120),
            prompt_version INTEGER,
            user_chars INTEGER NOT NULL,
            system_chars INTEGER NOT NULL,
            trace_id VARCHAR(64),
            task_id VARCHAR(64)
        )
        """,
        f"""
        CREATE INDEX IF NOT EXISTS ix_telemetry_llm_audit_events_at
        ON {TELEMETRY_SCHEMA}.llm_audit_events (at DESC)
        """,
        f"""
        CREATE INDEX IF NOT EXISTS ix_telemetry_llm_audit_events_provider_at
        ON {TELEMETRY_SCHEMA}.llm_audit_events (provider, at DESC)
        """,
        f"""
        CREATE TABLE IF NOT EXISTS {TELEMETRY_SCHEMA}.llm_call_timings (
            event_key VARCHAR(64) PRIMARY KEY,
            at TIMESTAMPTZ NOT NULL,
            provider VARCHAR(64) NOT NULL,
            model VARCHAR(200),
            prompt_tokens INTEGER,
            answer_tokens INTEGER,
            load_ms DOUBLE PRECISION,
            prompt_ms DOUBLE PRECISION,
            answer_ms DOUBLE PRECISION,
            total_ms DOUBLE PRECISION,
            before_first_token_ms DOUBLE PRECISION,
            answer_tokens_per_s DOUBLE PRECISION,
            context_limit INTEGER,
            context_full BOOLEAN NOT NULL DEFAULT FALSE,
            trace_id VARCHAR(64),
            task_id VARCHAR(64)
        )
        """,
        f"""
        CREATE INDEX IF NOT EXISTS ix_telemetry_llm_call_timings_at
        ON {TELEMETRY_SCHEMA}.llm_call_timings (at DESC)
        """,
        f"""
        CREATE TABLE IF NOT EXISTS {TELEMETRY_SCHEMA}.llm_quota_snapshot (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            daily_remote_limit INTEGER NOT NULL,
            synced_at TIMESTAMPTZ NOT NULL
        )
        """,
        # One label per posting, rebuilt by `make grafana-sync` from titles
        # Grafana never sees (packages/analytics/posting_roles.py).
        f"""
        CREATE TABLE IF NOT EXISTS {TELEMETRY_SCHEMA}.posting_roles (
            posting_id UUID PRIMARY KEY,
            role VARCHAR(80),
            role_group VARCHAR(80),
            role_label VARCHAR(120) NOT NULL,
            synced_at TIMESTAMPTZ NOT NULL
        )
        """,
        f"""
        CREATE INDEX IF NOT EXISTS ix_telemetry_posting_roles_label
        ON {TELEMETRY_SCHEMA}.posting_roles (role_label)
        """,
    )


def _score_bucket_sql(column: str) -> str:
    return (
        f"CASE "
        f"WHEN {column} IS NULL THEN 'unscored' "
        f"WHEN {column} < 0.50 THEN '0.00–0.50' "
        f"WHEN {column} < 0.65 THEN '0.50–0.65' "
        f"WHEN {column} < 0.80 THEN '0.65–0.80' "
        f"ELSE '0.80–1.00' END"
    )


def _view_ddl(*, pg_stat_statements_ready: bool) -> dict[str, str]:
    slow_queries_sql = (
        f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.pg_slow_queries AS
        SELECT
            s.queryid::text AS query_id,
            s.calls,
            s.total_exec_time AS total_exec_ms,
            s.mean_exec_time AS mean_exec_ms,
            s.max_exec_time AS max_exec_ms,
            s.rows,
            s.shared_blks_hit,
            s.shared_blks_read,
            CASE
                WHEN (s.shared_blks_hit + s.shared_blks_read) > 0
                THEN s.shared_blks_hit::double precision
                    / (s.shared_blks_hit + s.shared_blks_read)
                ELSE NULL
            END AS cache_hit_ratio,
            s.temp_blks_written,
            left(regexp_replace(s.query, E'\\\\s+', ' ', 'g'), 240) AS query_preview
        FROM public.pg_stat_statements s
        JOIN pg_database d ON d.oid = s.dbid
        WHERE d.datname = current_database()
        """
        if pg_stat_statements_ready
        else f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.pg_slow_queries AS
        SELECT
            NULL::text AS query_id,
            NULL::bigint AS calls,
            NULL::double precision AS total_exec_ms,
            NULL::double precision AS mean_exec_ms,
            NULL::double precision AS max_exec_ms,
            NULL::bigint AS rows,
            NULL::bigint AS shared_blks_hit,
            NULL::bigint AS shared_blks_read,
            NULL::double precision AS cache_hit_ratio,
            NULL::bigint AS temp_blks_written,
            NULL::text AS query_preview
        WHERE FALSE
        """
    )

    return {
        "queue_tasks": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.queue_tasks AS
        SELECT
            qt.id,
            qt.kind,
            qt.status,
            qt.attempts,
            qt.run_after,
            qt.locked_at,
            qt.locked_by,
            qt.lease_expires_at,
            qt.created_at,
            qt.finished_at,
            COALESCE(qt.finished_at, qt.created_at) AS activity_at,
            CASE
                WHEN qt.finished_at IS NOT NULL AND qt.locked_at IS NOT NULL
                THEN GREATEST(EXTRACT(EPOCH FROM (qt.finished_at - qt.locked_at)), 0.0)
                ELSE NULL
            END AS duration_seconds,
            (
                qt.status = 'running'
                AND qt.lease_expires_at IS NOT NULL
                AND qt.lease_expires_at < now()
            ) AS is_lease_expired,
            left(regexp_replace(COALESCE(qt.last_error, ''), E'\\\\s+', ' ', 'g'), 180)
                AS error_summary
        FROM public.queue_tasks qt
        """,
        "worker_heartbeats": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.worker_heartbeats AS
        SELECT
            wh.worker_id,
            wh.hostname,
            wh.pid,
            wh.started_at,
            wh.last_seen_at,
            wh.current_task_kind,
            wh.tasks_completed,
            wh.last_error_kind,
            wh.stopped_at,
            GREATEST(EXTRACT(EPOCH FROM (now() - wh.last_seen_at)), 0.0) AS seconds_since_seen,
            CASE
                WHEN wh.stopped_at IS NOT NULL AND wh.stopped_at >= wh.last_seen_at THEN 'stopped'
                WHEN EXTRACT(EPOCH FROM (now() - wh.last_seen_at)) > {STALE_AFTER_S} THEN 'stale'
                ELSE 'alive'
            END AS state
        FROM public.worker_heartbeats wh
        """,
        "crawler_host_budgets": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.crawler_host_budgets AS
        SELECT
            hb.host,
            hb.next_allowed_at,
            hb.delay_seconds,
            hb.requests,
            hb.waited_seconds,
            hb.network_seconds,
            CASE
                WHEN hb.requests > 0 THEN (hb.network_seconds / hb.requests) * 1000.0
                ELSE NULL
            END AS avg_network_ms,
            CASE
                WHEN (hb.waited_seconds + hb.network_seconds) > 0
                THEN hb.waited_seconds / (hb.waited_seconds + hb.network_seconds)
                ELSE NULL
            END AS wait_share,
            hb.updated_at
        FROM public.crawler_host_budgets hb
        """,
        "crawler_request_budgets": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.crawler_request_budgets AS
        SELECT
            rb.id,
            rb.window_started_at,
            rb.requests
        FROM public.crawler_request_budgets rb
        """,
        "crawl_runs": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.crawl_runs AS
        SELECT
            cr.id,
            cr.trigger,
            cr.status,
            cr.started_at,
            cr.finished_at,
            CASE
                WHEN cr.finished_at IS NOT NULL
                THEN GREATEST(EXTRACT(EPOCH FROM (cr.finished_at - cr.started_at)), 0.0)
                ELSE NULL
            END AS duration_seconds,
            cr.companies_total,
            cr.companies_fetched,
            cr.companies_skipped,
            cr.companies_failed,
            cr.postings_new,
            cr.postings_updated,
            cr.postings_closed,
            jsonb_array_length(cr.suspect_companies) AS suspect_count
        FROM public.crawl_runs cr
        """,
        "company_crawl_health": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.company_crawl_health AS
        SELECT
            c.id AS company_id,
            c.name AS company_name,
            COALESCE(c.ats_type, 'unknown') AS ats_type,
            c.source_status,
            ccs.next_due_at,
            ccs.last_attempt_at,
            ccs.last_success_at,
            ccs.consecutive_failures,
            ccs.last_status,
            left(regexp_replace(COALESCE(ccs.last_error, ''), E'\\\\s+', ' ', 'g'), 180)
                AS error_summary,
            ccs.discovery_attempts,
            CASE
                WHEN ccs.consecutive_failures > 0 AND ccs.last_success_at IS NOT NULL
                THEN GREATEST(EXTRACT(EPOCH FROM (now() - ccs.last_success_at)) / 3600.0, 0.0)
                ELSE NULL
            END AS failing_hours
        FROM public.company_crawl_states ccs
        JOIN public.companies c ON c.id = ccs.company_id
        """,
        "company_issues": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.company_issues AS
        SELECT
            ci.id,
            ci.company_id,
            c.name AS company_name,
            COALESCE(c.ats_type, 'unknown') AS ats_type,
            ci.stage,
            ci.category,
            ci.status,
            ci.times_noted,
            ci.noted_at,
            ci.last_noted_at,
            ci.queued_at,
            ci.deep_dived_at,
            ci.diagnosis,
            ci.fix,
            ci.resolved_at,
            ci.resolved_by
        FROM public.company_issues ci
        JOIN public.companies c ON c.id = ci.company_id
        """,
        "pg_database_stats": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.pg_database_stats AS
        SELECT
            d.datname,
            pg_database_size(d.datname) AS db_size_bytes,
            d.numbackends,
            d.xact_commit,
            d.xact_rollback,
            d.blks_read,
            d.blks_hit,
            CASE
                WHEN (d.blks_hit + d.blks_read) > 0
                THEN d.blks_hit::double precision / (d.blks_hit + d.blks_read)
                ELSE NULL
            END AS cache_hit_ratio,
            d.tup_returned,
            d.tup_fetched,
            d.tup_inserted,
            d.tup_updated,
            d.tup_deleted,
            d.conflicts,
            d.deadlocks,
            d.temp_files,
            d.temp_bytes,
            d.stats_reset
        FROM pg_stat_database d
        WHERE d.datname = current_database()
        """,
        "pg_connections": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.pg_connections AS
        SELECT
            COALESCE(a.state, 'background') AS state,
            COALESCE(a.wait_event_type, 'none') AS wait_event_type,
            COALESCE(a.wait_event, 'none') AS wait_event,
            a.backend_type,
            COUNT(*)::bigint AS connection_count,
            MAX(
                CASE
                    WHEN a.xact_start IS NOT NULL
                    THEN GREATEST(EXTRACT(EPOCH FROM (now() - a.xact_start)), 0.0)
                    ELSE 0.0
                END
            ) AS longest_tx_seconds,
            MAX(
                CASE
                    WHEN a.query_start IS NOT NULL AND a.state = 'active'
                    THEN GREATEST(EXTRACT(EPOCH FROM (now() - a.query_start)), 0.0)
                    ELSE 0.0
                END
            ) AS longest_query_seconds
        FROM pg_stat_activity a
        WHERE a.datname = current_database()
        GROUP BY 1, 2, 3, 4
        """,
        "pg_table_storage": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.pg_table_storage AS
        SELECT
            st.relname::text AS table_name,
            pg_total_relation_size(st.relid) AS total_bytes,
            pg_relation_size(st.relid) AS heap_bytes,
            GREATEST(pg_table_size(st.relid) - pg_relation_size(st.relid), 0) AS toast_bytes,
            pg_indexes_size(st.relid) AS index_bytes,
            st.n_live_tup AS live_tuples,
            st.n_dead_tup AS dead_tuples,
            CASE
                WHEN (st.n_live_tup + st.n_dead_tup) > 0
                THEN st.n_dead_tup::double precision / (st.n_live_tup + st.n_dead_tup)
                ELSE 0.0
            END AS dead_tuple_ratio,
            st.seq_scan,
            st.idx_scan,
            CASE
                WHEN (st.seq_scan + st.idx_scan) > 0
                THEN st.idx_scan::double precision / (st.seq_scan + st.idx_scan)
                ELSE NULL
            END AS index_scan_ratio,
            st.last_vacuum,
            st.last_autovacuum,
            st.last_analyze,
            st.last_autoanalyze,
            (
                st.relname IN (
                    'postings',
                    'posting_chunks',
                    'posting_chunk_vectors',
                    'interview_vectors'
                )
            ) AS is_vector_table
        FROM pg_stat_user_tables st
        WHERE st.schemaname = 'public'
        """,
        "pg_index_usage": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.pg_index_usage AS
        SELECT
            ui.relname::text AS table_name,
            ui.indexrelname::text AS index_name,
            am.amname::text AS access_method,
            pg_relation_size(ui.indexrelid) AS index_bytes,
            ui.idx_scan,
            ui.idx_tup_read,
            ui.idx_tup_fetch
        FROM pg_stat_user_indexes ui
        JOIN pg_class ic ON ic.oid = ui.indexrelid
        JOIN pg_am am ON am.oid = ic.relam
        WHERE ui.schemaname = 'public'
        """,
        "pg_slow_queries": slow_queries_sql,
        "vector_corpus_summary": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.vector_corpus_summary AS
        SELECT
            (SELECT COUNT(*) FROM public.postings) AS postings_total,
            (SELECT COUNT(*) FROM public.postings WHERE closed_at IS NULL) AS postings_open,
            (
                SELECT COUNT(*)
                FROM public.postings
                WHERE closed_at IS NULL AND description_embedding IS NOT NULL
            ) AS open_postings_embedded,
            (
                SELECT COUNT(DISTINCT pc.posting_id)
                FROM public.posting_chunks pc
                JOIN public.postings p ON p.id = pc.posting_id
                WHERE p.closed_at IS NULL
            ) AS open_postings_chunked,
            (
                SELECT COUNT(DISTINCT pc.posting_id)
                FROM public.posting_chunks pc
                JOIN public.posting_chunk_vectors pcv ON pcv.chunk_id = pc.id
                JOIN public.postings p ON p.id = pc.posting_id
                WHERE p.closed_at IS NULL
            ) AS open_postings_chunk_vectorized,
            (SELECT COUNT(*) FROM public.posting_chunks) AS posting_chunks_total,
            (SELECT COUNT(*) FROM public.posting_chunk_vectors) AS posting_chunk_vectors_total,
            (SELECT COUNT(*) FROM public.interview_vectors) AS interview_vectors_total
        """,
        "chunk_vector_growth": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.chunk_vector_growth AS
        SELECT
            pcv.chunk_id,
            pcv.embedding_model,
            pcv.created_at
        FROM public.posting_chunk_vectors pcv
        """,
        "postings_facts": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.postings_facts AS
        SELECT
            p.id,
            p.company_id,
            COALESCE(c.name, 'unknown') AS company_name,
            COALESCE(p.ats_type, c.ats_type, 'unknown') AS ats_type,
            p.country_code,
            p.state_code,
            p.is_remote,
            p.embedding_model,
            (p.description_raw IS NOT NULL AND length(p.description_raw) > 0) AS has_description,
            (p.description_embedding IS NOT NULL) AS has_embedding,
            (p.requirements_version IS NOT NULL) AS has_requirements,
            p.salary_min,
            p.salary_max,
            p.salary_currency,
            p.salary_period,
            p.published_at,
            p.first_seen_at,
            p.last_seen_at,
            p.closed_at,
            CASE
                WHEN p.published_at IS NOT NULL AND p.first_seen_at >= p.published_at
                THEN EXTRACT(EPOCH FROM (p.first_seen_at - p.published_at)) / 3600.0
                ELSE NULL
            END AS ingest_lag_hours,
            COALESCE(rl.role_label, '{UNSYNCED_ROLE_LABEL}') AS role_label
        FROM public.postings p
        LEFT JOIN public.companies c ON c.id = p.company_id
        LEFT JOIN {TELEMETRY_SCHEMA}.posting_roles rl ON rl.posting_id = p.id
        """,
        "profiles_dim": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.profiles_dim AS
        SELECT
            pr.id,
            pr.label,
            pr.min_match_score,
            pr.target_seniority,
            pr.created_at
        FROM public.profiles pr
        """,
        "matches_facts": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.matches_facts AS
        SELECT
            m.id,
            m.profile_id,
            pr.label AS profile_label,
            m.posting_id,
            COALESCE(p.ats_type, 'unknown') AS ats_type,
            m.score,
            {_score_bucket_sql("m.score")} AS score_bucket,
            m.decision,
            m.decided_at,
            COALESCE(m.decided_at, m.created_at) AS decision_at,
            m.skip_reason,
            (m.tailored_resume_id IS NOT NULL) AS has_tailored_resume,
            m.created_at,
            COALESCE(rl.role_label, '{UNSYNCED_ROLE_LABEL}') AS role_label
        FROM public.matches m
        JOIN public.profiles pr ON pr.id = m.profile_id
        JOIN public.postings p ON p.id = m.posting_id
        LEFT JOIN {TELEMETRY_SCHEMA}.posting_roles rl ON rl.posting_id = m.posting_id
        """,
        "posting_labels_facts": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.posting_labels_facts AS
        SELECT
            pl.id,
            pl.profile_id,
            pr.label AS profile_label,
            pl.posting_id,
            pl.relevance,
            pl.score_at_label,
            COALESCE(pl.stream, 'unspecified') AS stream,
            pl.created_at,
            COALESCE(rl.role_label, '{UNSYNCED_ROLE_LABEL}') AS role_label
        FROM public.posting_labels pl
        JOIN public.profiles pr ON pr.id = pl.profile_id
        LEFT JOIN {TELEMETRY_SCHEMA}.posting_roles rl ON rl.posting_id = pl.posting_id
        """,
        "applications_facts": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.applications_facts AS
        WITH alias_engaged AS (
            SELECT DISTINCT im.application_id
            FROM public.inbound_messages im
            WHERE im.application_id IS NOT NULL
              AND im.link_method = 'alias'
              AND im.classification IN ({_ENGAGING_CLASSIFICATIONS_SQL})
        )
        SELECT
            a.id,
            a.profile_id,
            pr.label AS profile_label,
            a.posting_id,
            COALESCE(a.ats, 'unknown') AS ats_type,
            a.status,
            a.failure_reason,
            a.outcome,
            a.outcome_at,
            a.created_at,
            a.updated_at,
            m.score AS match_score,
            {_score_bucket_sql("m.score")} AS score_bucket,
            (a.status = 'submitted') AS is_submitted,
            (a.status = 'submitted' AND a.outcome IN ({_ANSWERED_OUTCOMES_SQL})) AS is_answered,
            (
                a.status = 'submitted'
                AND (a.outcome IN ({_ENGAGED_OUTCOMES_SQL}) OR ae.application_id IS NOT NULL)
            ) AS is_engaged,
            CASE
                WHEN a.outcome_at IS NOT NULL AND a.outcome IS NOT NULL
                THEN GREATEST(EXTRACT(EPOCH FROM (a.outcome_at - a.created_at)) / 86400.0, 0.0)
                ELSE NULL
            END AS reply_latency_days,
            CASE
                WHEN a.outcome = 'rejected' THEN 'rejected'
                WHEN a.outcome IN ({_ENGAGED_OUTCOMES_SQL}) THEN 'engaged'
                WHEN a.outcome IS NOT NULL THEN 'other'
                ELSE NULL
            END AS reply_category,
            COALESCE(rl.role_label, '{UNSYNCED_ROLE_LABEL}') AS role_label
        FROM public.applications a
        JOIN public.profiles pr ON pr.id = a.profile_id
        LEFT JOIN public.matches m
            ON m.profile_id = a.profile_id AND m.posting_id = a.posting_id
        LEFT JOIN alias_engaged ae ON ae.application_id = a.id
        LEFT JOIN {TELEMETRY_SCHEMA}.posting_roles rl ON rl.posting_id = a.posting_id
        """,
        "inbound_classification_facts": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.inbound_classification_facts AS
        SELECT
            im.id,
            im.application_id,
            COALESCE(im.classification, 'unclassified') AS classification,
            im.link_method,
            im.link_confidence,
            im.at
        FROM public.inbound_messages im
        """,
        "tailored_resumes_facts": f"""
        CREATE OR REPLACE VIEW {TELEMETRY_SCHEMA}.tailored_resumes_facts AS
        SELECT
            r.id,
            r.tailored_by,
            COALESCE(r.role, 'general') AS role,
            r.created_at
        FROM public.resumes r
        WHERE r.tailored_by IS NOT NULL
        """,
    }


_SET_ROLE_CREDENTIAL = text(
    "SELECT "
    "set_config('jobrunner.grafana_role', :role, true), "
    "set_config('jobrunner.grafana_password', :password, true)"
)

_CREATE_OR_UPDATE_ROLE = text(
    """
    DO $jobrunner$
    DECLARE
        grafana_role text := current_setting('jobrunner.grafana_role');
        grafana_password text := current_setting('jobrunner.grafana_password');
    BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = grafana_role) THEN
            EXECUTE format(
                'ALTER ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
                'NOREPLICATION NOBYPASSRLS INHERIT PASSWORD %L',
                grafana_role,
                grafana_password
            );
        ELSE
            EXECUTE format(
                'CREATE ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
                'NOREPLICATION NOBYPASSRLS INHERIT PASSWORD %L',
                grafana_role,
                grafana_password
            );
        END IF;
    END
    $jobrunner$
    """
)


async def _pg_stat_statements_available(connection: AsyncConnection) -> bool:
    preloaded = (
        await connection.scalar(text("SELECT current_setting('shared_preload_libraries', true)"))
        or ""
    )
    libraries = {item.strip() for item in preloaded.split(",") if item.strip()}
    if "pg_stat_statements" not in libraries:
        return False
    installed = await connection.scalar(
        text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_stat_statements')")
    )
    if not installed:
        try:
            async with connection.begin_nested():
                await connection.execute(text("CREATE EXTENSION IF NOT EXISTS pg_stat_statements"))
        except SQLAlchemyError:
            return False
    return True


async def _refuse_elevated_role(connection: AsyncConnection, role: str) -> None:
    row = (
        await connection.execute(
            text(
                "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
                "FROM pg_roles WHERE rolname = :role"
            ),
            {"role": role},
        )
    ).one_or_none()
    if row is not None and any(row):
        raise TelemetryProvisionError(
            f"existing role {role!r} has elevated privileges; refusing to alter it"
        )


async def provision_telemetry_on_connection(
    connection: AsyncConnection,
    *,
    database_name: str,
    maintenance_role: str,
    grafana_password: str,
    grafana_role: str = DEFAULT_GRAFANA_ROLE,
) -> TelemetryProvisionReport:
    """Create/update the `telemetry` schema, views, and read-only Grafana role."""
    if not grafana_password:
        raise ValueError("grafana_password must be non-empty")
    if grafana_role == maintenance_role:
        raise TelemetryProvisionError(
            "the Grafana read-only role must differ from the connecting maintenance role"
        )
    quoted_role = _quote_ident(grafana_role)
    quoted_db = _quote_ident(database_name)

    await _refuse_elevated_role(connection, grafana_role)
    stats_ready = await _pg_stat_statements_available(connection)

    for statement in _table_ddl():
        await connection.execute(text(statement))

    views = _view_ddl(pg_stat_statements_ready=stats_ready)
    for view_sql in views.values():
        await connection.execute(text(view_sql))

    await connection.execute(
        _SET_ROLE_CREDENTIAL,
        {"role": grafana_role, "password": grafana_password},
    )
    await connection.execute(_CREATE_OR_UPDATE_ROLE)

    grant_statements = (
        f"ALTER ROLE {quoted_role} SET default_transaction_read_only = on",
        f"ALTER ROLE {quoted_role} SET statement_timeout = '{GRAFANA_STATEMENT_TIMEOUT}'",
        f"ALTER ROLE {quoted_role} SET search_path = {TELEMETRY_SCHEMA}, pg_catalog",
        f"REVOKE ALL PRIVILEGES ON DATABASE {quoted_db} FROM {quoted_role}",
        f"GRANT CONNECT ON DATABASE {quoted_db} TO {quoted_role}",
        f"REVOKE ALL PRIVILEGES ON SCHEMA public FROM {quoted_role}",
        f"REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM {quoted_role}",
        f"REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM {quoted_role}",
        f"REVOKE ALL PRIVILEGES ON SCHEMA {TELEMETRY_SCHEMA} FROM PUBLIC",
        f"REVOKE ALL PRIVILEGES ON SCHEMA {TELEMETRY_SCHEMA} FROM {quoted_role}",
        f"GRANT USAGE ON SCHEMA {TELEMETRY_SCHEMA} TO {quoted_role}",
        f"GRANT SELECT ON ALL TABLES IN SCHEMA {TELEMETRY_SCHEMA} TO {quoted_role}",
        f"ALTER DEFAULT PRIVILEGES IN SCHEMA {TELEMETRY_SCHEMA} "
        f"GRANT SELECT ON TABLES TO {quoted_role}",
    )
    for statement in grant_statements:
        await connection.execute(text(statement))

    stats_granted = False
    try:
        async with connection.begin_nested():
            await connection.execute(text(f"GRANT pg_read_all_stats TO {quoted_role}"))
            stats_granted = True
    except SQLAlchemyError:
        stats_granted = False

    return TelemetryProvisionReport(
        schema=TELEMETRY_SCHEMA,
        role=grafana_role,
        database=database_name,
        views_created=len(views),
        pg_stat_statements_enabled=stats_ready,
        pg_read_all_stats_granted=stats_granted,
    )


async def provision_telemetry(
    database_url: str,
    *,
    grafana_password: str,
    grafana_role: str = DEFAULT_GRAFANA_ROLE,
) -> TelemetryProvisionReport:
    """Connect with `database_url` and provision the telemetry schema and role."""
    parsed = make_url(database_url)
    if not parsed.database or not parsed.username:
        raise TelemetryProvisionError("database_url must specify both a username and database")

    engine = create_async_engine(
        async_database_url(database_url), pool_pre_ping=True, hide_parameters=True
    )
    try:
        async with engine.begin() as connection:
            return await provision_telemetry_on_connection(
                connection,
                database_name=parsed.database,
                maintenance_role=parsed.username,
                grafana_role=grafana_role,
                grafana_password=grafana_password,
            )
    except TelemetryProvisionError:
        raise
    except SQLAlchemyError as exc:
        raise TelemetryProvisionError(
            f"could not provision telemetry schema ({type(exc).__name__})"
        ) from None
    finally:
        await engine.dispose()


def _parse_iso(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _audit_event_key(entry: audit.AuditEntry) -> str:
    payload = "|".join(
        (
            entry.at,
            entry.provider,
            entry.model or "",
            entry.task,
            entry.prompt_name or "",
            str(entry.prompt_version or ""),
            str(entry.user_chars),
            str(entry.system_chars),
            entry.user_sha256,
            entry.system_sha256,
            entry.trace_id or "",
            entry.task_id or "",
        )
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _timing_event_key(entry: timing.CallTiming) -> str:
    payload = "|".join(
        (
            entry.at,
            entry.provider,
            entry.model or "",
            entry.user_sha256,
            str(entry.prompt_tokens),
            str(entry.answer_tokens),
            str(entry.total_ms),
            entry.trace_id or "",
            entry.task_id or "",
        )
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def sync_llm_telemetry_on_connection(
    connection: AsyncConnection,
    *,
    audit_entries: Sequence[audit.AuditEntry] | None = None,
    timing_entries: Sequence[timing.CallTiming] | None = None,
    daily_remote_limit: int | None = None,
) -> TelemetrySyncReport:
    """Refresh disposable LLM audit/timing mirror tables inside one transaction."""
    entries = list(audit.read_trail() if audit_entries is None else audit_entries)
    timings = list(timing.read_timings() if timing_entries is None else timing_entries)
    limit = (
        get_settings().llm_daily_remote_calls if daily_remote_limit is None else daily_remote_limit
    )

    audit_rows: list[dict[str, Any]] = []
    seen_audit_keys: set[str] = set()
    for entry in entries:
        at = _parse_iso(entry.at)
        if at is None:
            continue
        key = _audit_event_key(entry)
        if key in seen_audit_keys:
            continue
        seen_audit_keys.add(key)
        audit_rows.append(
            {
                "event_key": key,
                "at": at,
                "provider": entry.provider,
                "model": entry.model,
                "left_machine": bool(entry.left_machine),
                "task": entry.task,
                "prompt_name": entry.prompt_name,
                "prompt_version": entry.prompt_version,
                "user_chars": int(entry.user_chars),
                "system_chars": int(entry.system_chars),
                "trace_id": entry.trace_id,
                "task_id": entry.task_id,
            }
        )

    timing_rows: list[dict[str, Any]] = []
    seen_timing_keys: set[str] = set()
    for item in timings:
        at = _parse_iso(item.at)
        if at is None:
            continue
        key = _timing_event_key(item)
        if key in seen_timing_keys:
            continue
        seen_timing_keys.add(key)
        timing_rows.append(
            {
                "event_key": key,
                "at": at,
                "provider": item.provider,
                "model": item.model,
                "prompt_tokens": item.prompt_tokens,
                "answer_tokens": item.answer_tokens,
                "load_ms": item.load_ms,
                "prompt_ms": item.prompt_ms,
                "answer_ms": item.answer_ms,
                "total_ms": item.total_ms,
                "before_first_token_ms": item.before_first_token_ms,
                "answer_tokens_per_s": item.answer_tokens_per_second,
                "context_limit": item.context_limit,
                "context_full": bool(item.context_full),
                "trace_id": item.trace_id,
                "task_id": item.task_id,
            }
        )

    # Keep the derived mirror exact to the retained JSONL authority: prune rows
    # dropped by retention and insert any newly appended lines atomically.
    await connection.execute(text(f"DELETE FROM {TELEMETRY_SCHEMA}.llm_audit_events"))
    if audit_rows:
        await connection.execute(
            text(
                f"""
                INSERT INTO {TELEMETRY_SCHEMA}.llm_audit_events (
                    event_key, at, provider, model, left_machine, task,
                    prompt_name, prompt_version, user_chars, system_chars,
                    trace_id, task_id
                ) VALUES (
                    :event_key, :at, :provider, :model, :left_machine, :task,
                    :prompt_name, :prompt_version, :user_chars, :system_chars,
                    :trace_id, :task_id
                )
                ON CONFLICT (event_key) DO NOTHING
                """
            ),
            audit_rows,
        )

    await connection.execute(text(f"DELETE FROM {TELEMETRY_SCHEMA}.llm_call_timings"))
    if timing_rows:
        await connection.execute(
            text(
                f"""
                INSERT INTO {TELEMETRY_SCHEMA}.llm_call_timings (
                    event_key, at, provider, model, prompt_tokens, answer_tokens,
                    load_ms, prompt_ms, answer_ms, total_ms,
                    before_first_token_ms, answer_tokens_per_s,
                    context_limit, context_full, trace_id, task_id
                ) VALUES (
                    :event_key, :at, :provider, :model, :prompt_tokens, :answer_tokens,
                    :load_ms, :prompt_ms, :answer_ms, :total_ms,
                    :before_first_token_ms, :answer_tokens_per_s,
                    :context_limit, :context_full, :trace_id, :task_id
                )
                ON CONFLICT (event_key) DO NOTHING
                """
            ),
            timing_rows,
        )

    now = datetime.now(UTC)
    await connection.execute(
        text(
            f"""
            INSERT INTO {TELEMETRY_SCHEMA}.llm_quota_snapshot (
                id, daily_remote_limit, synced_at
            ) VALUES (1, :limit, :synced_at)
            ON CONFLICT (id) DO UPDATE SET
                daily_remote_limit = EXCLUDED.daily_remote_limit,
                synced_at = EXCLUDED.synced_at
            """
        ),
        {"limit": int(limit), "synced_at": now},
    )

    return TelemetrySyncReport(
        audit_events_total=len(audit_rows),
        timing_events_total=len(timing_rows),
        daily_remote_limit=int(limit),
        synced_at=now,
    )


async def sync_llm_telemetry(
    database_url: str,
    *,
    audit_entries: Sequence[audit.AuditEntry] | None = None,
    timing_entries: Sequence[timing.CallTiming] | None = None,
    daily_remote_limit: int | None = None,
) -> TelemetrySyncReport:
    """Connect with `database_url` and mirror the LLM audit/timing journals."""
    engine = create_async_engine(
        async_database_url(database_url), pool_pre_ping=True, hide_parameters=True
    )
    try:
        async with engine.begin() as connection:
            return await sync_llm_telemetry_on_connection(
                connection,
                audit_entries=audit_entries,
                timing_entries=timing_entries,
                daily_remote_limit=daily_remote_limit,
            )
    except SQLAlchemyError as exc:
        raise TelemetryProvisionError(
            f"could not sync LLM telemetry ({type(exc).__name__})"
        ) from None
    finally:
        await engine.dispose()
