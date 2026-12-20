# Wave 3, part 2a contract

Draft for lead and owner approval. This part covers crawler readers and Dice
ingestion into the scored feed. Applying through Workday, scraping Indeed,
LinkedIn or Wellfound, and résumé intelligence (claude-3) are outside this part.

## C. New ATS readers

### Registry evidence and build order

The lead counted companies with registry evidence on 2026-12-19. The owner
approved the order below. Registration still requires the per-board listing
and robots evidence under Listing surfaces and admission.

| Detected ATS | Companies | Admission decision |
|---|---:|---|
| BambooHR | 21 | Withheld. No recorded registry board response showing jobs or a positive empty state, and no matching robots allow decision. |
| Gem | 10 | Withheld. The inspected hosted board did not establish a readable public listing, and no matching robots allow decision is recorded. |
| Teamtailor | 9 | Withheld. No qualifying employer-linked registry board and host robots allow decision are recorded. |
| JazzHR | 9 | Withheld. The detection domain does not verify the employer's published listing path, and no matching robots allow decision is recorded. |
| Jobvite | 8 | Withheld. The vendor example points to a replacement. No working employer-published registry listing and matching robots allow decision are recorded. |
| Dover | 7 | Withheld. No employer-published registry listing URL and matching robots allow decision are recorded. |
| SuccessFactors | 23 | Excluded from the initial build. |
| Eightfold | 12 | Excluded from the initial build. |

On a representative approved snapshot, take one read-only transaction
over `companies`. Count distinct company IDs for each normalized
`ats_type` and for structured current `source_evidence` identifying
`other_job_system` through a URL recognized by `job_systems.py`. Report those
counts, their intersection, the distinct union, and the subset eligible for
a newly supported, own-employer board. Exclude stale `previous` evidence,
prose matches, shared portfolio boards, conflicting identity and companies
already served by a working reader from the unlock count. Report unresolved
conflicts and count their company IDs once separately. Rank eligible readers
by descending unlock count, with canonical ATS key breaking ties. The 2026-12-19
build uses the owner-approved order in the table.

### Listing surfaces and admission

A documented or vendor-published candidate-facing HTML listing can qualify.
The employer must link to that listing and its host and path must explicitly
pass the crawler's robots controls for our user agent. Product documentation,
a public apply form and an indexed example each leave that host check open.
The paths below are candidates or exclusion evidence. Reader enablement
requires public, unauthenticated listing evidence and a recorded robots
allow decision for an actual registry board.

