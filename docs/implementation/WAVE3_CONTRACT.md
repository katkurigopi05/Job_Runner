# Wave 3, part 1 contract

Draft for lead and owner approval. Part 1 covers the three feed filters and
dashboard careers-link correction in MASTER_PROGRESS. New ATS readers and
résumé intelligence belong to part 2, which requires a Claude review.

## A. Feed filters

### API and clients

- Extend `GET /matches` with three optional, single-value query parameters.
  Use a Pydantic `MatchFeedFilterQuery` for the new parameters, translated into
  the existing `SearchFilters`. Keep the existing `MatchOut` response.
- `work_arrangement`: `remote`, `hybrid`, `onsite`.
- `employment_type`: `full_time`, `part_time`, `contract`, `internship`.
- `source`: canonical keys written to `Posting.ats_type` by existing readers
  and the resolver, such as `greenhouse`, `lever`, `ashby`, and `workable`.
  Use one explicit vocabulary across API validation, MCP schema and dashboard
  options. Include crawler writers as well as the adapter registry. Never
  offer `unknown` or use the company's current ATS to label a posting.
- Omission means no filter. Reject an empty or unrecognized API value as
  `invalid_request`. Apply supplied filters with AND in
  `packages/matching/search.py` before the feed takes its result limit.
  Null, unrecognized and ambiguous stored values fail their respective
  filter, except that `is_remote = true` qualifies a null work arrangement as
  remote when the evidence does not conflict. Conflicting arrangement evidence
  fails the arrangement filters. Omitted filters leave those postings eligible. The existing
  `remote` boolean keeps its own semantics and combines with the new filters.
- Add the three optional keys to `my_matches` and forward supplied values to
  `GET /matches`. Keep the API as the authority for applying them.
- Add an “Any” option to each new feed dropdown. Use the same query keys in
  `filter-bar.tsx` and the feed page's `FILTER_KEYS`. Preserve the selections
  through reload and the existing default-search save and restore. Clearing a
  selection removes its URL key.

### Evidence and migration

- `Posting.is_remote` is a nullable boolean and `locations_json` holds
  per-office evidence. Neither a false boolean nor an office address establishes
  onsite work. Use an explicit posting-level workplace label, or a consistent
  explicit source label across the listed locations. Leave missing or
  conflicting arrangement evidence null. A label saying hybrid maps to hybrid.
- Map explicit structured employment metadata or labeled posting details to the
  employment vocabulary. Leave missing, conflicting and unmapped values null.
  A seniority label or title keyword alone cannot establish employment type.
- Add nullable `postings.work_arrangement` and `postings.employment_type` in one
  migration. Add both optional fields to `ExtractedPosting` and carry them into
  existing posting writes. Populate them where existing readers expose
  explicit evidence, starting with workplace labels already seen in Ashby and
  Rippling. Include both fields in change detection so a label-only revision
  can be stored. A partial refresh without evidence must preserve the previous
  label. An authoritative refresh that removes or contradicts it clears it.
- No migration backfill and no extra crawl. Legacy rows start null for the two
  new fields and become eligible as normal refreshes record explicit evidence.
  Existing source values are immediately usable. Downgrade drops the two
  nullable columns. Source needs no schema change.

### Acceptance

1. Existing extractor fixtures cover explicit remote, hybrid and onsite;
   each supported employment value; missing and ambiguous labels; and a label-only
   update, partial refresh, and authoritative removal. Office-only or
   `is_remote=false` evidence never produces onsite.
2. Matcher and `GET /matches` cases cover each filter individually, AND across
   filters and with legacy `remote`, exclusion of unknowns (including literal
   `unknown` source), results limited after filtering, and unchanged results
   when the new keys are omitted. Empty and invalid values use the §10 envelope.
3. `my_matches` forwards the three exact query keys when set and omits unset
   keys. For the same profile and request options, its result IDs match the API.
4. Feed tests set and clear all three controls, reload a filtered URL, and
   save and restore the selection. Changing one filter preserves other
   selections and the displayed rows follow the API result.
5. Migration accepts existing rows without rewriting them. Verify old rows'
   nullable fields and existing source, then test upgrade and downgrade.

## B. Dashboard careers-link correction

### API and dashboard

- Add `GET /companies` for the dashboard's company picker.
  `CompanyListQuery` accepts optional name query `q`, `limit` (default 25,
  1–100) and `offset` (default 0, nonnegative). `CompanyListOut` has
  `items: list[CompanySummaryOut]` and `next_offset: int | None`.
  `CompanySummaryOut` contains UUID `id`, `name`, nullable `domain` and
  nullable active `careers_url`. Order by name then ID for paging.
- Add `GET /companies/{company_id}` returning `CompanyCareersOut`, with
  those summary fields plus `correction: CareersCorrectionOut | None`.
  Keep the existing `GET /companies/status` static route reachable.
- Add `PATCH /companies/{company_id}/careers-url` with
  `CareersCorrectionIn` (required `careers_url: HttpUrl`, public HTTP(S),
  no credentials). Return `202` with `CompanyCareersOut` for queued or
  still-pending work. The PATCH does no network I/O. When there is no pending
  correction and the normalized URL equals the active URL, return the
  current representation with `200` and queue nothing.
