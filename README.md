# Jobrunner

A local, single-user job-application agent. It finds postings on company careers pages, scores them against your profile, tailors your résumé for each one, fills the employer's real application form in a headless browser, and then **waits for you**. Nothing is submitted until you approve it.

It runs on your own machine at no recurring cost. Résumés, browser sessions and screenshots stay in local storage.

<p align="center">
  <a href="docs/media/jobrunner-brag.mp4"><img src="docs/media/jobrunner-brag.gif" alt="Jobrunner in 22 seconds: scored match cards, a tailored résumé line, a question the agent would not guess, and the Approve & submit button" width="880"></a>
  <br>
  <sub>22 seconds, recorded from <code>make demo</code>'s synthetic data. <a href="docs/media/jobrunner-brag.mp4">Watch with sound (MP4)</a>.</sub>
</p>

## What it does

| Step | What happens | Where |
| --- | --- | --- |
| **Find** | Reads careers pages and ATS job boards (Greenhouse, Lever, Ashby, Workable, Workday, Rippling, Breezy, iCIMS, and pages with schema.org job data), and discovers new boards to add to the registry. | `packages/crawler` |
| **Score** | Scores each posting against your profile and shows its working: title and body match, the skills you already have, work authorization, required years. | `packages/matching` |
| **Tailor** | Rewrites résumé bullets and a cover letter for the posting. With the fabrication guard on (the default), a rewrite may not add a skill, employer, date, credential or metric that its source does not support. | `packages/tailor` |
| **Fill** | Opens the employer's apply form in Playwright and fills it through a per-ATS adapter. A question it cannot answer from your profile parks the application with the employer's exact wording. | `packages/ats` |
| **Hold** | Every filled application waits in the review queue. You read the diff, answer what it would not guess, and approve or reject. | `apps/web`, `/review` |
| **Track** | Recruiter replies arrive at a per-application `+alias` address, are classified on your machine, and are routed back to the application as an outcome and a task. An interview invitation starts a local prep plan. | `packages/inbox`, `packages/tracking`, `packages/interview` |

## What it will not do

These are correctness rules, enforced in code and covered by tests:

- **Submit without you.** `AUTO_SUBMIT=false` is the shipped default. Auto-submit is an opt-in per profile, and only above a match-score threshold.
- **Generate legal answers.** Work-authorization, sponsorship and employment-history answers are copied word for word from your profile, never written by a model.
- **Guess.** A question it cannot answer sets the status to `needs_review` and shows you the exact question. It is never left blank or made up.
- **Get around a block.** No captcha solving, bot-detection evasion or proxy rotation. A blocked site ends as `manual_completion_required`, and you finish that application by hand.
- **Crawl rudely.** It honours `robots.txt`, `Crawl-delay` and `Retry-After`, and waits at least 5 seconds between requests to the same host.
- **Leak.** Everything binds to `127.0.0.1`. ATS passwords are encrypted (Fernet), and secrets never reach the database in plain text or the logs. The only text that leaves the machine is a model call to a provider you chose, and that call is logged.

## Architecture

### System

```mermaid
flowchart TB
    browser["Browser"] --> web
    mcpclient["MCP client"] --> mcp

    subgraph local["Your machine · everything binds 127.0.0.1"]
        web["Next.js dashboard · :3001"] -- "/api proxy" --> api["FastAPI · :8000"]
        mcp["MCP server"] --> api
        api <--> db[("PostgreSQL + pgvector<br/>data and task queue")]
        db <--> worker["Worker processes<br/>FOR UPDATE SKIP LOCKED"]
        api --> llm["LLM router"]
        worker --> llm
        llm --> ollama["Ollama · local models"]
        worker --> store["./storage and Fernet vault<br/>résumés · PDFs · screenshots · ATS passwords"]
    end

    worker -- "robots.txt · ≥5 s per host" --> boards["Careers pages<br/>and ATS boards"]
    worker -- "Playwright · ATS adapters" --> forms["Employer<br/>apply forms"]
    worker --> mail["Gmail inbox · IMAP<br/>+alias per application"]
    api --> github["GitHub API"]
    llm -. "only when you name it" .-> remote["Remote models"]
```

