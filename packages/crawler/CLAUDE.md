# Notes on the crawler and the registry

## Mandatory location rules

Follow [AGENTS.md](AGENTS.md) for every crawler database write. Board crawls,
aggregator discovery, and detail backfills share `crawl._store`, structured
location normalization, and the US-only admission gate. Database constraints
validate country/state formats, office JSON, extractor versions, and agreement
between scalar summaries and per-office facts. Run `make check-crawler-locations`
before completing crawler changes. These checks also belong to gate 5 and CI.

Moved here from the root `CLAUDE.md` on 2026-10-11, word for word, so they
load only when work touches this directory. "§N" below is a section of
the root file, which keeps every heading and says where each section went.

## §1 and §2.6: moved from the root on 2026-12-01

Moved word for word to keep the root file short. The root keeps a one-line
pointer for §1 and every operative number of rule §2.6.

**From §1. "Any company" is a direction, not a claim.** The registry in `seeds/companies.yaml` is a
seed, not the boundary. Discovery ingests postings from aggregators, resolves each to a
real ATS form where it can, and promotes the boards it finds into the registry so the
crawler polls them first-hand from then on (`packages/crawler/discover.py`). The list grows
itself from what it finds rather than being written up front. A commercial product in this
space indexes 106,000 career portals; we index what we have promoted so far, and the
mechanism that closes that gap is promotion, not a bigger hand-written file. See
`docs/REFERENCE.md`.

**From §2.6, the three amendments to the rate-limit rule:**

**Amended 2026-11-02, owner approved:** this read "Minimum 60s, configurable up, never
down" until a description backfill read job pages at 5 s a host with no `429` and
refusals no higher than at 60 s. The owner set the range to 5–60 s.
`ratelimit.MIN_DELAY_SECONDS` and `MAX_CONFIGURED_DELAY_SECONDS` hold the two numbers,
the setting is refused outside them, and the migration `c4e6a8b0d2f4` lowered the hosts
the crawler had stored at 60 s, since a stored delay only ratchets up.

**Amended:** a host that is *known* to be a multi-tenant ATS API — one endpoint
serving thousands of companies' boards, listed explicitly in
`ratelimit.SHARED_API_HOSTS` — has its own floor of 2s instead. The original rule
pictures a company's own careers page, where 60s is courtesy. Applied to
`boards-api.greenhouse.io` it protects nobody: it serializes every company in the
registry behind one counter, capping the crawler at 60 boards an hour regardless of
how many are listed. What makes this a narrowing rather than a loophole: the host
list is explicit so nothing is promoted by resembling it, the 2s floor is refused
below exactly like the 5s one, a site's own `Crawl-delay` still raises its host's
delay, and a `429`/`Retry-After` backs that host off for as long as it asks. Polling
faster is only defensible while also listening.

**Amended 2026-11-02, owner approved:** `make backfill-descriptions pace=5,10,15,20`
may read job pages (never lists) of Workday, Rippling and Breezy boards at 5 s a host,
for that command only. It steps to 10, 15 and 20 s when 30% of the last 60 pages are
refused, never steps back, and stops the run if refused at 20 s. A `Crawl-delay` and
a `429` still win. Since the range change above, the crawler's limiters refuse
anything under 5 s too, and without `pace=` the backfill uses them. `packages/crawler/backfill.py`, `Pace`.

## §9, Phase 5: the registry

The registry started at 50. `make validate-seeds` found that 21 of those
returned 404 from both the board API and the rendered page — those companies
have left Greenhouse — and they were removed, taking it to 29. A 404 board is
worse than an absent one: it yields zero postings, which reads identically to
"nothing new since the last poll".

The import of career-ops' company list then added 90 entries, taking it to 119.

**It is now 181 live boards and 14 retired ones**, and this paragraph carried
three wrong claims until someone read the file. It has said "29", then "119",
then "105", and twice described a state of the registry that had already been
superseded — which is the failure mode worth naming here, because a count in
prose goes stale the moment anything writes to the file it describes. It went
stale again the same day, when the OpenHire import below added 76.

What is actually true, read from `seeds/companies.yaml` on **2026-09-13**:

| | |
|---|---|
| live entries under `companies:` | 181 — greenhouse 100, ashby 66, lever 15 |
| entries under `retired:` | 14 |
| stamped `checked` | **105 of 181**, all `2026-09-07`, all state `api` |
| **unstamped** | **76** — the OpenHire import, never verified from here |
| last full sweep | `2026-09-12`, over the 105 then present: all `api=200` |

**Those 76 are the state this section spent three paragraphs warning about**,
and they are here deliberately rather than by oversight. They came from a peer
project that verified each one live, and no machine in this session can reach
an ATS host to confirm it — so they are added *unstamped*, which is the one
honest representation of "somebody else says these work". `make
validate-seeds-write` from the owner's machine is what turns them into
evidence, and until it runs a dead one among them yields zero postings exactly
like a quiet board.

So the two claims this paragraph used to make are both retired with it:

- It said "there is no retired section in that file and never has been". There
  is one now, and it holds what §15 argued for — the evidence rather than a
  deletion. Every entry carries the statuses that condemned it
  (`temporaltechnologies`, `runpod`, `ada`, `lindy`, `factorial`, `vinted` and
  the rest: `404` from the API, and `404` or nothing from the rendered page).
- It said "the 90 imported entries have never been validated", and warned that
  a meaningful share were probably polling nothing. A `--write` sweep on
  2026-09-07 checked **all 105** and every one answered through the board API.
  There are no unvalidated boards left.

The 2026-09-12 re-sweep took just over three minutes for 105 boards, which is
the §2.6 amendment doing its job: every one of these hosts is in
`ratelimit.SHARED_API_HOSTS`, so the floor is 2s rather than 60s. At 60s the
same sweep is 105 minutes, which is the difference between a check you run
before trusting a crawl and one you never run. `api.ashbyhq.com` returned 401
for robots.txt again, which the fetcher logs and treats as it always has.

One gap in what the sweep recorded, since it is the kind of thing that is only
visible later: **every retired entry has `company: None`.** The slug and the
evidence survived the move; the human-readable name did not. A slug that 404s
today may be a rename rather than a departure, and the name is half of what
would tell those apart a year from now.

`make validate-seeds` reports without touching the file;
`make validate-seeds-write` re-stamps. Re-run before trusting a quiet crawl: a
stamp says a board answered on the day it was written, not today, and a board
that has since died yields zero postings — which reads identically to nothing
new since the last poll. That is the whole reason this sweep exists.

## From §15: What the gates do and do not prove

### §2.6 did not hold for `make workers n=4`

The shared host limiter landed with `CRAWLER_SHARED_RATE_LIMITER=false`, on the
reasoning that the crawl was one cycle in one worker and the in-process limiter
was the one with tests measuring it. That reasoning was wrong about its own
codebase, and measuring took four lines:

```text
a = build_fetcher(); b = build_fetcher()
await a.rate_limiter.acquire("boards-api.greenhouse.io")  -> waited 0.000s
await b.rate_limiter.acquire("boards-api.greenhouse.io")  -> waited 0.000s
```

`build_fetcher()` constructs a **new** `HostRateLimiter` on every call. So the
counters were never per-process, they were per-fetcher — and `make workers n=4`
is a documented command that runs four claimants in one process. Four
independent counters, four simultaneous requests to a host owed 2s, measured
0.000s apart. Only `crawl_company_job` passed `shared=True`, so every other
path — discovery, `validate-seeds`, `probe-bespoke`, the inline cycle — ran at
up to 4× the permitted rate.

Every gate passed throughout, and `tests/test_ratelimit_concurrency.py` passed
too, because it builds its limiter explicitly and therefore shares one by
construction. The suite proved the limiter worked and never asked whether
callers got the same one. The two new tests go through `build_fetcher`, which
is the part that was wrong; with the default reverted they report requests
0.000s apart.

The default is now `true`. That makes a reachable database a requirement for
fetching, and an unreachable one fails the fetch rather than falling back to
per-process counting — the right way round, because a fallback here is a breach
nobody would ever see. The table fixes both halves at once: two limiters in one
process and two in separate processes reserve from the same row, so there is no
arrangement of workers that outruns the floor.

