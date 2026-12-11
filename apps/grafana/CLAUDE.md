# Notes on Grafana telemetry

`make grafana-up` runs an optional read-only Grafana sidecar (`profiles: [grafana]`
in `docker-compose.yml`) on `http://127.0.0.1:3002` beside `apps/web`.

`apps/web` remains the interactive workbench (approvals, Resume Studio, chat,
grading, tracking). Grafana exists strictly for read-only telemetry across three
provisioned dashboards:

1. **Crawler & Worker Ops** (`crawler-worker-ops.json`) — `queue_tasks`
   throughput, failures, retries, lease expiry, and duration percentiles;
   `worker_heartbeats` liveness (`STALE_AFTER_S = 90s`); `crawl_runs`;
   `crawler_host_budgets` (§2.6 rate-limit wait vs network time) and global
   `crawler_request_budgets`; `company_issues` and failing boards.
2. **Postgres & pgvector Health** (`postgres-pgvector-health.json`) —
   `pg_stat_statements` slow queries, buffer cache hit ratio, active/idle-in-tx
   sessions, deadlocks, temp disk spills, heap/TOAST/index byte breakdown,
   autovacuum bloat, HNSW vs B-tree index usage, and pgvector embedding/chunk
   coverage and daily growth.
3. **Long-Horizon Search Trends** (`search-trends.json`) — postings crawled vs
   closed per day, crawl ingestion lag (`first_seen_at - published_at`), match
   score distribution drift (p25/p50/p75/p90) and swipe calibration,
   reply-latency histograms (engaged vs rejected), score-band funnel with the
   `submitted >= 5` denominator guardrail (`packages/analytics/funnel.py`), and
   Kaggle/LLM call usage, local-vs-remote §2.8 audit split, and Ollama timings.
   A **Role** filter (2026-12-11) narrows every panel over postings, matches,
   applications and grades, and row 2 shows open postings and the feed by role.

## The Role filter

Grafana never reads a title, so a role reaches it as a label:
`packages/analytics/posting_roles.py` reads each title on the maintenance
connection and `make grafana-sync` rebuilds `telemetry.posting_roles` whole,
in one transaction. The label is the résumé picker's own reading
(`nearest_role.nearest_roles`): the role the title is or the one it names,
else "Other <IT group>", else "Not IT". A role the picker reaches only by
group is a stand-in for a missing base and is not claimed. Until the first
sync a posting reads "Not synced yet". On 2026-12-11, 51,587 titles took 4s
and gave 25 labels. The two by-role panels hide "Not IT" and "No title"
unless they are picked. `tests/test_grafana_posting_roles.py` holds that every
panel over a role view obeys the filter.

## Security and isolation boundaries

Held by `tests/test_grafana_dashboards.py` and `tests/test_database_binds_loopback.py`:

- **Loopback only.** Published as `127.0.0.1:${GRAFANA_PORT:-3002}:3000`. Port
  3000 is taken on the owner's machine and 3001 serves `apps/web`.
- **Read-only, twice.** Provisioned dashboards and datasources are `editable: false`
  under anonymous `Viewer` access, and Postgres enforces
  `default_transaction_read_only = on` plus `statement_timeout = '15s'` on the
  dedicated `jobrunner_grafana` role.
- **No PII or secrets reachable.** `jobrunner_grafana` has `USAGE` and `SELECT`
  on the curated `telemetry` schema only — zero `SELECT` privileges on `public`
  tables (`resumes`, `profiles`, `candidates`, `users`, `applications`,
  `inbound_messages`, `contacts`). Views project strictly non-PII facts and
  metrics.
- **No `.secrets/` mount.** `llm-audit.jsonl` and `llm-timings.jsonl` stay in
  `VAULT_ROOT` on the host. `make grafana-sync` mirrors only non-sensitive
  call metadata and timing counters (zero prompt/résumé text, zero digests)
  into disposable `telemetry.llm_audit_events`, `telemetry.llm_call_timings`,
  and `telemetry.llm_quota_snapshot` tables. `llm-audit.jsonl` remains the
  single canonical authority for quota enforcement (`packages/llm/quota.py`).
- **No outbound telemetry.** Grafana analytics reporting, update checks, news
  feeds, sign-up, and iframe embedding are all disabled.
- **Alembic untouched.** The `telemetry` schema sits outside Alembic's `public`
  metadata so `make check-migrations` stays unaffected.
- **Bounded memory & opt-in.** `profiles: [grafana]` keeps `make up`
  Postgres-only; `mem_limit: 512m` prevents Grafana from crowding Postgres or
  local Ollama.

## Usage

Add a random `GRAFANA_DB_PASSWORD` to your gitignored `.env` once (never commit it):

```sh
python3 -c 'import secrets; print(f"GRAFANA_DB_PASSWORD={secrets.token_urlsafe(24)}")' >> .env
make grafana-up     # starts postgres if needed, provisions telemetry + syncs LLM journals, starts Grafana
make grafana-sync   # refreshes the LLM journal and posting-role mirrors in telemetry.* anytime
make grafana-down   # stops only the grafana container (leaves postgres running)
```

Open `http://127.0.0.1:3002` after `make grafana-up`.