There is no message broker: PostgreSQL holds both the data and the work queue. The API and the workers are separate processes that meet in the database. The dashboard's live status comes from the API tailing `application_events`, the log every status change writes.

### The worker's task kinds

Every handler is idempotent, because delivery is at least once. Retries back off by kind, a handler past its kind's time limit is stopped, and finished tasks are pruned after a week.

| Kind | Does |
| --- | --- |
| `crawl`, `crawl_company` | Read each verified board in the registry; record new, changed and closed postings |
| `discover`, `discover_company` | Find a company's careers board and verify it before it joins the registry |
| `deep_dive_company` | Look into companies a crawl could not read. Runs only when you ask (`make deep-dive`) |
| `rescore` | Score postings against each profile |
| `apply` | Pick the résumé, tailor it, open the form, fill it, and hold it for review |
| `inbox` | Poll the inbox, classify replies (rules first, then a local model), and route them |
| `interview_prep` | Build or research an interview plan for a confirmed round |

Discovery runs only when nothing else is waiting.

### An application's life

Every status change goes through `packages/core/state.py::transition()`, which checks the edge and appends an `ApplicationEvent`.

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> running: a worker claims it
    running --> needs_review: filled, held for you
    running --> needs_otp: the site sent a code
    running --> submitted: auto-submit (opt-in)
    running --> failed: blocked or unsupported
    needs_otp --> running: you enter the code
    needs_review --> running: you approve
    needs_review --> failed: you reject
    needs_review --> submitted: you sent it yourself
    failed --> submitted: you finished it by hand
    submitted --> [*]
```

The two edges into `submitted` from `needs_review` and `failed` are owner-only: the worker can never take them, so a redelivered task cannot revive a finished application.

### From posting to reply

```mermaid
sequenceDiagram
    autonumber
    participant B as Job board
    participant W as Worker
    participant DB as PostgreSQL
    participant M as Model (local by default)
    participant You
    participant E as Employer form
    participant I as Inbox

    W->>B: crawl (robots.txt, 5 s per host)
    W->>DB: postings, requirements, scores
    You->>DB: queue an application from Matches
    W->>M: rewrite bullets for this posting
    M-->>W: rewrite, checked by the fabrication guard
    W->>E: fill the form (Playwright adapter)
    W->>DB: needs_review, with the diff and any unanswered question
    You->>DB: approve
    W->>E: submit
    I-->>W: a reply to the application's +alias address
    W->>M: classify locally
    W->>DB: outcome, task, interview prep plan
