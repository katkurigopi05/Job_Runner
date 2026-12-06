# Notes on the dashboard

Moved here from the root `CLAUDE.md` on 2026-10-11, word for word, so they
load only when work touches this directory. "§N" below is a section of
the root file, which keeps every heading and says where each section went.

- The review screen's document panels are in `packages/tailor/CLAUDE.md`.

## All minimatch engines patched (2026-11-03)

Dependabot #52 identified CVE-2026-118764 (GHSA-g3hv-75wg-m249), fixed in
minimatch 11.0.1. The initial parser-only pin left legacy 3.1.5 installed
and reduced the full audit from 14 to 13 moderate entries. The owner asked
for complete remediation; no vulnerable engine remains in the lockfile.

The parser still gets minimatch directly, pinned in `overrides`. Scoped overrides route the six legacy
ESLint consumers through the private `tooling/minimatch-compat` adapter.
It preserves their callable CommonJS export while delegating all matching
to upstream minimatch, installed as `minimatch-engine`. The alias keeps npm from
recursively applying a legacy override to the adapter's own engine. Both
npm 10.9.4 (CI toolchain) and npm 12.0.1 clean installations passed without
relaxing npm's remote-fetch policy. Existing platform metadata is preserved.

This is a compatibility layer for the APIs those consumers use, not a full
replacement for every minimatch 3 API. In particular, import/no-internal-modules
only uses `makeRe(pattern).test(path)`: the adapter supplies `.test()` through
v11's nonrecursive matcher, not a RegExp or the removed regex engine. Seven
Node tests cover the callable export, defaults/options, constructors, ESM
interop and real React, accessibility and import lint rules. CI runs them.