### Three thousand careers URLs, and how many are actually a problem

The owner has a CSV of ~3,000 companies with careers URLs.
`scripts/import_portals.py` already stated why they cannot simply be added:

> A company whose careers page is its own site (`twilio.com/careers`) is
> reported and skipped: we have no extractor for a bespoke page, so adding it
> to the registry would mean a crawl cycle that fetches and parses nothing
> every hour, forever.

So the first question is not "how do we scrape 3,000 sites". It is **how many
of them are bespoke at all** — careers URLs very often already *are* a
Greenhouse, Lever, Ashby or Workable board, and each of those needs no new
code: it is a registry row the existing crawler polls first-hand, through the
rate limiter and robots.

`make import-csv src=companies.csv` answers that. Four things are deliberate:

- **Offline.** No network, so 3,000 rows sort in **0.02s** (measured, and
  asserted at that size). A probe per row would make the answer depend on
  which sites happen to be up, and turn a question worth re-asking while
  cleaning the sheet into an hours-long crawl.
- **The remainder is a file, not a number.** Bespoke rows are written to a CSV
  with every original column preserved — a sheet carrying a sector or a
  headcount keeps it, because whatever reads it next may want the biggest
  companies first. A count tells you the size of the problem; the list is what
  the next tool takes as input.
- **"No URL" and "cannot read this page" are separate buckets.** They need
  different fixes, so collapsing them would hide the cheaper one.
- **It never writes to the registry.** `scripts/import_companies.py` appends
  through `import_portals.append_to_registry`, so there is one door. The test
  checks the AST rather than the source text, because the module docstring
  names that function to say it is somebody else's job and a grep would read
  the explanation as the violation.

A link to one posting still yields the board — `board_root` anchors to the
front page on purpose, and a hand-assembled sheet is full of deep links, so
discarding those would count companies we *can* crawl as bespoke, which is the
one number this exists to produce.

### On Scrapling for the bespoke remainder

Recorded because the library is a reasonable idea whose headline feature §2.5
forbids outright. Its README: *"Its fetchers bypass anti-bot systems like
Cloudflare Turnstile out of the box"*, plus a spider with *"automatic proxy
rotation"* that *"backs off when it starts blocking you"*, and
`StealthyFetcher.fetch(...)  # Fetch website under the radar!`. That is
captcha bypass, bot-detection evasion and proxy rotation — three of §2.5's
clauses, and not incidentally: it is the pitch.

Its *parser* is a different matter and is BSD-3, so §3's cost rule is fine. If
it is ever adopted it must be as a parser only, behind `PoliteFetcher`:
Scrapling's fetchers honour neither robots.txt nor our per-host floor, so
letting it fetch turns §2.6 from a control into a comment.

Two further limits worth keeping visible:

- **Adaptive selectors are wrong inside an ATS form.** Its value proposition
  is "if the element moved, find one that looks similar". §2.2 makes
  work-authorization answers verbatim because they have legal consequences,
  and §2.4 says an unanswerable question parks rather than guesses. A drifted
  selector must fail loudly, not find a plausible neighbour.
- **It buys nothing on the boards we already read.** The crawler fetches
  `boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true` — JSON. There
  is no HTML to adapt to.

For a bespoke careers page the higher-yield path is **JSON-LD**: career sites
publish schema.org `JobPosting` for Google Jobs, already structured, with no
selector to drift. ~~That is the next build~~ — built, below.

### Reading a bespoke careers page

`packages/crawler/jsonld.py` is that extractor, and `seeds/bespoke_careers.csv`
— the remainder `make import-csv` writes — is its input.

Structured data rather than selectors because career sites publish
`JobPosting` **so that machines read it**: it is what Google Jobs indexes, and
a site that wants its roles found keeps it accurate. That makes it the one
part of a bespoke page with a stable contract. §15 already records what the
alternative costs — a Greenhouse fixture had native `<select>` while the live
board had moved to react-select, and the suite stayed green while the adapter
misread every dropdown. Multiply that by three thousand sites and it is not a
maintenance burden, it is the whole project.

Four things are load-bearing:

- **A page with no JSON-LD yields nothing, and that is the answer.** Not a
  reason to start guessing at markup. The count of pages that yield nothing is
  the measurement that says whether a second strategy — sitemaps, then
  rendered HTML — is worth building, and `make probe-bespoke` is what produces
  that count.
- **`import_portals.py`'s rule survives having an extractor.** It refused
  bespoke pages because "adding it to the registry would mean a crawl cycle
  that fetches and parses nothing every hour, forever". A page that publishes
  no structured data is still exactly that, so `make probe-bespoke` promotes
  only the pages that answered — and a board yielding zero postings reads
  identically to a board with nothing new, which is the failure §9 Phase 5
  already recorded for the 21 dead Greenhouse slugs.
- **A fetch failure is not a verdict.** Blocked by robots, a 403, a timeout:
  each is its own state and none of them promotes or retires anything. A site
  that is down this afternoon is not a site without structured data, and
  `make validate-seeds` treats a `jsonld` seed the same way — it asks whether
  the page still publishes, because a careers page returns HTML and the JSON
  board check would condemn every live one.
- **A `jsonld` seed's slug is its page URL.** The four board APIs derive their
  URL from a company slug; a bespoke page has no such rule, the address *is*
  the identity. Carrying it in `slug` rather than special-casing the crawler
  keeps `(ats, slug)` the de-duplication key it already is in `discover.py`,
  `import_companies.py` and `import_portals.py`. It is deliberately kept out
  of `EXTRACTORS` for the mirror-image reason: callers that iterate that dict
  build a URL from a slug, which is the one question this extractor cannot
  answer.

Nothing here fetches. `PoliteFetcher` gets the bytes, because it is what
enforces robots.txt and the per-host floor (§2.6), and an extractor that
fetched for itself would route around both. The floor costs nothing on this
sweep — thousands of *distinct* hosts, one request each, so no two are ever
serialized behind one counter.

**Not built, and worth stating rather than implying.** There is no sitemap
path: a site that publishes `JobPosting` only on individual posting pages,
with none on the index, still reads as empty. And the sweep needs network
egress from the owner's machine, like `make validate-seeds` — so how many of
the ~3,000 bespoke pages actually publish is, today, an unmeasured number.

## §25: one board is polled under one company row

The owner asked for no duplicates on 2026-10-06, after a crawl. There were
282, and none of the constraints could see them.

Eleven boards were each verified under two company rows: Vercel and ZEIT,
Elastic and Elastic.co, Flexport and Deliverr, Teleport and Gravitational,
Replit and Repl.it. The owner's sheet lists a company under an old name and a
new one, discovery resolved both to the same board, and nothing asked whether
somebody already held it. Each board was fetched twice a cycle and every
posting on it stored twice, same URL and same text: 282 of 11,429 open
postings. The assistant had answered a Kafka question with a Vercel job listed
as "ZEIT". `uq_postings_company_external_id` is per company, and the two
copies belong to two companies.

`packages/crawler/duplicate_boards.py` is the fix, in three places:

- **Discovery asks first.** `holder_of` is consulted before a company is
  verified. A held board sets the newcomer aside only with positive identity
  evidence (see below); otherwise it is an unconfirmed name collision and
  discovery keeps looking. Neither path queues a second crawl for that board.
- **The database refuses the rest.** `uq_companies_verified_board` is a
  partial unique index on `(ats_type, slug)` for verified rows only. Two
  discovery tasks can resolve one board at once, each before the other
  commits, and then neither finds a holder: the index is what still holds.
  The handler writes inside a savepoint and comes out of that with the
  company classified as an alias or a name collision, not with a failed task.
- **`make merge-duplicate-boards` repaired what was there**, after a verified
  backup: 11 rows set aside, 282 copies deleted, 32 scores that only a copy
  had moved to the original, nothing of the owner's touched.

Five things to keep:

- **The row that loses a board is kept.** It becomes `failed`, with no slug,
  carrying what it resolved to and who holds it (`duplicate_board`). The
  registry keeps evidence, not deletions (§9), and the row is the only record
  that the sheet named that company. The earlier implementation also set
  namesakes aside, stopping discovery of their own boards. That is now a
  `name_collision`, retained under `unconfirmed` with its holder and normal
  discovery backoff, rather than the alias's 30-day backoff.