```

### Code map

| Path | Holds |
| --- | --- |
| `apps/api` | FastAPI app: one router per resource, the assistant (`/chat`), and the live status stream |
| `apps/worker` | The worker loop, its handlers and the apply pipeline |
| `apps/web` | Next.js 15 dashboard with hand-rolled components; proxies `/api/*` to the API over loopback |
| `apps/mcp` | MCP server; every tool goes through the HTTP API, and none submits |
| `apps/dab` | Optional read-only Data API Builder on 127.0.0.1:5050 |
| `packages/core` | Models, the state machine, the queue, the vault, settings |
| `packages/crawler` | Board readers, discovery, the registry, robots.txt and the per-host rate limiter |
| `packages/matching` | Scoring, eligibility and experience reading, filters, résumé choice, retrieval |
| `packages/tailor` | Bullet and cover-letter rewriting, the fabrication guard, the review diff, PDF and DOCX output. `make latex` adds the optional LaTeX PDF styles |
| `packages/ats` | The adapter contract (`base.py`) and one adapter per ATS: Greenhouse, Lever, Ashby, Workable |
| `packages/llm` | The provider interface, task routing, and the local and opt-in remote providers |
| `packages/inbox` | IMAP polling, the `+alias` address, classification, routing |
| `packages/tracking`, `packages/interview` | Outcomes, tasks and reminders; interview rounds and plans |
| `packages/github` | Project import, and the repository evidence the résumé guard may cite |
| `rust/pattern-search-rs` | Optional Rust skill matcher (`make rust`); Python's `re` gives the same answers, slower |

### Models

All model calls go through `LLMProvider` (`packages/llm/provider.py`) and a task router.

- **Local by default.** The assistant answers from Ollama on your machine unless you choose otherwise, and inbox classification never leaves it.
- **Remote only when named.** Gemini, OpenRouter, Anthropic, Ollama's hosted models or your own Kaggle notebook answer only a task you route to them. Nothing falls back silently, and a hosted model is never labelled local.
- **Recruiter mail stays local** unless you share it for one question.
- **Tests never reach a network model.** They use `StubProvider`, which production never falls back to.

## Quickstart

Prerequisites: Python 3.12, Node.js 22, npm, Docker with Compose v2, and native PDF libraries. On macOS: `brew install pango cairo gdk-pixbuf libffi`. On Debian/Ubuntu: `sudo apt-get install -y libpango-1.0-0 libpangocairo-1.0-0 libcairo2 libgdk-pixbuf-2.0-0 libffi8` (see also [Dockerfile](Dockerfile)).

```bash
git clone https://github.com/katkurigopi05/Job_Runner.git   # or your fork's address
cd Job_Runner
make demo
```

This installs missing dependencies, starts loopback-only PostgreSQL, migrates a separate `jobrunner_demo` database, seeds synthetic fixtures, and starts the API and dashboard. Open **http://127.0.0.1:3001**. Ports 8000 and 3001 must be free; if they are not, use `DEMO_API_PORT=18000 DEMO_WEB_PORT=13001 make demo`. PostgreSQL uses port 5432; if that is taken, see [the setup guide's table](docs/SETUP.md#when-something-goes-wrong). Ctrl-C stops the demo; `make down` stops the database without deleting its volume.

Explore `/matches` (10 scored jobs), `/review` (a résumé diff and an unanswered question), `/resumes`, and `/tracker` (interview, assessment, awaiting and rejected outcomes). All job links use the reserved `demo.invalid` domain, so nothing is sent. The demo starts no worker and needs no model or GitHub credentials. `DEMO_INTERVIEW=1 make demo` adds an interview round, and the one worker that prepares it: see [Interview prep](docs/INTERVIEW_PREP.md).

`make demo-story` runs one made-up application from start to finish and checks each step: the match, the tailored documents, a reviewed send to a local form, an interview invitation, and a Companion session that is saved and then deleted. It needs `make install` (which `make demo` runs), and Chromium and a test database, which `make demo` does not set up for it. With PostgreSQL still running (`make up` starts it):

```bash
.venv/bin/playwright install chromium
TEST_DATABASE_URL=postgresql+asyncpg://jobrunner:jobrunner@localhost:5432/jobrunner_test make demo-story
```

It empties the database `TEST_DATABASE_URL` names, so it refuses one that is not marked as a test database. PostgreSQL's first start creates and marks `jobrunner_test`.

`make demo-question` asks the assistant how many jobs are stored, in the real chat page, and holds each answer to the database: the same count in two wordings, a follow-up, a count after a job closes, and a question it refuses to guess at. No model is used. It takes the same setting in front, and also needs the dashboard's packages: `make demo` installs them, and so does `make web-install`:

```bash
TEST_DATABASE_URL=postgresql+asyncpg://jobrunner:jobrunner@localhost:5432/jobrunner_test make demo-question
```

It works in a new database beside the one named, and drops it at the end.

To stop, restart or remove everything, follow [Stop, Restart and Uninstall](docs/SETUP.md#stop).

## Running it on your own profile

[docs/SETUP.md](docs/SETUP.md) is the full guide: the vault key, your profile and résumé, backups and uninstalling. In short:

```bash
cp .env.example .env
make install
make vault-key  # put what it prints after VAULT_KEY= in .env
make nltk-data
.venv/bin/playwright install chromium
make up
make migrate
make web-install
make doctor
# Separate terminals:
make api
make web
make worker  # starts real queued work; configure your profile first
```

Select `LLM_PROVIDER=ollama` (and pull the local model) before real tailoring; `.env.example` sets `LLM_PROVIDER=stub` for tests and offline checks. [docs/USAGE.md](docs/USAGE.md) covers provider setup, dashboard routes and troubleshooting. The full template is [.env.example](.env.example); defaults live in `packages/core/config.py`.

| Setting | Purpose |
| --- | --- |
| `DATABASE_URL` | PostgreSQL with pgvector; Compose uses a public local-development credential |
| `AUTO_SUBMIT=false` | Keep the approval gate; profiles also have their own opt-in |
| `LLM_PROVIDER`, `LLM_TASK_*` | Model routing; `stub` for tests and the demo, `ollama` for local inference |
| `TAILOR_FABRICATION_GUARD` | On by default. Off, a rewrite the guard would refuse is kept and marked unverified in the review diff. The switch on the Résumés page replaces this once used |
| `OLLAMA_*`, provider API keys | Configure only providers you choose; remote calls can carry résumé text |
| `GITHUB_USERNAME`, `GITHUB_TOKEN` | Project import, and the code evidence Resume Studio can cite |
| `VAULT_KEY`, `VAULT_ROOT` | Encrypt ATS credentials; generate a key with `make vault-key` |
| `STORAGE_ROOT` | Local résumés, artifacts and browser state; excluded from git and Docker |
| `JOBRUNNER_ENV_FILE` | Select a private settings file outside the checkout |
| `QWEN_VECTOR_BACKEND` | `pgvector` (default) or the optional `redis_hnsw` cache for Qwen chunk vectors |

## Engineering notes

- **Measured retrieval.** On 500 paraphrased queries over a read-only snapshot of 19,245 open postings, the original posting appeared in the top five for **330 (66.0%)** with the shipped baseline and **358 (71.6%)** with Qwen semantic candidates. [Report](docs/evaluations/paraphrased-500-results-2026-11-03.md).
- **Grounded assistant.** Counts and application states come from SQL, and answers cite stored postings. It combines keyword constraints, chunk retrieval and reciprocal rank fusion, and adds [graph retrieval](docs/GRAPH_RAG.md) for recurring skill gaps. It is one model call over text the application read first, not an agent with tools.
- **ATS contract.** Adapters share inspection, field mapping, fill reports and explicit failure reasons; selectors live in one `SELECTORS` table per adapter.
- **Durable execution.** Postgres leases with `SKIP LOCKED`, per-kind retries and time limits, an append-only event log, and a submission ledger that fences duplicate attempts.
- **Resume Studio.** Ranks your GitHub projects against a posting and checks claims against [commit-pinned source files](docs/GITHUB_CODE_EVIDENCE.md) before you approve them.
- **Interview prep.** An invitation starts a local plan; research and Kaggle synthesis are opt-in per round. [Details and benchmarks](docs/INTERVIEW_PREP.md).

More: [vector backends](docs/VECTOR_BACKENDS.md), [ML evaluation](docs/ML_EVALUATION.md), [build phases](docs/BUILD_PHASES.md). Design notes for contributors are in [CLAUDE.md](CLAUDE.md) and the `CLAUDE.md` beside each package.

## Development and license

See [CONTRIBUTING.md](CONTRIBUTING.md) for checks and ATS adapter development, and [SECURITY.md](SECURITY.md) for the trust model and vulnerability reporting. [MIT licensed](LICENSE).
