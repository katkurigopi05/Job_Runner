# Live mock interview: Wave 1 contract (2026-12-15)

The lead owns this file and `packages/interview/live/contracts.py`. Agents build against both
and do not edit them; a change goes through the lead. Integration branch: `feat/live-interview`.

## What Wave 1 delivers

A spoken mock interview at `/interview/live`. The owner picks:
- an interview type, difficulty, length (15/30/45/60 minutes or custom) and interviewer;
- optionally an application, plan or résumé.

Then the session runs as a loop:
1. The interviewer **speaks** a question, with the Mac's own voices.
2. The owner **answers aloud**.
3. A live transcript appears while they talk. The end of the answer is detected, and the
   answer is transcribed on this machine with faster-whisper.
4. The interviewer asks a follow-up or the next question.

The owner can pause, resume, correct a transcript or type an answer instead. A refreshed
page recovers. When time runs out, or the owner ends it, a report shows measured delivery
metrics and rule-based notes. Past sessions are listed at `/interview/history`.

**Local by default.** Questions come from:
- a question bank written for this feature;
- the saved prep plan;
- the résumé's sections and GitHub project names. These are local data, and no model call
  is made.

Follow-ups and notes come from code. Remote AI (Kaggle) is used **only** when the owner
ticks it for that session, after seeing `RemoteDisclosure`.

## Routes (prefix `/interview/live`, all HTTP, behind `LocalhostOnlyMiddleware`)

No WebSocket: the localhost guard is a `BaseHTTPMiddleware` and does not see WebSocket
connections.

| Method and path | Owner | Body → response | Notes |
|---|---|---|---|
| `GET /readiness` | engine | → `Readiness` | whisper model name and load state; ffmpeg; Kaggle's local configuration only, `unconfigured` or `unchecked`, never a network check (decided 2026-12-15); disclosure |
| `POST /sessions` | engine | `SessionCreate` → `SessionView` | state `created` |
| `GET /sessions?limit=&cursor=` | engine | → `SessionPage` | newest first, limit 1-100 (default 20) |
| `GET /sessions/{id}` | engine | → `SessionView` | all turns and the checkpoint: what recovery reads |
| `POST /sessions/{id}/{action}` | engine | → `SessionView` | action: start, pause, resume, finish; idempotent; a bad edge gives `invalid_state` |
| `PUT /sessions/{id}/checkpoint` | engine | `Checkpoint` → `SessionView` | the browser saves its phase and open answer |
| `POST /sessions/{id}/next` | engine | → `InterviewerTurn` | the next question or follow-up; if the last interviewer turn is unanswered, that same turn again (no duplicates on retry or refresh); `closing` when under 90 s remain; a session whose time has run out is settled, then refused (decided 2026-12-15) |
| `PUT /sessions/{id}/answers/{answer_id}/audio?seq=N` | speech | raw PCM body → `PartialTranscript` | `application/octet-stream`, mono 16 kHz s16le, ≤ `MAX_CHUNK_BYTES`; a repeated seq is ignored |
| `DELETE /sessions/{id}/answers/{answer_id}/audio` | speech | → 204 | discard the buffer (retake) |
| `POST /sessions/{id}/answers/{answer_id}/finalize` | engine | `AnswerFinalize` → `CandidateTurn` | calls `get_transcriber().finalize(session_id, answer_id)`; **idempotent by answer_id**: see "Decisions after review" |
| `PATCH /sessions/{id}/turns/{seq}` | engine | `TurnCorrection` → `CandidateTurn` | transcript correction; metrics kept, `corrected=true` |
| `GET /sessions/{id}/report` | engine | → `SessionReport` | built on finish, stored; 409-style `invalid_state` before finish |
| `DELETE /sessions/{id}` | engine | → 204 | deletes the session and its turns |

Rules for every route:
- Errors use the shared envelope (`ApiError`, `ErrorCode`).
- An unknown session gives `not_found`.
- Every route that needs an active session uses a dependency from
  `apps/api/routers/interview_live_guard.py`. It reads the table with plain SQL, so the
  audio router does not import the engine's model; speech's tests override it. `answer_id`
  is a UUID path parameter. There are three (decided 2026-12-15):
  - `require_active_session` (audio): refuses a session not active, or whose time has run
    out even before a request has marked it completed;
  - `require_finalizable_session` (finalize): a new answer needs the stored state
    `active`; an `answer_id` already saved passes, for an exact retry;
  - `require_stored_active_session` (`next`): stored `active`, due or not, so the route
    settles a due session under its row lock before refusing it.
- **Expiry in the guard (decided 2026-12-15):** one SQL predicate, `EXPIRED`, says a
  session's active time has reached its length. The guards read it, and `GET /sessions`
  settles every due session with one `UPDATE … WHERE` before paging. `engine.expire` is
  the same rule in Python. A report missing from a session settled that way is built the
  first time it is read.

## Database (one migration, owned by the engine agent)

Down revision `d4f6a8c0e2b1`. The migration must be reversible.

**`interview_live_sessions`:**
- `id` uuid pk
- `config` JSONB (the `SessionCreate`)
- `interview_type` text, indexed
- `state` text
- `current_difficulty` text
- `elapsed_s` float
- `active_since` timestamptz null (set while active; elapsed is the stored sum plus now minus this)
- `checkpoint` JSONB
- `memory` JSONB (asked question keys, topic coverage, a short running summary)
- `report` JSONB null
- `application_id` uuid FK applications, ON DELETE SET NULL
- `plan_id` uuid FK interview_plans, ON DELETE SET NULL
- `created_at`, `started_at`, `finished_at`

