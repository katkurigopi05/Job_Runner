# Master progress: next-generation Job Runner (started 2026-12-15)

The lead orchestrator (Claude, Herdr pane w1:p1) keeps this file. It is the registry another
session resumes from. Integration branch: `feat/live-interview`, in worktree
`/private/tmp/jr-interview`, cut from main `e9ba1bd`.

**Nothing is pushed or merged without the owner's say-so.** Each agent commits on its own
branch, the lead reviews and merges into `feat/live-interview`, and the owner merges to
main.

Statuses: PENDING, IN_PROGRESS, IMPLEMENTED, TESTING, REVIEW_REQUIRED, CHANGES_REQUESTED,
VERIFIED, INTEGRATED, BLOCKED.

## How to resume

1. `git -C /Users/gopikrishnareddykatkuri/Desktop/Job_Runner worktree list`
2. Read this file, then `LIVE_INTERVIEW_CONTRACT.md`.
3. `herdr agent list` shows the agents still running. Their briefs and reports are under
   `/private/tmp/jr-interview-work/`.
4. Each agent tests against its own database, never against another's:
   - `jobrunner_test_live_engine`
   - `jobrunner_test_live_speech`
   - `jobrunner_test_live_review`

   All three carry the comment `jobrunner:test`. `jobrunner_test` stays free for other
   sessions.

## Agent registry (Wave 1)