2026-12-06: both pins moved from 11.0.1 to 11.0.10 for Dependabot #55-#58
(GHSA-cf2h-pxjq-68xw, fixed in 11.0.7; GHSA-c859-jr93-m5j4, fixed in
11.0.8). 11.0.10 needs Node 20 or later. In the same change, cross-spawn
went to 7.1.2 in the lock (#54, GHSA-ghv9-86vm-4v8m); eslint asks for
`^7.0.6`, so no override was needed. After it, `npm audit` reported 0.

Measured: full `npm audit` **zero vulnerabilities**, including development
dependencies (previously 14 moderate); production audit also zero. The offline
security floor failed first on 3.1.5, then the focused Python checks passed
**93 tests**. Clean install, ESLint, TypeScript and production build passed.
No direct runtime package, application behavior, live database or running
checkout changed. Reverting the patch restores the former dependency tree
and its advisory; remove the adapter only when upstream consumers support
the patched API. Never use `npm audit fix --force` to downgrade lint tooling.
GitHub closes the alert after the owner merges and the default branch rescans.

## Keep the assistant open while reading a posting (2026-11-02)

The assistant's `PostingLink` navigated to `/postings/{id}` in the chat tab.
That unmounted `Assistant`, whose conversation and provider choice live in
React state; returning mounted an empty conversation. Source links now use
the existing `POSTING_LINK` policy, so the original assistant stays mounted.
Cited sources and the expanded match lists share this component.

The dashboard link-policy check failed for the assistant before the change;
afterwards all 24 link-policy and dashboard-effects checks passed, along with
Ruff and the dashboard production build (including lint and types). CI then
caught the 800-line source limit at 801; removing the redundant link comment
restored 800, and the size guard plus the nearby assistant checks passed.
Chat storage, intentional navigation away and its stream-abort rule were left
alone. The same small component patch was applied to the frontend worktree
serving port 3001, preserving its notes toggle and provider controls.

## Notes behind a header icon (2026-11-02)

The owner asked for a notes symbol that opens the editor on click. `SideNotes`
now lives in the header and starts closed, so the old side column is released.
The icon toggles the panel; opening focuses the editor and Escape closes it
and returns focus to the icon. Hiding keeps the editor mounted and its draft
intact. The browser-only storage key and explicit Save button stay the same.

Measured before editing: the served page had no notes toggle. Afterwards its
single labelled button controlled a hidden panel, and clicking it in Chrome
opened the editor with keyboard focus. ESLint, TypeScript and the production
build passed. Changes were made in a worktree; the owner's running checkout
and stored notes were left alone.

## The crawler indicator does not guess through a disconnect

`crawler-spider.tsx` polls the queue status rather than inferring activity from
an old crawl row. Its rendering decision lives in `lib/crawler-state.ts`, where
controlled fixtures hold five distinct states: checking, working, stalled,
idle and unavailable. A failed refresh replaces any earlier walking state with
`crawl status unavailable`; it never keeps animating stale work or disappears
as though the queue were idle. The API's lease/heartbeat tests remain the
authority for whether work is running or stalled; the browser only renders that
verdict.

## §3: the frontend row, and the two effect libraries

The frontend line originally said shadcn/ui. It was built without it, and the
row now says so. The components are small and few, the theme is ported wholesale
from another project of the owner's, and a generator that writes files into the
tree buys little when there are a dozen of them. Recording the deviation matters
more than the choice: a stack table that describes something the repo does not
contain is worse than either option.

**Two effect libraries, since 2026-10-05.** `border-beam` and `thinking-orbs`
(MIT, no dependencies of their own, from `Jakubantalik/Libraries.dev`) are the
dashboard's first runtime dependencies beyond Next and React. The owner asked
for them and approved the two placements, and each has exactly one: the orb in
the assistant while a question is out, the beam round the heading of the card
at the head of `/review`. `globals.css` rule 2 is one meaning per accent, and a
travelling light is a louder accent than a colour; `tests/test_dashboard_effects.py`
holds the two placements and the exact pins. `/chat` grew 109 to 120 kB of
first-load JavaScript and `/review` 120 to 143 kB.

Four things about `border-beam` that only its built file and a screenshot
showed, each handled in `review-card.tsx`:

- Its `theme="auto"` reads the system preference and never `[data-theme]`, so
  with light picked in the toggle on a dark system it drew for dark.
  `lib/display.ts` resolves the theme by `globals.css`'s own rule and passes it.
- It reads a detected corner radius of zero as "not found" and falls back to
  16px, which rounded every card in the queue. The radius is passed.
- It sweeps by angle. Round the whole card, which runs to several screens, the
  light spent its cycle on the long sides and was out of view; it goes round
  the heading.
- Its travelling kind leaves reduced motion to the caller, so the beam is
  switched off there. Every card is wrapped and `active` chooses, because
  wrapping only the lit card would remount the next one as it moved up and drop
  the answers typed into it.

## §3: the dashboard binds loopback, and why

**This paragraph used to say `0.0.0.0`, and that is now reversed.** The reason
for the LAN bind was real — reading the review queue from a phone away from the
desk — and the reason for reversing it is that the cost was larger than this
paragraph understood. It described the risk as "who can reach the dashboard".
The actual reach was the **API**, in full, with no authentication.

`apps/web/next.config.ts` rewrites `/api/:path*` to `127.0.0.1:8000`, and
`apps/api/middleware.py` refuses non-loopback callers by reading the socket
peer. Through the rewrite that peer is always the Next server, on loopback. So
the guard never saw a network client and never had cause to refuse one. It is
not the `--proxy-headers` hole the middleware's docstring warns about; no header
is involved, and no misconfiguration. Binding the dashboard to the LAN was
sufficient on its own.

Measured, with `make api` on 127.0.0.1 and `make web` as it was:

```text
GET  http://127.0.0.1:8000/health        from a LAN address -> refused
GET  http://<lan-ip>:3001/api/health     from a LAN address -> 200
GET  http://<lan-ip>:3001/api/candidates from a LAN address -> 200   (PII)
GET  http://<lan-ip>:3001/applications   from a LAN address -> 200
POST http://<lan-ip>:3001/api/applications                  -> 400, not 401
```

The last line is the one that settles it. A validation error means the request
reached the handler: the write path — the one that submits real job
applications under the owner's name — was reachable from the network.

Two smaller corrections come with it. This paragraph claimed "`next start` is
unchanged and still binds localhost": it never did. `next start` took no `-H`,
and Next passes an undefined hostname straight to `server.listen`, which binds
every interface. And "set it back on an untrusted network" was advice nobody
can act on before the fact — the exposure is the default, and the café is
exactly where you forget.

The phone case is kept as an opt-in rather than deleted: `JOBRUNNER_WEB_HOST`
(and `JOBRUNNER_WEB_PORT`) override the default in both scripts, so
`JOBRUNNER_WEB_HOST=0.0.0.0 make web` is the old behaviour, typed out, on a
network the owner has decided to trust. `tests/test_dashboard_binds_loopback.py`
holds the default, and holds these documents to it — the stale `next start`
claim survived in two files precisely because nothing checked prose.

### A page on another site, through the owner's own browser

Found by the 2026-10-14 audit, confirmed live on 2026-10-15: the API, the
dashboard's `/api` proxy and its pages all answered `Host: evil.example` with
200. Binding loopback does not cover this. DNS rebinding points a domain the
attacker owns at 127.0.0.1, so a page on it reaches this machine from the
owner's own browser, which treats it as same-origin and lets it read the
replies. From the dashboard that is the review queue, and the approve action.

What the browser will not let the page change is the `Host` it sends.
Everything here is reached by `localhost` or an IP address, never by a domain
name, so a domain is refused. That includes a phone on the LAN under
`JOBRUNNER_WEB_HOST`, which uses the address. Two places, because neither
can see the other's requests:

- **`src/middleware.ts`** runs on every path, no `matcher`: 403 for a
  `Host` naming a domain, or a write whose `Origin` does (`null` included).
  The rule is `src/lib/local-host.ts`, which `tests/test_rebinding_guard.py`
  runs through `node` rather than restating.
- **`apps/api/middleware.py`** does the same for direct callers, and reads
  `X-Forwarded-Host` too. Next's proxy rewrites `Host` to the API's own
  address (`changeOrigin: true`) and puts the browser's there. Server
  actions call the API from loopback with no browser `Host` attached, which
  is why the dashboard needs its own check.

After: the rebound `Host` gets 403 from the dashboard and 401 from the API,
`localhost` and `127.0.0.1` still get 200, and the status stream still
arrives through the proxy uncompressed.

## From §15: What the gates do and do not prove

### Nested forms on the review card

Found while adding the editor, and worth recording because it was silent.

`TailoringCompare` renders forms of its own, and the review card wrapped it in
the approve `<form>`. An HTML parser drops a nested `<form>` start tag, so on
the server render those buttons were inert — the feature worked when reached by
client-side navigation and not on a fresh load, which is the hardest kind of
bug to believe a report of.

The approve form no longer wraps the document panels. Its button and note bind
to it by `form` id instead, and `Submitting` takes `pending` explicitly because
`useFormStatus` reads the enclosing form and a detached button has none. Served
HTML for `/review` now has form nesting depth 1.

### Using it felt tense, and two mechanical choices were most of the reason

The owner's words. Not that the dashboard was ugly — that applying for jobs
through it felt worse than it needed to. Worth measuring rather than
sympathising with: **56% of the interface's sentences contained a negation or
a warning.** Every reassurance was phrased as a prohibition, every empty state
opened with "Nothing", and the app talked mostly about what it would not do
and what the owner lacked.

Two of those were structural rather than verbal.

**The feed showed only what you lack.** `/matches` rendered `missing_terms`
three times and `matched_terms` zero times — the API had been sending both all
along. So the screen's answer to "how do I look for this job" was eight chips
of absent skills and nothing about the ones on the résumé. Fit now leads, in
the positive colour, on the face of the card; the gaps sit inside the
breakdown and no longer open with the word "not".

**The score graded the owner against an unreachable bar.** It is a cosine
similarity, and §15 already recorded that the shipped 0.75 threshold was
unreachable — the first real run peaked at 0.271. On the owner's current
database: **74 matches spanning 0.000–0.081, thresholds of 0.75 and 0.0.** A
big "8%" on every card reads as "you are a poor fit for everything", and it
does not mean that.

The first attempt at this replaced the number with a word and kept comparing
against the threshold, which is worse: with those numbers every posting is a
"long shot" under one profile and a "strong match" under the other. Both
collapse. **The label is rank within the feed** — measured spread on the live
data: 5 / 13 / 17 / 15 across four labels. Rank cannot degenerate, and "near
the top of what you are being shown" stays true whatever the absolute scale
turns out to be. Clearing the owner's own threshold is reported separately,
because that is the one number they actually set.

`legitimacy.py` reached this conclusion first, for the other score in this
app: "a tier and a findings table, never a number", because a number invites a
precision the thing does not have. This is the same argument arriving late.

The verbal half: the line on every page went from "Nothing submits without
your approval" to "You approve every application before it is sent" — the same
promise, and only one of them opens by naming what will not happen. The
warning that renders most often, work authorization "Unknown", went from three
lines to one. The home page's headline numbers were two counts of work not
done out of four; one is now work done. The ratio is 50% and should not be
driven lower by deleting real warnings — a résumé an ATS cannot parse needs to
say so.

`tests/test_feed_reads_as_encouraging.py` holds the two structural ones, since
both are a one-line revert away and neither would fail anything else.

### The tracker dropped five of seven outcomes, and looked fine doing it

Phase 6's whole deliverable. Found by screenshotting the dashboard rather than
reading it: the page rendered a heading, a paragraph, and nothing at all, while
the database held two rejected applications.

The column keys came from the wrong enum. `Classification` is what an inbound
*email* is; `Outcome` is what lands on the application, and the board was keyed
on the first:

| column key | what the API sends | matched |
|---|---|---|
| `rejection` | `rejected` | never |
| `info_request` | `info_requested` | never |
| — | `assessment` | no column |
| — | `acknowledged` | no column |
| — | `awaiting` | no column |

Five of seven, including the one §15 argues is the most time-critical: an
assessment is an opportunity with a deadline, and the window closes while the
tracker looks calm.

**It did not look broken, and that is the part worth keeping.** `columnFor`
returned a non-null key, so `tracked.length` was 2 and the "nothing submitted
yet" empty state did not fire either. The failure produced an empty `<div>`
between the header and the footer — no error, no zero, nothing to notice.

Two fixes rather than one. The keys are `Outcome` values now, and
`columnsFor` renders an unnamed column for any outcome nothing matched, so the
next value added to the enum surfaces unstyled instead of vanishing. A column
nobody designed is a much smaller problem than an application nobody can see.

`tests/test_tracker_columns.py` reads the TSX and the enum rather than a list
of expected strings, which would be a third place for the same drift, and it
is in `GATE6_TESTS`. Against the old keys it fails on five outcomes.

### The design pass, and what it turned up

`/matches` was a 31,000px wall and `/` was fine, which is what said the tokens
were not the problem. Four habits were, and they are written into
`globals.css` because a rule nobody can point at is a preference: **mono is
for values, not prose**; **one meaning per accent** (amber had drifted onto
eight missing-skill chips per card, so the "needs you" colour was the most
common thing on a card needing nothing); **proximity carries the grouping**;
**no boxes inside boxes**.

Two of the findings were not cosmetic at all, and both came from looking at a
rendered page rather than at source:

- The tracker, above.
- **The same score read `8%` on `/matches` and `0.081` on `/swipe`** — one
  number, two notations, on two screens the owner moves between while making
  the same judgement.

And one thing the screenshots caught that no test would have: `/matches`
returned **500** on a database where the `citizenship_status` migration had
not been applied. That is ordinary — a model column without its migration is
always a hard failure — but worth knowing that it takes the whole page rather
than degrading, because the review queue is what the owner opens first.

`profiles.citizenship_status` also had no control. The column, the schema, the
filter and the tests all shipped in one commit and the owner had no way to set
the value, so the citizenship filter could never fire on real data. It is on
`/profile` now, inside the work-authorization aside, and the screen states the
distinction the column exists for: this one filters, the box above it is what
gets copied onto a form.

### The dashboard put the API on the network, and the guard could not see it

Reported by a reader of the source and confirmed by running it. Worth recording
because the control that failed was working exactly as designed, and was
looking at the wrong end of the connection.

`apps/api/middleware.py` refuses non-loopback callers by reading the socket
peer, which cannot be forged. Its docstring names the one way that goes wrong —
`uvicorn --proxy-headers`, which makes the app trust `X-Forwarded-For`. That is
not what happened here. `next dev -H 0.0.0.0` bound the dashboard to every
interface, and `next.config.ts` rewrites `/api/:path*` to `127.0.0.1:8000`, so
the peer FastAPI saw was always the Next server, on loopback. No header, no
misconfiguration, no flag: the shipped default was enough.

The measurements are in §3. The line that settles it is
`POST /api/applications` answering **400, not 401** — a validation error means
the request reached the handler, so the endpoint that submits real applications
under the owner's name was reachable from the LAN.

Both scripts now bind `127.0.0.1`, and `JOBRUNNER_WEB_HOST` is the opt-in for
the phone case that motivated the original exposure. Two things are worth
keeping visible beyond the fix:

- **`next start` was never loopback-bound**, though §3 and `docs/USAGE.md` both
  said it was. It passed no `-H`, and Next hands an undefined hostname to
  `server.listen`, which binds everything. A wrong reassurance is worse than
  none: it is what a reader checks against before deciding whether they are
  exposed.
- **The guard is unchanged and still worth having.** With the dashboard on
  loopback it is what refuses a direct `uvicorn --host 0.0.0.0`. It was never
  wrong; it was answering a question about the proxy rather than about the
  person.

`tests/test_dashboard_binds_loopback.py` holds the default, and holds these
documents to it — the stale `next start` claim survived in two files precisely
because nothing checked prose. It allows a retraction to quote what it
retracts, because this file's convention is to record what a paragraph used to
say rather than edit it away.

## The spider says how much is left (2026-10-19)

The owner kept asking how long the crawl had to go. `/crawl/status` now
carries `backlog` (`packages/crawler/progress.py`): for boards, discovery and
the deep dive, what is left, the last half hour's pace, and an estimate. The
header shows it beside the spider ("discovery 2,621 left ~4h 44m · deep dives
2,132 left after discovery"), with the detail in its tooltip. Two rules:

- **An estimate only from a measured pace.** A stage that has not moved in
  the last half hour shows no time; one waiting behind another names it.
- **Only from a fresh response**, like the spider: a count from a poll that
  failed would read as current.

It is hidden below the `lg` breakpoint, where the header has no room.
`tests/test_crawl_progress.py`, `tests/test_crawler_spider_ui.py`.