Index on `(created_at desc)`.

**`interview_live_turns`:**
- `id` uuid pk
- `session_id` FK, ON DELETE CASCADE
- `seq` int
- `role` text (interviewer or candidate)
- `kind` text
- `question_key` text null
- `question_seq` int null
- `answer_id` uuid null
- `text` text
- `corrected` bool
- `words` JSONB
- `metrics` JSONB
- `notes` JSONB
- `topic`, `difficulty`, `source` text null
- `created_at`

Constraints:
- unique `(session_id, seq)`;
- unique `(session_id, answer_id)`: zero duplicate finalized turns;
- index `(session_id, seq)`.

No column holds audio or video.

## The transcriber (speech agent: `packages/interview/live/speech.py`)

Implements `contracts.StreamingTranscriber`, with `get_transcriber()` returning one
process-wide instance.

**Session-scoped (decided 2026-12-15, `1f790d6`):** keyed by `(session_id, answer_id)`:
`append(session_id, answer_id, seq, pcm)`, `finalize(session_id, answer_id)`,
`discard(session_id, answer_id)`.
- A late chunk for a finalized or discarded answer raises `contracts.AnswerClosed`, and
  the audio router returns `invalid_state`.
- A failed finalize raises, keeps the audio and leaves the answer open. The engine returns
  `internal_error`, saves no turn, and a retry works.

- Reuse `coach_media._whisper_model()`: `base.en`, CPU int8, loaded once.
- Reuse `analyze_pcm_samples` for duration, the volume label (its own values: `ok`,
  `too_quiet`, `too_loud`, `clipping`, `inaudible`; `coach_schema.VolumeLabel`) and pauses.
  `clipping_ratio` is computed beside it, by the same measure: the share of samples at or
  above 0.985 of full scale.
- **Partial:** transcribe the audio received so far.
  - Keep a committed prefix: text from audio more than about 10 s before the end, once two
    passes agree on it. Re-transcribe only the tail window.
  - Target: a partial within 1 s of a chunk arriving for answers under 60 s. Measure it.