- **The row named like the board keeps it** (`keeper_of`): "Vercel" for
  `vercel`, "Teleport" for `goteleport`. The name is what the owner reads on
  a card. Where the names say nothing, the older row. Discovery cannot wait
  to compare names, so there the first row verified keeps it.
- **A row that loses a board loses its postings to the holder too**
  (`absorb`). Nothing polls a set-aside row, so nothing would ever close
  them, and the holder's next fetch would store each one a second time.
  `sync_registry` does this when a seed names a board a sheet row holds.
- **The index is only on verified rows.** The comment on
  `ix_companies_ats_slug` wanted a collision to stay a fact to look at, and
  it does: hint, unverified and failed rows may name a board any number of
  times.
- **The opening of a savepoint flushes.** The first version changed the row
  and then opened the savepoint, so the change met the index outside it and
  took the whole transaction down. The row is changed inside.

This paragraph used to say that an employer listing the same job more than
once, with the same title, place and text but its own requisition id and URL
each time, was left alone: 41 open postings then, Process Street with one five
times. The owner replaced that on 2026-12-07: "no single post should stored more
than once".

### One row per post (owner, 2026-12-07)

Listings of one company with the same title, place and description, word for
word once whitespace is evened out (`chunks.normalize`), are one post and are
stored once (`packages/crawler/copies.py`). The others are kept in
`posting_copies` as the requisition id and URL they were listed under, so no
listing is lost: the next poll stamps a copy instead of storing it again, the
post stays open while any of its listings is on the board (a copy takes over
when the stored one goes), and a copy no longer listed is forgotten.

- **Text decides, never a title alone.** A posting with no text yet is compared
  once its text is read (backfill calls `_store`). Another place, title or text,
  even one word, is another post.
- **The oldest row stays**, so its matches, chunks and vectors are kept. A row
  holding the owner's records (`retention._owned`: an application, a tailored
  résumé, a grade, a judgement, a decided match) is never folded; it stays
  instead of the oldest, and when two twins both hold records, both stay.
- **What this gives up:** an employer hiring two people may list the same text
  twice, and that is now one posting with two listings. The owner chose that
  over the duplicates.
- **Rows stored before the rule** are folded by `make fold-copies` (dry run,
  then `apply=1` after `make backup`). On 2026-12-07 that was 349 rows in 149
  groups at 28 companies, none with owner records; 3,284 more matched only
  because their text was empty, and are not folded.

## A company not verified is noted, with what its site showed

Added 2026-10-19 at the owner's asking: a company whose careers page is not
found should be noted and fixed where it can be, not retried for ever with
nothing learned.

**Why so many failed.** 3,684 of the 4,251 companies on
`bay_area_tech_companies.csv` were `failed`. Its careers column is 3,797
Google search links, 445 blanks and 9 real URLs, and a search link is never a
lead (`lead_for`; fetching it would be scraping Google, which robots.txt
forbids). So discovery read each company's own website, and recorded only
"its own site names no supported board". A read-only sample of 40 of those
found a careers page for 26: one on a supported board discovery had missed,
five on other job systems, twenty on the company's own page.

**What discovery does now** (`find_boards.from_url`, `resolve_site`):

- **A careers link on the company's own subdomains is followed**
  (`site_of`): `careers.acme.com` and `jobs.acme.com` were skipped by an
  exact-host match.
- **`/careers` then `/jobs` are tried when the site links no careers page**
  (`COMMON_CAREERS_PATHS`), stopping at the first that exists. Each is a
  request to the company's host at the 60s floor, so a company with no link
  costs up to two minutes more of a worker's time. Nothing deeper is guessed.
- **What the careers page is built on is recorded**: another job system by a
  link to its host (`job_systems.py`; Workday, BambooHR, Oracle, Dover and
  more, never by a name in prose), and schema.org JobPostings it publishes.
- **Every failure gets a category** (`SiteReading.category`) and a reason
  that says what was found: `other_job_system`, `structured_jobs`,
  `careers_page_unreadable`, `no_careers_page`, `multi_company_board`,
  `no_website`, `board_empty`, `blocked`, `unreachable`. The careers page, the job system
  and what was tried go into `source_evidence`.

`make discovery-report` lists every failed company with its careers page,
category and fix, as a CSV in `storage/exports/`, and counts how many
companies each job system would unlock. A company that failed before this has
no category until discovery tries it again (`not_yet_rechecked`).

What a later change could undo:

- **`blocked` means a robots.txt that disallows us**, nothing else. A
  robots.txt that could not be fetched is still treated as a refusal
  (RFC 9309), and is filed `unreachable`: on 2026-10-19 that was 678 of 739
  "blocked" companies, nearly all connection errors and timeouts on sites
  that are down or gone, against 61 real refusals.
- **Only what was found is recorded.** An absent field means it was not
  seen, never "none".
- **`resolve_one` is unchanged** for its callers; `resolve_site` returns the
  site's reading beside the outcome.
- **A page naming several companies' boards names none of them**
  (`_read_page`). The first recheck with the code above verified GGV
  Capital on Cyderes's Lever board: GGV's careers link is a Getro board
  listing its portfolio's jobs, and discovery took the first board on it. A
  read of the 79 companies verified from their own site then found Cargo,
  verified 2026-10-05 on whichever of 290 boards its `/jobs` aggregator listed
  first. A board is taken when the page names one company's (any number of
  its jobs, on any number of systems), or, among several, the one whose slug
  is the site's own name. Nothing is taken from a page built on a network
  board system (`job_systems.NETWORK_BOARDS`, Getro). The boards it named go
  into `source_evidence.boards_named`. Sony PlayStation's careers page lists
  its studios' boards and would now fail too; it keeps the board it was
  verified on, because a verified company is not rediscovered.

Not done, each a decision for later: a reader for any of the other job
systems (the report says which would unlock the most companies); taking the
structured jobs a careers page publishes (`jsonld.py` exists, discovery does
not verify a company on it); and pages that build their job list in the
browser, which the fetcher never runs, so a board embedded by JavaScript
reads as a careers page with nothing on it.

## A company a worker cannot read is noted, then looked into

Asked for by the owner on 2026-10-19: when a worker cannot read a company, it
should note it, move on, look into the noted ones once everything else is
done, and put what it cannot fix on a separate list.

- **Noted** (`issues.py`, table `company_issues`, one open row per company
  and stage). Discovery notes every failure but `board_empty`. A crawl notes
  a board after `CRAWL_FAILURES_BEFORE_NOTED` (3) failures in a row:
  `board_gone` (HTTP 404/410), `board_error`, `board_blocked`,
  `board_reads_empty`. Before this, a board that moved was retried every few
  hours for ever; seven were returning 404 that day. A later success closes
  the note (`resolved_by` discovery or crawl).
- **Looked into, with the owner's permission** (`deep_dive.py`, task
  `deep_dive_company`). The owner asked for the deep dive at the end, with
  their permission. Nothing starts one until they say so: `make deep-dive`
  or `POST /company-issues/deep-dive` (`issues.start_deep_dives`), unless
  `DEEP_DIVE_AUTO` gives standing permission, when the tick starts them
  capped by `max_backlog`. The first build started them on every tick; 2,343
  were queued to run overnight unasked, and were cancelled. Once started they
  are claimed only when nothing else is runnable, discovery included. A note
  whose deep dive is cancelled or fails for good is offered again by the next
  start. Once per note otherwise: the same failure again does not reopen one
  the deep dive gave up on; a different failure does.
- **The error list** is the notes the deep dive could not fix
  (`needs_owner`), each with a diagnosis, a fix and `findings.kind`. `make
  company-issues` writes `companies_noted.csv` and `company_errors.csv`.

