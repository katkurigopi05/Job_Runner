# Job Runner Usage Guide

Job Runner is a local job-search and application assistant. You can use it through the web dashboard, talk to it from an MCP-enabled coding assistant, or call its local API directly.

The safe default is simple: Job Runner may find, prepare, and fill an application, but it stops for your approval before submitting. If it cannot answer a question safely, it also stops and shows you the employer's exact wording.

## Command types at a glance

This project has three kinds of “commands.” They are related, but they are not interchangeable.

| Type | Example | Where to use it |
|---|---|---|
| Shell command | `make api` | A terminal opened in the project directory |
| Dashboard path | `/review` | After `http://localhost:3001`, for example `http://localhost:3001/review` |
| MCP tool | `review_queue` | Called by an MCP-enabled assistant, usually through a plain-language request |

Job Runner currently has no custom literal slash commands such as `/apply` or `/status`. A slash in this guide normally means a dashboard path. When using Claude Code or another MCP client, ask in plain English; the client selects the appropriate Job Runner tool.

## 1. Requirements

Install these before the first run:

- Python 3.12
- Docker Desktop or Docker Engine with Compose
- Node.js and npm
- Chromium for Playwright
- Pango and related native libraries for résumé PDF rendering
- Optional: Ollama for the private, local dashboard assistant

On macOS, install the PDF libraries with:

```bash
brew install pango cairo gdk-pixbuf libffi
```

## 2. First-time setup

Run all commands from the repository root:

```bash
cp .env.example .env
make install
.venv/bin/playwright install chromium
make nltk-data
make web-install
make up
make migrate
make doctor
```

What each command does:

- `cp .env.example .env` creates your private local configuration. Never commit `.env`.
- `make install` creates `.venv` with Python 3.12 and installs the backend and development packages.
- `.venv/bin/playwright install chromium` installs the browser version required by the worker.
- `make nltk-data` downloads the POS tagger the fabrication guard uses. Skipping it does not fail: the guard falls back to a capitalization heuristic that cannot see a lowercase invented claim, and `make doctor` reports which one is active.
- `make web-install` installs the dashboard's Node packages. `make web` does not do this for you.
- `make up` starts Postgres and pgvector in Docker.
- `make migrate` creates or updates the database schema.
- `make doctor` checks the database, migrations, browser, PDF libraries, vault key, and optional local services. It prints the command needed to fix each failed check.

### Database port

