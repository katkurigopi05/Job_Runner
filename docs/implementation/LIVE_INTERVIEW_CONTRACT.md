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
| `GET /readiness` | engine | → `Readiness` | whisper model name and load state; ffmpeg; Kaggle state; disclosure |
| `POST /sessions` | engine | `SessionCreate` → `SessionView` | state `created` |
| `GET /sessions?limit=&cursor=` | engine | → `SessionPage` | newest first, limit 1-100 (default 20) |
| `GET /sessions/{id}` | engine | → `SessionView` | all turns and the checkpoint: what recovery reads |
| `POST /sessions/{id}/{action}` | engine | → `SessionView` | action: start, pause, resume, finish; idempotent; a bad edge gives `invalid_state` |
| `PUT /sessions/{id}/checkpoint` | engine | `Checkpoint` → `SessionView` | the browser saves its phase and open answer |
| `POST /sessions/{id}/next` | engine | → `InterviewerTurn` | the next question or follow-up; if the last interviewer turn is unanswered, that same turn again (no duplicates on retry or refresh); `closing` when under 90 s remain |
| `PUT /sessions/{id}/answers/{answer_id}/audio?seq=N` | speech | raw PCM body → `PartialTranscript` | `application/octet-stream`, mono 16 kHz s16le, ≤ `MAX_CHUNK_BYTES`; a repeated seq is ignored |
| `DELETE /sessions/{id}/answers/{answer_id}/audio` | speech | → 204 | discard the buffer (retake) |
| `POST /sessions/{id}/answers/{answer_id}/finalize` | engine | `AnswerFinalize` → `CandidateTurn` | calls `get_transcriber().finalize`; **idempotent by answer_id**: a second call returns the stored turn |
| `PATCH /sessions/{id}/turns/{seq}` | engine | `TurnCorrection` → `CandidateTurn` | transcript correction; metrics kept, `corrected=true` |
| `GET /sessions/{id}/report` | engine | → `SessionReport` | built on finish, stored; 409-style `invalid_state` before finish |
| `DELETE /sessions/{id}` | engine | → 204 | deletes the session and its turns |

Rules for every route:
- Errors use the shared envelope (`ApiError`, `ErrorCode`).
- An unknown session gives `not_found`.
- Every route that needs an active session (audio, `next`, finalize) uses the lead's
  `apps/api/routers/interview_live_guard.require_active_session` dependency. It reads the
  table with plain SQL, so the audio router does not import the engine's model; speech's
  tests override it. `answer_id` is a UUID path parameter.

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
- **Follow-ups:** at most one per question, chosen by rules: an answer under 25 words, no
  result stated, or STAR parts missing for a behavioral question. Templates follow
  `mock._local_followup`. With `remote_ai`, the follow-up may come from Kaggle through
  `protect_provider` (audit task `interview_live`), and tests use a scripted provider.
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

## Acceptance (the reviewer checks each)

1. Every route exists, follows the table, and has tests:
   - the state edges;
   - idempotent `next`, finalize and actions;
   - the duplicate answer_id refused as a duplicate;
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
| `packages/interview/live/{engine,questions,store,notes}.py` | ✔ | | |
| `apps/api/routers/interview_live.py`, registering it in `apps/api/main.py`, and the one import line for the new models module | ✔ | | |
| `packages/interview/live/speech.py`, `apps/api/routers/interview_live_audio.py` | | ✔ | |
| `tests/test_interview_live_*.py` | `_engine`, `_api` | `_speech` | |
| `apps/web/**` for the interview and the NAV entry | | | ✔ |
| `contracts.py`, `interview_live_guard.py`, this file, `MASTER_PROGRESS.md`; registering the audio router at integration | lead | lead | lead |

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

### 3. Outlines of a stronger answer

These come from the same review call as use 1, as notes with category `outline`, for answers whose content notes are `warn` or `flag`.
- An outline describes structure ("state the result, with a figure if you have one").
- It is refused if it names an employer, a date, a number or a tool that the answer does not contain.
- **Ownership:** owned by codex-2, with use 1.

### Frontend (agy-2)

- **Report view:** a "Review with Kaggle" action showing `review_disclosure` first. Model notes are labelled "Remote AI", and outlines are shown as "How to structure it".
- **Setup screen:** when an application is chosen and remote AI is ticked, the disclosure lists the posting line.
- **Questions:** a posting question is labelled "From the posting".
