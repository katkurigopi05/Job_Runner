"""Settings loaded from the environment. See .env.example."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from packages.core.database_access import async_database_url
from packages.core.enums import PdfStyle, ResumeFont, ResumeLayout, TailorMode

ENV_FILE_VARIABLE = "JOBRUNNER_ENV_FILE"


class SettingsEnvFileError(RuntimeError):
    """An explicitly selected settings file cannot be read safely."""


def settings_env_file() -> Path:
    """Return the settings file selected by the process that launched Jobrunner.

    The default keeps existing launches compatible. An explicit pointer fails
    closed when it is missing so a typo cannot silently start against default
    paths or credentials.
    """
    configured = os.environ.get(ENV_FILE_VARIABLE, "").strip()
    path = Path(configured or ".env").expanduser().resolve()
    if configured and not path.is_file():
        raise SettingsEnvFileError(f"{ENV_FILE_VARIABLE} must point to a regular file")
    return path


#: The approved free tiers' monthly allowance, Brave and Tavily alike (§11).
FREE_SEARCH_MONTHLY = 1_000


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+asyncpg://jobrunner:jobrunner@localhost:5432/jobrunner"
    #: Connections one process keeps, and how many more it may open when those
    #: are taken. SQLAlchemy's own defaults, which fit the API and a few
    #: claimants. A larger worker pool needs more (`apps/worker/run.py` says
    #: how many and refuses a count this cannot hold); `make workers n=...`
    #: sets the first from the count.
    db_pool_size: int = Field(default=5, ge=1)
    db_max_overflow: int = Field(default=10, ge=0)

    #: Nothing submits without approval unless this is flipped AND the profile
    #: opts in above its match threshold. CLAUDE.md §2.3.
    auto_submit: bool = False
    auto_submit_daily_limit: int = Field(default=10, ge=1, le=100)
    min_match_score: float = 0.75

    llm_provider: str = "stub"
    #: Daily ceiling on calls to a provider that leaves the machine. 0 means
    #: unlimited. Local providers are never counted — see packages/llm/quota.py
    #: on why exceeding this refuses instead of downgrading.
    llm_daily_remote_calls: int = 200

    #: Provider credentials. Read here rather than straight from os.environ so
    #: that `.env` works — pydantic-settings loads that file into *this
    #: object*, never into the process environment, so a provider calling
    #: `os.environ.get("GEMINI_API_KEY")` cannot see a key the owner put in the
    #: documented place and is told the variable "is not set". A real
    #: environment variable still wins, which is how CI and one-off runs
    #: override without editing a file.
    gemini_api_key: str | None = None
    #: Overrides GeminiProvider.DEFAULT_MODEL. Models retire — when one
    #: does, every call 404s and this is the one-line fix.
    gemini_model: str | None = None
    #: Seconds between calls to one remote provider. Sized for a free tier;
    #: set to 0 in tests, where the sleeps are pure wall clock.
    llm_call_interval_s: float = 4.0
    anthropic_api_key: str | None = None
    #: OpenRouter reaches many upstream models through one key. Read the same
    #: way as the keys above, so `.env` works.
    #:
    #: Setting it does not change what "auto" picks: this provider is left out
    #: of `router.QUALITY_ORDER` on purpose, so it answers only when named by
    #: `LLM_PROVIDER` or one of the per-task settings below. OpenRouter forwards
    #: to an upstream provider the audit trail cannot see, and for a cloaked
    #: `stealth/*` route that provider is undisclosed by design — §2.8 wants the
    #: one permitted upload to be auditable, so a route whose recipient cannot
    #: be named has to be chosen deliberately rather than inherited from a key
    #: being present.
    openrouter_api_key: str | None = None
    #: Overrides OpenRouterProvider.DEFAULT_MODEL. Pre-release `stealth/*`
    #: routes are withdrawn without notice, at which point every call 404s and
    #: this is the one-line fix.
    openrouter_model: str | None = None
    #: TokenRouter, a second OpenAI-compatible gateway. Held to the same rule
    #: as the key above and for the same reason: it forwards to an upstream it
    #: does not name, so a key being present must not make it the answer to
    #: anything. `router.QUALITY_ORDER` leaves it out; naming it is what
    #: reaches it.
    tokenrouter_api_key: str | None = None
    #: Overrides TokenRouterProvider.DEFAULT_MODEL.
    tokenrouter_model: str | None = None
    #: Where Ollama listens. Same reason as the keys above: `.env.example`
    #: documents this key, so reading it only from os.environ meant a `.env`
    #: pointing at another host was ignored and the caller fell back to
    #: localhost. It matters more here than for a credential — CLAUDE.md §14
    #: pins the assistant to Ollama by name and refuses to fall back to a
    #: cloud provider, so an unreadable base URL is an assistant that is down
    #: rather than one that quietly costs money.
    ollama_base_url: str = "http://localhost:11434"
    #: Which local model answers. Benchmarked against this project's own
    #: tasks rather than chosen by reputation: on the 30 labeled recruiter
    #: emails behind Gate 6 it classified 30/30 where the next best managed
    #: 28, it answers the assistant's probes from the context it was handed,
    #: and it redirects a salary question to the profile instead of advising
    #: on one — which `qwen2.5-coder` did not. It is also the most concise of
    #: the six, and CHAT_SYSTEM asks for brief.
    #:
    #: A field rather than a Python default because the value was previously
    #: written into three files and settable in none.
    #:
    #: That paragraph describes `llama3.1`, which this was until 2026-10-06.
    #: The owner then compared local models on the assistant itself: twelve
    #: questions, prompts built from their data as `/chat` builds them, each
    #: answer checked against what the model had been handed. `llama3.1` got
    #: 2 right and 5 wrong or invented; Qwen3 8B at 3 bits got 9 right and
    #: none wrong, holding 4.82 GB against 5.26, at 12 tokens a second against
    #: 15. The same model at 4 bits could not load under a 30%-free floor on
    #: this 16 GB machine. One run each, one judge: CLAUDE.md §14 has the table.
    #:
    #: The email benchmark above was not repeated for it. Nothing constructs
    #: `LLMClassifier` (§14), so no live path reads mail with this model.
    #:
    #: Pulled with `ollama pull hf.co/unsloth/Qwen3-8B-GGUF:Q3_K_M` (4.1 GB).
    ollama_model: str = "hf.co/unsloth/Qwen3-8B-GGUF:Q3_K_M"
    #: The context a local model is loaded with, in tokens. What a loaded
    #: model holds grows with this, and the comparison above was made at
    #: 4,096: the assistant's longest prompt is about 1,700 tokens and it may
    #: answer in 600. A prompt longer than this is cut by Ollama without an
    #: error, so raise it before pointing a longer task at the local model.
    ollama_num_ctx: int = 4096

    #: The model that turns a question into a Qwen3-Embedding-4B vector, on
    #: this machine through Ollama (`packages/matching/query_vectors.py`). The
    #: 4-bit build: measured 2026-11-02 against the TPU's chunk vectors, it
    #: found 34 and 11 of 56 targets in the top five where the TPU's own
    #: question vectors found 35 and 10, at 0.1-0.2 s a question, holding about
    #: 2.5 GB while loaded. Pulled with
    #: `ollama pull hf.co/Qwen/Qwen3-Embedding-4B-GGUF:Q4_K_M`.
    query_embed_model: str = "hf.co/Qwen/Qwen3-Embedding-4B-GGUF:Q4_K_M"
    #: A question is at most 4,000 characters; 1,024 tokens holds it and keeps
    #: what the loaded model holds small.
    query_embed_num_ctx: int = Field(default=1024, ge=256, le=8192)
    #: How long Ollama keeps it loaded after a question: the next one in that
    #: time skips the 3 s load. A caller can ask for "0" to free the memory at
    #: once, which the local chat model may need.
    query_embed_keep_alive: str = "5m"

    #: Which model the `ollama_cloud` provider asks for — one Ollama hosts on
    #: its own servers rather than this machine.
    #:
    #: Unset by default, and that is what keeps it opt-in. `_configured`
    #: reads this field, so naming a model here is what makes the provider
    #: reachable at all — the equivalent of pasting an API key for the others,
    #: except that Ollama needs no key once the local daemon is signed in.
    #: Which is precisely why it is kept out of `router.QUALITY_ORDER`: with
    #: no key to be absent, a provider in the quality order would become the
    #: "auto" default for every task the moment this line existed, and §2.8
    #: permits that upload without permitting it to happen unnoticed.
    #:
    #: Must carry a "cloud" marker; `OllamaCloudProvider` refuses a local tag
    #: so the audit trail cannot claim a résumé left when it did not.
    ollama_cloud_model: str | None = None

    #: Only needed when OLLAMA_BASE_URL points at ollama.com directly. The
    #: local daemon proxies cloud models once it is signed in, so the common
    #: case sends no credential at all.
    ollama_api_key: str | None = None

    #: Session credentials stay outside .env and source control. Refreshed
    #: explicitly when the owner's Kaggle notebook session changes.
    kaggle_connection_file: Path = Path("storage/kaggle-connection.json")

    #: Entry test reports default to the model-admission folder in storage_root.
    kaggle_admission_dir: Path | None = None

    #: Where to send "an application is waiting on you". Comma separated, any
    #: of: log, desktop, webhook. Unset means the log line only, which is the
    #: shipped default and sends nothing anywhere.
    #:
    #: `webhook` is the one that leaves the machine. It is opt-in by naming it,
    #: and `packages/core/notify.py` documents exactly what the payload
    #: carries — an id, a status, the company and role, and a localhost link.
    #: Never the résumé, the answers, or the posting body.
    notify_backends: str | None = None

    #: Where the `webhook` backend POSTs. The owner's own endpoint — ntfy, a
    #: Telegram bot, a Slack hook — so a phone alert costs this project no
    #: dependency and no money.
    notify_webhook_url: str | None = None

    #: Base URL a notification links back to, so the owner can act on it.
    #: Localhost because §1 says that is where the dashboard lives.
    dashboard_url: str = "http://localhost:3001"

    #: Which provider answers each §7 task that is allowed a choice.
    #:
    #: "auto" keeps `router.best_available()` — the strongest configured
    #: provider — which is what shipped. Naming one ("ollama", "gemini",
    #: "anthropic", "openrouter") pins that task, so local tailoring no longer
    #: requires deleting the API key that every other task wants kept.
    #:
    #: Only these three are settable, and that is a §2.8 boundary rather than
    #: an oversight: inbound-email classification reads recruiter mail, which
    #: §2.8 does not permit uploading, and stays on Ollama in code. A setting
    #: that could send it to a third party would be a way to opt out of a
    #: non-negotiable. The assistant is not one of the three either; it has
    #: `llm_task_chat` below.
    llm_task_tailor: str = "auto"
    #: The assistant's provider when a question names none (§14, the owner's
    #: decision 2026-12-01): Ollama as shipped, or the owner's Kaggle notebook,
    #: and nothing else. The chat screen opens on it and says when it is
    #: remote. Recruiter mail still goes only when shared for the question.
    llm_task_chat: Literal["ollama", "kaggle"] = "ollama"
    #: How a résumé is tailored for a posting (`packages/tailor/dispatch.py`).
    #: `rewrite` sends every tailorable bullet to the model. `targeted` sends
    #: only the bullets with a supported term to gain, and none when there is
    #: nothing to gain. An enum, so a typo refuses to start: read as a string,
    #: "targetted" would have been neither and rewritten everything.
    tailor_mode: TailorMode = TailorMode.REWRITE
    #: Whether the fabrication guard refuses a rewrite (CLAUDE.md §2.1,
    #: amended 2026-12-01 at the owner's request). Off, a rewrite that takes
    #: a posting term the résumé does not back, names something no source
    #: has, joins facts the source kept apart or raises a bullet's claim is
    #: kept, and what the guard found is recorded on the line for review.
    #: What a rewrite drops, a placeholder, and the length and overlap bounds
    #: are still refused. Shipped on; `tests/conftest.py` holds it on for the
    #: suite, so the gate tests the guard and not the owner's `.env`.
    tailor_fabrication_guard: bool = True
    #: Rewrite the résumé's summary for each posting, one more call per
    #: posting (`packages/tailor/summary.py`). Built only from the résumé's
    #: facts whatever `TAILOR_FABRICATION_GUARD` says.
    tailor_summary: bool = False
    #: Put the projects a posting asks for first, one more call per posting
    #: (`packages/tailor/project_order.py`). The model answers with numbers and
    #: writes nothing, so `TAILOR_FABRICATION_GUARD` does not matter to it.
    tailor_project_order: bool = False
    #: The owner's CV details file (`packages/tailor/cv_details.py`): the
    #: academic CV's own facts, which no model writes. PII, so under storage/
    #: and never committed; `seeds/cv_details.example.yaml` is the template.
    cv_details_path: Path = Path("storage/profile/cv_details.yaml")
    #: Include a live GitHub coverage report during application review.
    tailor_live_github_code: bool = False
    #: The face a tailored résumé and its cover letter are set in
    #: (`packages/tailor/style.py`). An enum of faces macOS installs, so
    #: "calibri" refuses to start rather than printing in Verdana.
    resume_font: ResumeFont = ResumeFont.DEFAULT
    #: `compact` sets a tailored résumé on one page in Times New Roman at 8.4pt,
    #: Education first, dates flush right and hyphens for dashes. It ignores
    #: `RESUME_MAX_PAGES`; a `RESUME_FONT` other than the default outranks its face.
    #: `ats` is the template without icons, letter spacing or capitals.
    resume_layout: ResumeLayout = ResumeLayout.STANDARD
    #: The PDF an employer gets: `standard`, or a LaTeX look (`blue`, `plain`,
    #: `cv-blue`, `cv-plain`), which needs `make latex`. Used until the choice
    #: on the Résumés page is (`packages/tailor/pdf_style.py`).
    resume_pdf_style: PdfStyle = PdfStyle.STANDARD
    #: Tighten a tailored résumé's type, within fixed limits, when a few lines
    #: spill onto a last page. Spacing and size change; words never do.
    resume_fit_pages: bool = True
    #: At most this many pages, when tightening within the limits can reach
    #: it. Unset leaves the length to the content.
    resume_max_pages: int | None = Field(default=None, ge=1, le=3)
    llm_task_cover_letter: str = "auto"
    llm_task_open_ended: str = "auto"
    #: On a spent quota or an unreachable remote provider, answer with the
    #: local model instead of refusing.
    #:
    #: §7 says nothing falls back to the stub, and that still holds — the stub
    #: returns canned text and putting that on a real application is the
    #: failure it was written to make visible. A local model is a real answer,
    #: and `QuotaExceeded` already tells the owner to "run a local provider",
    #: which is this, automated. The audit trail records which one answered.
    llm_fallback_local: bool = True

    #: Stable across restarts so a worker recognizes its own abandoned lease.
    #: Defaults to the hostname when unset.
    worker_id: str | None = None
    #: How long a claimed task stays owned without a heartbeat.
    lease_seconds: int = 300
    #: How long finished queue tasks are kept before the worker clears them
    #: (`queue.prune_finished`): done and cancelled ones, then failed ones,
    #: which are kept longer because a failure is what gets looked back at.
    #: The newest finished task of each kind is always kept.
    #: Start a deep dive for each noted company without asking. Off: the owner
    #: starts them (`make deep-dive`, `POST /company-issues/deep-dive`), as
    #: they asked on 2026-10-19 — the deep dive at the end, with permission.
    deep_dive_auto: bool = False
    queue_keep_done_days: int = Field(default=7, ge=1)
    queue_keep_failed_days: int = Field(default=30, ge=1)

    #: Managed inbox — the mailbox recruiter replies land in.
    imap_host: str | None = None
    imap_port: int = 993
    imap_username: str | None = None
    imap_password: str | None = None
    #: Delay between completed mailbox polls. The queue stores the next wakeup,
    #: so a restart does not reset this into a tight process-local loop.
    inbox_poll_seconds: int = Field(default=60, ge=10, le=86_400)
    #: The bare address aliases are built from: you@gmail.com.
    inbox_alias_base: str | None = None

    vault_key: str | None = None
    #: Kept out of storage_root on purpose — see packages/core/vault.py.
    vault_root: str = "./.secrets"

    #: Floor, not a default — the crawler refuses to go below this.
    #: 5 to 60 s, owner's range (2026-11-02); `ratelimit.MIN_DELAY_SECONDS` and
    #: `MAX_CONFIGURED_DELAY_SECONDS` hold the same two numbers.
    crawler_min_delay_s: int = Field(default=5, ge=5, le=60)
    #: Boards of one zone (`ratelimit.SHARED_ZONES`, Workday) read at once. Each
    #: company is paced at the floor on its own, so this is what bounds the
    #: requests the zone sees: 8 boards at 5 s is at most 1.6 a second
    #: (owner, 2026-12-08). It replaced pacing all of Workday as one host.
    crawler_zone_boards_at_once: int = Field(default=8, ge=1, le=40)

    #: Connection pooling for the crawler's HTTP client.
    #:
    #: A client was built and torn down around every request, so each fetch
    #: paid a fresh TCP handshake and a fresh TLS negotiation. Against a
    #: shared ATS API — one host serving thousands of boards at the amended
    #: §2.6 floor of 2s — that is the same handshake to the same machine, over
    #: and over, for the entire registry.
    #:
    #: Pooling changes nothing about politeness: robots.txt and the per-host
    #: floor are enforced in `PoliteFetcher.fetch` before a connection is
    #: reached for, so a reused socket waits exactly as long as a new one
    #: would have. It removes setup cost, not delay.
    crawler_http_max_connections: int = 32
    #: Kept well below `max_connections`. These are sockets held open against
    #: hosts we are about to wait at least 2s before touching again, so a
    #: large idle pool is memory spent on connections the far end is likely to
    #: have dropped anyway.
    crawler_http_max_keepalive: int = 16
    crawler_http_timeout_s: float = 30.0

    #: Enforce the §2.6 floor in Postgres rather than in this process.
    #:
    #: **On by default**, and it was off for exactly as long as it took to
    #: measure what that meant. `build_fetcher()` constructs a *new*
    #: `HostRateLimiter` on every call, so two concurrent tasks in one process
    #: hold two independent counters and both fire at once:
    #:
    #:     a = build_fetcher(); b = build_fetcher()
    #:     await a.rate_limiter.acquire(shared_host)  -> waited 0.0s
    #:     await b.rate_limiter.acquire(shared_host)  -> waited 0.0s
    #:
    #: against a host owed 2s. `make workers n=4` is a documented command and
    #: runs four claimants in one process, so the shipped default was up to 4×
    #: the permitted request rate on every path except the one handler that
    #: passed `shared=True` explicitly. That is not a tuning choice, it is §2.6
    #: not holding.
    #:
    #: The table fixes both halves at once: two limiters in one process and two
    #: in separate processes all reserve from the same row, so there is no
    #: arrangement of workers that can outrun the floor.
    #:
    #: The cost is that fetching now needs a reachable database, and an
    #: unreachable one fails the fetch instead of quietly falling back to a
    #: per-process counter. That is the right way round: a fallback here is a
    #: politeness breach nobody would see.
    crawler_shared_rate_limiter: bool = True

    #: How often the dispatching cycle wakes to enqueue whatever has come due.
    #:
    #: Not the poll interval — that is per company. This is only how finely
    #: the registry is swept. Five minutes means a company is crawled within
    #: five minutes of becoming due, which against an hourly interval is
    #: noise, and it keeps each tick's batch small.
    #: Vendors discovery may probe when evidence-based resolution fails, as a
    #: comma-separated list. All four by default. Narrowing it is a budget
    #: control, not a speedup: CLAUDE.md records Workable at ~3.9s per probe
    #: against ~1.5s for the others and resolving nothing in a 60-company
    #: sample, so `greenhouse,lever,ashby` is a defensible pilot setting — and
    #: a real coverage loss, since genuine Workable employers become invisible.
    crawler_discovery_vendors: str = "greenhouse,lever,ashby,workable"

    #: When discovery guesses board slugs from a company's name: `no_website`
    #: (only for a company with no URL to read), `always`, or `never`. Guessing
    #: is ~10 probes per company against shared ATS hosts at a 2s floor, and on
    #: the 200-company trial of the owner's sheet it found none of the 188 sheet
    #: companies — every sheet board came from the site or the directories —
    #: while being nearly all of the wall clock. The 5 it did find were registry
    #: companies with no website, which `no_website` keeps.
    crawler_name_guessing: Literal["always", "no_website", "never"] = "no_website"

    #: Requests the crawler may make per window, across every host and every
    #: worker. **0 means unlimited, and that is the shipped default.**
    #:
    #: Off by default because a budget that silently halts a sweep is worse
    #: than none: the symptom is a crawl that stops early, which reads exactly
    #: like the "board yields nothing" failure §9 records twice. Turning it on
    #: is for a run you are watching — a pilot, or a first sweep of an imported
    #: sheet.
    #:
    #: The rate limiter caps how *fast* a host is touched; this caps how many
    #: requests happen at all, which is the bound a pilot actually needs and
    #: the one that did not exist.
    crawler_request_budget: int = 0
    #: The window that budget applies to. Rolling, reset on first use after it
    #: lapses.
    crawler_budget_window_seconds: float = 3600.0

    #: Postings older than this many days are not stored, and
    #: `make prune-postings` deletes the ones already held. The owner's search
    #: is for jobs posted in the last month; on 2026-09-30, 19,258 of 25,738
    #: postings were older than that or closed, and the postings table was
    #: 226 MB of a 275 MB database, every row of it scanned by search.
    #:
    #: Only a posting new to the database is skipped. One already held is still
    #: updated, because `_close_missing` closes anything a crawl did not stamp
    #: as seen, so leaving it out would close a posting that is still listed.
    #: A posting with no date is kept: an unknown age is not evidence of an old
    #: one. 0 keeps every age.
    posting_max_age_days: int = 30
    #: Prune at the start of every matching pass, by the same rules as
    #: `make prune-postings`. The limit above only stops new old postings
    #: arriving; without this, held ones age past it and stay searchable,
    #: along with their chunk vectors, until someone runs the command. The
    #: day after the first prune, 222 postings and 3,132 chunks had aged out.
    posting_auto_prune: bool = True

    #: Read a big Workday board's IT job families only (`workday_it`). The
    #: owner reads IT roles only (2026-12-08); 85% of open Workday postings
    #: were not IT, and TJX listed 2,180 for 4. Off reads every board whole.
    crawler_workday_it_families: bool = True

    #: How long a board waits between polls when its open postings hold no IT
    #: or IT-adjacent role (`it_titles`). The owner reads IT roles only
    #: (2026-12-08), and such a board was read in full every pass: Dollar Tree,
    #: 2,359 open postings and none IT. 0 polls it like any other board.
    crawler_no_it_poll_interval_s: int = Field(default=7 * 24 * 3600, ge=0, le=30 * 24 * 3600)

    crawler_tick_seconds: int = 300
    #: Companies enqueued per tick. The cap is the difference between a queue
    #: and one long cycle wearing a queue as a disguise.
    crawler_dispatch_batch: int = 250
    #: Stop dispatching while this many crawl tasks are still outstanding.
    #: Workers that cannot keep up should make the backlog visible, not carry
    #: it — an unbounded queue turns a slow cycle into an unbounded one.
    crawler_max_backlog: int = 2000

    #: The owner's search is United States only, California first. On by
    #: default because it is a standing preference rather than a per-search
    #: one — §1 calls filters the owner's input, and this is that input stated
    #: once instead of retyped on every request. `?us_only=false` overrides it
    #: for a single call, which is how you look outside without editing a file.
    search_us_only: bool = True

    #: The second half of that preference: on-site is wanted in California and
    #: nowhere else, so every other state has to offer remote. Separate from
    #: `search_us_only` because it is separately reversible — someone willing
    #: to relocate wants the first without the second.
    search_remote_outside_california: bool = True

    #: Whether a job that neither names a California office nor says it is
    #: remote is shown as a maybe: "United States", a blank location, a place
    #: no rule recognizes. Off since 2026-12-24 (owner: "california anymode and
    #: us remote only"). The crawler still stores such a job, so it appears once
    #: its page says it is remote. Read only while the two above are on.
    search_unstated_location: bool = False

    #: The career-ops Map (https://career-ops.org/map) as a discovery source: a
    #: public index of postings from career-ops' registry of employer boards.
    #: Empty is off, and nothing is sent. Set (comma-separated job titles), each
    #: discovery run sends these title words, `career_ops_map_country` and a date
    #: a week back to mcp.career-ops.org, and nothing else: no résumé, profile or
    #: application (owner approved 2026-12-21). `career_ops_map.py`.
    career_ops_map_titles: str = ""
    career_ops_map_country: str = Field(default="US", pattern=r"^[A-Z]{2}$")

    #: Opt-in admission: skip only NEW postings positively outside the search
    #: area. Unknown offices and held postings remain; disabling takes effect
    #: on the next poll. Uses the standing search settings, never deletes rows.
    crawler_store_search_area_only: bool = False

    #: Feed scoring accepts "lexical" (offline) or "qwen" (local Ollama).
    #: The legacy semantic selector is mapped to Qwen by qwen_scoring.enabled.
    embedding_backend: str = "lexical"

    # Optional Redis acceleration for Qwen. PostgreSQL remains authoritative.
    qwen_vector_backend: Literal["pgvector", "redis_hnsw"] = "pgvector"
    interview_qwen_embeddings: bool = False
    #: Saves each finished any-job practice as text in `storage_root`, for the daily
    #: practice. Off, nothing new is saved and what is there stays.
    interview_keep_practices: bool = True
    redis_url: str = "redis://127.0.0.1:6379/0"
    vector_ef_search: int = Field(default=100, ge=10, le=10000)
    kaggle_qwen27_dataset: str | None = None

    #: A sentence on each job the assistant picked, written by the owner's Kaggle
    #: notebook and checked against that job's text (`apps/api/chat_prose.py`).
    #: One more call a question. Off, the jobs' own text is the answer.
    chat_kaggle_prose: bool = True
    interview_brave_api_key: SecretStr | None = None
    tavily_api_key: SecretStr | None = None
    tavily_keyless: bool = False
    #: Credits a month each search provider may spend (CLAUDE.md §11, owner
    #: 2026-12-15): the free tier, 1,000, at most. A setting may only lower it;
    #: a higher one is refused at startup, so nothing is ever billed.
    #: `search_allowance.reserve` stops the calls there.
    brave_monthly_allowance: int = Field(default=FREE_SEARCH_MONTHLY, ge=0, le=FREE_SEARCH_MONTHLY)
    tavily_monthly_allowance: int = Field(default=FREE_SEARCH_MONTHLY, ge=0, le=FREE_SEARCH_MONTHLY)

    #: A second model that re-orders the assistant's top search results
    #: (`matching/rerank.py`): an embedding model or a cross-encoder, and the
    #: model named says which. Empty, as shipped, means none: a fresh
    #: checkout neither downloads a model nor holds one in the API process.
    #: The owner's machine names `Qwen/Qwen3-Embedding-0.6B`, which took the
    #: right posting into the top five for 77% of questions against 64%, at
    #: about 1.6 s a question and 0.7 GB.
    chat_rerank_model: str = ""
    #: How many of the search's top results the re-ranker re-scores. The cost
    #: is per candidate, and 100 measured no better than 30.
    chat_rerank_pool: int = 30
    #: When the model named above is a cross-encoder: how many of the postings
    #: nearest the question, that the keywords did not find, it is also handed
    #: to judge. 50 is what was measured. 0 leaves keywords deciding what is
    #: relevant, as CLAUDE.md §14 has it, and the model only re-orders.
    chat_rerank_widen: int = 50

    #: Experimental: merge neural chunk candidates into keyword searches
    #: before ranking. Off until evaluated against the owner's questions;
    #: semantic similarity can introduce near-topic noise. Existing explicit
    #: role/title searches retain their constrained candidate sets.
    #:
    #: Measured on 2026-10-10 on known-target questions it no longer costs a
    #: question that names its job, and it finds more paraphrased targets.
    #: It is still off: what it adds to the five shown has no relevance
    #: grades behind it, and `docs/ML_EVALUATION.md` says what would change
    #: that. Since 2026-11-22 it needs `CHAT_QWEN_SEARCH` or `CHAT_QWEN_ONLY`:
    #: candidates come from Qwen chunk vectors, the only ones chunks have, and
    #: only beside what the keywords found.
    chat_semantic_candidates: bool = False

    #: Opt-in Qwen discovery; keyword ordering and uncovered postings retain keyword scoring.
    chat_qwen_search: bool = False

    #: Qwen3-Embedding-4B is the only model that orders or finds postings, and
    #: implies `chat_qwen_search`. The lexical spaces are never
    #: loaded or scanned; a question Qwen cannot embed is refused with the
    #: reason, never searched another way. Postings without Qwen vectors are
    #: still found by keywords, unranked by meaning, and counted in the reply.
    chat_qwen_only: bool = False

    #: Corrective RAG (`matching/crag.py`): Kaggle grades the postings it is
    #: about to be shown, and a weak grade searches again with its rewrite
    #: before the answer. Kaggle only, through the provider the owner picked;
    #: at most two extra calls a question; a failed reply keeps the search as
    #: it was. Off as shipped: off is today's behaviour, call for call.
    chat_crag: bool = False

    #: What the assistant does with a title that names no level when a
    #: question names one ("senior data engineer jobs").
    #:
    #: Off: such a posting is left out and counted, and the answer says how
    #: many were. Unknown is not a pass (CLAUDE.md §16). On: they are listed
    #: after the titles that are at the level, and the model is told not to
    #: call one senior. Nearly half the titles in the owner's area name no
    #: level, which is why it is theirs to set. A title naming *another* level
    #: is never listed under either.
    chat_allow_unknown_seniority: bool = False

    storage_root: str = "./storage"
    #: Where `make backup` writes. Outside storage_root so a backup never
    #: contains itself, and outside the checkout: `./backups` restarted
    #: the reloading API mid-backup, and went wherever the checkout's sync
    #: client sends it (2026-12-08). `./backups` stays gitignored for anyone
    #: who sets it back.
    backup_root: str = Field(default_factory=lambda: str(Path.home() / "jobrunner-backups"))

    #: Read-only token. Raises the API limit from 60/hour to 5000/hour and
    #: allows private repositories to be listed.
    github_token: str | None = None
    github_username: str | None = None
    #: Screenshots of long job descriptions can be large; cap what a single
    #: audit artifact may occupy.
    storage_max_file_mb: int = 10

    #: Refuse non-loopback callers. Only turn this off if you have put your
    #: own authentication in front of the API.
    allow_non_local: bool = False

    @property
    def async_database_url(self) -> str:
        """Normalize a psycopg-style URL to the asyncpg driver."""
        return async_database_url(self.database_url)


@lru_cache
def get_settings() -> Settings:
    """Get the cached settings instance."""
    return Settings(_env_file=settings_env_file())