The committed `docker-compose.yml` publishes Postgres on `127.0.0.1:5432`, this machine only. If another database already uses `5432`, publish a different port as [the setup guide shows](SETUP.md#another-database-port). Keep the `127.0.0.1:` prefix: without it Docker publishes on every interface.

The URLs in `.env` must match the published port. `.env.example` already names `5432`; for `5433` they are:

```dotenv
DATABASE_URL=postgresql://jobrunner:jobrunner@localhost:5433/jobrunner
TEST_DATABASE_URL=postgresql://jobrunner:jobrunner@localhost:5433/jobrunner_test
```

### Create the vault key

The vault encrypts ATS credentials. Generate a key locally:

```bash
.venv/bin/python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Copy the printed value into `VAULT_KEY=` in `.env`. Do not paste the key into issues, chat messages, screenshots, or commits.

## 3. Start Job Runner

For normal use, keep these processes running in separate terminals.

Terminal 1 — database:

```bash
make up
```

Terminal 2 — API:

```bash
make api
```

The API is available at `http://127.0.0.1:8000`. Interactive API documentation is at `http://127.0.0.1:8000/docs`.

`make api` never restarts by itself, so a running exam or practice interview is
safe. After pulling changes, stop it with Ctrl-C and start it again. While editing
the code, `make api-dev` restarts on every saved file instead.

Terminal 3 — worker:

```bash
make worker
```

The worker claims queued tasks, drives the browser, and moves applications into review or completion states. If it is not running, applications remain `queued`.

Terminal 4 — web dashboard:

```bash
make web
```

Open `http://localhost:3001`.

Port `3001` because `3000` was already taken on this machine.

`make web` builds the dashboard and then serves it, so the first line takes a
minute to appear and every page after that is quick. Run it again after pulling
changes. `make web-dev` runs `next dev` instead: it shows an edit at once, and
every page is slower.

**The dashboard binds `127.0.0.1` — loopback only — and so does `next start`.**
It used to bind every interface, so it could be read from a phone on the same
network. What that also did was put the API on the network: the dashboard
rewrites `/api/*` to the backend, and the backend's localhost guard reads the
socket peer, which through the rewrite is always the dashboard itself on
loopback. A LAN client could read candidate records and reach the endpoint that
creates applications. There was no misconfiguration involved; that was the
shipped default.

To get the phone case back, on a network you have decided to trust:

```bash
JOBRUNNER_WEB_HOST=0.0.0.0 make web
```

Nothing about the dashboard is authenticated, so that decision is the whole of
the protection. `JOBRUNNER_WEB_PORT` moves the port the same way.

Optional — query the job tables directly:

```bash
make dab
```

Open `http://127.0.0.1:5050/swagger`. This is Microsoft's Data API Builder over
companies, postings and matches, read only: REST with `$filter`, `$select`,
`$orderby`, `$first` and `$after`, and GraphQL at `/graphql`.

```text
http://127.0.0.1:5050/api/Posting?$filter=closed_at eq null and salary_currency eq 'USD' and salary_period eq 'year' and salary_min gt 200000&$select=title,location,salary_min&$orderby=salary_min desc&$first=10
```

It needs the tool installed once (`dotnet tool install --global
Microsoft.DataApiBuilder`) and the migrations applied (`make migrate`), and it
does not need `make api`. It listens on this machine only;
`JOBRUNNER_DAB_PORT` moves the port. CLAUDE.md §23 has what it serves and why.

The header shows a status pill. When everything is up it reads `localhost only`;
it turns amber for `db down` (run `make up`) and red for `api down` (run
`make api`), so you never have to guess which process stopped.

Beside it is a spider showing what the crawler is doing:

| Spider | Meaning | What to do |
|---|---|---|
| 🕷 walking across the top of the window — `crawling` | A crawl is running | Wait; new postings land in `/matches` when it finishes |
| 🕷 still, amber — `N queued` | Queued, but nothing is draining it | `make worker` |
| 🕷 asleep with `z z z` — `postings 5d ago` | Nothing crawling | `make crawl` if that age looks wrong |

The idle label carries the age of the newest posting, because that is the number
that actually answers "are my results current". Only genuine idleness sleeps —
a queued crawl with no worker stays awake and amber, because that is something
to fix rather than something to rest through. An empty "posted in the last
day" search usually means nothing has been *looked for* since the last crawl.

While a crawl runs the spider leaves the header and walks the top edge of the
page on a thread, left to right. It is the only moving thing on screen, so
"is anything happening" is answerable without reading a word. It does not appear
at all if your system asks for reduced motion — the header label still says
`crawling`.

Optional terminal 5 — local assistant:

```bash
ollama serve
```

In another terminal, pull the default model once:

```bash
ollama pull hf.co/unsloth/Qwen3-8B-GGUF:Q3_K_M
```

The dashboard assistant answers locally by default, and `LLM_PROVIDER` never
changes that — `/chat` ignores it. You can pick a cloud model per question from
the panel's `model` dropdown; see "Choosing which model answers" below.

### Choosing which model answers

Job Runner uses a model for five things, and you can pick the provider for the
three that upload your own writing. Set these in `.env`:

```dotenv
LLM_PROVIDER=stub                # ollama | gemini | anthropic | openrouter | stub
LLM_TASK_TAILOR=auto             # auto | ollama | gemini | anthropic | openrouter
LLM_TASK_COVER_LETTER=auto
LLM_TASK_OPEN_ENDED=auto
LLM_FALLBACK_LOCAL=true
```

`auto` picks the strongest provider you have configured, which is what ships.
Naming one pins that task — so you can tailor locally without deleting the API
key everything else wants kept.

Only those three are settable. Inbound-email classification is pinned to the
local model in code and no environment variable can move it: it reads recruiter
correspondence, and a setting able to redirect that would be a way to opt out of
a privacy rule by editing a file.

`LLM_FALLBACK_LOCAL=true` answers with the local model when the daily remote
allowance runs out or a cloud provider is unreachable, instead of refusing.
Whichever model actually answered is recorded, and the review screen shows it —
a résumé written by `llama3.1` after the allowance ran out is a different
document from one written by Gemini, and you should be able to tell before
approving it.

#### The local model's context

`OLLAMA_NUM_CTX` in `.env` is how many tokens a local model is loaded with:
its prompt and its answer together. It ships at 4,096. The assistant's longest
prompt is about 1,400 tokens with 600 to answer, so it fits with room to spare.

Ollama refuses a prompt that is longer than the context (HTTP 400). If a
tailoring or cover-letter call on the local model fails that way, the context
is what to raise. Measured on a 16 GB Mac on 2026-10-07, same model, same
twelve questions:

| setting | memory held | answer speed |
|---|---|---|
| context 4,096 (shipped) | 4.82 GB | 11.7 tokens a second |
| context 4,096, 8-bit cache | 4.54 GB | 13.5 tokens a second |
| context 8,192, 8-bit cache | 4.98 GB | 8.7 tokens a second |

The 8-bit cache is a setting of Ollama itself, not of Job Runner. The answers
were the same with it on. To turn it on for the Ollama app on macOS, set both
variables and reopen Ollama:

```bash
launchctl setenv OLLAMA_FLASH_ATTENTION 1
launchctl setenv OLLAMA_KV_CACHE_TYPE q8_0
```

That is Ollama's documented way to give the app a setting, and it lasts until
the Mac restarts. The measurement was made by starting `ollama serve` with the
two variables set, not through the app.

#### When an OpenRouter route stops working

`OPENROUTER_MODEL` defaults to `stealth/ox-alpha`, and pre-release routes are
withdrawn without notice — that one now returns 404 for every call. The symptom
is a tailorer that appears to do nothing on a provider you believe is working.

Set `OPENROUTER_MODEL` in `.env` to a route that still exists;
`https://openrouter.ai/models` lists them, and free ones end in `:free`. The
error names this fix when it happens.

Free routes also rate-limit hard. Several calls in quick succession return 429,
and a comparison run right after another one can fail on the cloud side alone.
Raise `LLM_CALL_INTERVAL_S` for a real batch.

#### Free and paid providers

All cloud LLM calls use contact masking, including chat, résumé tailoring and
cover letters. Known names from local profiles/résumé contact blocks, email
addresses and common phone formats become per-call placeholders before they
leave this machine. Returned placeholders are restored locally; original
profile data and résumé contact headers keep their real values. A failure to
read the contact dictionary blocks the cloud call. Local models on a loopback
Ollama endpoint remain unmasked; another machine's Ollama endpoint is masked.

This is **not full anonymization**: unknown names, unrelated personal handles,
employment/project history and other identifying prose can remain. Matching
may mask ordinary words that coincide with a known name. Cloud provider choice
and the separate recruiter-mail consent still matter. No setting enables an
unmasked cloud path.

```dotenv
GEMINI_API_KEY=
ANTHROPIC_API_KEY=
OPENROUTER_API_KEY=
OPENROUTER_MODEL=                # defaults to stealth/ox-alpha
```

OpenRouter is deliberately **not** part of `auto`. Setting the key changes
nothing on its own; it answers only when you name it (`LLM_PROVIDER=openrouter`,
or `LLM_TASK_TAILOR=openrouter`). One key reaches many upstream models, and on a
cloaked `stealth/*` route the upstream vendor is undisclosed by design — so the
audit trail can record that your résumé went to OpenRouter but not who
ultimately received it. That is a choice worth making on purpose rather than
inheriting from a key being present. Read the route's data policy first; free
routes commonly log prompts and share them with the model's creator.

Note that free routes rate-limit hard. A multi-bullet résumé can trip `429` at
the default `LLM_CALL_INTERVAL_S=4.0`; raise it for a batch.

After editing `.env`, **restart the API**. Settings are read at startup, and
nothing restarts `make api` for you.

## 4. Create your candidate and profile

The current dashboard edits existing profiles but does not create the first candidate or profile. Create them through the API documentation at `/docs`, through an API client, or with the following `curl` examples.

### Create a candidate

```bash
curl -sS -X POST http://127.0.0.1:8000/candidates \
  -H 'Content-Type: application/json' \
  -d '{
    "name": "Your Name",
    "email": "you@example.com",
    "email_mode": "self"
  }'
```

Copy the returned `id`; this is your `candidate_id`.

### Create a profile

Replace `CANDIDATE_ID` with the ID returned above. Write work authorization exactly as you want it copied onto real forms.

```bash
curl -sS -X POST http://127.0.0.1:8000/profiles \
  -H 'Content-Type: application/json' \
  -d '{
    "candidate_id": "CANDIDATE_ID",
    "label": "Primary",
    "phone": "+1 555 555 0100",
    "location": "San Francisco, CA",
    "work_auth": "YOUR EXACT ANSWER",
    "needs_sponsorship": false,
    "links": {
      "linkedin": "https://www.linkedin.com/in/your-name",
      "github": "https://github.com/your-name"
    },
    "min_match_score": 0.75,
    "auto_submit": false
  }'
```

Copy the returned profile `id`. After this, use the dashboard's `/profile` page for ordinary profile edits.

### Upload a résumé

Open `http://localhost:3001/resumes` and upload a text-based PDF, DOCX, TXT, or Markdown file. Scanned image-only PDFs will not parse reliably.

The dashboard makes the upload the first listed profile's base résumé automatically. Then inspect the parsed preview: if Job Runner does not show a section, an ATS may not see it either. If you keep multiple profiles, use `POST /resumes/{resume_id}/set-base?profile_id={profile_id}` to assign the intended base explicitly.

## 5. Dashboard paths (`/` routes)

The paths below come after `http://localhost:3001`.

| Path | Purpose |
|---|---|
| `/` | Desk: counts, recent activity, top matches, and anything waiting on you |
| `/review` | Inspect applications parked for approval — see below for what it shows |
| `/finish` | Work through applications and questions that need your action |
| `/matches` | Browse scored job matches and inspect score breakdowns |
| `/swipe` | Mark postings as interested or skipped to calibrate your threshold |
| `/applications` | View the entire application pipeline by status |
| `/applications/{id}` | Inspect one application and its current state |
| `/applications/{id}/apply` | Prepare or complete the manual application handoff |
| `/resumes` | Upload résumés, inspect what the parser extracted, and edit it in place |
| `/tracker` | View outcomes, recruiter replies, and follow-up activity |
| `/chat` | Ask an assistant about your stored application data — local by default |
| `/interview/live` | Practise a timed, spoken mock interview — see below |
| `/interview/history` | Past mock interviews: reports, resume, delete |
| `/profile` | Edit the answer set copied onto application forms |

### What the review screen shows

Everything the employer would receive, before it is sent:

- **The filled form** — every answer, plus a screenshot, plus the exact text of
  any question that could not be answered.
- **Résumé to be sent** — the actual document that will be uploaded, labelled
  `tailored for this posting` or `profile base, unmodified`, and **editable
  while the application is parked**. See *Editing the résumé about to be sent*
  below.
- **What tailoring changed** — the rewritten bullets against the originals, how
  many the fabrication guard refused, and which model wrote the document
  (`written by gemini`, or `ollama:llama3.1` if the allowance ran out mid-run).
  "not recorded" means the résumé predates that being tracked, never a guess.

  A refusal is not only for something invented. The guard also refuses a
  rewrite that takes something true *out*: a technology your résumé lists, or
  a number the bullet states. `reaching a test ROC-AUC of 0.72` rewritten
  without the `0.72` is refused, and so is `by 30%` rewritten as `by 30`. The
  same value written another way (`1,000` as `1000`, `30%` as `30 percent`) is
  not a change, and a date is not a number: a rewrite may leave a year out.
  Either way the bullet that is sent is the one your résumé had.
- **Cover letter** — the letter itself, open by default, with its word count,
  how many sentences the guard stripped, and which model wrote it. Present only
  when the form actually asked for one, which most do not. A refusal is shown
  too: a letter has no original to fall back to, so "the guard refused it, here
  is why" has to look different from "the form never asked".
- **Compare models** — collapsed by default. Tailors the same posting with the
  local model *and* the cloud one and shows both side by side, each with its
  rewrite and refusal counts and a button to make it the version uploaded.

  It runs only when you ask, because each cloud side is another upload of your
  résumé to a third party. Comparing the same posting twice sends nothing — the
  tailoring cache is keyed per provider. Both sides are checked by the
  fabrication guard before either is shown; a side that cannot run (no key,
  spent allowance, Ollama not started) appears as a column with the reason
  rather than silently vanishing.

  Once you pick a column it stays picked. Approving re-runs the pipeline, and
  until recently that re-tailored with the default provider and quietly
  replaced your choice on the way out — the screen showed one document and the
  employer got the other.

  **Choose the cloud side per comparison.** The picker above the button names
  which remote model runs — leave it on "whatever tailoring uses" for the usual
  question, or pick one. This applies to that comparison only and does not
  change what your applications tailor with. It exists because OpenRouter is
  deliberately not in the automatic order, so comparing against it otherwise
  meant setting `LLM_TASK_TAILOR=openrouter` and adopting it for everything
  first. Each option says where your résumé goes.

  A column reads `never answered` when the model failed rather than when the
  guard refused it. The two are counted separately on purpose: "refused by the
  guard" says the model tried to invent something, and a provider that was down
  should not be read that way.

### Editing a résumé

`/resumes` shows each résumé as the parser reads it, with an `edit` button in
the corner. Pressing it turns that same document into the editor — every line
stays where it will appear and you type in place, rather than filling a form
beside a preview and mapping between the two.

Per line: hover or focus a line to get a `✕` that removes it, and each section
has a `+ line`. Boxes grow with their text, so a long bullet is never cut off
at the end — which is the part most likely to be wrong after tailoring.

Blank lines are dropped and an emptied section is removed, so what gets saved is
what you see with the empties gone.

Saving does three things worth knowing about:

- It creates a **new version** rather than rewriting the one on screen. An
  application may already have sent that version, and its receipt has to keep
  describing what actually went.
- It **re-renders the PDF**, so the stored file and the parsed text cannot
  disagree. A failed render refuses the save rather than storing an edit no
  application could see.
- It **moves every profile** that used the old version onto the new one, or the
  edit would change nothing and the screen could not tell you. This last one is
  specific to `/resumes`; editing from `/review` deliberately does not.

Editing also widens what tailoring is allowed to say, because the guard checks
rewrites against your résumé's own text. That is intended: the guard exists to
stop the model inventing, not to stop you writing your own résumé.

### Rewriting for one job without pasting it

**Rewrite résumé** on a match, on a posting's page, or on a Finish card with only
the base résumé opens the Resume Studio with that job's saved description. In the
studio itself, **Find one of your matches** looks one up. Paste the text only for a
job stored without a description, which the studio says.

Save it, and the Finish page offers that version for that job.

### What a résumé file is called

`Name_Company_Position_Date`, with the day it was written:
`Ada-Lovelace_Acme_Data-Engineer_2026-12-30.pdf`. The employer sees this name too.
One written for no particular job says `Resume` in place of the company and position,
and a file you uploaded keeps your own name.

### Editing the résumé about to be sent

`/review` has the same editor, on the document that application will upload.
Open **Résumé to be sent** and press `edit before sending`.

Use it when a tailored bullet reads wrong for one job. Editing the base on
`/resumes` would not help there: a résumé already tailored for this posting is
not the base, and the application is not going to send the base.

The difference from `/resumes` is scope. Saving here attaches the new version to
**that application only** — your base résumé and every other application are
left alone. A résumé written for one posting is a poor starting point for the
next, so this is not something to inherit by accident. If the fix is true
everywhere — a typo, a changed phone number — tick **Also make this my base
résumé** under the editor, which is off by default.

Two things follow from saving:

- The **tailoring diff above says so**. It still shows what tailoring did, but
  it now describes the résumé yours was derived from, not the file going out,
  and it says that rather than letting you read it as current.
- **Approving sends your version.** Nothing re-tailors over it.

Only available while the application is parked at `needs_review`. A running one
is mid-fill in a browser and a submitted one has already sent its file, so
editing either would change the screen and nothing else.

### Choosing who answers in `/chat`

The chat panel has a `model` dropdown: `local` (the default), `gemini`,
`anthropic`, `openrouter`. Local is the only one where nothing leaves the
machine, and it is what answers if you never touch the control.

Picking a cloud model sends the context — your application URLs, profile fields
and recruiter correspondence — to that provider. Two things limit that:

- **Recruiter mail is gated separately** and defaults to *withheld*. A checkbox
  appears only for cloud models. Your own material still goes; other people's
  emails about you do not, unless you tick it for that question. Agreeing to
  send your own data somewhere is not the same as agreeing to send theirs.
- **Nothing ever falls back.** A local model that is down will not quietly
  promote your question to a cloud provider, and a cloud provider that fails
  will not drop to the local one.

Every remote answer is labelled in the transcript with the model, that it left
the machine, and whether mail went with it. The choice is per question and is
not remembered.

**It remembers the conversation you are in.** The last few exchanges go with
each question, so "which of those are remote?" refers to the answer above it.
The postings an earlier answer cited are read again from the database, not
taken from what the assistant said about them. Three limits:

- An earlier answer written with recruiter mail in hand is not passed to a
  cloud model unless the mail box is ticked for the new question. The status
  line says when an exchange was held back.
- A question about what *you* should put for salary, sponsorship, work
  authorization or employment history is still refused, and asking it in two
  parts does not get round that.
- It lasts while the page is open. **New conversation**, beside the status
  line, forgets it at once; so does reloading. Nothing is saved anywhere.

**The answer appears as it is written.** The local model's words show up as it
writes them, and the postings it cited are listed when it has finished. A cloud
model's answer still arrives in one piece. If an answer stops part way the
panel says so, and what had arrived stays on screen.

The panel reads `POST /chat/stream`. `POST /chat` is unchanged and still
returns the whole reply at once, for a script or `curl`.

Useful dashboard assistant prompts include:

```text
Which applications are waiting on me right now?
Summarize where my applications stand.
Have I had any replies, and what did they say?
What happened with my application to Example Company?
```

The assistant refuses to invent or choose work-authorization, sponsorship, employment-history, and salary answers. Those values must come from your profile or from you.

### Live mock interview — `/interview/live`

A timed interview you answer aloud. The interviewer speaks each question with
your Mac's own voices, you answer, and it asks a follow-up or the next
question. Open **Interview** in the sidebar.

**Before you start**, choose:

- **Interview type:** recruiter screen, HR screen, behavioral, technical,
  hiring manager, system design, project deep dive, leadership, final round, or
  salary negotiation. Salary negotiation practises the conversation only; it
  never reads or states your salary details.
- **Difficulty:** adaptive, easy, medium or hard. Adaptive steps up after two
  strong answers in a row and down after two weak ones.
- **Interviewer:** friendly, neutral or challenging. This changes the wording,
  never the scoring.
- **Duration:** 15, 30, 45 or 60 minutes, or a custom length.
- **Mode:** mock gives the report at the end, and guided shows coaching notes
  after each answer. **Feedback level** goes from "off during session" to
  "detailed".
- **Optional:** an application, and the résumé whose projects the questions
  may name.
- **Microphone and voice:** the microphone, with a level meter, and a local
  voice. With no local voice, the questions are shown as text.
- **Camera preview:** off by default. It stays inside the page: never uploaded,
  stored or analysed.

The readiness panel shows local Whisper, ffmpeg, and whether a Kaggle notebook
is configured. It reports Kaggle as "unchecked" and contacts nothing.

**Where the questions come from:**

- a question bank written for this feature;
- the saved prep plan;
- your résumé's section headings and GitHub project names. These are names
  only, never invented facts;
- with remote AI ticked and an application chosen, up to three questions your
  Kaggle notebook writes from the job posting, labelled "From the posting".

A question you were asked in your last five sessions of the same type is
skipped. When the bank runs out, the one asked longest ago is reused, and the
report marks it as a repeat. Each question gets at most one follow-up, chosen
by rules: the answer was short, it named no result, or a story left out the
situation or your own part. With under 90 seconds left, the interviewer asks a
closing question.

**During the interview:**

- About 1.2 seconds of silence ends an answer. With **Push-to-talk** on, hold
  Space and release to send. **Type instead** switches to a typed answer.
- A live transcript appears while you speak. The final transcript is made on
  this Mac when the answer ends. You can correct it later: the delivery
  numbers are kept, and the turn is marked corrected.
- **Pause** (or Esc) stops the clock and mutes the microphone. **Resume
  interview** carries on. Time counts only while the interview is active.
- **End interview** finishes it and shows the report. When the timer reaches
  zero the interview ends by itself. Audio sent after that is refused, but an
  answer being finalized at that moment is kept.
- Refreshing the page recovers the interview where it stopped.

**The report** has:

- measured delivery: speaking pace, fillers, long pauses and volume, and
  repeated phrases;
- a breakdown for each question, with your answer and its notes. Each note
  says where it came from (measured, rules or remote AI) and how it went
  (pass, watch, needs work, not measured);
- what to practise next.

**History** (`/interview/history`) lists past interviews, newest first. From
there you can open a report, resume a paused interview, or delete one. Deleting
removes the interview and its transcript. Opening the list also ends any
interview whose time has run out.

**Privacy, in plain words:**

- **Audio stays on this Mac and is never stored.** It is transcribed in memory
  by faster-whisper and dropped. It is never written to the database or to
  disk, and never logged. Pausing, finishing or deleting an interview, or its
  time running out, drops any audio still held for an unfinished answer at
  once.
- **Transcripts are kept as text history** in the local database until you
  delete the interview: the questions, your answers, word timings, delivery
  numbers and notes (owner's decision, 2026-12-15).
- **Nothing you say reaches Kaggle during the interview.** Follow-ups are
  worded on this Mac, from the rules above (owner's decision, 2026-12-15).
- **Remote AI is off unless you tick it for that interview**, after opening
  its disclosure. Ticking it does one thing: for an interview started from an
  application, your Kaggle notebook writes up to three questions from the job
  posting, once at the start. Only the posting's title and description are
  sent, which is the employer's text. A question it writes about pay,
  sponsorship or work authorization is dropped, even when the posting mentions
  them, and so is one that assumes anything about your past: each must be put
  as "How would you…", "What would you…", "How do you approach…" or "Describe
  how you would…", and a dropped one is replaced from the question bank.
  Salary negotiation practice never uses Kaggle.
- **Review with Kaggle, after the interview, answer by answer.** A finished
  interview's report offers **Review with Kaggle**. It first shows every
  answer exactly as it would be sent, with its question when that is a
  built-in one, and nothing has left this Mac yet. Names, email addresses and
  phone numbers already show as `[name]`, `[email]` and `[phone]`, because
  that is what is sent, and a long answer is cut where it will be cut. You
  tick the answers to send, and only those are sent, exactly as you saw them:
  if an answer was corrected, or a contact detail was added, after you opened
  the review, nothing is sent and the review asks you to look again. A
  contact added while the answers are being sent is masked from the next
  review on. Each is
  sent once: an answer already reviewed is not sent again, and correcting its
  transcript drops its review. An answer for which Kaggle gave no usable note
  stays unreviewed, and you can send it again.
- **Some answers start unticked**, with the reason shown, because they look
  like salary, work authorization or employment history:
  - an answer that uses a word about citizenship, residency, visas,
    sponsorship, permits or the right to work, or puts a pay word near an
    amount ("I'm on 150 base");
  - a question that asks for your employment history (a résumé walk-through,
    why you left, gaps, dates), or an answer that gives two dated spans, two
    dated jobs, or "three years at one company, then another";
  - every answer in salary negotiation practice.

  This is a convenience, not a promise: no rule catches every wording, so read
  each answer before you tick it. An answer you tick is sent even if it
  started unticked.
- **Never sent:** audio or video, answers you leave unticked, questions built
  from your plans, résumé or project names, résumé text, recruiter mail,
  profile answers or contact details.
- **Kaggle only picks; it never writes what you read.** Each note is a fixed
  category, a status and one of a fixed list of phrases. Kaggle's own words,
  and any quote of your answer, are never shown or kept. An outline is one of
  a few fixed descriptions of an answer's structure. If Kaggle does not answer every ticked
  answer, nothing is saved.
- **Contact details are masked** before sending, and each call is listed in the
  audit trail as `interview_live`.

## 6. Use Job Runner from Claude Code or another MCP client

The repository's `.mcp.json` registers the Job Runner MCP server. Start the API first:

```bash
make api
```

Open the repository in the MCP-enabled client and ask in plain language. Examples:

```text
Which ATS platforms are supported?
Is https://example.com/jobs/123 a supported application URL?
List my candidates and profiles.
Search indexed postings for backend Python roles in California.
Show my top ten matches that say sponsorship is available.
Apply to this URL using my Primary profile: https://example.com/jobs/123
What is in my review queue?
Show the unanswered questions for application APPLICATION_ID.
Approve APPLICATION_ID.
Reject APPLICATION_ID and note that the role is no longer relevant.
Show the complete history for APPLICATION_ID.
What needs a follow-up this week?
Who am I in touch with about APPLICATION_ID, and what is left to prepare?
What left my machine this week?
Is my setup healthy?
How did this week go?
Is the crawler working? When did a new posting last arrive?
Run a crawl.
Let me grade some postings. Show me three.
How many postings have I graded, and is that enough yet?
Inspect my latest résumé as the parser sees it.
Sync my GitHub projects and preview which four fit this job description.
```

### Approving, entering a code and starting a crawl always ask you first

`approve_application` and `submit_otp` are the two tools that move a parked
application forward. `start_crawl` makes real requests to every employer's
board in the registry. In Claude Code each call to any of the three stops at a
permission prompt, whatever permission mode the session is in, and there is no
"don't ask again" for them. In the mode that never prompts, the call is refused.

Two things make that happen, and both name the same three tools:

- The server marks them in its tool list (`ASKS_THE_OWNER` in
  `apps/mcp/server.py`). This needs Claude Code 2.1.214 or later.
- `.claude/settings.json`, shared through git, holds an ask rule for each. An
  older Claude Code that does not read the mark still asks because of the rule.

Another MCP client reads neither. There the review queue in the dashboard is
still the gate: nothing is sent until an application is approved, and an
assistant approving on its own is what these prompts are for.

`reject_application` does not ask. It is permanent, but it sends nothing.

### You type the missing answers and the code yourself

If an application was parked with questions the agent could not answer,
approving it shows you a form with each question in the employer's own words.
A question with choices offers those choices. What you type is what goes on
the application. A field you leave empty stays an open question.

`submit_otp` works the same way: the form asks for the code.

The assistant cannot pass either one. They are not arguments of the tools, so
it has nowhere to put an answer it made up, and that includes a
work-authorization answer. Closing the form approves nothing and sends nothing.

A client that cannot show a form gets an error pointing at `/review` in the
dashboard, where the same questions can be answered.

### Use GitHub skills that are missing from your base résumé

First set `GITHUB_USERNAME` in `.env`. A read-only `GITHUB_TOKEN` is optional for public repositories and required when you choose to include private repositories. Then ask your MCP-enabled assistant:

```text
Sync my GitHub projects.
For this posting, show which required skills are supported by my GitHub projects.
Preview the projects that would be added to the tailored résumé and show the evidence.
```

Job Runner compares the posting with source-reported repository metadata: the repository name, description, primary language, and topics. For example, a repository with the topic `time-series`, language `Python`, and a forecasting description can support those terms in the Projects section even when the base résumé does not mention them.

Keep repository descriptions and topics accurate if you rely on this feature. Job Runner does not infer proficiency merely from a repository existing, and it does not move project evidence into an employer's experience bullets. The generated PDF prints the verified language and topics beside the selected project so both a reviewer and an ATS can see why it is relevant.

### MCP tool reference

You normally do not call these by hand. They are listed so you know what the assistant can actually do.

One asymmetry is worth knowing. `edit_application_resume` runs every edit
through the fabrication guard, and the `/review` editor does not. That is not an
oversight in either direction: §2.1 exists to stop a *model* inventing, and you
are the authority on your own employers and dates. When you type on `/review`
the author is you. When an assistant calls the tool the author is a model, so
the same words get checked.

If you ask an assistant to add something true and the guard refuses it, type it
on `/review` yourself rather than asking the assistant to reword it past the
check.

| Tool | What it does |
|---|---|
| `detect_ats` | Detect an ATS from a posting URL |
| `supported_ats` | List ATS adapters Job Runner can drive |
| `search_postings` | Search locally indexed postings |
| `my_matches` | Your scored feed, best first, with the matches page's filters |
| `apply_to_url` | Queue an application; it does not immediately submit |
| `application_status` | Get one application's current status and what its review is waiting for |
| `application_history` | Read its append-only event history |
| `list_applications` | List applications, optionally filtered by status |
| `review_queue` | List applications parked at `needs_review` |
| `approve_application` | Approve and resume work; you type any missing answers into a form |
| `reject_application` | Reject a parked application permanently |
| `submit_otp` | Resume after a verification code, which you type into a form |
| `compare_tailoring` | Tailor a parked application both locally and in the cloud, and return both |
| `select_tailoring` | Choose which compared résumé that application will upload |
| `inspect_application_resume` | Show the résumé a parked application will actually upload, line by line |
| `edit_application_resume` | Edit that résumé — fabrication-guarded, unlike the dashboard editor |
| `list_candidates` | List candidate records and their IDs |
| `list_profiles` | List reusable application profiles and their IDs |
| `list_resumes` | List a candidate's uploaded résumés |
| `inspect_resume` | Show how many lines the résumé parser found in each section, and the lines on request |
| `preview_resume` | Preview résumé assembly for job text |
| `make_resume` | Write a résumé for one stored job and keep it as a new version. Does not apply |
| `sync_github_projects` | Import or refresh GitHub repositories |
| `list_projects` | List imported projects |
| `preview_projects` | Rank projects against job text and return matched GitHub evidence terms |
| `follow_ups` | Open tasks (overdue, due soon, undated) and submitted applications nobody has answered. Read only |
| `application_tracking` | One application's tasks, and its contacts by name and role. Read only |
| `audit_trail` | What left this machine in the last N days: how many calls, to whom, for which task. Counts and sizes only |
| `setup_health` | What is not working in this installation, with the steps to try |
| `weekly_digest` | The week in numbers, and at most five things to do about it, soonest first |
| `crawl_status` | Whether the crawler is working and how fresh the postings are |
| `start_crawl` | Queue one crawl of the registry. Asks you first, every time |
| `next_to_grade` | The next few postings for you to grade, without the ranker's opinion of them |
| `grade_posting` | Record your grade for one of them; you pick it in a form |
| `grading_progress` | How many you have graded and what the set still lacks |
| `curate_project` | Pin a project or exclude it from future selection |

Lists of jobs and applications come back short: enough to choose from, with the
company named. For everything about a few of them the assistant repeats the
call with their ids (`ids`, up to 10), or asks for `detail="full"`.

No tool shows what is private to you: the answers typed into a form, a
verification code, your work-authorization, sponsorship and salary answers, or
the contact details on your résumé. An email address or a phone number inside
other text, such as a note, shows as `[email 1]`. An assistant's résumé edit
keeps those details as they are unless you give it a new one.

Each tool may be called a set number of times a minute, and every call leaves a
line in the server's log with the tool, the decision and the size of the
answer, never its content. The table is `apps/mcp/rules.py`.

There is deliberately no `submit_now` tool. Approval releases an application to
the worker, which enforces the project's submission rules.

`make_resume` writes the résumé an application to one stored job would send,
without applying. The app picks your résumé for that kind of role, the model set
for tailoring rewords lines and puts the projects in the job's order, and the
result is kept as a new version named after the job. Apply to that job later
and the same résumé is used. The assistant picks the job and writes no line of
it. Your bullets and the posting go to that model; your base résumé stays as it
is. `preview_resume` previews assembly and selected projects without writing
anything.

`compare_tailoring` costs a real upload: each remote side sends your résumé to a
third party. Ask for it when you want the comparison, not to browse. Asking
twice for the same posting sends nothing, because the tailoring cache is keyed
per provider.

`select_tailoring` and `approve_application` are separate on purpose. Choosing
which document goes is not the same act as deciding to send it, and the approval
gate has to stay its own deliberate step.

`follow_ups` and `application_tracking` read the tracker and change nothing in
it. You add a task, tick one off and link a contact on the dashboard. Two
things about what they send:

- A task with no date is listed, under `undated`. An interview or assessment
  task made from a recruiter's reply has no date until you set it.
- A contact is sent as name, relationship, company and role. Their email,
  phone and profile link, and your notes on them, are not sent to the
  assistant.

Nothing here writes to an employer. A follow-up is yours to write and send.

`audit_trail` cannot show what a call contained, because the trail does not
hold it. To check that a particular text was sent, post it to `/audit/verify`
on the local API, which compares its digest against the trail on this machine.
No tool does that, because it would mean handing the assistant the text.
`setup_health` reports and does not repair: the registry repair stays on
`/setup`, where you preview it first.

Grading in a conversation is the same loop as `/label`. Your grades are what
the ranker gets measured against, so the assistant is kept out of them:

- You pick the grade in a form. The assistant cannot pass one.
- The assistant is not shown the ranker's score or which stream a posting was
  drawn from. `/label` shows you both; here they are held back so the
  assistant cannot lean its description of a posting toward the ranker's view.
- The form names the posting it is about. If that is not the posting you were
  just shown, close the form.

The assistant is asked not to say which grade it would give. That part is a
request, and if it does offer an opinion, ignore it.

## 7. Typical application workflow

1. Start Postgres, the API, worker, and dashboard.
2. Run `make doctor` and fix blocking failures.
3. Check `/profile` for your exact legal and contact answers.
4. Check `/resumes` to confirm the parser sees every important section.
5. Find a posting in `/matches`, through MCP search, or from a URL you selected yourself.
6. Queue it through an MCP request or `POST /applications`.
7. Let the worker fill the ATS form.
8. Open `/review` or ask, “What is in my review queue?”
9. Inspect the job, filled answers, unanswered questions, résumé, and screenshot.
10. Fix anything the résumé got wrong for this job with `edit before sending`, if needed.
11. Approve with exact missing answers, reject it, or finish manually if automation is blocked.
12. Check `/applications` and `/tracker` for status and replies.

Application states normally move like this:

```text
queued -> running -> needs_review -> running -> submitted
                    |                    |
                    +-> failed          +-> failed
                        (rejected)           (including manual completion)
```

`needs_otp` means the employer requested a one-time code. `manual_completion_required` means the site needs human action, often because of a captcha or unsupported browser behavior. Job Runner does not bypass those controls.

## 8. Discovery, matching, and maintenance commands

Open **Matches → Search Dice** to look for tech jobs by keyword. Location,
workplace, employment type, posting age, and sponsorship are optional filters.
Job Runner sends the entered search terms and filters to Dice when you search
or change pages. Open a result to review the listing or application in a new tab.
Dice results stay in the search panel, outside the scored Matches feed.
[Dice MCP](https://www.dice.com/about/mcp)

```bash
make validate-seeds
```

Checks `seeds/companies.yaml` before a crawl.

```bash
make discover
```

Runs a broad aggregator discovery pass and promotes resolved company boards into the seed registry. It can be slow and makes network requests.

```bash
make crawl
make crawl force=1
```

Or from Claude Code, `/spider` — the same crawl with the checks around it that
`make crawl` leaves to you: that a worker is actually draining the queue, that
the task got claimed, and what the sweep added when it finishes. It also reads
the worker log before calling a zero result "nothing new", because a board the
crawler could not reach reports the same zero as one that had no new postings.

```bash
```

Polls the company registry for new postings, then embeds and re-scores whatever
it finds. This is what makes `/matches` current; without it the feed keeps
describing whenever a crawl last ran.

It **enqueues** — `make worker` does the work, and nothing happens until the
worker drains it. Running it twice while one is still pending is refused rather
than doubled: two crawls minutes apart poll the same hosts and the later one
emits nothing, having spent the rate limit to do so.

`force=1` re-emits postings whose content is unchanged. Normally a second run
emitting nothing is change detection working correctly, so use this only when
you have reason to distrust the stored hashes.

If postings look stale, this is the command. Check `/matches` and look at how
old the newest posting is before concluding the job market went quiet — an empty
"posted in the last day" filter usually means nothing has been *looked for*
since the last crawl, not that nothing was posted.

```bash
make rescore
make rescore p=backend
make rescore dry=1
```

Recomputes match scores for all profiles, one named profile, or in read-only preview mode.

```bash
make workers        # 100 of them
make workers n=4    # fewer
```

Runs several queue claimants in one process. Start with `make worker`; use multiple workers only when you understand the browser and queue workload. A hundred need up to 200 database connections, which `docker-compose.yml` allows for; run `docker compose up -d postgres` once after pulling that change.

```bash
make import-portals f=/path/to/portals.yml ARGS=--dry-run
```

Previews importing a maintained company portal list. Remove `ARGS=--dry-run` after inspecting the result.

### From a spreadsheet of companies to a matched posting

This is the whole path for a CSV of company names and careers URLs. Each step
is separately resumable, and nothing submits anything.

```bash
# 1. See what the sheet contains. Offline, read-only, no database.
make inspect-csv src=companies.csv

# 2. Register every row as a company the crawler can reach.
#    Idempotent: run it again after editing the sheet. A board that discovery
#    has already verified is never downgraded back to a hint.
make import-csv src=companies.csv register=1

# 3. Optional, and a different thing: append the rows that are *already* a
#    board URL to the curated git-tracked registry.
make import-csv src=companies.csv write=1

#    Or career-ops' employer registry (~60,000 boards, CC BY 4.0) from a
#    checkout of it: report first, then add the boards whose company the
#    table does not hold. A name or board already held is never touched.
make import-career-ops src=../career-ops
make import-career-ops src=../career-ops register=1

# 4. Project that curated registry into the database too, if you keep one.
#    Preview first: it reports rows created, repaired and retired, and writes nothing.
make registry-sync dry=1
make registry-sync

# 5. Dispatch a cycle: discovery for companies without a board, fetching for
#    the boards already verified. Enqueues only.
make crawl

# 6. Drain the queue. This is what does the work, and it is interruptible —
#    ^C and run it again, nothing is lost and nothing is repeated.
make workers
```

Progress, at any point:

```bash
curl -s localhost:8000/companies/status | python -m json.tool
```

It reports companies by source status, how many are waiting on a discovery
retry and when the next one is due, queue depth per kind, postings and matches
stored, and — when the posting corpus is still small — why scoring is using the
unweighted embedder rather than looking like a failure to match.

Resuming after an interruption is steps 5 and 6 again. A discovery that failed
is retried on a widening backoff rather than immediately, so a second `make
crawl` straight after the first will correctly do less than you expect; the
`retrying_next_at` field says when.

### A bounded live pilot

Everything above can be exercised offline. A pilot is the first time real
employers' hosts are touched, so bound it explicitly rather than trusting
yourself to stop.

```bash
# 20 companies, 200 requests, 15 minutes. One tick that does not re-arm.
head -21 companies.csv > /tmp/pilot.csv          # header + 20 rows
make import-csv src=/tmp/pilot.csv register=1
make crawl dispatch=1 limit=20 once=1
CRAWLER_REQUEST_BUDGET=200 timeout 900 make worker
curl -s localhost:8000/companies/status | python -m json.tool
make crawl-metrics                               # what it actually cost
```

Three bounds, and each one is a different failure it prevents:

- `limit=20` caps the companies enqueued by this tick. Without it the tick
  enqueues up to `CRAWLER_DISPATCH_BATCH` (250).
- `once=1` stops the tick scheduling its successor. A dispatch tick normally
  re-arms every five minutes, which is what makes the sweep continuous — and
  what makes an unattended pilot keep running after you stop watching.
- `timeout 900` is the wall clock.
- `CRAWLER_REQUEST_BUDGET=200` is the request ceiling, across every host and
  every worker. This is the bound the rate limiter cannot give you: the
  limiter caps how *fast* one host is touched, not how many requests happen in
  total. Exhausting it raises rather than waits, and the window
  (`CRAWLER_BUDGET_WINDOW_SECONDS`, an hour by default) rolls on first use
  after it lapses.

  Unlimited by default, deliberately: a ceiling that silently halts a sweep
  looks exactly like the "board yields nothing" failure this project has been
  bitten by twice. Set it for a run you are watching.

Request counts per host are in `crawler_host_budgets`; `make workers n=4`
shares those counters rather than multiplying them, so raising the worker count
shortens the wall clock without raising the rate any host sees.

### Where the time actually went

```bash
make crawl-metrics
make crawl-metrics n=30
```

Splits every host's cost into the two halves that want opposite responses:

- **waiting on the rate limiter** — §2.6 being obeyed. Not a slowness, and
  driving it down means breaking the rule. A cycle that is 98% wait has
  nothing to tune; it finishes sooner by touching *more hosts in parallel*,
  never by waiting less per host.
- **in the request itself** — the only half where a speed-up exists.
  Connection reuse, body size, and how many requests one company costs.

Reads counters, fetches nothing, safe to run mid-crawl. It reports nothing
until the first fetch after the counters were added: an existing host row has
served requests nobody measured, and 0 there means uncounted rather than free.

For scale, the floors alone: 181 boards at the 2s shared-API floor is about
6 minutes serialised on one vendor and 1.5 across four; a company's own site
is 60s, so discovery costs about 2 minutes per company — overlapping, since
those are all distinct hosts.

### Revising only the bullets that can gain a term

```bash
python -m scripts.tailor_targeted <posting-id>
python -m scripts.tailor_targeted <posting-id> --run
```

The ordinary tailorer sends every bullet to a model with the whole posting. On
a posting your résumé already matches as well as it truthfully can, that has
nothing to win and everything in the bullet to lose. This asks the question
first.

**Without `--run` no model is asked anything and nothing is written.** The
posting's terms are sorted against your base résumé, four ways:

- **covered**: the résumé says it.
- **supported synonym**: the résumé says it another way (`UI` for "user
  interface"). A parser that matches words does not see it.
- **supported, not stated**: no form of it is on the résumé, and something
  that may speak for you supports it. A bullet that says pytest ran its checks
  supports "automated testing"; a GitHub project supports what GitHub reports
  of it. Naming pytest is not enough: a skills line, a plan to learn it and a
  bullet that says it was not used all name it.
- **gap**: none of those. Never written in.

It then lists the bullets a revision would be asked for, and why. When there
are none it says `no supported keyword gain available` and stops.

**With `--run`** those bullets, and only those, go to the tailoring provider:
one call each, and at most one more if the first answer is refused. The model
is given the bullet, the terms and the evidence for each, not the posting. A
revision is kept only if it adds the term and does nothing else: every
number, unit, name, model name and date of the bullet has to still be there,
no other word may arrive ("across the company" is a larger claim in ordinary
words), and a term goes only into the bullet that holds its evidence, beside
it. Anything else and the bullet stays as you wrote it.

What is kept is published as a new résumé version, and its PDF is read back:
the added terms and every figure and listed technology have to be in the
extracted text, which is what an employer's parser reads. Then the scores
before and after are printed twice, document to document and PDF to PDF, with
both PDFs rendered by the same template.

Three things it does not do:

- **It attaches nothing.** No match and no application is changed, and the
  version is not offered to the tailoring cache. Choosing it is yours to do.
- **It decides nothing from a score.** A fall in any part is listed under
  `for review`. The scores are heuristics about a parser and a reader, not a
  prediction about a hiring decision. One of them falls by arithmetic: the
  scan score is the share of matched terms near the top of the page, so a term
  gained lower down lowers it with nothing at the top having changed.
- **It adds no skill.** The only rule that reads a term into a bullet is the
  one row in `packages/tailor/practices.py`, pytest for "automated testing",
  and a second row would be a decision about what may be said on your behalf.

Applications and the nightly batch still rewrite every bullet. To have them
revise only where a term can be gained, set this in `.env` and restart the
worker:

```dotenv
TAILOR_MODE=targeted             # rewrite (the default) | targeted
```

With it set, a posting with nothing to gain and no GitHub project to add gets
no tailored résumé and your base is uploaded; the review screen's payload says
"no supported keyword gain available". A revision is attached only after its
PDF has been read back and holds the added term and every figure and listed
technology. Remove the line to go back; nothing is migrated either way. The
dashboard does not yet show which mode wrote a résumé.
`docs/TARGETED_TAILORING_INTEGRATION.md` has what was built and what was not.

## 9. Development and verification commands

| Command | Purpose |
|---|---|
| `make test` | Run the Python test suite; DB tests may skip if Postgres is unavailable |
| `make lint` | Check Ruff lint and formatting |
| `make fmt` | Format code and apply safe Ruff fixes |
| `make typecheck` | Run mypy on the typed Python packages |
| `make check-migrations` | Detect model/schema migration drift |
| `make check` | Run lint, type checking, and tests |
| `make gate-0` | Run the required base gate with database tests enabled |
| `make gate-1` … `make gate-6` | Run phase-specific verification gates |
| `make gate-1-live URL=...` | Validate against a real Greenhouse posting |
| `make gate-2-live URL=...` | Measure filling against a real Greenhouse posting |
| `make revision m="description"` | Generate an Alembic migration after model changes |

Frontend checks run from `apps/web`:

```bash
cd apps/web
npm run lint
npm run typecheck
npm run build
```

## 10. Stop and restart

Stop the foreground API, worker, web server, or Ollama process with `Ctrl+C` in its terminal.

Stop the database container without deleting its volume:

```bash
make down
```

Your Postgres data remains in the Docker volume. Local résumés, PDFs, screenshots, and browser profiles remain under `storage/`.

For the next session:

```bash
make up
make doctor
```

Then restart `make api`, `make worker`, and `make web` in separate terminals.

## 11. Troubleshooting

### `make doctor` reports Postgres unavailable

Run `make up`, then check that `.env` uses the same host port as Compose. The port is `5432` unless you made a `docker-compose.override.yml`.

### The API works, but an application stays `queued`

Start `make worker`. The API creates queue tasks; the worker performs them.

### The dashboard says it cannot reach the API

Start `make api` and keep it on `127.0.0.1:8000`. The web app proxies its `/api/*` requests to that local service.

### The dashboard assistant is unavailable

Run:

```bash
ollama serve
ollama pull hf.co/unsloth/Qwen3-8B-GGUF:Q3_K_M
```

Ollama is optional for core crawling and application work.

The assistant will not fall back to a cloud provider on its own, so a local
model that is down is an error rather than a silently remote answer. If you want
a cloud one, pick it from the `model` dropdown for that question.

### A cloud model says the key is not set

`OPENROUTER_API_KEY environment variable is not set`, or the same for Gemini or
Anthropic. Add the key to `.env` and **restart the API**: settings are read at
startup, and nothing restarts `make api` for you.

Edit `.env` in an editor rather than `echo >> .env`; the shell version writes
your key into your command history, which is the one place `.gitignore` cannot
help.

### A cloud model returns an empty answer

Reasoning models spend the token budget thinking before they write. If a route
returns nothing, the error will say whether it was cut off at the token limit —
raise `REASONING_HEADROOM_TOKENS` in `packages/llm/provider.py` if so.

### `429` errors while tailoring

Free routes rate-limit hard. Raise `LLM_CALL_INTERVAL_S` in `.env`; the default
of `4.0` is not enough for a multi-bullet résumé on some free providers.

### The dashboard or type checker breaks with duplicate files

If this checkout is inside an iCloud-synced folder (Desktop or Documents),
iCloud will race itself over `node_modules` and write `filename 2.ext`
duplicates. Symptoms are `TS2688`/`TS2300` from `tsc`, or `MODULE_NOT_FOUND`
crashing the dev server.

Exclude the churning directories from sync once:

```bash
xattr -w 'com.apple.fileprovider.ignore#P' 1 apps/web/node_modules
xattr -w 'com.apple.fileprovider.ignore#P' 1 apps/web/.next
xattr -w 'com.apple.fileprovider.ignore#P' 1 .venv
```

None are tracked by Git and all are regenerable, so nothing of value stops being
backed up. Reverse with `xattr -d`.

### Playwright cannot find Chromium

Run:

```bash
.venv/bin/playwright install chromium
```

### PDF or WeasyPrint import errors on macOS

Run:

```bash
brew install pango cairo gdk-pixbuf libffi
```

Then restart the API and worker.

### An application asks for missing profile fields

Complete `/profile`, upload a résumé at `/resumes`, and make it the profile's base résumé. Job Runner refuses to queue an application when required candidate data is already known to be incomplete.

### A site presents a captcha or blocks automation

Finish that application manually, on `/finish`. The résumé is still rewritten for the
job first, because that needs only its description, but the form is not read or filled. Captcha solving, browser-fingerprint spoofing, proxy rotation, and bot-detection evasion are intentionally outside this project's scope.

## 12. Safety rules worth remembering

- Keep `.env`, `.secrets/`, and `storage/` out of Git.
- If the checkout is in a synced folder, follow [PRIVATE_PATH_CUTOVER.md](PRIVATE_PATH_CUTOVER.md)
  to stage and verify a private copy before switching paths.
- Leave `AUTO_SUBMIT=false` until you explicitly decide otherwise.
- Review work authorization, sponsorship, salary, and employment-history answers yourself.
- Treat everything in `storage/` as personally identifiable information.
- Do not expose port `8000` publicly. The API is designed for localhost and has no user authentication.
- Use the crawler only for postings you genuinely intend to consider, and preserve its robots.txt and rate-limit behavior.
- Never approve an application until you have inspected the actual answers, résumé, and unresolved questions.
- The assistant is local unless you pick otherwise, per question. Picking a cloud model sends your applications and profile to it; recruiter mail stays behind unless you also tick the box.
- OpenRouter's cloaked `stealth/*` routes do not disclose which upstream provider receives your data. The audit trail records the hop, not the destination.
- Read the model's data policy before pointing a free route at your résumé. Free access is often paid for with your prompts.

## 12. Setup, requirements, ranking, tracking and backups

These flows were added on 2026-09-14. Each is local; none sends anything to an
employer.

### Setup and recovery — `/setup`

One page for everything the installation needs: API and database, schema
migrations, the queue worker (from its heartbeat), the vault key, the inbox,
the company registry, crawler freshness, backups, and the local tools. Every
problem carries the exact command or edit that fixes it, worst first. No
secret value is ever shown.

- **Worker** shows *alive*, *stale* (silent without a clean stop) or *stopped*.
  A worker started before heartbeats existed must be restarted once to report.
- **Company registry** offers *Preview repair* then *Apply repair*: the same
  `sync_registry` as `make registry-sync`. Applying makes boards fetchable, so
  the next crawl polls them.
- `make doctor` reports the same vault, inbox and registry diagnostics in a
  terminal.

A vault key that is invalid is described by shape (length, quotes, an inline
comment) and never echoed. If encrypted credentials exist, the fix says *not*
to generate a new key. Nothing writes a key for you: `make vault-key` prints
one to paste.

### Pay, skills and education — Matches filters

Postings carry salary range, currency and period, and required / preferred /
unclassified skills and education, each with the line it was read from. The
crawler reads new and edited postings; existing ones need one backfill:

```bash
make extract-requirements
```

Filters on Matches: *pay reaching* (compared only in the same currency and
period — never converted), *skills I lack* (drops postings that require them),
*must name*, and *my education*. **An unstated value never passes a filter.**
Each filter has its own switch to include postings that do not say. *Read
salaries of 10,000+ with no stated period as annual* is a separate, visible
opt-in. *Save as default search* stores filters in `search_preferences`, never
on the profile.

### Copies and history — `/postings/{id}`

The same requisition listed on two sources is grouped only on positive
evidence (same company, different source, and a shared requisition id or the
same title, location and near-identical text). The feed shows one card with
every source and its own decision; *History & sources* shows each source and
what the posting said over time. *Not the same job — split* separates a
listing permanently.

```bash
make canonicalize dry=1   # preview grouping of stored postings
make canonicalize
```

### Ranking — Rate, Matches, `/ranking`

- **Rate:** after ←, pick a skip reason (keys 1–9) or none.
- **`/ranking`:** add bounded adjustments (±0.30) for a skill, company, title
  word, location word, or remote/on-site. Suggestions from repeated skip
  reasons appear for you to accept; nothing is applied on its own.
- **Matches → order: with my adjustments** orders by the personalized score.
  The base score is unchanged and each card lists every adjustment that moved it.
- **Is it better?** compares both orders on held-out grades from `/label`. With
  fewer than 100 owner grades from two sampling streams it reports *not
  validated* — there is no learned model.

### Contacts and tasks — application page and Tracker

On an application: record people (recruiter, hiring manager, interviewer) and
add interview, assessment, follow-up or prep tasks with a due time, a reminder
and a checklist. A routed interview or assessment reply creates one task
automatically, without a date. Reminders ring through `NOTIFY_BACKENDS` on this
machine. Download `.ics` files for your own calendar from the application page
or the Tracker's *Next two weeks* panel. Follow-up tasks are reminders to write
a message yourself.

### Backup and verified restore

```bash
make backup                       # database + résumés, receipts, diagnostics
make backup vault=1               # also vault ciphertext — never the key
make backup-verify dir=$HOME/jobrunner-backups/jobrunner-20260914T180000Z
```

A backup is a directory under `~/jobrunner-backups/` (`BACKUP_ROOT`; `dest=` for
one run), outside the checkout so the reloading API and a synced Desktop never
see it: `database.dump`,
`artifacts/`, and `manifest.json` with checksums, table row counts taken in the
same snapshot as the dump, the schema revision, and what was excluded (browser
profiles and logs by default). **Keep your `VAULT_KEY` separately**; without it,
restored credentials are unreadable.

`make backup-verify` restores into a throwaway `jobrunner_restore_*` database
and a throwaway directory, checks the dump checksum, restore, row counts,
schema revision and every artifact checksum, then removes both (`keep=1` to
inspect). It refuses the live database name and any directory overlapping
`storage/`, so verification cannot overwrite your installation. It needs the
PostgreSQL 16 client tools or the running `jobrunner-postgres` container.

To recover onto a fresh machine: `make up`, create an empty database, then
`pg_restore --no-owner --dbname <database> database.dump`, copy
`artifacts/*` into `storage/`, restore `VAULT_KEY` from where you kept it, and
run `make doctor`.