What it tries is what found something when 53 just-failed companies were read
again by hand that day, and nothing else. Unreachable: the DNS of both forms
of the address, then the other form (2 of 17 answered at `www.`, 3 had no
DNS). A careers page with no board: one page further in (Boeing to Workday),
links to other sites (named, never followed: a board there could be anyone's),
its own job pages, applications by email. No careers page: what the home page
links to. More usual addresses and the sitemap found nothing on 15 sites, so
they are not tried. A known board that stopped answering: the site is read
again for a board it moved to, and a board found is verified through
`discover_company_job.verify_board`, the same path as discovery.

Not done: pages that build their jobs with JavaScript (10 of the 21 careers
pages) say so and wait for a browser step.

## Workday reading and verification (2026-10-20)

Owner approved reading after Phase 6; applying through Workday forms remains
out of scope (§11). `board_root` recognizes `tenant.wdN.myworkdayjobs.com`,
with or without a locale and with deep posting/login links. The identity is
`host|tenant|site`, preserving the site name's case, so the existing verified
board unique index includes tenant, data centre and site. No tenant/site is
guessed. `myworkdaysite.com` links and malformed site names remain unsupported.
Supported Workday links no longer count as `other_job_system`.

Before implementation, robots.txt was read through PoliteFetcher on 23andMe
(wd5), Ameren (wd1) and Atmos Energy (wd108), using `User-Agent: jobrunner`.
All returned 200, allowed their named career-site prefixes and disallowed
`/refreshFacet/`. Neither the list `/wday/cxs/{tenant}/{site}/jobs` nor detail
paths were disallowed. Normal robots checks remain mandatory on every tenant;
a refusal or HTTP 403 is a failure, never an invitation to evade it.

The existing POST path already uses the same robots and host-rate gates as
GET. Tenant hosts remain outside `SHARED_API_HOSTS`: **60 seconds**, unchanged.
(Since 2026-11-02 §2.6 is 5 to 60 s a host, 5 by default, so the timings below
are the 60 s worst case. `details.DETAIL_REQUESTS_PER_CRAWL` = 5 was sized for 60 s
and could now be raised; that is the owner's decision.)
At 300 jobs, 15 list pages span at least 14 minutes between first and last
request, plus network time. Fetching 300 details in that cycle would mean
315 requests, at least 314 minutes (5h14m). Instead:

- All list pages each crawl, up to 60; truncation or inconsistent/duplicate
  pagination closes nothing. A page failure abandons the read.
- **Up to 100 since 2026-11-11, not 60.** Sixty pages was an hour at the old
  60 s floor. It also meant no board over 1,200 postings was ever read whole:
  28 boards holding 28,179 open postings (49% of the table) came back
  `suspect` on every crawl, so nothing on them closed. 100 pages is Workday's
  own window of 2,000 and about eight minutes at 5 s; it lets the 11 boards of
  1,213 to 1,996 postings finish. A first-page total of 2,000 or more is
  still marked truncated (`workday.REPORTED_TOTAL_CEILING`): Workday stops
  counting there, so Walmart, Accenture and Citi each "have 2,000". The first whole
  read of a 2,000-posting board also bound 34,000 parameters in one INSERT,
  past asyncpg's 32,767; `_store` writes in batches.
- **A board at the ceiling is read one filter value at a time** (2026-12-08,
  `workday_slices.py`). Thirty boards had sat at 2,000. A first page names
  the board's filters with a count per value, and `appliedFacets` narrows a
  list request to one value (checked on NVIDIA: a family of 39 listed 39).
  NVIDIA said 2,000; its 15 job families (largest 1,608), worker types and
  time types each added up to 2,653. A filter is used when every value is
  under 2,000 and another filter adds up to the same total, the evidence
  that each posting has exactly one value; fewest pages wins. The read
  closes things only if every slice listed what its filter counted and the
  distinct postings match the total. Without an agreeing filter, or past
  `MAX_SLICED_PAGES` (250, about 21 minutes), the board is read as before.
- **Only the first page names the total.** Every later page says `total: 0`
  (read live on 2026-11-01: 94, then 0). Until then a later page's 0 counted
  as the board shifting mid-walk, so every board longer than one page came
  back `suspect` on every crawl. Two costs: nothing it dropped was closed
  (2 of 16,716 Workday postings had ever closed), and `suspect` is a failure
  status, so the backoff spaced those boards to every 13 hours and 15,838
  descriptions waited. 89 of 106 multi-page boards were affected; all 19
  single-page boards were fine. A later page naming a different nonzero
  count still marks the read, and the distinct-id count must still equal the
  first page's total. The synthetic boards in the tests used to repeat the
  total on every page, which is how a green suite missed it.
- At most five details per crawl. New/missing or visibly changed listings
  get four slots when cached jobs exist; one rotates through cached jobs to
  detect description-only edits. Once caught up all five rotate. The nullable
  `company_crawl_states.workday_detail_cursor` persists cached validation;
  `workday_pending_cursor` rotates pending jobs independently. Otherwise a
  detail proving a job too old to store could consume the budget on every
  crawl and strand newer jobs behind it.
- A stable 300-job board initially takes about 75 successful crawls
  to hydrate (five first, then four per crawl), about 75 hours only if hourly
  scheduling holds. Once caught up, a full refresh takes 60 crawls. Fleet
  scheduling can extend these lags, the explicit cost of this budget and floor.
  A 15-page + 5-detail crawl spans at least 19 minutes, plus network time;
  the 60-page cap plus five details spans at least 64 minutes.
- Cached text survives unchanged listings. A visible title/location/URL edit
  clears stale text until refreshed. The board hash includes effective posting
  content, so identical listings cannot strand pending or edited descriptions.
  Fully hydrated unchanged content creates no posting versions or match work.
- Until hydration, the existing matcher has title/location only, an empty
  body and no body embedding; requirements remain unstated. Hydration emits a
  normal changed posting for embedding, requirements extraction and rescoring.
  No matcher or feed code changes.
- Exact `startDate` comes from detail. English relative ages are used only
  as lower bounds for `POSTING_MAX_AGE_DAYS`, without inventing a timestamp;
  unknown/localized ages stay unknown until detail. Existing held jobs remain
  subject to the ordinary sighting/closure rules.

`python -m scripts.probe_workday --out /tmp/workday.json` reads the live
inventory in REPEATABLE READ, READ ONLY, then probes one list page per parsed
board for its reported total. It uses one in-memory limiter and disables DB
metrics, so it writes only the output file. Do not run concurrent probes to
the same Workday hosts. The crawler still uses its shared persistent limiter.

The 2026-10-20 read-only run: **120 companies, 111 parse, 106 verify**, one
empty board, four unreachable; nine unparseable (five `myworkdaysite.com`,
four malformed site names). No discovery, company, posting or metrics writes.
Real public Ameren payloads are trimmed under `tests/fixtures/workday`.
The non-empty boards reported 41,668 jobs in total. Eleven exceed the existing
60-page / 1,200-job cap: their crawls expose only the first 1,200 and report
truncation, without closing anything. Verification reports their full API
total, not a claim that a bounded crawl reaches every posting. Increasing
coverage beyond that cap needs a separate crawl-budget decision.

Migration `a6c8e0f2b4d7` adds only two nullable cursors, with no backfill;
downgrade drops only that scheduling state. It was not applied live. After
merge the owner chooses when to migrate and re-discover these companies.

## The company workbook (`make company-sheet`, 2026-10-19)

The owner asked for their CSV's companies split in two: those on a job board
we read, and the rest with their careers pages, as the list to work from.
`make company-sheet` rebuilds `<csv>.xlsx` beside the CSV from the database:
"All companies" (each row, its board, open jobs, how it was found) and "Not
on a job board we read" (careers page from discovery or the deep dive, where
applicants go, what was found, what to do). It is the same set the workers act
on — discovery and the deep dive take exactly the companies with no board — so
rebuilding it after a crawl or a deep dive is what keeps it current. Read-only;
the CSV is never changed. The owner's CSV is git-ignored by name and the
workbook is excluded locally (`.git/info/exclude`): the repo is public.
`openpyxl` is the one dependency it added. `tests/test_company_sheet.py`.

After the Workday reader, `BOARDS` includes Workday and the About board list
comes from that mapping. Sheet 2 stays in the same position with a count-free
name. Unverified companies whose evidence names Workday say "Workday: readable
now, waiting for re-discovery", keeping their Workday URL in "Where to apply".
This only changes the next export; it neither re-discovers companies nor
rebuilds the owner's existing workbook. Tests write temporary files only.

## The career-ops Map as a discovery source (owner approved 2026-12-21)

The first source that sends anything about the owner's search off the
machine, so what it sends is fixed in code (`career_ops_map.py`):

- **Off until `CAREER_OPS_MAP_TITLES` names titles.** Empty sends nothing
  and discovery reads the three free feeds as before (`default_sources`).
- **Title words, a country and a date, nothing else.** `request_body`
  refuses any key outside `ARGUMENT_KEYS`. Every request is logged
  (`career_ops_map_request`), and `make discover` prints the run's receipt
  (`SourceResult.sent`). No résumé, profile or application.
- **Through `PoliteFetcher`**, so the 5 s floor of §2.6 applies; career-ops
  itself waits 1.1 s. At most 24 requests a run, 4 pages a search. A `429`,
  a refusal or a pause stops the run and is the source's `failure`.
- **A card is a lead**, stored through `crawl._store` like any aggregator
  posting: each listed place is its own office, and the searched country is
  never written as the posting's. No description comes with a card.
- **A lead is kept apart until the employer is read** (`leads.py`, no column:
  a Map id and no text). The feed leaves it out unless `leads=true`, and the
  API refuses to apply or tailor. `verify_open` reads the job's JSON-LD from
  the page it already fetches, best titles first, and only if any redirect
  ended on the same job; a board that lists the job takes the row over
  (`leads.adopt`), closes any other lead for it and keeps the newest decision.
  The worker parks a lead before it opens the page. A closed row never clears
  a lead, and keeps a new card out only if its own board can reopen it.

Measured 2026-12-21 with the owner's 15 career-ops titles at career-ops'
1.1 s: 28.8 s, 125 US postings from the last week passed their title filter,
and Jobrunner held 17 of them (by employer and title). At our 5 s floor the
same run is about 75 s.

## One discovery task per company (2026-10-19)

`due_for_discovery` skips a company that already has a `discover_company`
task waiting or running. `dispatch_discovery` marks a company taken for one
hour, and with a five-hour queue every tick queued each still-waiting company
again: 3,974 tasks for 2,621 companies that evening, 1,220 of them cancelled
by hand. A duplicate cost a worker a minute of waiting on a site it had just
read, and bumped the company's attempts, pushing its next retry out a step.
The one-hour mark stays, for a worker lost mid-task; it no longer has to be
longer than the queue. `tests/test_discovery_no_duplicates.py`.

## Company identity before suppressing discovery (2026-10-20)

`duplicate_boards.identity_reason` is the automatic discovery/deep-dive gate:
- Same company website domain (excluding shared ATS/search/directory hosts).
- An own-site link: a current or historical `discovery_from_url` record for
  the same ATS/slug, with the lead's host matching `companies.domain` (case
  insensitive, ignoring `www.` only). This does not require name overlap:
  a rename or acquisition can change the entire name. A supplied website
  alone is not a substitute for the stored company domain.