- `CareersCorrectionOut` has UUID `id`, `candidate_url: HttpUrl`,
  `status: pending | verified | failed`, and nullable `error: ApiErrorDetail`
  with the §10 `code` and `message` fields. The dashboard shows the active URL
  and proposed URL separately, refreshes via GET while pending, shows bounded
  failure messages, and lets the owner resubmit after failure. Use the
  existing owner authorization on all three routes.
- Add a small Companies dashboard view with search, active link and edit
  form. While a correction is pending, show its progress and disable edits.

### Verification and migration

- Add a `company_careers_corrections` table with one current correction per
  company (unique company FK), an attempt UUID, candidate, status, nullable
  error code/message, the active board identity and verification timestamp
  captured at submission, and timestamps. No backfill. Downgrade removes
  correction tracking after correction work is drained.
- Persist a pending attempt and enqueue its worker task in one transaction.
  Repeat PATCH for the same pending candidate returns the same attempt.
  A different candidate during that attempt gets `409 invalid_state`.
  After failure a new submission starts a fresh attempt UUID. Queue payload
  is a Pydantic `VerifyCareersCorrectionTask` with company and attempt IDs.
- Give the worker the submitted URL as its lead. Reuse the crawler's existing
  URL/site/board resolution and evidence checks on that lead and the boards it
  points to. A URL-pattern match, guessed slug or fallback to the active board
  cannot independently justify the correction. An existing supported board
  can pass with zero open jobs when discovery has positive identity evidence.
  Ordinary `discover_company` skips verified rows. Reuse the evidence and
  success-write logic from `verify_board` with correction-specific conflict
  handling. Its existing occupied-board path can mutate the company, so
  correction conflicts must instead fail the attempt and preserve the row.
- All outbound verification uses the existing worker `PoliteFetcher` with
  shared host controls. Apply public-destination checks to the submitted URL,
  resolved addresses and redirects. Keep robots checks, configured budget,
  host/zone backoff and §2.6 floors (5 s per host, 2 s only for the explicit
  shared ATS API list), honoring higher Crawl-delay and Retry-After.
  Defer transient throttling through the existing worker retry policy.
- Keep the current company URL, ATS, slug, source status/evidence, and polling
  active while verification is pending or fails. On success, lock and
  recheck the attempt and active board snapshot. A stale attempt or changed
  board cannot overwrite a newer decision. Respect
  `uq_companies_verified_board`, including races at commit.
  Atomically promote the crawler-verified canonical URL, ATS, slug,
  provenance, and verification time, mark the correction verified, and enqueue
  the first crawl in that transaction. Preserve imported
  `supplied_career_url` and existing postings. Duplicate task delivery is a
  no-op after completion. A stale in-flight crawl cannot commit old-board
  results against the replacement board.

### Errors and acceptance

HTTP errors follow CLAUDE.md §10:
`{"error":{"code":"invalid_request","message":"..."}}`.
Use `invalid_request` for invalid filter/body/path input, `unauthorized`
for owner-auth failures, `not_found` for an absent company, `invalid_state`
for a competing pending edit, `rate_limited` for an HTTP request refused
by a limiter, and `internal_error` for unexpected server failures. Failure
after enqueue is returned by a successful status GET in `correction.error`.
Use `invalid_state` for rejected evidence, robots denial or a board conflict,
`rate_limited` if retries for throttling exhaust, and `internal_error`
for unexpected worker failure. Expose actionable messages without upstream
HTML or internal details.

1. API tests cover paged lookup and duplicate names, status-route ordering,
   owner authorization, unknown company, malformed URL, same-active URL,
   pending replay, competing submission and §10 responses. Verify PATCH
   performs no fetch, and pending state and its task commit together.
2. With fixture responses, a reachable, positively identified replacement
   becomes active with its canonical URL, associated fields, evidence and first
   crawl together. Test a verified empty board and a careers page linking to a
   board. A shape-only URL or unrelated fallback cannot win.
3. Robots denial, non-public destination or redirect, mismatched evidence,
   unsupported board and exhausted retries leave the old identity and poll
   schedule intact. Prove normal host and shared-API floors, robots checks on
   redirects, and that Crawl-delay and Retry-After defer work through the
   crawler controls without a real external request.
4. Test duplicate delivery, stale attempt completion, simultaneous board
   ownership, a concurrent active-board change, and a crawl already in flight
   against the old board. Assert no double enqueue or partial promotion and
   no changes to imported provenance or existing postings.
5. Dashboard tests cover picking the right company, pending state across reload,
   verified URL replacement, failure showing the active URL, and resubmission.
   Verify migration upgrade/downgrade with pre-existing companies.

## Ownership and owner decisions

- codex-2 owns implementation and integration after lead and owner approval.
- kaggle-1 may take one single-file task at a time: matcher predicate tests,
  `my_matches` forwarding tests, or correction request-validation tests.
  It may do first-pass reviews of filter parity and of correction verification,
  rollback and crawler-limit coverage.
- Owner approval includes the proposed employment vocabulary (including
  part-time), source as posting ATS, and legacy rows remaining unclassified
  until normal refresh. No other open questions.