| Agent | Kind | Herdr pane | Task (prompt's agent numbers) | Branch and worktree | Owns | Status | Review |
|---|---|---|---|---|---|---|---|
| lead | Claude | w1:p1 | audit, contracts, integration, browser check | `feat/live-interview` (`/private/tmp/jr-interview`) | `contracts.py`, the docs in this folder | IN_PROGRESS | — |
| claude-3 | Claude | w1:pE | 01 session engine + 17 database, for the live interview; per-answer review, retention, payload | `feat/live-interview-engine` (`/private/tmp/jr-live-engine`) | see the contract's ownership table | PENDING | independent reviewer subagent |
| codex-2 | Codex | w1:pF | 02 local streaming transcription | `feat/live-interview-speech` (`/private/tmp/jr-live-speech`) | `speech.py`, `interview_live_audio.py` | PENDING | independent reviewer subagent |
| agy-2 | Antigravity | w1:pG | 03 voice + 04 frontend | `feat/live-interview-web` (`/private/tmp/jr-live-web`) | `apps/web` interview files, NAV | PENDING | independent reviewer subagent |

Agents busy with other work today, not on this program:
- claude-2: Corrective port.
- agy-1: title-hold ranks check.
- codex-1: the Dice panel, in root.

## Wave 0 audit (2026-12-15): what exists

Sources are two read-only audits. Their full reports are in the lead's session; the main
points are kept here.

### Interview platform (prompt §3)

| Feature | Status | Evidence / note |
|---|---|---|
| Interview prep engine (plan, evidence, Kaggle research) | COMPLETE | `packages/interview/service.py`, `plan.py`, `research.py` |
| Text mock (one question, one follow-up, rubric feedback) | COMPLETE | `packages/interview/mock.py:387` |
| Interview Coach: 14 categories, 12 by code and 2 by model | COMPLETE | `coach_schema.py:11-43`, `coach_categories.py:35` |
| faster-whisper transcription, whole file after Stop | COMPLETE | `coach_media.py:275-342` (base.en, CPU int8) |
| MediaPipe face landmarks (eye contact), lighting | COMPLETE | `coach_media.py:246`, `lib/interview-coach.ts:326` |
| Streaming transcription, VAD, end of answer | MISSING | Wave 1 (codex-2) |
| TTS interviewer voice | MISSING | Wave 1 (agy-2): the Mac's local voices only |
| Live session engine: timed, multi-question, adaptive, recovery | MISSING | Wave 1 (claude-3) |
| `/interview/live`, `/interview/history` | MISSING | Wave 1 |
| `/interview/analytics`, `/questions`, `/learning` | MISSING | Wave 2 |
| `/interview/coding` (editor + sandbox) | MISSING | Wave 4. No editor library installed; the sandbox needs a design decision |
| `/interview/system-design` (whiteboard) | MISSING | Wave 4. No canvas library installed |
| Live coaching (WPM, fillers, STAR, framing) | PARTIAL | Coach metrics exist per recorded answer; live delivery comes in Wave 2 |
| Interview RAG and personalization | PARTIAL | Prep evidence exists (`service.collect_local`); per-session retrieval comes in Wave 2 |
| Mode 3, "interview companion" | REQUIRES_VERIFICATION | Owner's decision. If built: captions and notes only, never answer suggestions during a real interview |

### Job discovery and application (prompt §4)

| Feature | Status | Evidence / note |
|---|---|---|
| Greenhouse, Lever, Ashby, Workable (read + apply) | COMPLETE | `packages/crawler/extract.py`, `packages/ats/registry.py` |
| Workday, Rippling, Breezy, iCIMS, Oracle (read) | COMPLETE | Workday application stays OUT_OF_SCOPE (§11) |
| Dice | PARTIAL | Official MCP; uncommitted work by codex-1 in root |
| ZipRecruiter | MISSING | A claude.ai connector exists. Its submit and upload would break §2.3 and §2.8, so at most read-only search |
| Indeed, LinkedIn, Wellfound scraping | OUT_OF_SCOPE | §2.5, §2.6 and the sites' terms. Search links plus imports the owner starts are allowed |
| SmartRecruiters | REQUIRES_VERIFICATION | The docs disagree on robots.txt; re-check before any reader |
| BambooHR, Jobvite, SuccessFactors, Eightfold, Teamtailor, JazzHR, Gem, Dover | MISSING | Detected only (`job_systems.py`). Order them by `make discovery-report` unlocks, robots first |
| Feed filters: keywords, place, salary, sponsorship, experience, age, saved searches, dedupe | COMPLETE | `apps/api/routers/matches.py` |
| Hybrid/onsite, employment type, source filter on `/matches` | PARTIAL / MISSING | Wave 3 |
| Discovery, diagnostics, retries, unsupported-ATS detection, manual completion | COMPLETE | `packages/crawler`, `company_issues` |
| Manual careers URL correction (API/UI) | PARTIAL | CSV only today. Wave 3 |
| Résumé comparison, explainable selection, readiness, keyword stuffing, missing qualifications | COMPLETE | `packages/tailor`, `packages/matching` |
| Per-change explanations, transferable skills, contradiction and seniority checks | PARTIAL / MISSING | BACKLOG P5, P13. Wave 3 |
| Funnel, rates, response times, score vs outcome, reminders | COMPLETE | `packages/analytics`, `packages/tracking` |
| Conversion by source, company and résumé version; salary and skill trends; draft follow-ups | MISSING | Wave 5. Drafts only; nothing is sent |
| Calendar | PARTIAL | `.ics` export only. Writing to a calendar needs the owner's authorization |

### AI infrastructure and ML (prompt §5)

| Feature | Status | Evidence / note |
|---|---|---|
| Kaggle queue, GPU, VRAM, readiness, priority, cancel, backpressure, reconnect | COMPLETE | `kaggle_metrics.py`, `kaggle_qwen4_helper.py` |
| CPU, RAM, uptime; Kaggle tokens, tokens/s, time to first token | MISSING / PARTIAL | Wave 6 (extend `timing.note` to Kaggle) |
| Grading workflows | COMPLETE | `/label`, MCP `grade_posting` |
| Owner labels (ranker, groundedness, interview evidence) | BLOCKED | Needs the owner to grade. Labels are never invented |
| Transcription accuracy (WER) | MISSING | Wave 6. Needs recorded clips with reference transcripts from the owner |
| Offer comparison, decision matrix, progression | MISSING | Wave 5. A calculator over numbers the owner enters; no model makes up figures |
| Negotiation practice | PARTIAL | A practice interview type in Wave 1. It never reads or states the owner's salary (§2.2) |

### Conflicts and findings to raise with the owner

1. **The Coach calls Kaggle without a per-use opt-in** (`coach.py:583`), unlike prep and mock
   (`docs/INTERVIEW_PREP.md:15`). A separate fix will be proposed. The live interview does
   not inherit this: remote AI is off unless ticked for the session.
2. **Paid web search for Kaggle chat** (Brave/Tavily, `docs/KAGGLE_ASSISTANT.md:34-52`) runs
   into §11's "any paid API". No recorded owner approval was found.
3. **The Dice work is uncommitted in root.** Commit it before more feed work.
4. **The ZipRecruiter connector must never be wired** to submit or upload (§2.3, §2.8).
5. **Docs out of date:** the Grafana "Kaggle Daily Quota" panel, and PARITY's contacts and
   prep rows.

## Waves

| Wave | Content | Status |
|---|---|---|
| 0 | audit, hardware, contracts, test databases, agents | INTEGRATED (this file, the contract) |
| 1 | live interview MVP: engine, streaming transcription, voice, workspace, history, report | MERGED, PR #432 |
| 2 | live coaching, interview RAG, company questions, analytics, learning | MERGED, PR #434 |
| 3 | job discovery expansion, feed filters, careers URL edits, résumé intelligence | MERGED, PRs #437-#441, #443 |
| 4 | coding workspace (sandbox design first), system-design whiteboard | MERGED, PR #449; live DB `f8c4a2d7e9b1` |
| 5 | recruiter and career analytics, offers, calendar (read-only unless authorized) | MERGED, PR #461; live DB `a3d5f7b9c1e2` (2026-12-22) |
| 6 | Kaggle telemetry, ML evaluation, security review, regression, docs | IN_PROGRESS on `feat/wave6` (contract `WAVE6_CONTRACT.md`) |

## Hardware and test conditions (Wave 0)

- Apple M4, 10 cores, 16 GB RAM, macOS 27.2.1.
- ffmpeg 8.1.2 (Homebrew).
- faster-whisper 1.2.1 on ctranslate2 4.9.2: CPU only, int8; no Metal backend.
- onnxruntime 1.32 (faster-whisper's Silero VAD), mediapipe 1.3.0, numpy 2.5.4.
- No TTS library. The browser's `speechSynthesis` with `localService` voices uses macOS's
  own voices, on this machine.
- Other load during Wave 1: the dev API and dashboard, Ollama (local search embeddings), and
  a Kaggle benchmark run. Latency figures measured today carry this note.

## Log

- 2026-12-15:
  - Wave 0 audits done.
  - Contract and three test databases created.
  - claude-3, codex-2 and agy-2 started in Herdr tab "interview" (w1:t7).

- 2026-12-17 00:20, lead: **Wave 1 is built.** It is in its last review round.
  - **Integrated at `5d68304`:** the engine, speech, voice and workspace; the owner-approves-each-answer review; posting questions by number; freeing audio on stop; aborting uploads; the database-failure wrapper.
  - **Reviews that passed:**
    - the posting change (agy-2);
    - the retention fixes (security subagent);
    - the upload abort (TypeScript subagent);
    - stale-reload choices (codex-2).
  - **Open:** brief 67, the fixes for re-review 66 (claude-3); brief 69, the review of brief 64 (codex-2); brief 68, the real end-to-end rerun (agy-2).
  - **Owner decisions:** per-answer approval (2026-12-15); history kept as text only.
- 2026-12-17 01:55, lead: **Wave 1 is complete locally** at `cda6513`.
  - **Final real end-to-end run** (agy-2): 3 of 3 real specs pass, plus both manual checks (a pause while TRANSCRIBING; the review preview without sending).
    - Readiness: 8 ms.
    - Partials: p50 405 ms, p95 565 ms.
    - Finalize: 446 to 700 ms for normal answers. A 2.4 s cut-off took 3.26 s, because Whisper repeats the last phrase on very short cut-offs.
    - Words recognized: 16 of 18. It still misses "postgresql" and "reconciliation".
    - 0 provider calls, 0 transcript text in logs, 0 errors.
  - **CI dry run** (lead, CI's database setup): 8,949 passed, 7 skipped (optional or environment); gates 1 to 6 green; the migration check, the security tests and the dashboard build all green.
  - **Next:** the owner approves the push and the PR. After merge, the owner approves migrating the live database to `e5c7a9b1d3f6`.
- 2026-12-17 02:10, lead: **Wave 2 started.** The contract is `f05220f`.
  - **claude-3:** brief 80 first, the Brave and Tavily monthly hard stop, as a separate PR on main from `fix/search-allowance`. Then the Wave 2 server.
  - **agy-2:** brief 81, the live coaching strip and the analytics, questions and learning pages, in `feat/w2-web`.
  - **codex-2:** out of usage. It takes personalization and company questions when it is back.
  - **Effort:** claude-3 runs at medium, at the owner's request.


- 2026-12-22, lead: **Wave 5 merged (#461) and live**; the guard fix #462 merged. Owner said yes to the go-live: backup `jobrunner-20261222T092334Z` verified, root moved to `c910a4a2`, live DB migrated to `a3d5f7b9c1e2`.
  - **Wave 6 decisions (owner):** WER ships as a tool and is recorded later from the owner's clips; the Kaggle Daily Quota panel is removed; the security review fixes Medium and above; the local code runner keeps sampled limits (Docker stays the default with hard ones); offer questions in chat are answered (G5).
  - **Findings from waves 0-5, closed:** the Coach opt-in (`coach.py` `use_kaggle=False`); Brave and Tavily approved 2026-12-15 (PR #433).
  - **Security review (codex-3, review 182):** all nine findings at Medium and above are fixed: 1, 2, 8 (Ollama off this Mac counts as remote; §2.2 before any Coach model; §2.2 on coding and design review); 3, 4 (local runner: default-deny reads, sampled 256 MiB memory and 64 MiB disk caps); 5, 6, 7, 9 (fixed provider error text, host-only fetch logs, upload caps before parsing, strict consent booleans).
  - **Left as backstop limits:** the coding-review check does not read a "we" voice in comments, a question split by an f-string field, or one wrapped over two docstring lines.
  - **Not verified:** word error rate (needs the owner's clips).