- Normalised names overlap **and** the actual board names this company's
  website. `Resolved.confirmed_domain` carries fresh directory evidence;
  historical `confirmed_by: board names the website` counts only for the
  same ATS/slug and lead domain. Slug/name agreement alone does not count.
- A sourced `relationship` record naming both companies: `kind` is `rename`
  or `acquisition`, `from`/`to` name the two parties, `source_url` cites the
  evidence. A previous `duplicate_board` verdict or arbitrary diagnosis prose
  is not a relationship record.

The discovery handler filters occupied candidates while still searching, so a
name collision does not terminate the directory or slug loop. Vendor network
probes still run concurrently with the same robots/rate gates; identity reads
on their shared AsyncSession are serialized. Verification checks identity
again, including after the uniqueness race. Deep dives leave collisions
unresolved instead of closing the issue as fixed. No index/schema change.

`Resolved.source_url` marks an actual URL resolution, so fresh own-site proof
reaches the identity filter before verification. Directory candidates and name
guesses never set it. A name guess after reading a site is recorded as
`discovery_from_name`, not `discovery_from_url`; otherwise it could become
false own-site evidence on a later run. Portfolio/multi-company page refusal
is unchanged and happens before a URL resolution is returned.

The revised live read-only dry run found 17 set-aside rows: nine supported
duplicates (eight own-site links plus Elastic.co's board-domain evidence).
Twelve Labs and Charter Communications remain collisions. Repl.it, Gen
Digital, Intricately, Qordoba, Stessa and Streamlit remain unproven and keep
searching. Missing proof is not proof of distinct companies. No records were
repaired or re-discovered; that remains the owner's decision. The revised
per-row table is recorded with PR #198 and its post-merge amendment.
The explicit legacy
`merge-duplicate-boards` repair/registry absorption is unchanged; this gate
covers automatic discovery and deep dives, not an operator-directed merge.

## Breezy and Rippling boards (2026-10-26)

The owner's sheet had about 3,600 companies on no board Jobrunner read. A
search assistant filled in boards for the first 100 (`storage/exports/
careers_links_2026-10-26`), and Breezy (14) and Rippling (12) were the two
largest systems among them. Both are read now.

- **Neither list carries a description.** Breezy's `/json` and Rippling's
  board page list title, place and link; the text is on each job's own page.
  Workday had the same shape, so its bounded detail reading moved to
  `details.py` and all three use it: five job pages per crawl, cached against
  the listed title, place and URL. A reader that has a `hydrate` method gets
  it; `crawl._poll_paged` no longer checks for Workday by name. The two
  cursor columns keep their Workday names: a company has one board.
- **Workday stays strict, the new two are lenient.** A failed Workday detail
  is the board's own API failing, so the board fails as before. A Breezy or
  Rippling job page is HTML that can close between the list and the request;
  one bad page leaves that posting waiting for its text. robots.txt refusing
  a job page still refuses the board.
- **Rippling repeats a job once per location**, under the same id. `branch`
  reported 24 items that were 14 jobs on 2026-10-26. `merge_rows` makes one
  posting carrying every place, and completeness is judged on rows read
  against `totalItems`, which counts rows. The discovery probe reads one page,
  so for a multi-page board its job count is that row total.
- **`ats.rippling.com` is not in `SHARED_API_HOSTS`.** It serves every Rippling
  company's board, which is the §2.6 amendment's criterion, but that list is
  the owner's decision. Until they add it, every Rippling company waits behind
  one 60 s counter. Breezy boards are each company's own subdomain.
- **Two of the assistant's "high confidence" Breezy boards did not exist**
  (`Career portal not found`, HTTP 404). A suggested board is probed before
  it is trusted; that is what discovery does with any link.
- **Applying is not supported for either**, so their postings are read and
  matched, and applied to by hand.

`tests/test_breezy_reader.py`, `tests/test_rippling_reader.py`, with trimmed
public payloads and their provenance in `tests/fixtures/breezy` and
`tests/fixtures/rippling`.

## Reading a description backlog at once (2026-11-02)

Five job pages a crawl keeps one crawl short, and leaves a large or new
board without text for weeks. On 2026-11-01, 16,102 of 26,263 open postings
had none (15,838 Workday, 265 Rippling), so the assistant's search could not
see them. `make backfill-descriptions` (`backfill.py`) reads every missing
page at once:

- **The floor holds because it is per host.** Each host waits its own minute
  between pages through the same PoliteFetcher and the shared limiter, so a
  crawl running beside it waits its turn too. Hosts run side by side, the
  longest first; the largest board decides the run's length (552 pages, a
  little over nine hours). Every Rippling company shares `ats.rippling.com`,
  so those 265 are one queue.
- **Oracle, Phenom and Paylocity are read too** (owner, 2026-12-22). Every
  Paylocity company shares `recruiting.paylocity.com`, so they are one queue at
  the 5 s floor. `ats=` names the systems to read, and `feed=1` reads only what
  passed the hard filters, which is what the owner is shown.
- **A job page may hold its text outside the JobPosting.** In the owner's run of
  2026-12-22, 122 Phenom, 26 Paylocity and 7 Breezy pages answered 200 with the
  whole text and no JobPosting, or an empty one a script fills. `job_page.py`
  reads the JobPosting first, then where that system keeps the text: Phenom's
  `phApp.ddo`, only when its `jobId` is this posting's, and the shown job section
  on Paylocity and Breezy. A page with neither is still refused.
