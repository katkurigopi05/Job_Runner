# Interview Companion: contract (2026-12-24, brief 312)

A page the owner keeps beside a real interview, at `/interview/companion`. They type,
paste or hear a question, and press **Suggest**. The answer is built in code from
their own records. No model is called, and nothing leaves this machine.

It is not Mock Interview (`/interview/live`): no shared routes, tables, state or page.
Use it only where notes and transcription are allowed; the owner ticks that each session.

It gives an outline of the owner's own record lines, quoted, and prompts for what no record
says. It writes no sentence for them to read out as fact.

## What is stored, and when

| When | Where | What |
|---|---|---|
| Start to Save | The API process's memory | Records read at the start, notes, questions, suggestions |
| **Save** (stopped sessions only) | Two tables, one transaction | Notes, questions, suggestions, what was missing |
| Discard, or Delete now | Nowhere | Memory dropped, both tables' rows deleted |

Until Save there is no row, log line, file or browser storage with any text in it. The
page keeps only the session's id, in its URL, so a refresh finds the session again. If the
API restarts, an unsaved session is gone, and the page says so. At most 5 unsaved sessions
are held; the sixth is refused, not swapped for the oldest. Raw audio is never stored.

**`interview_companion_sessions`**: `id`, `application_id` (SET NULL), `context` JSONB
(company, role, résumé, missing items), `notes`, `created_at`, `stopped_at`, `saved_at`.
**`interview_companion_questions`**: `id`, `session_id` (CASCADE), `seq`, `text`, `origin`,
`suggestion` JSONB; unique `(session_id, seq)`. One reversible migration on `2e4c6a8b0d12`.

## States

The server holds `active`, `paused`, `stopped`. There is no session before the owner
presses Start, so "not started" is the page's own.

| Shown | Server | Edges |
|---|---|---|
| Not started | none | Start (consent ticked) → active |
| Listening off (typed questions only) | `active` | pause → paused, stop → stopped |
| Listening | `active`, and a source is on | the same |
| Paused | `paused` | resume → active, stop → stopped |
| Stopped | `stopped` | Save, or Discard |

Every action is idempotent. A bad edge is `invalid_state`. Nothing starts by itself.

## Routes (prefix `/interview/companion`, HTTP only, behind the localhost guard)

| Method and path | Body → response | Notes |
|---|---|---|
| `GET /readiness?application_id=&plan_id=&resume_id=` | → `CompanionReadiness` | what is ready and missing; opens nothing |
| `POST /sessions` | `CompanionCreate` → `CompanionView` (201) | `consent` must be `true`; state `active` |
| `GET /sessions` | → `CompanionList` | unsaved ones in memory, and the newest 50 saved |
| `GET /sessions/{id}` | → `CompanionView` | memory first, then the saved rows |
| `POST /sessions/{id}/{pause\|resume\|stop}` | → `CompanionView` | |
| `PUT /sessions/{id}/questions/{seq}` | `QuestionAsk` → `CompanionQuestion` | active only; see below |
| `POST /sessions/{id}/save` | → `CompanionView` | stopped only; a repeat returns the saved one |
| `DELETE /sessions/{id}` | → 204 | any state; 204 also when nothing is left to delete |

**A newer question cancels an older answer.** The page numbers its questions. A `seq`
above the last is a new question, equal to it is a correction of that question, and below
it is refused with `invalid_state`. The page also aborts the older request and ignores
its reply. Suggesting never happens on its own: the owner presses Suggest, or has turned
on automatic hints for that session (off by default, and only for questions that were heard).

## What a suggestion is built from

- **Only the application's own candidate and profile.** A plan of another application, or
  a résumé of another candidate, is refused with `not_found`.
- **The submitted résumé** is the one `submission_sources` recorded. Without that record it
  is listed as missing. The owner may choose a version, which is then labelled as chosen,
  not submitted. A tailored résumé that was only selected is never called submitted.
- **Backing evidence:** that résumé's lines, public non-fork GitHub projects, confirmed
  internships. Each item is quoted with a link to its source.
- **Shown beside it, never as backing:** job description lines, the plan's researched
  sources, and the owner's notes, each labelled. They are untrusted text. They are matched
  and quoted, and nothing in them is followed or counted as a fact about the owner.
- **An open question that names no skill** may point at a kind of record: testing,
  deployment, work with other people, or a project (`topics.py`). The closest lines are
  quoted and called the closest record, not an answer. A disagreement is never read into one.
- **What only the owner can say** (a weakness, a reason, a goal) comes back in `fill` as
  prompts, shown under "Yours to fill in". No record line is offered as a weakness.
- **Nothing found:** the reply says what is unknown, with prompts or a question to ask back.

| `kind` | When | Gives |
|---|---|---|
| `evidence` | most questions; "tell me about a project" gives the ones nearest the posting | up to 3 quoted record lines |
| `star` | behavioral questions | situation, task, action, result; a part no record states says so |
| `fit` | "why this role", "tell me about yourself", "your strengths" | what the posting asks for beside the record that meets it |
| `ask` | "any questions for us?" | the prep plan's questions |
| `protected` | §2.2: `reading.question_reason` finds a topic | the profile's saved value word for word, or that none is saved; never an outline. It says how the question was read. A pull request, an L1 cache, "opt out" and Visa the payments company are not §2.2; a phrase that could be either is |
| `unknown` | nothing backs it | what is not in the records |

English only. No rating of the owner's delivery. No screen-share hiding.

## Audio: hearing the call's tab

Off until the owner presses **Listen to a tab** in a session they have consented to. The
browser's own picker chooses the tab. Typing never depends on any of this.

`companion-audio.ts` captures, `companion-listening.ts` sends and finds questions, and
`companion-source.ts` is the interface the page uses. `use-listening.ts` holds the one open
source, and `listening-panel.tsx` shows it.

| Rule | How |
|---|---|
| Never the microphone, a whole screen or a service | `getDisplayMedia` only; another source is refused, not replaced |
| Sound is sent only while somebody talks | from the half second before the first word to the end of the utterance |
| One upload at a time | what arrives meanwhile goes in the next one; ten seconds waiting holds the capture back, and then it stops and says so |
| A question is handed over once | at its end (`companion-question.ts`), into the box, marked `audio` |
| Text the owner typed or changed is never overwritten | the heard question waits beside the box |
| Talk that is no question | shown as "Last words", with a button that puts it in the box |

Chrome gives a page an internal id for a tab, not its title. The panel then says "A browser
tab" instead of showing the id.

### Routes (prefix `/interview/companion/sessions/{id}/audio`, active sessions only)

| Method and path | Body → response | Notes |
|---|---|---|
| `GET` | → `{model, installed}` | looks for the files; loads nothing |
| `POST /load` | → 204 | loads the model while the owner picks a tab |
| `PUT /{utterance}?seq=` | 16 kHz s16le PCM → `{seq, text}` | the live interview's limits: `seq` from 0, a repeat is ignored, 2 MiB a chunk |
| `DELETE /{utterance}` | → 204 | drops its sound; a late chunk is refused |

The model is `base`, from this Mac's cached files. When they are missing the routes say so;
nothing is downloaded. The mock interview keeps `base.en`.

### What becomes of the sound

It is in memory only: never a file, a row or a log line. The API drops it when the question
is found, when the page stops or is left, when the session pauses, stops or is deleted
(`registry.on_release`), and 20 seconds after an utterance stops arriving, which is what a
lost connection looks like. The page releases its tracks, buffers and the upload under way at
the same moments, and starts no timers. Pausing keeps the tab, muted, so that resuming does
not ask again.