- **Final:** the whole buffer with `vad_filter=True` and `word_timestamps=True`.
  - Metrics: words per minute; fillers (reuse the Coach's filler list); long pauses;
    repeated phrases (3-grams said 3 or more times).
  - Then drop the audio.
- **Memory:** the total buffered audio across answers is bounded; the oldest stale buffer
  (idle over 15 minutes) is dropped.
- **Logs:** only lengths and timings. Never text or audio.

## The engine (engine agent: `packages/interview/live/{engine,questions,store}.py`, `apps/api/routers/interview_live.py`)

- **State machine** as above. Elapsed time is counted only while active. `next` and
  `finalize` refuse unless the session is active.
- **Time:** when the remaining time reaches 0, the session is finished on the next request.
- **Questions:**
  - An original bank, at least 6 questions for each `InterviewType` across easy, medium and
    hard, in a data module (no model).
  - Plus plan questions (`interview_plans.progress`, via `mock._saved_questions` or similar)
    and résumé/project questions ("Walk me through <project name>"). These use names only,
    never invented facts.
  - Dedupe by `question_key` within the session and against the last 5 sessions of the same
    type.
  - **Bank fallback (decided 2026-12-15):** when no fresh question is left, the least
    recently asked one is reused (an opener only at the start). The interviewer turn
    carries a `repeat` note, which the report shows beside the question and never lists as
    a next step.
- **Follow-ups:** at most one per question, chosen by rules: an answer under 25 words, no
  result stated, or STAR parts missing for a behavioral question. Templates follow
  `mock._local_followup`. With `remote_ai`, the follow-up may come from Kaggle through
  `protect_provider` (audit task `interview_live`), and tests use a scripted provider.
  - **No result stated (decided 2026-12-15):** asked of every story, and of every question
    in a behavioural, project deep-dive or leadership interview except its opener and
    plain conversation.
  - **Before and after the remote call (decided 2026-12-15):** the protected-topic rule and
    the follow-up validator under "Decisions after review". A follow-up either check
    refuses is asked by the local template, with a note saying why. After one Kaggle
    failure, the rest of the session stays local.
- **Adaptive difficulty:** step up after two strong answers, down after two weak ones.
  "Strong" and "weak" are read by rules (length, STAR coverage, relevance overlap with the
  question's keywords).
- **Interviewer personality** changes wording only (openers, transitions), never scoring.
- **Notes per answer** (`EvaluationNote`):
  - measured: delivery metrics against the Coach's thresholds;
  - rules: STAR coverage, relevance overlap, conciseness;
  - model: only with consent.
- **The report:** per question and totals, built on finish and stored.
- **Salary negotiation:** a practice type. It never reads or states the owner's salary data
  (§2.2). It is practice of the conversation only.

## The frontend (frontend agent: `apps/web/src/app/interview/{live,history}/`, `apps/web/src/components/interview-live/`, `apps/web/src/lib/interview-live.ts`)

- **Navigation:** add "Interview" to `NAV` (`components/dashboard-shell.tsx`), linking to
  `/interview/live`. History is reached from there.
- **Setup screen:** type, difficulty, duration presets and custom, interviewer, mode (mock or
  guided), feedback mode, and an optional application. Plus:
  - a microphone picker with a level meter;
  - a camera preview, optional and off by default. In Wave 1 it stays in the browser: never
    uploaded, never measured;
  - readiness (whisper, Kaggle);
  - the remote-AI checkbox, showing `RemoteDisclosure` before it can be ticked.
- **The interview workspace:**
  - the current question and its progress (n of about N);
  - a timer and the remaining time;
  - the interviewer's speaking indicator;
  - the microphone waveform and the live transcript (stable and tentative text styled apart);
  - connection status;
  - pause/resume, end, replay question, push-to-talk toggle, and "type instead".
- **Conversation state machine:** the `Phase` values, as a pure reducer with unit tests
  (`node --test`).
  - Half duplex: capture is muted while SPEAKING (echo prevention, plus the
    `echoCancellation` constraint).
  - Speaking during SPEAKING stops the speech (barge-in).
  - End of answer: about 1.2 s of silence after speech, by an energy detector in an
    AudioWorklet. Push-to-talk ends on release.
- **Audio:** an AudioWorklet downsamples to 16 kHz s16le and sends a chunk about every
  0.5–1 s with an increasing seq. Retry with the same seq on network failure; finalize on
  end of answer.
- **TTS:** `speechSynthesis` with voices where `localService === true` only. Remote voices
  are never used. With no local voice, fall back to text only. Rate and voice are
  configurable, and replay is supported.
- **No `SpeechRecognition` anywhere:** `tests/test_coach_media_stays_local.py` enforces it.
- **Recovery:** on load with an active or paused session id (from the URL `?session=`), read
  `GET /sessions/{id}` and show RECOVERING. Discard or finalize `checkpoint.open_answer_id`,
  then carry on. Save the checkpoint on every phase change (debounced).
- **The report view** and `/interview/history` (list, open, delete), with real data only.
- **Playwright:**
  - mock-api fixtures for every route;
  - Chromium fake media flags, with a synthetic WAV file for the microphone;
  - tests for: start → question spoken (speechSynthesis stubbed) → answer → partial →
    finalize → next; pause/resume; refresh recovery; microphone permission denied → "type
    instead"; delete from history.

## Decisions after review (decided 2026-12-15)

What the two reviews of the engine settled. Each holds a test in the engine's files.

**Finalize and duplicate answer ids.**
- An exact retry, meaning the same `answer_id` for the same question, returns the stored
  turn. This holds even after the session has completed or been paused, so the closing
  answer can be retried after the interview has finished.
- The same `answer_id` for another question gets `invalid_state`. So does a new answer to
  a session that is not stored as active.
- An answer is inserted only under the session's row lock (`SELECT … FOR UPDATE`), taken
  again after transcription. Finish, pause and expiry take the same lock. Either they wait
  and the report holds the answer, or they came first and the answer is refused unsaved.
- The deadline exception: a session still stored as active keeps an answer whose time ran
  out while it was transcribed, then finishes in the same request.
- Flush and commit share one recovery. A `(session_id, answer_id)` violation from another
  worker returns the stored turn if it answers the same question, otherwise
  `invalid_state`.

**The protected-topic rule** (the lead's reading of §2.2 for a mock interview). It is
checked in code before any provider is built, in
`packages/interview/live/protected.stays_local`, using the shared topic words from
`apps/api/protected_questions.py`.
- **Always local:** salary-negotiation practice, and an answer stating eligibility or pay.
  - Eligibility: citizenship, permanent residency or a green card, a visa or its type,
    "authorized / eligible to work", needing or not needing sponsorship.
  - Pay: salary, compensation, a rate, expected or current pay, an amount.
- **Employment history is local when either is true:**
  - the question asks for it: a résumé walk-through, why the candidate left, gaps, dates
    of employment;
  - the answer is mainly employers with dates: two sentences, or at least half of them,
    pairing an employment verb with a year.
- **An ordinary story that mentions one employer** ("at my last company we…") may be sent.
  Blocking it would turn off every remote follow-up.
- **Families, not phrases (brief 46, decided 2026-12-15).** A false "local" costs a
  template follow-up; a false "sent" breaks §2.2.
  - Pay: "comp", earn or paid with a figure, make or get with a figure and a unit, figures
    in words.
  - Eligibility: visa types written any way (`h-?1-?b`), residence cards, work or legal
    status, "legally", "a … national".
  - Employment history: two year ranges in one answer, and questions about dates, where
    the candidate worked, titles or previous employers.
- **Words and context (brief 47, decided 2026-12-15).** It replaces the eligibility and pay
  families above, and keeps their patterns as a floor.
  - Eligibility by word: any of visa, passport, citizen, national, PR, green or blue card,
    work permit, EAD, OPT, CPT, H-1B (any spelling), L-1, O-1, TN, sponsor, immigration,
    asylum, refugee, settled status, "right to work" or "eligible to work" keeps an answer
    local. "legally" counts only beside work, employ, reside, status, a job or a hire.
    Accepted over-blocks include "opened a PR", "L1 cache", "opt out" and "executive
    sponsor".
  - Pay by context: a money word within six words of an amount.
    - Strong words (salary, pay, comp, offer, bonus, equity, CTC, take-home) count with any
      amount.
    - Weak words (on, at, make, get, earn, rate, base, package) count with money ("8k", "six
      figures", "95 an hour") or with a figure that counts nothing ("I'm on 150").
    - Not an amount: a figure that counts a noun ("on 3 services"), a year, a percentage or
      a multiplier.
  - Employment history: two dated spans, month names included ("Jan 2019 to Mar 2022"), or
    two years in sentences about where the candidate worked. One dated sentence is a story.

**The follow-up validator** (`protected.allowed_followup`). Kaggle's reply is spoken only
if it is one sentence that:
- opens with an interrogative: what, how, why, when, where, which, who, whose, tell me,
  walk me through, can / could / would you;
- ends with its only "?";
- has no clause before the question, no premise about the candidate ("you said you
  led…", "since you…"), no feedback or praise, and no protected topic;
- is at most 30 words.

Tightened after a third review (brief 46, decided 2026-12-15):
- **Clauses:** no clause set off by a dash or brackets. No comma clause unless it joins a
  second question ("…, and why?").
- **Context about the candidate:** none ("given", "considering", "as a / the …", "with
  your experience").
- **Dates and employment:** no year, and no employment fact about the candidate ("who
  hired you", "you joined").
- **Allowed:** a plain past action that refers back to the answer ("How did the team you
  led react?").
- **Brief 47:**
  - Praise: "such a success", "so strong" and "a strong result" count as praise.
  - Premise: a relative clause ("the outage that you caused") is a premise.
  - Allowed: one aside of up to four words straight after "walk me through" or "tell me"
    ("Walk me through, step by step, how you built it?"), if it does not mention the
    candidate.

Anything else is replaced by the local template.

**What is sent.** The answer's transcript is sent. The question's text is sent only when
it is a bank question or a résumé section heading; a plan or project question is not
sent. The interviewer style and the reason for the follow-up are sent too.
`REMOTE_DISCLOSURE` lists exactly this.

## Acceptance (the reviewer checks each)

1. Every route exists, follows the table, and has tests:
   - the state edges;
   - idempotent `next`, finalize and actions;
   - a duplicate answer_id: the stored turn for the same question, `invalid_state` for
     another (decided 2026-12-15, "Decisions after review");
   - not_found and invalid_state;
   - time expiry.
2. The migration upgrades and downgrades on a scratch database, and `alembic check` is
   clean.
3. The transcriber is tested on synthetic audio (a generated WAV, or a short TTS clip made
   at test time if available), including:
   - a repeated seq;
   - a gap;
   - discard;
   - finalize twice;
   - the buffer cap.

   Partial and final latencies are measured (p50 and p95) and written down, with the
   hardware.
4. No raw audio is persisted or logged (a test). No `SpeechRecognition` (the existing test
   passes). A remote call happens only with `remote_ai` (a test with a provider that fails
   if called).
5. ruff, ruff format, mypy (the changed packages) and the touched pytest files pass.
   Frontend: tsc, eslint and Playwright pass.
6. Run in a real browser against the real API on this machine, by the lead: a spoken answer
   is transcribed and the next question follows.

## Ownership (no agent edits another's files)

| Area | Engine | Speech | Frontend |
|---|---|---|---|
| `migrations/versions/*live_interview*` and `packages/core/models_interview_live.py` | ✔ | | |
| `packages/interview/live/{engine,questions,store,notes,protected,posting}.py` | ✔ | | |
| `apps/api/routers/interview_live.py`, registering it in `apps/api/main.py`, and the one import line for the new models module | ✔ | | |
| `packages/interview/live/speech.py`, `apps/api/routers/interview_live_audio.py` | | ✔ | |
| `tests/test_interview_live_*.py` and `tests/interview_live_support.py` | `_engine`, `_api`, `_tables`, `_races`, `_remote`, `_protected`, `_posting`, the support module | `_speech` | |
| `apps/web/**` for the interview and the NAV entry | | | ✔ |
| `contracts.py`, `interview_live_guard.py`, this file, `MASTER_PROGRESS.md`; registering the audio router at integration | lead | lead | lead |

The engine edited `interview_live_guard.py` (its expiry predicate and the finalize and
`next` guards) and this file (the decisions below) with the lead's authorization
(briefs 32, 42 and 43).

## Kaggle additions (owner, 2026-12-15)

The owner asked for three uses of their Kaggle notebook. Each sends text only, and only with consent. Each reuses the engine's §2.2 gate (`stays_local`) and its reply validator. If the notebook is unreachable or a reply fails validation, nothing is invented: the session simply goes without that note or question.

### 1. A content review of a finished session: `POST /interview/live/sessions/{id}/review`

**Request:** body `ReviewRequest`, with `consent: true` required.
- The report screen shows `Readiness.review_disclosure` (`REVIEW_DISCLOSURE`) before the button can be pressed.
- The request is the consent, for this session only.

**Response:** `SessionReport`.
- Model notes (`EvaluationNote.source = "model"`) are added to each `QuestionReport.notes`.
- `used_remote_ai` becomes true.

**Refusals:**
- `invalid_state`: the session is not completed.
- `not_found`: no such session.
- `internal_error`, with "nothing was saved": the notebook is unreachable or not ready.

**Idempotent:** if the stored report already holds model notes, they are returned without calling the notebook again.

**What is sent:** each answer's transcript, and its question only when `engine.shareable_question` allows it. A pair that `engine.stays_local` flags is skipped entirely.
- The provider is `protect_provider(KaggleProvider(audit_task="interview_live"))`.
- The readiness check runs here, inside the consented request.

**The notes:**
- each carries a category from `MODEL_NOTE_CATEGORIES` and a status of `pass`, `warn` or `flag`;
- the text is bounded and names no protected topic;
- it makes no claim about the candidate beyond the transcript;
- a note that fails these checks is dropped.

**Ownership:** owned by codex-2, in new files (`packages/interview/live/review.py`, `apps/api/routers/interview_live_review.py`). The guard for this route is session-exists plus completed.

### 2. Questions from the posting

When the session was started from an application (`application_id`) **and** has `remote_ai`, the engine asks the notebook once, at start, for up to 3 questions written from the posting.
- **What is sent:** only `postings.title` and `postings.description_raw`. That is the employer's text, not the owner's.
- **Checks:** each question is validated like a follow-up (one plain interviewer question, no protected topic, no claim about the candidate) and served with `InterviewerTurn.source = "posting"`. Posting questions are deduplicated with the rest.
- **On failure:** the bank is used, as now.
- **Disclosure:** the session's `RemoteDisclosure.sends` gains "the job posting's title and description, when the interview is started from an application".
- **Ownership:** owned by claude-3, in `engine.py`.
- **As built (brief 50):**
  - **The call:** `engine.posting_questions` runs from `posting.prepare` at `POST /sessions`,
    once per session. It sends nothing for salary practice or a posting without a
    description.
  - **Where the questions go:** they are kept in the session's memory. They come first
    among the personal questions, except in a project deep dive, where they come last.
  - **Never sent on:** a review does not send a posting question
    (`shareable_question`).
  - **On failure:** the session uses the bank. Since brief 51 nothing else in the
    session is remote, so there is nothing more to keep local.
    Tests: `tests/test_interview_live_posting.py`.

### 3. Outlines of a stronger answer

These come from the same review call as use 1, as notes with category `outline`, for answers whose content notes are `warn` or `flag`.
- An outline describes structure ("state the result, with a figure if you have one").
- It is refused if it names an employer, a date, a number or a tool that the answer does not contain.
- **Ownership:** owned by codex-2, with use 1.

### Frontend (agy-2)

- **Report view:** a "Review with Kaggle" action showing `review_disclosure` first. Model notes are labelled "Remote AI", and outlines are shown as "How to structure it".
- **Setup screen:** when an application is chosen and remote AI is ticked, the disclosure lists the posting line.
- **Questions:** a posting question is labelled "From the posting".

### The owner approves each answer (owner, 2026-12-15; supersedes the "What is sent" lines above)

Three rounds of adversarial probes showed that a filter cannot reliably keep answers about pay, work authorization or employment history from reaching the notebook. In the last round, 32 of 60 fresh wordings got through. The owner chose to approve each answer instead:

- **Nothing reaches Kaggle during the interview.** Follow-ups are worded on this machine, from the local templates. The remote follow-up path is removed, and no new turn has source `model`. The value stays in the `Literal` so that stored rows still load.
- **`SessionCreate.remote_ai` now covers only the questions from the posting.** Only the posting's title and description are sent (use 2, unchanged). The session's `RemoteDisclosure` says so.

**The review takes two steps:**
1. `GET /interview/live/sessions/{id}/review/preview` returns a `ReviewPreview`, built locally with no network call.
   - Each completed answer is a `ReviewPreviewItem`: the exact answer text and the exact question text that would be sent. The question is None when it stays local.
   - `flagged` and `flag_reason` come from the filter (`protected.py`, formerly the gate) and only decide what is pre-unticked.
   - Refusals: `invalid_state` when the session is not completed; `not_found`.
2. `POST /interview/live/sessions/{id}/review` takes a `ReviewRequest` with `consent: true` and the ticked `answer_ids`, between 1 and 100.
   - **Only those answers are sent,** each with its shareable question. An id that is not a candidate answer of this session gets `invalid_request`, and nothing is sent.
   - The owner has seen the exact text, so a ticked answer is sent even if it was flagged.
   - Answers that already hold model notes are not sent again.
   - The returned `SessionReport` carries model notes only for the ticked answers.

**What does not change:** the reply checks. Every model note and outline, and every posting question, is still validated: fixed categories, no protected topic, no claim about the candidate, and no fact absent from the answer. A §2.2 claim is never generated or kept.

**As built (brief 51; claude-3 took over codex-2's review route):**
- **Names:** the gate `protected.stays_local` is now the filter `protected.flag_reason(type, question, answer)`,
  which returns `pay`, `work_authorization`, `employment_history` or None. `protected_reason(text)` checks a
  review note. `engine.remote_followup` and its constants are removed.
- **What a candidate is:** every candidate turn with an `answer_id` and a non-empty transcript, in answer
  order. The preview and the send use the same cut: 4,000 characters of the answer and 600 of the question
  (`review.MAX_ANSWER_CHARS`, `MAX_QUESTION_CHARS`). A question is shared only when its turn is a bank
  question (`source == "bank"`, `kind == "question"`) and `shareable_question` allows its key.
- **Where the notes go:** on the answer's own turn (`InterviewLiveTurn.notes`), then `report` is rebuilt
  from the turns. So "already reviewed" is per answer, and correcting a transcript drops only that
  answer's model notes. Model notes are left out of `next_steps`.
- **The POST:** ids are checked under the row lock, before any provider is built. (A repeated id was sent
  once; since review 53 it is refused.) When every ticked answer is already reviewed, the current report
  is returned with no call. If a
  sent answer is corrected during the call, `invalid_state` and nothing is saved. If Kaggle answered but
  no note passed the checks, nothing is saved, so a later review of that answer sends it again.
- **Routing:** `interview_live_review.router` is included before `interview_live.router`, whose
  `POST /sessions/{id}/{action}` otherwise matches `/review`: with the old order the review's Postgres
  tests got the action route's 400.

### Review 53 changes (lead, 2026-12-16)

Answers to codex-2's BLOCK review (`reports/review-peranswer-by-codex-2.md`):

- **Approval is bound to the text the owner saw (P1).**
  - `ReviewPreviewItem.revision` is a server-issued fingerprint of the exact outbound question and answer text.
  - `ReviewRequest.answers` is a list of `ApprovedAnswer{answer_id, revision}`, replacing `answer_ids`. Under the session lock, the POST recomputes each revision from the text it is about to send. On any mismatch (an edit since the preview) it returns `invalid_state` with nothing sent, and the screen reloads the preview.
- **The preview shows redacted text (P2).** It shows the locally redacted text the outbound call will carry, with contact details masked. The revision is computed over that text.
- **Repeated ids are refused (P3),** at the model level, before any provider exists.
- **The POST returns `ReviewResult{report, reviewed, skipped}` (P2).** The screen marks an answer done only when it is listed in `reviewed`. An answer skipped with `no_admissible_notes` stays selectable, and its reason is shown.
- **Posting questions get their own validator (P1).** A question about the role must not reference the candidate's past: no "you" or "your" followed by a past-tense or perfect verb, and no "you've". It must also not touch §2.2 under the wider filter families: pay, work authorization (including permission, employment, expire and status) and employment history.
  - Allowed shapes: "How would you …?", "What would you …?", "How do you approach …?", "Describe how you would …".
  - Any doubt drops the question. The local bank fills the gap.
- **No protected sentence is stored as evidence (P2).** An evidence sentence that the filter flags is dropped. The fixed feedback stays.

**As built (brief 54, claude-3):**
- **Masking:** `review.ShownRedactor` is the privacy wrapper's `Redactor` with fixed labels (`[name]`,
  `[email]`, `[phone]`, `[link]`) in place of its per-call random markers. The preview's text is masked,
  then cut. The wrapper still runs on the call and finds nothing left to mask, so the notebook receives
  the preview's text exactly. If the contacts cannot be read, the preview and the POST return
  `internal_error`, and nothing is shown or sent.
- **Revision:** `review.revision_of(question, answer)` is the sha256 hex of
  `{"answer", "question"}` as sorted JSON, over the masked outbound text.
  - The POST recomputes it under the session lock with freshly read contacts.
  - A contact added since the preview therefore also refuses the approval.
  - Check order: unknown id (`invalid_request`), then any stale revision (`invalid_state`), then
    already reviewed (skipped).
- **ReviewResult:**
  - `reviewed` and `skipped` follow the order of `answers`.
  - An answer another request reviewed during the call is skipped as `already_reviewed`.
  - A `no_admissible_notes` answer saves nothing, so it can be sent again.
- **Posting validator:**
  - `protected.allowed_posting_question` takes at most 25 words: one sentence, with no comma, dash or
    bracket.
  - It drops these premises:
    - "you" followed by a past tense, unless an auxiliary comes first ("would you split" is fine; "the
      migration you led" is not);
    - "you've", "you'd", "you have" and "you had";
    - "your" followed by a past participle, or by previous, former, prior, past or last.
  - It also drops anything the wider check (`protected.doubtful_reason`) doubts. That check is the
    filter plus any word of three families:
    - pay: salary, pay, paid, compensation, wages, bonus, benefits, "how much", money and offers;
    - work authorization: permit or permission, employ, expire, status, legal, eligible, resident and
      relocate;
    - employment history: a previous or current job, employer or team; left, quit, resign or fired;
      career; résumé.
  - Known over-blocks, accepted as "any doubt drops": "status page", "role permissions" and a payments
    ledger "that never loses money".
- **Evidence:** an excerpt that `doubtful_reason` flags is dropped. The fixed detail stays, so the note is
  still stored, and the answer still counts as reviewed.

### Retention audit fixes (brief 60, claude-3)

Answers to codex-2's storage and privacy audit (`reports/review-retention-by-codex-2.md`, findings 1 and 2):

- **A stopped session holds no audio.** These discard every answer buffer the session holds, once their change is committed:
  - pause and finish;
  - every settle of an expired session: `GET` on the session, the history list, `next`, the checkpoint, the report, a correction, and an answer saved after the time ran out;
  - delete;
  - an audio upload or discard the guard refuses.

  The ids are closed too, so a late chunk for one of them gets `invalid_state`. A resumed session takes new answer ids, as the screen already does. The idle sweeper (15 minutes) stays as a backstop.
- **An upload in flight when the session stops is refused.**
  - `PUT …/audio` keeps nothing it read before a close. It returns `invalid_state` with "The interview session stopped while this audio was arriving, so it was not kept."
  - The audio is admitted only after the body has arrived, against the session's epoch read before the guard.
- **Unchanged:** a decoder failure in finalize keeps the audio for a retry while the session is active.
- **A database failure saves nothing and says so.** Any route that saves an answer, a checkpoint or a report returns `internal_error` with "A database error stopped this request, so nothing was saved. Try again." The server logs only the exception's class and the ids, never the bound values.
- **Guard changes** (`interview_live_guard.py`, lead's file):
  - `require_active_session` takes the transcriber as a dependency. An override with any signature still replaces it.
  - `settle_expired_sessions` returns the ids it settled instead of a count.
- **Security review notes (brief 64):**
  - `database_failures` is listed first on every route that has it, so a database error in a session check is mapped too. It is now also on `PUT` and `DELETE …/audio`, whose guard reads the table.
  - The guard discards the audio of a session that is not active, but not of an unknown one: closing a made-up id would record it and push live sessions out of the 1,024-entry registry.

### Review 59 changes (lead, 2026-12-16): no model-written text reaches the owner or storage

Three rounds of probes found protected topics and invented premises slipping past every filter on model-written text. So the model no longer writes any text that is shown, spoken or stored. It only picks from options it is given, by number. **This supersedes the "Posting questions" validator and the note-evidence rules above.**

**Posting questions (use 2):**
1. This machine finds the posting's skills with `packages/matching/skill_vocab.find_skills` over the title and description. These are names from the fixed vocabulary, up to 12, most mentioned first.
2. The prompt carries the posting's title and description (unchanged from use 2), the numbered skill list, and the numbered fixed templates in `posting.TEMPLATES`.
3. Kaggle replies only with JSON `[{"skill": <n>, "template": <n>}]`, at most 3 items, distinct skills. The indices are validated, and anything else is refused.
4. This machine renders each question as `TEMPLATES[t].format(skill=SKILLS[s].name)`. Templates mention only the skill: never the title, the employer, the candidate's past, pay, location or status.
5. **Fallback:** if Kaggle fails, refuses, or there is no consent, the top skills are paired with the templates in order, and the interview still gets posting questions. With no skills found, there are no posting questions.
6. `source` stays `"posting"`.

**Review payload (use 1):**
- At preview and at POST, the server builds the exact transport strings by applying the provider wrapper's own redaction locally, with the same function and the same contact read.
- `revision` is computed over those final strings.
- The POST sends the checked payload. The wrapper runs in a check mode that refuses, instead of rewriting, if its redaction would still change the payload. That refusal returns `invalid_state`, and the screen reloads the preview.

**Model notes (uses 1 and 3):**
- The `evidence` field is removed. A note is its fixed category, its status and its vetted phrase from the fixed list, and nothing written by the model.
- Outlines are unchanged: vetted phrases only.

**As built (brief 63, claude-3), review payload and notes:**
- **The payload:** `review.outbound(redactor, question, answer)` builds the exact strings.
  - It masks with the wrapper's own `Redactor.mask`, using readable labels (`ShownRedactor`). The contacts are read with the wrapper's own `privacy.load_identifiers`.
  - The cut ends at a word's end, so "Robin" of "Robinhood" is not left as a fragment. A cut can still land mid-word, but only when no word ends within 64 characters.
  - It masks again, up to four passes, until masking the whole user prompt `{"answer", "question"}` changes nothing.
  - `revision_of(question, answer)` is the sha256 of that prompt.
  - A label that is itself one of the owner's contact words (an owner named "Link") shows as `[…]`.
  - Masking that never settles returns `internal_error`, and nothing is shown or sent.
- **The send:** `content_review` sends each candidate's prompt unchanged, through `protect_provider(kaggle, check=True)`.
  - The wrapper reads the contacts once, and `verify()` checks every ticked prompt before the first is sent.
  - A prompt it would mask raises `MaskingWouldChange`. The POST then returns `invalid_state` with "A contact detail changed since the preview, so the text to send no longer matches what you approved. Nothing was sent. Reload the preview."
  - The system prompt is this application's text and is still masked as usual.
  - Chat's default mode is unchanged.
- **Notes:**
  - `_NoteDraft` has no `evidence` field, and the prompt no longer offers one.
  - A note that carries one, even `null`, is refused under the strict schema.
  - A stored note is the category, the status and the vetted phrase. No vetted phrase is doubted by `doubtful_reason` (a test holds it).

### Review 66 decisions (lead, 2026-12-17)

- **Contacts are read once per review request (finding 2).**
  - The POST reads the contact list once, under the session lock. It builds every approved answer's transport string from that snapshot, checks each revision against it, and sends exactly those strings.
  - A contact added while that request's calls are running does not change them. The owner approved those exact strings with that name visible.
  - The next preview or POST uses the new list.
  - This is the guarantee. It is not a per-call re-read.
- **Notes are checked when read as well as when written (finding 1).**
  - When a model note is read back (report, transcript or history), it is reduced to its category, status and vetted phrase. Anything else in it is dropped.
  - Live interview data has never reached the owner's database (it is still at `d4f6a8c0e2b1`), so no stored rows need migrating. The read-side check covers test, scratch and restored data.
- **Review masking works on field values (finding 3).** It masks the answer and question values, not the serialized JSON, so a contact name that matches a key ("Answer", "Question") can't break the prompt. The approved string is still sent unchanged.

**As built (brief 67, claude-3), review 66 fixes:**
- **One contact snapshot per request.**
  - The POST reads the contacts once (`privacy.load_identifiers`), under the session lock. That snapshot masks every candidate (`review.candidates(..., contacts)`), and the revisions are checked against it.
  - `content_review(sent, contacts)` passes the same snapshot to `protect_provider(kaggle, snapshot=contacts)`. The wrapper reads no contacts of its own, checks every prompt before the first is sent, and sends each prompt unchanged.
  - A contact added after the snapshot changes nothing in that request. The next preview masks it, so its revision differs and an old approval returns `invalid_state`.
  - A refusal can only come from the preflight, so it means nothing was sent: `invalid_state`, "The text to send did not pass its privacy check, so nothing was sent. Reload the preview." If a refusal ever came after a call, it would return `internal_error` ("nothing was saved"), never "nothing was sent".
  - The stale-revision message now reads "An answer, or a contact detail that masks it, changed since the preview, so nothing was sent. Reload the preview."
- **Field values only.**
  - `review.outbound` masks, cuts and settles the answer and the question separately.
  - Check mode takes only `privacy.approved_prompt(fields)`, a JSON object of strings in its one serialization. It checks the values and not the keys, and refuses anything else (a duplicate key, other spacing, a non-string value) with `LLMError`.
  - Contacts named "Jordan Answer" or "Jordan Question" get a clean preview and send.
  - Chat's default mode is byte-for-byte unchanged.
- **Read-side note check.**
  - `packages/interview/live/vetted.py` holds the phrase lists, moved out of `review.py`. `phrase()` is the exact check for a reply. `read_back()` keeps a model note's vetted phrase and drops anything after it, or drops a note that starts with none.
  - `store.notes_of` applies `read_back`, so the transcript, a report rebuilt from turns, the planner's history and a review's save all read clean notes.
  - `_cached_report` serves a stored report only if reading its notes back changes nothing. Otherwise `GET …/report` rebuilds it and stores it, and the review's report is rebuilt too.
  - Turn rows are not migrated, per the decision above.

## Wave 2 contract (lead, 2026-12-17)

The types are in `packages/interview/live/insight_contracts.py`, and `LiveDelivery` is in `contracts.py`. Everything in Wave 2 is computed on this machine, from the text of the owner's own interviews, by code. No model writes or scores any of it. History stays text only.

**Live coaching**
- `PartialTranscript.live` is a `LiveDelivery`: the words so far, words per minute, a `Pace` band, filler counts, and at most one fixed `hint`.
- It is computed on the server with `coach_metrics` (the same bands as the Coach) over the partial text and `audio_s`. The browser displays it and never re-implements it.
- It is None below 15 words.

**Routes.** All are read-only, behind the local guard, and use the error envelope.
- `GET /interview/analytics` → `InterviewAnalytics`
  - It covers completed live sessions only.
  - `trend` is the last 30 sessions, oldest first.
  - `weakest` lists at most 3 categories, and appears only after `MIN_ANSWERS_FOR_WEAKNESS` answers.
  - STAR coverage reuses the live notes' rules reading (`live/notes.py`, `STAR_PARTS`).
- `GET /interview/questions?type=&topic=&difficulty=&q=&limit=&offset=` → `BankPage`
  - It reads the fixed bank only, never plan, résumé or posting questions.
  - `times_answered` and `last_answered_at` come from the live turns' `question_key`.
- `GET /interview/learning` → `LearningPlan`
  - It holds a `FocusArea` for each `weakest` category, with fixed guidance text from a table in code, and up to 5 bank questions that exercise it, least recently answered first.
  - If there is too little history, it holds only a fixed `note`.
- `POST /interview/live/practice` takes a `PracticeCreate` and returns a `SessionView`.
  - It starts a live session on exactly those bank questions, in that order.
  - Follow-ups stay local, and `remote_ai` is always off.
  - An unknown key gets `invalid_request`.

**Pages** (agy-2): `/interview/analytics`, `/interview/questions` (with "Practise these"), `/interview/learning`, and a live coaching strip in the live workspace.

**Ownership**
- claude-3 owns the server (`packages/interview/live/insights.py` and `apps/api/routers/interview_insights.py`) and the `PartialTranscript.live` computation.
- agy-2 owns the web.
- codex-2, when its usage allows: personalization from the owner's local evidence, and company questions from that company's stored postings. Both are local and come in a later contract section.

**Separate from Wave 2's branch:** claude-3 builds the Brave and Tavily monthly allowance counter as its own PR on main (CLAUDE.md §11). It must not wait for the live interview PR.

## Wave 2, part 2: personalized and company questions (lead, 2026-12-17)

Everything here is built locally by code. No model writes text, and nothing leaves the machine. kaggle-1's survey (`reports/kaggle-1-design93.md`, spot-checked by the lead) maps the code.

**(A) Personalized questions**
- When a mock session is created and the owner has at least `MIN_ANSWERS_FOR_WEAKNESS` answers, add up to **3** bank questions to the session's personal questions.
- They come from `insights.weakest()` and `_practice_for()`: the top weaknesses first, never-answered before least recently answered, and only bank questions of the session's interview type.
- They keep their bank keys, and the existing `choose_question` mixing applies.
- Practice sessions (`POST /interview/live/practice`) are not changed: they use exactly the questions picked.

**(B) Company questions**
- **When:** a session started from an application, for every interview type whose `PERSONAL_SOURCES` include `"posting"`.
- **Input:** read up to **50** of that company's stored postings (`Posting.company_id`, newest first; title and description only). It is a bounded query.
- **Skills:** count the skills found with `skill_vocab.find_skills`, the same vocabulary as `posting._ranked_skills`. Keep skills that appear in **at least 2** postings, take the top **3**, and drop any skill the posting questions would refuse.
- **Wording:** render each skill with `posting.py`'s fixed templates, so every text is in `_RENDERED_QUESTIONS`. Skip skills the session's own posting questions already cover.
- **Keys and source:** a new source `"company"`, with key `company:{sha256(text)[:16]}`.
- **Where they go:** merge them after the posting questions and before the plan, résumé and project questions.
- **Sharing:** whether a company question may go to Kaggle in the review follows the same rule as posting questions (`protected.shareable_question`).

**§2.2 (both parts):** no question about work authorization, sponsorship, employment history or salary.
- A test feeds postings full of sponsorship, clearance, visa and salary text, and asserts that no company question names them.
- Skills come only from the fixed vocabulary.

**No new API fields:** both features turn on by themselves when their data exists. The session view's existing question source shows `"company"` (the web may label it "From this company's postings").