- **Not a crawl.** It reads no list, so it opens and closes nothing. A page
  that fails (a 404 for a job closed since the list) leaves that posting
  waiting; the next read of the list decides whether it closed. robots.txt
  refusing a job page stops that host, and so do three refusals in a row
  (401, 403, 429) from a host that has served nothing this run: §2.5 leaves a
  site that says no alone. In a one-page-a-host trial on 2026-11-02, 114 of
  118 hosts gave their text; Zoetis, NiSource and ConocoPhillips answered 403.
- **A host that serves pages needs ten refusals in a row to stop.** Big
  tenants refuse about one page in five (jobs no longer public, it seems)
  and serve the rest, so three in a row came by chance: the live run left 21
  hosts alone that had each served 12 to 58 pages, J.B. Hunt with 498 to go.
  Pages a run is refused or cannot read are written to
  `storage/logs/backfill_left_waiting.txt` and a rerun reads them after the
  rest; a restart used to open every host with them.
- **Stored as a crawl stores it.** `_store` writes the version and drops the
  vector, so the matching pass that follows embeds and scores it, and the
  chunker makes it searchable. Each posting is committed as it lands; a
  stopped run keeps what it read, and a rerun reads only what is missing.
- **Looked at again before storing.** `_store` writes `closed_at = NULL`, and
  the list of what was missing is hours old by the end. A posting a crawl
  closed or filled since is skipped, never reopened or written over.
- **The index step is the crawler's own pass**, so with
  `POSTING_AUTO_PRUNE` on it prunes, as every crawl does.
- The readers' detail URLs are module functions now (`detail_url_for`), so
  a crawl and the backfill build the same address.

`tests/test_backfill_descriptions.py`.

## New postings wholly abroad are not stored (2026-10-28)

The crawler stored every posting a board listed and left the search area to
the scoring gate and the feed. After the 244 sheet boards were added, one
sweep stored 12,573 postings in six hours, 3,703 of them wholly abroad; the
owner had 9,175 deleted (backup first, list in
`storage/exports/non_us_postings/`). Boards poll hourly, so a deleted posting
came straight back as new.

`_store` now skips a **new** posting when `locality.wholly_abroad` says every
office it lists is abroad and `Settings.search_us_only` is on, beside the age
rule and with the same exception: a posting already held is still stamped as
seen, or `_close_missing` would close a listed job. What must not be undone:

- **One American office keeps the posting** ("San Francisco, CA; Toronto, ON").
- **No evidence is not evidence of abroad.** A location that names no place,
  a part no rule places ("2 Locations", Workday's list form), and a bare name
  shared with a Californian city ("Dublin", `_AMBIGUOUS_CALIFORNIA_CITIES`)
  are all stored, and the area rule decides at read time as before.
- **It follows the setting.** With `search_us_only` off everything is stored
  again from the next poll; postings skipped earlier come back only when a
  board is next read, since nothing was kept to restore.

`StoreResult.abroad` counts the skips and `abroad_postings_not_stored` logs
them per company. `tests/test_crawl_skips_abroad.py`.

## §16: additions of 2026-09-14, and what must not be undone

Moved here from the root `CLAUDE.md` on 2026-10-26, word for word, so it
loads only when work touches this directory. The root file keeps the
section heading and its safety rules.

Built against `docs/PROJECT_AUDIT_2026-09-14.md`. Each line is a property a
later change could quietly break.

- **Registry repair.** The 119 company rows predated `Company.slug`, so the
  source-status migration backfilled all of them to `no_website` and the
  dashboard asked for 119 URLs while 11,851 postings were open.
  `sync_registry` now also reads `retired:` and marks those rows `failed`,
  keeping earlier evidence under `previous`; `registry_health` diagnoses
  drift read-only. Live preview on 2026-09-14: 74 created, 181 verified,
  12 retired, Temporal and Runway moved boards. **Not applied** to the live
  database — `/setup` offers it.
- **Only the last month of postings is kept** (`POSTING_MAX_AGE_DAYS`, 30).
  The crawler does not store an old posting *new* to the database; one
  already held is still stamped as seen, because `_close_missing` closes
  whatever a crawl did not stamp, and a still-listed posting would be closed.
  `make prune-postings` deletes held postings that are closed or old, never
  one the owner applied to, swiped on, tailored a résumé for, or graded:
  `applications` and `resumes` point at postings `ON DELETE SET NULL`, and a
  tailored résumé that loses its posting reads as a base résumé. An undated
  posting is never deleted for its age. First run, 2026-09-30, after a
  verified backup: 19,807 deleted, 7 kept for the owner, the postings table
  226 MB to 39 MB, and chat search about 3x faster (940 to 329 ms).

  **The prune now runs itself** (`POSTING_AUTO_PRUNE`, on), at the start of
  every matching pass and by the same rules. The limit alone only stopped new
  old postings arriving: the day after that first run, 222 held postings and
  3,132 of their chunk vectors had aged out and were still searched. A
  posting's vectors go with it — `description_embedding` is on the row and
  `posting_chunks` cascades. The pass does not `VACUUM FULL`, which locks the
  tables search reads; the command still does, and now for every table a
  posting delete cascades into, read from the models. Its hand-written list
  had missed `posting_chunks`, the largest of them.

## A listing edit that keeps the description keeps its chunks (2026-11-18)

A chunk is current while its `content_hash` is the posting's, and `posting_hash` covers the
title, the location and the board's office facts as well as the description. So a Workday
listing that changed "2 Locations" to a city made every chunk stale: the next chunk pass deleted
them, their Qwen vectors went with them (`ON DELETE CASCADE`), and the same text went back to
the GPU. On 2026-11-18, 114 open postings held 1,915 vectors cut from a description that cut
the same chunks today.

`_store` now reads an edited posting's old description before the upsert, and when the
normalized text is unchanged moves the chunks cut from the replaced version to the new hash, in
the same transaction (`_same_description`, `_keep_chunks`). Chunks are cut from the description
alone, so their bge-small and Qwen vectors stay right. The old text is read with its hash and
trusted only when that hash is still the one `_store` read: another worker may have stored an
edit in between, and the chunks at the old hash were cut from the text before it. Chunks already stale before the edit stay
stale. The postings already stale on 2026-11-18 are not repaired: nothing stored their old text,
so they are re-cut and re-embedded once. `tests/test_chunks_survive_listing_edits.py`.

## Opt-in search-area admission

`CRAWLER_STORE_SEARCH_AREA_ONLY=false` preserves the default crawl. When
explicitly enabled alongside `SEARCH_US_ONLY`, `_store` also asks
`locality.area_exclusion` before inserting a NEW posting. It follows
`SEARCH_REMOTE_OUTSIDE_CALIFORNIA`; California and remote US offices stay.
A mixed list with an unplaced/unknown office stays because that office could
be in the area. Existing postings still update, reopen and receive seen stamps.
`StoreResult.outside_area` and `outside_area_postings_not_stored` count the
additional skips separately from the existing foreign/age counters.

This never deletes stored jobs or changes search visibility. Turning it off
lets subsequent polls admit previously skipped jobs. No live setting is enabled
by this change. `make check-crawler-locations` exercises the marked test database
and is included in gate 5. `tests/test_crawl_search_area.py` holds the opt-in,
unknown, mixed-office, widening and held-record cases.


Prospective admission measured read-only against the same 53,790 open-posting
snapshot on 2026-11-18 (treating each as new, normalizing its recorded source
locations): 53,775 admitted with the new flag off, 26,496 with it on; 27,279
additional skips, 15 excluded by the pre-existing foreign gate in both cases.
15,365 uncertain-office postings remain admitted. This is not deletion of held
rows: enabling the flag on the live database would retain all existing rows.
The original main vocabulary is used for this measurement; the separate foreign
vocabulary PR has its own audit counts. Live configuration stays unchanged.

## iCIMS/Jibe public careers reader (2026-11-18)

The discovery report names 37 iCIMS companies. This reader supports the Jibe
public careers variant actually observed at Aon, not every legacy iCIMS portal.
A fetched page must contain both its `window._jibe` tenant configuration and
an actual `app.jibecdn.com` script before discovery probes that origin's
`/api/jobs`. A privacy link or a vendor name in prose is not a board.

Live polite probes: two 10-job pages returned HTTP 200 and different IDs;
the API advertised 1,073 jobs. This verifies one representative board, not
all 37 companies or a full import. Before: no supported reader for this
board. After: discovery can verify it with one API page after reading its
career page. No live registry/posting changes were made.

Lists carry descriptions and source dates. Primary and every additional
location are preserved, with source country facts. Up to 200 ten-row pages
per crawl; short, repeated, changing-total, malformed, refused or capped
reads never authorize closing missing postings. All requests use PoliteFetcher
and the existing host floor. No shared-host exception was added. Forms and
login endpoints remain unsupported. Tests/provenance: `tests/test_icims_reader.py`
and `tests/fixtures/icims/README.md`; included in gate 5.

## Phenom career sites (2026-12-21)

The career-ops Map's week of the owner's titles showed 20 Cisco and 13 BAE
Systems postings Jobrunner never saw: both run Phenom sites on their own
hosts (`careers.cisco.com`, `jobs.baesystems.com`). `phenom.py` reads them
the way their own search page does.

- **Recognised from a page, never from a URL.** Every page on a Phenom site
  carries `var phApp = phApp || {...}` naming its `baseUrl`, widget endpoint,
  `refNum`, `locale`, `country` and `siteType`. `_read_page` takes the
  `baseUrl` (`https://careers.cisco.com/global/en`) as the board, as
  `icims.from_page` does for Jibe.
- **The site wins over the ATS its jobs apply through.** Cisco's real page
  names its Workday board in every job's `applyUrl`, and two boards on one
  page used to mean neither was taken. The `applyUrl` is where a form is;
  the page is the board. A company already verified elsewhere is not
  re-resolved: Cisco stays on Workday until the owner changes it.
- **Trusted only on its own host.** The settings are refused unless the
  endpoint is the page's own `/widgets`, the base is on the page's host, and
  `cdnUrl` is Phenom's CDN. Nothing is posted to a host the page did not
  come from.
- **Read:** the search page (settings, total), then `POST /widgets` for 100
  jobs a request: Cisco's 1,330 are 14 requests. A total that moves, a
  repeated or unreadable job, or more than `MAX_PAGES` (50) pages reads as
  truncated, and nothing closes. The search page is not hashed: it carries
  per-request tokens.
- **Offices and mode:** `multi_location`, each its own office with
  `source_remote` from `RemoteType` (Remote, Hybrid, "Onsite Only"), as
  Oracle does.
- **Text:** `{base}/job/{jobId}` (the bare id resolves; the title slug is
  cosmetic) carries a schema.org JobPosting, read by `details.hydrate`,
  five a crawl, `strict=False`.
- **robots.txt**, both sites on 2026-12-21: `/widgets`, search results and
  job pages allowed; `*/apply` and `*/px-widgets` refused and never read.
  Each site is the employer's own host, so the 5 s floor applies.

In `backfill.READERS` since 2026-12-22, on the owner's word.
`tests/test_phenom_reader.py`, in gate 5. Applying remains
unsupported.

## Oracle Recruiting public reader (2026-11-18)

The report names 33 Oracle Recruiting companies. An explicit HTTPS
`*.oraclecloud.com/hcmUI/CandidateExperience/{locale}/sites/{site}` URL is
required; host and site form the board identity. No guessed site, account,
application, internal requisition or secured endpoint is read.

Camden's own public JavaScript names the requisition list/detail APIs.
Polite probes read three list pages (all 54 distinct jobs, no truncation) and
one public detail; all returned HTTP 200. Before: unsupported. After:
discovery can verify that representative board with one list request. This
is not verification of all 33 companies or a live registry/posting import.

Crawls read at most 100 pages of 25. Totals, offsets and distinct IDs must agree;
otherwise the existing truncated-board path closes nothing. Descriptions use
`details.hydrate`, five requests per crawl and existing rotating caches.
A refused or malformed detail stops the board. Source primary country and
all secondary offices survive normalization; locale is never country evidence.
All requests go through PoliteFetcher, with no new shared-host exception.
`tests/test_oracle_reader.py` and `tests/fixtures/oracle/README.md` contain the
recorded public proof; the tests run in gate 5. Applying remains unsupported.

## Paylocity public reader (2026-12-21)

career-ops' registry names Paylocity boards, and the career-ops Map showed
US postings on them that Jobrunner never saw. A board is
`recruiting.paylocity.com/Recruiting/Jobs/All/<GUID>`: one page carries the
whole list as `window.pageData.Jobs` (no paging, no description), and each
job's page, `/Recruiting/Jobs/Details/<id>`, carries a schema.org JobPosting.

- **Found from a link, never guessed.** The id is a GUID. A job link names
  no board, so `job_systems` still names Paylocity for a careers page that
  carries only job links; a board link is read.
- **An id that is no one's board** redirects to `/Recruiting/Jobs/JobNotFound`
  (200, no `pageData`). The page is refused, never read as an empty board.
- **One host for every board**, not in `SHARED_API_HOSTS`: the 5 s floor of
  §2.6 holds across all Paylocity boards. `robots.txt` is a 404 (allowed).
- **Place:** the displayed `LocationName` plus the recorded country, because
  one recorded structured city was misspelt beneath a correct display name.
  `IsRemote` writes "Remote (...)"; a board told not to show a place gives
  none; internal postings are left out.
- Descriptions use `details.hydrate`, five job pages a crawl, and a bad job
  page leaves its posting pending (`strict=False`, as Breezy).

In `backfill.READERS` since 2026-12-22, on the owner's word.
`tests/test_paylocity_reader.py`, in gate 5. Applying
remains unsupported.

SmartRecruiters was looked at the same day and not built:
`api.smartrecruiters.com/robots.txt` disallows every agent but LinkedInBot,
and its careers pages build their lists from that API in the browser.

## Companies that match the owner's projects are crawled first (2026-11-19)

`runs.due_companies` orders due companies by how many of their open jobs directly require a
technology the owner's public, included, non-fork projects declare
(`skill_links.company_project_matches`), then by the schedule as before. `dispatch` gives each
task its own `run_after`, a microsecond apart in that order, because one transaction stamps
every task with the same `now()` and `claim_task` takes the oldest `run_after` first. Only the
order changes: poll intervals, host floors, robots.txt and the claim order between kinds (§24)
are untouched. With no saved links (before `make skill-links`), the schedule alone decides. On
2026-11-19, 270 of 1,036 crawlable companies led (NVIDIA 245 matching jobs, Accenture 59, Cisco
48); ranking the registry took 0.06 s. `tests/test_crawl_project_priority.py`.

## Workday is paced as one site (2026-11-23)

Every company's Workday host (`{tenant}.wdN.myworkdayjobs.com`) had its own
counter, so a pool of 40 workers reached about 210 boards within a second. On
2026-11-23 Cloudflare, in front of all of them, answered the crawler's client
429 on every board, `robots.txt` included. 210 of 213 boards had failed on
Nov 17 and Nov 23, and 150 had not been read since Nov 9.

**This change does not get Workday read again, and it was first described as
if it would.** It is not only pace. At 20:35 that day, after 90 minutes with no
Workday request from this machine, the crawler's client (`httpx`, User-Agent
`jobrunner`) got 429 on `robots.txt` while `curl` with the same User-Agent got
200, in the same minute. One `httpx` request at 19:25 had got 200, and that one
reading is what made it look like a limit that lifts. Cloudflare is refusing
this kind of client most of the time. Changing the client to look like another
one would be §2.5's bot-detection evasion, so Workday boards fail until that
changes on Workday's side, and the owner finishes Workday applications by hand
as before. To see whether it has, send one `httpx` request to one tenant's
`robots.txt`; don't dispatch boards to find out.

What this change is for: when Workday says 429, the crawler backs off all of
Workday at once instead of 210 boards knocking within a minute, and a pool can
never reach every tenant at once again.

- **`ratelimit.SHARED_ZONES`** lists `myworkdayjobs.com`, and `budget_key` maps
  every host under it to the zone. A 429 or `Retry-After` from any company is
  recorded against the zone, and both limiters fold a zone backoff into every
  company's wait, so one refusal backs all of Workday off. robots.txt,
  redirects, Crawl-delay and pacing stay per host.