| System / proposed reader | Listing decision |
|---|---|
| BambooHR / `bamboohr.py` | Candidate `GET https://{tenant}.bamboohr.com/careers` if the employer publishes that public board and the list is present in the first-party response. Check `https://{tenant}.bamboohr.com/robots.txt`. The [Job Summaries API](https://documentation.bamboohr.com/reference/get-job-summaries) requires ATS permissions. Exclude that API and undocumented `/careers/list` calls. |
| Jobvite / `jobvite.py` | Candidate `GET https://jobs.jobvite.com/{tenant}/jobs` when the employer publishes a working listing. The [Jobvite-hosted Employ example](https://jobs.jobvite.com/jobvite/jobs) points to a replacement. Verify the actual registry path and `https://jobs.jobvite.com/robots.txt`, plus any destination host. Exclude retired routes, credentialed feeds and undocumented requests. |
| SuccessFactors | Excluded from the initial build. The [SAP OData API](https://help.sap.com/docs/successfactors-platform/sap-successfactors-api-reference-guide-odata-v2) is an authenticated tenant interface. Employer-branded postings alone do not establish a documented, reusable list surface for the detected tenants. Reopen on a verified employer-linked public listing with its own host's robots decision. |
| Eightfold | Excluded from the initial build. The [vendor docs](https://docs.eightfold.ai/) did not establish an unauthenticated, documented listing route for the detected tenants. Exclude undocumented portal RPCs and challenge-protected boards. Reopen on a qualifying public list with its actual host's robots decision. |
| Teamtailor / `teamtailor.py` | Candidate `GET https://{board-host}/jobs`, as published by [Teamtailor's own candidate board](https://career.teamtailor.com/jobs). Check `https://{board-host}/robots.txt` for each tenant or custom host. Use public HTML. The [Teamtailor API](https://docs.teamtailor.com/) “Public Read” scope is an API token scope. |
| JazzHR / `jazzhr.py` | Provisional candidate `GET https://{tenant}.applytojob.com/apply`, with `https://{tenant}.applytojob.com/robots.txt`. Exclude from implementation until a first-party reference or employer-published board confirms the listing path and robots allows it. The detection domain alone is insufficient. |
| Gem / `gem.py` | Candidate `GET https://jobs.gem.com/{tenant}` on an employer-confirmed board. Gem documents [hosted career sites](https://help.gem.com/databases/guides/getting-started-for-talent-marketers) and publishes [its own board](https://jobs.gem.com/gem). The response inspected did not prove a readable list. Check `https://jobs.gem.com/robots.txt` and require recorded listing evidence before scheduling a reader. |
| Dover / `dover.py` | Candidate `GET` of the employer-published URL from Dover's [public careers-page Link flow](https://docs.dover.com/getting-started/careers-page/), with `https://{published-host}/robots.txt`. Resolve the listing by the stored link and verify employer ownership. An `app.dover.com` apply link is insufficient. The documented [`GET /api/v1/external/job-postings` API](https://docs.dover.com/api/) requires a Bearer key and ATS Premium and is excluded. |

No robots result from an inaccessible fetch is permission or evidence of
blocking. Exclude any required path disallowed by robots, any listing that
requires authentication, any CAPTCHA or bot challenge, and any vendor ban
on automation. Record the existing discovery failure category and retain
the evidence for manual review under §2.5. Eligibility is per board. Do
not use another route to fetch the same blocked listing.

### Crawler integration, models and migration

- One reader per file under `packages/crawler` with a top-level `SELECTORS`
  dict for list, row, positive empty state, next link and detail fields as
  applicable. Register the canonical source keys `bamboohr`, `jobvite`,
  `teamtailor`, `jazzhr`, `gem` and `dover` only as readers qualify. Reuse
  the existing resolver, registry, crawl and posting persistence paths. The
  readers return existing typed board and `ExtractedPosting` models and
  have no apply adapter (§8).
- Read only a verified employer-published board and its allowed same-board
  pagination and detail links. Use a stable provider job ID or canonical
  job URL, preserve explicit workplace and employment evidence, and support
  a positively identified empty board. Invalid or incomplete responses
  never retire prior postings. Preserve source evidence until verification
  succeeds. Use existing promotion and polling ownership checks to avoid
  duplicate boards.
- Use the existing `PoliteFetcher` for lists, pages, pagination and redirects.
  Check scheme, public destination, robot rules and host pacing on every
  redirect target before following it. Apply a 5 s per-host floor, or 2 s
  only for exact hosts already on `ratelimit.SHARED_API_HOSTS`. This contract
  adds no host to that list. Respect higher configured/stored delay, host
  and zone budgets, robots Crawl-delay and Retry-After. A refusal defers
  via the worker retry policy or records a blocked board, as appropriate.
- No public HTTP route or C-specific schema migration. Keep existing
  company/posting provenance and verified-board constraints. Add qualified
  keys to Part 1's source vocabulary, API schema and feed picker.
- Capture and redact permitted first-party responses and matching robots
  files before parser implementation. Record source shape, capture date,
  path, status and user-agent decision in fixture metadata. Include
  normal, multi-page and positively empty examples where supported. Use
  synthetic denial, challenge and malformed cases alongside recordings.
  One test file per admitted reader. CI is offline.

### Acceptance

1. A reader promotes only a verified own-employer board. Detection-only
   links, shared boards, unknown layout and an individual's apply form
   produce no promotion. Prove verified empty handling and preservation
   of prior postings on partial failure.
2. Recorded fixtures cover stable IDs, pagination and repeat-run upsert,
   explicit labels and missing/conflicting values. A single-job refresh
   cannot close unrelated jobs.
3. Test same-host concurrent pacing, the explicit shared-host exception,
   redirect robots and public-address checks, Crawl-delay, Retry-After,
   and a blocked listing that triggers no alternate request.

## E. Dice in the scored feed

### API and clients

- Keep owner-authenticated `POST /postings/dice/search` and its existing
  result fields. Add an opaque `result_set_id` and expiry backed by a bounded,
  expiring local cache. Cache validated server-side results only. The
  repo uses `https://mcp.dice.com/mcp`. [Dice's current candidate MCP documentation](https://www.dice.com/about/mcp)
  lists `https://candidate.mcp.dice.com/mcp`. Verify the documented endpoint's
  compatibility at build time before changing the configured address.
- Add owner-authenticated `POST /postings/dice/import` with a Pydantic
  `DiceImportRequest`: a discriminated union of `selection` (result-set ID,
  one to 20 distinct Dice IDs) and `search` (validated `DiceSearch`, one
  explicit page, up to 20 results). The dashboard supplies an explicit
  import action for selected results or one searched page. The selection
  path reads the local cache and performs no outbound request. Never accept
  a client-edited job payload. Reject IDs absent from the requested set.
- Return `DiceImportResult` with per-job Dice ID, posting ID and disposition
  (`created`, `already_imported`, `matched_existing`) and corresponding
  totals. Validate the batch before committing. Empty valid search results
  return zero counts. Show committed results in the existing feed once the
  normal scoring worker completes. Add `dice` to the Part 1 API/MCP/feed
  source vocabulary and picker.

### Persistence, scoring and filters

- Add `posting_source_refs` for Dice identity and provenance, with unique
  `(source, external_id)`, posting FK, timestamp and the validated Dice
  detail URL. Add a nullable unique canonical employer-job key to postings
  where identity is certain. Use the existing posting URL canonicalization
  and provider parsers for verified public ATS destinations. Preserve
  identity-bearing parameters. Avoid title/company-only merges, directory
  URLs, and automatic redirect requests to resolve tracking links.
- Upgrade adds the reference table and nullable key. Backfill deterministic,
  unambiguous keys from existing locally stored URLs with zero requests.
  Existing collisions stay nullable and route exact matches to the same
  deterministic existing posting (oldest ID) with the ambiguity tracked.
  Reuse that lookup and serialization from both ingest paths. Before
  downgrade, disable Dice writes and drain scoring work. Dropping the
  reference table and key leaves postings and saved matches intact.
- Deduplicate first by Dice external ID, then by exact canonical Dice URL
  or strong employer-job key. Share identity locking and conflict/re-read
  handling across Dice and crawler writers, including overlapping batches.
  A match links the Dice reference to the existing posting and preserves
  its source. A newly created posting sets `Posting.ats_type = "dice"`
  and retains that source if later enriched by its employer reader.
  Persist posting, reference and idempotent scoring work atomically.
- Reuse the scoring input and queue. Map Dice's explicit title, location,
  date and available description/summary, with sanitized display text.
  Missing text stays missing. Persist a single recognized workplace value
  and explicit `FULLTIME`, `PARTTIME` or `CONTRACTS` employment labels in the
  Part 1 vocabulary. Missing, conflicting or unmapped labels stay null.
  Explicit sponsorship false stays false and missing stays null. No applicant
  inference from a search constraint, office address or title. Every enabled
  predicate requires positive matching evidence. Unknown values remain
  eligible when the corresponding filter is omitted.
- Keep preview and import on the candidate `search_jobs` tool. Send only
  owner-entered keyword/location search terms plus fixed page size and the
  requested page number as protocol controls. Apply other filters locally
  from returned explicit fields. Sparse filtered pages may still have
  `has_more`, and upstream totals cannot represent local filtered totals.
  Keep profiles, résumés, selected IDs, query history and saved matches local.
  Route Dice-origin data through existing local scoring providers with no
  hosted fallback. Where no local model is available, use the normal local
  deterministic path if supported or leave scoring pending with a visible
  reason. Logs contain counts and coarse outcomes.
- An imported Dice posting offers an external link to its validated employer
  apply URL or Dice detail URL. Never follow it server-side or submit an
  application from a Dice-origin posting, even on an employer ATS and even
  with auto-submit enabled. Enforce this at API/MCP entry points and in
  the worker, including direct Dice URLs and retries. Use §2.3's existing
  manual-completion state where an application record already exists.

### Polling, errors and acceptance

Manual search/import is the default and ships with zero scheduled work.
If approved, an explicit local opt-in per saved query can schedule at most
one page per query daily, one request in flight per candidate host, and a
minimum 5 s across interactive and scheduled MCP calls to that host. Use a
shared limiter with longer Retry-After and bounded exponential backoff.
Disable cancels pending repeats and fences scheduled imports at commit.
Background requests use the same narrow payload and import path.

Use the §10 envelope `{"error":{"code","message"}}`. Owner auth failure is
401 `unauthorized`. Invalid shape, extra fields and mismatched selection are
422 `invalid_request`. Missing or expired result set is 404 `not_found`.
Local/upstream throttling is 429 `rate_limited` with Retry-After when known.
A Dice-origin application attempt is 409 `invalid_state`. Unexpected faults
or unavailable upstream search use 503 for dependency failure or 500 for
server failure with `internal_error`. Replays return the existing result.
Crawler tasks record actionable failures without returning upstream payloads.

1. Exercise both imports from fixed MCP responses and verify real persisted
   postings, source and eventual scores in `GET /matches`. Test empty,
   malformed, unauthorized, expired and throttled requests.
2. Verify replay, simultaneous import, crawler-first and Dice-first identity,
   an existing canonical collision, incomplete identity and rollback after
   a failed write. Assert one posting and scoring enqueue per new identity.
3. Verify feed, dashboard and MCP source parity, AND predicates, explicit
   values and unknown/ambiguous labels, including unqualified legacy rows.
4. Assert captured outbound args, zero requests on selection, no hosted
   grading, zero scheduled calls by default, opt-in throttle and disable
   fencing if built. Assert every Dice application path stops before submit.
5. Verify migration upgrade/downgrade with existing postings and matches,
   including collisions, source preservation and repeatability.

## Ownership and owner decisions

- codex-2 owns C reader admission, crawler integration and promotion.
- codex-3 owns E import, migration, feed integration and application guards.
- kaggle-1 takes single-file tests for one admitted parser or the Dice
  filter/dedupe behavior at a time. The feature owner runs integration gates.
- Owner to identify an approved registry snapshot and approve the measured
  reader order and per-board listing evidence before C build.
- Owner to approve verified Dice endpoint cutover if needed, the optional
  daily polling proposal and local-only scoring behavior before E build.
