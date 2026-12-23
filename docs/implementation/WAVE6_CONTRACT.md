# Wave 6 contract: telemetry, ML evaluation, security review, regression, docs

Approved by the owner, 2026-12-21. The last wave of the live-interview
program (`MASTER_PROGRESS.md`). Built on main after wave 5 merges. Nothing
here sends anything off the machine, adds a paid service or writes a number
nobody measured.

## A. Telemetry (Kaggle and this Mac)

- **Kaggle calls are timed like Ollama calls.** `packages/llm/timing.py`
  gains `from_kaggle(usage, started, first_token_at, finished)`: tokens read,
  tokens written, time to first token, tokens per second and the context
  limit. `KaggleProvider` calls `timing.note` after every reply, streamed or
  not. Time to first token is measured here, from the request to the first
  streamed chunk; a non-streamed reply records it as unknown, never as the
  whole duration. Counts and durations only, never text (§10).
- **The Kaggle session reports its machine.** The metrics helper adds
  `host: {cpu_pct, ram_used_mib, ram_total_mib, uptime_s}` to the snapshot it
  already returns, read from `/proc` inside the session (no new package
  there). `KaggleMetrics.host` is optional, so an older notebook still works.
- **This Mac's CPU, RAM and the API's uptime**, read with `os` and `resource`
  (no new dependency): `GET /system/metrics`, under the localhost guard.
- **Where it shows:** the existing Kaggle telemetry panel
  (`kaggle-telemetry.tsx`) gains the host row and a "last 20 calls" table
  (tokens in/out, first token, tokens/s, provider, model). A small "This Mac"
  card goes on `/setup`. No new page.
- **Grafana:** the timing file already feeds it. The sidecar gets
  first-token and tokens/s panels per provider. The stale "Kaggle Daily
  Quota" panel is removed (Kaggle has no daily cap since #386).

## B. ML evaluation

- **Transcription accuracy (WER).** `packages/interview/wer.py` computes
  word error rate (Levenshtein over normalised words, no new dependency),
  and `make wer clips=<folder>` runs the local transcriber over the owner's
  clips: `<name>.wav` plus `<name>.txt` holding the true transcript. It
  prints WER per clip and overall, and writes the run to
  `storage/evaluations/wer-<date>.json`.
  - **No clips, no number.** Without the owner's clips it refuses and says
    what it needs. The tests use a synthetic clip made with `say` only to
    test the harness, and that number is never reported.
  - Clips stay on this Mac and are never committed (`storage/` is ignored).
    Audio is read and dropped; nothing keeps it (owner, 2026-12-15).
- **One evaluation page in the docs.** `docs/ML_EVALUATION.md` gains a
  "Where each number stands" table: the assistant 500 benchmark, retrieval
  (RAG comparison), ranking (NDCG on the labelled slice), interview evidence,
  and WER, each with its date, sample size and what it may claim. A row with
  no owner labels says "not measured", never a placeholder number.

## C. Security review

Read-only review first (codex-3), then fixes as briefs. Scope: everything
waves 1-5 added.

- Every new route is under the localhost guard, and nothing new listens on
  anything but 127.0.0.1.
- No secret, private URL, résumé text, recruiter mail or interview answer
  reaches a log, an error message or the audit trail beyond what §2.8 allows.
- §2.2 refusals are reached before any model on every path: chat, live
  interview, Coach, follow-up drafts, MCP tools.
- Nothing sends mail, submits an application or writes to a calendar or
  account (§2.3 and §16).
- Remote models (Kaggle, OpenRouter, Ollama cloud) are reached only with the
  per-use opt-in each feature promises, and recruiter mail only with
  `share_mail`.
- The code runner's sandbox (wave 4) holds: no network, no repo reads, its
  limits.
- Web: no `dangerouslySetInnerHTML` over model or posting text, uploads
  capped, and the dashboard still binds loopback.

Each finding gets a test that fails first. Findings the review rates low are
listed, not built, unless the owner asks.

## D. Regression

- `make regression`: gates 0-6, the full suite on a fresh test database,
  migrations up/down/up, ruff, mypy, tsc, eslint, web unit tests, `next build`
  and Playwright on the production build. One command, one summary, the same
  steps CI runs.
- A Playwright smoke test that opens every page in the nav against the mock
  API and fails on any console error or failed request.

## E. Docs

- `MASTER_PROGRESS.md`: the waves table brought up to date (waves 1-5 merged,
  with PR numbers), the open-findings list closed or carried forward (the
  Coach opt-in is already fixed: `coach.py` `use_kaggle=False`; Brave and
  Tavily were approved 2026-12-15).
- `docs/PARITY.md`: the contacts and interview-prep rows.
- `docs/INTERVIEW_PREP.md`: what waves 1-5 added, in one page.

## Agents and order

1. codex-3: security review (C), read-only.
2. claude-2: telemetry backend (A, Python) and WER (B).
3. agy-2: telemetry panel, the "This Mac" card and the nav smoke test
   (A web, D smoke).
4. Lead: contract models first, `make regression`, docs (E), Grafana panels.
5. Fixes from the security review, then codex-3 reviews each part.

## Owner decisions (2026-12-21)

1. **WER ships as a tool**, marked "not measured" until the owner records
   clips. No number is reported before then.
2. **Grafana:** the stale "Kaggle Daily Quota" panel is removed and replaced
   by first-token and tokens/s panels per provider.
3. **Security fixes:** critical, high and medium findings are fixed in this
   wave, each with a test; low ones are listed for the owner.

## Out of scope

Owner labels of any kind (never invented), cloud monitoring, new paid
services, new pages beyond the cards above, and any change to `Match.score`.