- **Paced per company since 2026-12-08** (owner: "we need solution"). From
  2026-11-23 the zone was also paced as one host at 5 s: all of Workday got 12
  requests a minute, and 197 boards (about 1,670 pages) took 2.5 to 3.5 hours
  while Cloudflare refused 4 times in an afternoon. Each company now keeps
  §2.6's 5 s on its own counter, which is §2.6 as written.
- **A task for a busy host gets a turn of its own and gives its worker back**
  (`defer.defer_if_host_busy`, 2026-12-22). Turns are the host's delay apart,
  counted per kind, so a board read never queues behind company checks (§24).
  Sent back to one moment instead, they met again until each hit
  `MAX_DEFERRALS` and slept in the line. Discovery asks this before its first
  directory request too: 836 of 1,117 waiting checks asked Ashby first, and
  280 that needed only their own site waited behind them.
  `tests/test_busy_host_line.py`.
- **A link that names a board is that board** (2026-12-22). The directory
  took the link's host for the company's website, so every
  `job-boards.greenhouse.io/...` row had Greenhouse's own board asked for
  first: 2,106 of the 2,107 Greenhouse boards confirmed that night, half its
  requests. Ten companies got a same-named board instead of their link's.
  `find_boards.board_named_by` is asked before the directory, and the line
  joined is that board's API, not the host the link opens.
- **A turn is the first free one, not the end of the line**
  (`defer._free_turn`). Counted from the line's length, a task that lost its
  turn went to the back and left a hole. Nothing was due for 17 minutes with
  2,800 checks waiting.
- **robots.txt is read once an hour a site, not once a task**
  (`robots._shared`). Each task's fetcher read it again, one request a check
  that the per-host spacing never counted. Only rules that were read are
  shared: a Mac that was offline must not refuse every site for an hour.
- **A new board is read once** (`handoff.py`). Discovery keeps the page it
  confirmed the board with, in this process for five minutes, and the first
  crawl uses it. It was asked for twice, and Ashby's 2 s floor (§2.6) is what
  bounds how many boards an hour can be read. No worker count changes that.
- **At most `defer.zone_boards_at_once()` Workday boards are read at once**
  (`CRAWLER_ZONE_BOARDS_AT_ONCE`, 8; 2 until 2026-12-08). This is what keeps
  the 2026-11-23 burst (about 210 tenants within a second) from recurring: 8
  boards at 5 s is at most 1.6 requests a second to the zone. The rest are
  handed back for `ZONE_RECHECK_S` and do not spend retries.
- **A board counts only the boards claimed before it** (`locked_at`, then id).
  On 2026-12-03 the 20 boards left from a pass had all been handed back at
  once, so they came due together, each saw the other 19 running, and all 20
  were handed back every two minutes for over an hour without a board read.
  Counted in claim order, the first boards of a burst go ahead, up to the cap.
- **Cost:** a full Workday read is about 3,200 requests (2,160 list pages,
  1,065 details): about 4.5 hours with one zone counter, and about an eighth
  of that with 8 boards on their own counters. The description backfill is
  paced per host too, and still backs off with the zone.
- **The backfill reads one Workday company at a time** (`backfill.ZONE_HOSTS`,
  2026-12-23). It had no cap, opened 48 in one second, and all six paced runs
  in December were refused into stopping within 10 minutes. Four at a time
  passed a 49-second trial and failed the real run: 192 Workday pages in 49
  minutes, then stopped. After each 429 the four waited out the zone's minute
  together and asked again in the same second (65 of 84 refusals came two or
  three at once). One at a time, 32 pages in 3 minutes met no refusal, which is
  too few to promise a long run. Other sites are not held up: the zone's turn
  is waited for before a place among `MAX_HOSTS`.
- **A crawl's five job pages go to IT roles in the owner's area first**
  (`details._wanted`), then to the rest in the order they had.
- **If the 429s come back:** lower `CRAWLER_ZONE_BOARDS_AT_ONCE`. At 1 it is
  one board at a time; the zone backoff applies at every setting.

`tests/test_workday_zone.py`.

## A big Workday board is read for its IT families (2026-12-08)

The owner reads IT roles only. Of 41,986 open Workday postings on
2026-12-08, 6,118 were IT roles: TJX listed 2,180 for 4, O'Reilly 2,891 for
15, each about 100 pages a pass. `workday_it.py`; on unless
`CRAWLER_WORKDAY_IT_FAMILIES=false`.

- **Which boards.** The crawl passes the open IT postings it holds
  (`held_it`); with them, a board listing `IT_ONLY_FROM` (400) or more that
  names a job-family filter (`jobFamilyGroup`, then `jobFamily`) is read by
  family. Discovery and the backfill pass nothing and read as before.
- **Which families.** Each family's first page is read. One listing an IT or
  IT-adjacent title (`it_titles.is_it_role` with every `ADJACENT_GROUPS`), or
  holding 20 postings or fewer, is read whole. The others stop there, which is
  also where a newly posted job appears.
- **Closing.** Such a read is `partial`: it closes nothing and is not a fault
  (`crawl_partial_read_not_closing`). When an open IT posting we hold is in no
  family read, every family is read, so a posting that left is closed by a
  whole read, unless the board cannot be read whole (a family past 2,000, or
  no second filter agreeing on the total). Then it stays partial: reading
  everything would close nothing and repeat every pass.
- **Live, TJX:** 28 requests and 2.3 minutes, against about 100 pages; 18 of
  20 families read, 72 IT or IT-adjacent postings found where the 2,000-cut
  read had stored 4.

`tests/test_workday_it_families.py`.

## A board holding no IT role is polled weekly (2026-12-08)

The owner reads IT roles only ("we need only IT related jobs ... rest useless
for me"). On 2026-12-08, 193 of the 783 companies holding open postings held
no IT or IT-adjacent title (`it_titles.is_it_role` with every
`ADJACENT_GROUPS`), 35 of them on Workday; Dollar Tree alone was 2,359
postings, about 120 pages read every pass for nothing.

- **After a successful crawl**, `runs.record_attempt` sets such a board's next
  poll `CRAWLER_NO_IT_POLL_INTERVAL_S` out (a week; 0 to 30 days, 0 is off),
  when that is longer than its own interval.
- **A board with nothing stored keeps its interval.** Nothing stored is
  nothing known, and a new board has to be read to be judged.
- **A failing board keeps its backoff**; closed postings do not count.
- Postings are still stored as before, IT or not, so counts stay whole. A
  board that starts posting IT roles is seen within the week.

`tests/test_no_it_poll.py`.

## career-ops' employer registry (2026-12-21)

career-ops v2.0 ships a registry of about 60,000 employer boards
(`employers/boards/<ats>/*.ndjson`, CC BY 4.0). `make import-career-ops
src=<checkout>` keeps the boards on systems we read (Workday left out),
drops the EU ones, and writes `storage/board_directories/career-ops-registry.csv`
with its attribution beside it. Offline; 1.4 s over the real registry.

One file, two readers. Discovery reads it as a third board directory, so a
proposal still has to pass `confirms`. `register=1` adds the rest as
`unverified` candidates through `register_candidates(create_only=True)`.

What must not be undone:

- **A held name is left alone, whatever its status.** Plain `register`
  updates an unverified row of the same name: its ats, slug and
  `source_file`. Here that would hand the owner's sheet row a same-named
  employer's board, the Artemis case in `board_directory.confirms`.
- **A held board is left alone too**, under any name (`held_boards`):
  "Stripe, Inc." on greenhouse/stripe is the board our "Stripe" polls.
- **Six hours, not the column's hour** (`POLL_INTERVAL_S`). About 6,000 of
  the boards are on Greenhouse, over three hours a pass at the 2 s floor. A
  board whose postings are all abroad stores nothing, so the weekly no-IT
  interval never reaches it.

Measured 2026-12-21 against the live table (read only): 18,681 kept, 770
boards and 146 names already held, **17,478 would be created** (Greenhouse
5,880, Ashby 3,714, Workable 3,135, Lever 1,965, Breezy 1,741, Oracle 706,
Rippling 337). As a directory it gives 50 more of the 3,424 unresolved
companies a board to probe (141 to 191).
