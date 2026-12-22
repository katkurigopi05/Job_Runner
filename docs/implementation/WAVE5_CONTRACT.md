# Wave 5 contract: career analytics, recruiter follow-ups, offers, calendar

Approved by the owner, 2026-12-21, with the three recommendations in G and one
rule: **the calendar is in Pacific Time**. Everything here reads data that is
already on this machine, or that the owner types in. Nothing is sent to an
employer or recruiter, nothing is written to a calendar, and no model makes up
a figure.

Four parts, each its own branch off `feat/wave5`, merged into one PR the way
wave 4 was.

## A. Career analytics (backend `packages/analytics`, page `/insights`)

Built on `packages/analytics/funnel.py` and `cadence.py`, which already count
stages, rates and response times.

- **Conversion by group:** for applications grouped by **source** (ATS or
  posting source), **company**, **résumé version** (the base résumé a
  tailored one came from), and **role family** (`packages/matching/roles.py`).
  Each row counts submitted, replied, interviewing, offered and rejected, with
  the median days to a first reply.
- **Small numbers stay counts.** A group with fewer than 5 applications shows
  "3 of 4", never "75%", and the page says the sample is small. No trend line
  is drawn from fewer than 3 points.
- **Salary trends:** the posted ranges (`Posting.salary_min/max/period`),
  normalised to a yearly figure, by role family and month. These are
  employers' posted numbers. The owner's own salary expectation is never read
  here (§2.2).
- **Skill trends:** how often each skill appears in open in-area postings per
  week, from the skill links the extractor already writes, against whether
  the owner's base résumé backs it. This reuses the vocabulary; it does not
  read text again.
- **API:** `GET /analytics/conversion?by=source|company|resume|role`,
  `GET /analytics/trends/salary`, `GET /analytics/trends/skills`. Read-only,
  under the localhost guard, with the shared error envelope.
- **Charts** are hand-drawn SVG, like the existing rate charts. No chart
  library.

## B. Recruiter threads and follow-up drafts (page `/tracker`, new tab)

- **Threads:** per application, the recruiter messages already routed to it
  (`InboundMessage` via the `+app{id}` alias): who wrote, when, how long since
  the last word from either side. Read from what is stored; no new mail
  access.
- **Follow-up drafts:** the owner presses "Draft follow-up" on an application
  that has gone quiet (the existing `cadence.silence` thresholds). The draft is
  written by the **local model** (`LLM_TASK_CHAT` local route) from the
  posting, the application dates and the last message. Kaggle only when the
  owner ticks it for that draft, and recruiter mail goes to Kaggle only with
  `share_mail` ticked too (§14). Without it Kaggle gets only the date of
  the last message: when, never what (review 164). A message that touches a
  §2.2 topic is never quoted to any model.
- **The screen is a backstop (owner, 2026-12-21).** A word list cannot tell
  every employment claim from an ordinary sentence (reviews 164-167). The
  safeguards are that no fact about the owner is in the prompt, that every
  draft is shown with "Check before sending: never state your work
  authorization, work history or pay", and that nothing is ever sent. The
  owner chose this over fixed-template drafts.
- **Drafts only.** The page shows the text with a Copy button. There is no
  send path in code, and a test asserts no route, task or MCP tool can send
  mail. Drafts never state work authorization, employment history or salary
  (§2.2): those topics are refused before the model is reached, through
  `apps/api/protected_questions.py`.
- Drafts are stored as text on the application's history, so the owner can
  see what they copied and when.

## C. Offers (page `/offers`)

- **Entered by the owner, nothing else.** One row per offer: company, title,
  linked application (optional), base, bonus (target %), equity per year,
  sign-on, currency, location, work arrangement, PTO days, start date,
  decision deadline, notes. No field is ever filled from a posting or a model.
- **Comparison is arithmetic in code:** first-year and steady-state total,
  and a decision matrix where the owner sets the criteria and weights
  (pay, growth, commute, team, and their own) and scores each offer 1-5. The
  page shows how each total is made.
- **Offers stay local.** They are never put in a model prompt, Kaggle
  included; the assistant refuses questions about them (an addition to the
  §2.2 salary refusal); and no MCP tool reads them. A test holds each of these.
- Deadlines feed the existing reminders (`packages/tracking/reminders.py`)
  and the `.ics` export, on the owner's own backends only.

## D. Calendar, read-only (page `/tracker`, "Upcoming")

- **Source:** an `.ics` file the owner exports, or (owner's choice below) their
  calendar's private iCal address. That address is a credential: it goes in
  the vault (`packages/core/vault.py`), is never logged or shown again, and is
  fetched at most every 30 minutes.
- **Parsing:** `icalendar` (BSD-2) with recurrence expanded over the next 60
  days. Events are stored as text (title, time, place, UID); descriptions and
  attendee lists are not stored.
- **Pacific Time throughout (owner, 2026-12-21).** One constant,
  `CALENDAR_TZ = "America/Los_Angeles"` in `packages/career/contracts.py`.
  Times are stored as UTC (`timestamptz`) and always shown in PT with the
  daylight-saving offset of that date (PST or PDT, labelled). An event with
  an explicit zone (UTC included) keeps that zone's wall time when expanded;
  only floating times are read as PT. All-day events stay dates in PT, never
  shifted to the day before. Recurrence is expanded, and the 60-day window
  measured, in PT, so a weekly 10:00 meeting stays at 10:00 across the March
  and November changes. Offer deadlines, reminders and the `.ics` export of
  them use PT too. Tests cover both DST change days.
- **Matching to applications is a suggestion.** An event whose title names a
  company with an open application is offered as "Interview with X?"; it
  links only when the owner confirms. Interview prep (`interview-autoprep`)
  can then start from it, as it does from an invitation email.
- **Never writes.** No create, update or delete on any calendar, and a test
  asserts the client has no write method. Writing stays out until the owner
  authorises it separately.

## E. Storage

One migration: `offers`, `offer_criteria` (the owner's weights),
`calendar_events`, and `application_followups` (draft text, created_at,
provider). Nothing for analytics, which is computed on request, with a 5-minute
in-process cache.

## F. Who builds what

- **codex-3:** part A (backend and API) and the migration.
- **claude-2:** part C (offers, back and front) and part D (calendar); both
  touch §2.2 or a credential, so they get a Claude build and a codex-3
  review.
- **kaggle-1:** part B's thread view and tests over fixtures; claude-2
  reviews the draft prompt.
- **agy-2:** none (Gemini usage, owner's decision 2026-12-21). The `/insights`
  page goes to claude-2 or codex-3.
- **Lead:** this contract, the shared models file, merges, full checks, PR.

## G. Owner decisions (2026-12-21)

1. **Calendar source:** an `.ics` upload **and** the private iCal address,
   kept in the vault.
2. **Follow-up drafts:** the local model, with a per-draft Kaggle tick.
3. **New dependency:** `icalendar` (BSD-2) approved.
4. **The calendar is in Pacific Time** (section D).
5. **Offer questions in chat are answered** (owner, 2026-12-21). Saved offers
   never reach a prompt, an MCP tool or a log, and tests hold that. A
   question the owner types about an offer is answered by the chosen chat
   model like any other. The refusal patterns in `protected_questions.py`
   are a backstop for the obvious phrasings, not a promise to catch every
   one.

## H. Checks before the PR

Full suite on a fresh test database, migration up/down/up, ruff, mypy, tsc,
eslint, web unit tests, Playwright on the production build
(`E2E_MODE=start`), and `next build` sizes. The §2.2, no-send, no-write and
no-model-for-offers tests are merge gates for this wave.
