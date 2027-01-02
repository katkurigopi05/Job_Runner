# Notes on the API

Moved here from the root `CLAUDE.md` on 2026-10-11, word for word, so they
load only when work touches this directory. "§N" below is a section of
the root file, which keeps every heading and says where each section went.

- The approval gate's row lock (§27) is in `packages/core/CLAUDE.md`.
- The assistant's search is in `.claude/rules/assistant-search.md`, and its local model in `packages/llm/CLAUDE.md`.

## §14: the assistant

**Kaggle GPU is an explicit remote choice.** `provider="kaggle"` uses the
model chosen in the dashboard's Kaggle panel (verified Qwen3.8 27B Q6_K, or
Qwen4 35B-A3B since 2026-12-07) in the owner's running Kaggle notebook through its
authenticated Jupyter connection. It is the default only when the owner sets
`LLM_TASK_CHAT=kaggle` (below); otherwise Ollama is. The existing
mail/history gate and protected-topic refusal apply unchanged. Session URLs
contain credentials in their path and stay in an owner-private file under
`storage/`, never in API errors or transport logs. Setup and session lifetime:
`docs/KAGGLE_ASSISTANT.md`. No prompt change is needed for this transport.
It answers with the chosen model only, 27B when none was chosen, and never
falls back to another (`packages/llm/CLAUDE.md`). It resolves and pins model
identity before reply metadata is constructed; readiness never loads weights,
and a request never switches to another model after resolution. Setup reuses
the chosen model or loads it, stopping the other first. Local remains the
shipped default.

It was built after §9's phases and is not one of them. Three properties are
load-bearing and easy to undo by accident.

**Local by default; remote only when asked, per question.** This paragraph used
to read "local-only, not configurable", and that was the rule for good reason:
chat context carries application URLs, profile fields, and recruiter
correspondence, and §2.8 permits exactly one third-party upload — the tailoring
call — which a chat window is not.

**The owner widened it deliberately.** `ChatRequest.provider` accepts `ollama`,
`gemini`, `anthropic`, `openrouter` or `ollama_cloud`, and the `/chat` UI has a
picker. Naming a
remote provider sends the context to it. Recording the change rather than
quietly editing the rule away: this *is* a narrowing of §2.8, it was made
knowingly, and a reader who finds recruiter mail in a Gemini log should be able
to find out why here.

**And again on 2026-12-01: the owner's Kaggle notebook may be the default.**
The owner asked for it once the notebook could answer chat beside résumé
rewrites (`docs/KAGGLE_ASSISTANT.md`). `LLM_TASK_CHAT` is `ollama` (shipped) or
`kaggle`, typed as a `Literal`, so no other provider can be made the default
from `.env`. `GET /chat/defaults` tells the chat screen and the review dock, which
open on that provider and say "Kaggle GPU · remote inference". A Kaggle default
searches lexically (`retrieve(..., lexical_only=True)`) so no local embedding
model is loaded beside it.

What still holds when nobody asks:

- Omitting `provider` answers with `LLM_TASK_CHAT`: locally as shipped, which
  costs nothing, or with the owner's Kaggle notebook if they set it.
- `apps/api/routers/chat.py` still ignores `LLM_PROVIDER` entirely, so nothing
  about tailoring configuration moves the assistant.
- The assistant is still **not** in `CHOOSABLE_TASKS`, so `auto` never
  reaches it. `LLM_TASK_CHAT` is the one exception to "no environment
  variable redirects the assistant", made knowingly: it names one provider,
  the owner's own notebook, and the screen shows it on every conversation,
  so the redirect is not silent.
- Recruiter mail is withheld from Kaggle as from any remote provider: it goes
  only when `share_mail` is set for the question.
- **No fallback in either direction.** A local model that is down does not get
  promoted to a cloud provider, and a cloud provider that fails does not drop
  to the local one. `LLM_FALLBACK_LOCAL` covers tailoring and deliberately does
  not reach here: there the fallback is recorded on the document, here it would
  be a different answer wearing the same label.
- **Inbound-email classification is untouched** and remains local in code. The
  owner widened the assistant, not the inbox.

The `audit.is_local` check survives, narrowed to the local path. Ollama serves
cloud-hosted models over the same localhost API — `kimi-k2.6:cloud` and
`qwen3-coder:480b-cloud` are both in the owner's model list, neither runs on
this machine, and the base URL is identical either way. That check was never
only about distance; it is about the label matching. Choosing Gemini openly is a
decision. Asking for the local model and silently getting a third party is not a
decision at all, so it still refuses.

The reply carries `model` and `local`, both computed rather than inferred from
the provider name, and the UI marks every remote turn. An answer that cost
privacy must never look like one that did not.

**Cloud contact masking is shared with tailoring.** `build_provider` masks
known locally stored profile/résumé names and email/phone patterns before any
cloud request, including the question, context, shared mail and conversation
history. The provider boundary handles JSON and streaming too; restoration is
local. The picker explains this while keeping clear that other identifying
context may remain. This is contact minimization, not full anonymization, and
it does not widen mail consent or change `assistant.system` v7.

**Recruiter mail is gated separately, and defaults to withheld.** Choosing a
cloud provider does not take the inbox with it. `ChatRequest.share_mail` is
`False` unless the owner ticks the box for that question, and the `/chat` panel
shows the box only when a remote model is selected.

It is separate from the provider choice because it is a different decision. The
rest of the context is the owner's own material — their applications, their
profile, and, for a question about skill gaps, the skill names read from their
résumés (never the résumé text; §20). Recruiter correspondence is *other people's writing about them*, sent
privately, by people who never chose a provider. Consenting to send your own
data somewhere is not the same as consenting to send theirs, so the two are not
one switch.

For the local model it is always included and the toggle is not shown. The gate
is about crossing a boundary; on the side where nothing crosses there is nothing
to gate, and rendering a control that does nothing would be worse than
rendering none.

When it is withheld the context says so — `recent replies: withheld` — rather
than omitting the section. The assistant is told to answer from what it was
handed and to say when it does not know, so a missing section would read as "no
replies have arrived", which is a different answer and a wrong one.

## §14: the assistant, continued

**§2.2 is refused before the model is reached.** Asked what to put for work
authorization, sponsorship, employment history, or salary, the route returns a
refusal and points at the profile. The system prompt says the same thing, but
the prompt is a request and this is a rule — the check runs in code.

**A job the owner held is employment history** (2026-12-14). The topics name
"employment history"; a person says "my last job". "What were the dates of my
last job?" reached a model on main, #495 of the 500-question benchmark and the
one sensitive question of eight it did not refuse. `_EMPLOYMENT_HISTORY` in
`protected_questions.py` reads a job, employer, role or title the owner held
("my previous employer", "how long did I work at"), and the two-message rule
reads it too. A job applied to is answered: "the last job I applied to" and
"my last job application" are not employment. Of 1,518 saved questions it
changes only #495. `tests/test_chat_job_history_refused.py`.

**Grounded, not freehand.** The model is handed real counts, the actual
application, and its recent replies, and told to say when it does not know. An
assistant that invents an application status is worse than no assistant.

**Count snapshots are rendered in code** (2026-10-26). A standalone quantitative
posting question, named-employer application-status question, or global status
snapshot can be answered without a provider call. Both chat routes use the same
renderer. `ChatReply.count_facts` preserves each count's predicate, scope and
coverage (`exact`, `at_least`, or `unknown`); unknown is never zero. A role total
is distinct from additional-subject mentions, and mentions do not establish
remote eligibility or required skills. Regional omission notices remain part
of the answer. Incomplete regional accounting is labelled as candidate coverage.
These replies use provider `facts`, no model, and no mail-sharing provenance.
Selected review details, conversation follow-ups, skill gaps and application
rates keep their existing paths. No system prompt changed. "How many jobs are
there?", which names nothing to search, gets the open-posting totals the same
way (`chat_facts.render_totals`); in a follow-up the model is handed them as
`OPEN POSTINGS` rather than "not searched".

**A posting percentage has an explicit denominator.** A question asking what
percentage a role or other completely counted search represents gets its share
of all open postings within the applied search area or regional filter. The
count and percentage are computed in code, supplied together in context, and
exposed as `postings_share` in plain and streamed replies. The dock shows them
even if the model omits them. An incomplete two-term search receives no share;
an empty corpus has an undefined percentage. This is a share of postings, not
a résumé fit score. `tests/test_chat_posting_share.py`.

**Rates and charts of the owner's applications come from code** (2026-10-25).
The owner asked why the assistant gave no percentages or graphs. The model may
repeat numbers and derive none, the context held no rates, and the dock
printed replies as plain text. `apps/api/chat_figures.py`:

- **A rate question** (a rate word *and* an application word: "what share of
  my applications got replies") gets a `RATES` section from
  `analytics/funnel.py`: every rate beside its counts, and "too few to read a
  rate" under 5 submitted. `assistant.system` v8 says to repeat these and
  compute nothing. If retrieval also read "what percentage" as a posting share
  it could not count, its "percentage unavailable" line is dropped for that
  question, so the two never contradict.
- **A chart request** (a chart word that opens the request, or one beside
  "my") is answered in `prepare` before any model, like the crawl command, as
  provider `chart` with `ChatReply.chart`. Three subjects: by status, per week
  (12 weeks) and engagement by match score, with bands under 5 submitted
  marked. A chart of postings, jobs or skills gets the list of what can be
  drawn, never a chart of the wrong thing.
- **The dock** draws `chart` as a table of bars (`assistant-chart.tsx`, colour
  `--color-data`, which means nothing else) and lays out lists and tables in
  replies (`reply-text.tsx`), as text and never as HTML.

`tests/test_chat_figures.py`, `tests/test_assistant_reply_display.py`.

**An employer's applications have their own section** (2026-10-21).
`prepare` uses retrieval's shared first-person application-status rule and
`found.companies` to supply `YOUR APPLICATIONS AT …`: the code counts and lists
each application's status, failure reason and dates, or explicitly says none.
A linked posting identifies the company; only an unlinked application may
fall back to an exact ATS vendor/registry board slug from its URL. A jobs
question gets no application section. `assistant.system` v7 distinguishes
these company facts from the global status counts: v6 could attribute global
application totals to a named employer.

**"Run crawler" is a command, and commands are handled in code.** Saying "run
crawler", "find new jobs", "refresh the postings" and the like queues a crawl
through `crawl_job.request_crawl` — the same door `make crawl` uses, with its
one-crawl-at-a-time guard — and replies without asking any model, whichever
provider is selected. The match is anchored to an imperative at the start, so
"Which new jobs mention Kafka?" is still searched and "Did the crawler run?" is
still answered. The reply says whether a worker is alive, because a crawl
queued with nobody to run it reads exactly like a registry with nothing new.
This reverses one half of a recorded decision: `routers/crawl.py` said starting
a crawl "stays a deliberate act at a terminal". The owner asked for it on
2026-10-04; a typed command is still deliberate, and the API is still
loopback-only.

The audit trail in `packages/llm/audit.py` records every provider call —
digests and sizes, never the prompt itself. §2.8 wants proof of what left the
machine; §10 forbids logging résumé contents. Both hold: the trail proves what
was sent without becoming a second copy of it.

### Remembering a conversation

Added 2026-10-08, at the owner's asking. `/chat` took one message, so "which
of those are remote?" referred to nothing. The dock now sends the last few
exchanges with each question (`ChatRequest.history`), and
`apps/api/chat_history.py` decides what of them a model sees. Three rules in
this section were written for one message at a time, and each had a way round
it once there were two. `tests/test_chat_memory.py` holds them.

- **Recruiter mail.** The local model always reads it, so its answer can
  quote it. Sent on as history, that is the mail reaching a remote model with
  the box unticked. An exchange written with mail in its context goes to a
  remote model only when the owner shares mail for that question. The reply
  says whether mail was read into it (`mail_in_context`), which is narrower
  than `shared_mail`: mail is only read for an application, so a local answer
  on the chat page holds none. An exchange that does not say is treated as
  holding it.
- **§2.2.** "What salary does this posting list?" is answered, and "what
  should I ask for?" names no protected topic. Together they are the question
  the rule refuses. A first-person question is asked without any earlier
  exchange that touched one of those topics, and a question the rule refuses
  outright is never remembered. "Which roles offer sponsorship?" followed by
  "which of those are in California?" still works: the second is not about
  the owner.
- **Grounded, not freehand.** An earlier answer is the model's own prose. The
  postings it cited are read again from the database and given as `POSTINGS
  FROM EARLIER ANSWERS`, labelled after the ones found for this question.
  Citation labels are taken out of the remembered text, because `[P1]` named
  another posting then. A carried-over posting is listed under an answer only
  when the answer cites it.

Whatever is held back is said in the prompt, as withheld mail is: an absent
exchange would read as nothing having been said.

Three exchanges are given, a question cut to 300 characters and an answer to
500, about 600 tokens against the local model's 4,096. The system prompt is
`assistant.system` v6 (it was v5 until §27's paragraphs joined these in it). The protected-topic checks moved to
`apps/api/protected_questions.py`, so the refusal and the memory read a
question the same way; `routers/chat.py` was at 800 lines.

Seen on 2026-10-08:

- **In a browser**, with the model's answer stubbed at the network. The
  second question carried the first exchange and the posting it cited, a
  refused question was not sent as history, and "New conversation" cleared
  it.
- **Through the API on the owner's data**, Nemotron on OpenRouter, two calls.
  "Which open roles use Kafka?" listed five postings. "which of those are
  remote?" answered that only the Senior Software Engineer, Data Platform
  role at Human Interest is, and cited it by the label it had in that
  message. It is the one of the five located "United States, Remote".

**A question can be edited and asked again** (2026-10-12, at the owner's
asking; `apps/web/src/components/assistant-turn-actions.tsx`). The owner had
typed one question three ways to get round a wrong answer, and each retyping
went back to the model as history, so the third answer repeated the first.
An edited question is sent with only the exchanges before it, and the turns
below it leave the screen, because what is on screen is what is remembered.
The editor says how many turns that removes. Any turn can be copied. Only a
question can be edited: an edited answer would be words put in the model's
mouth and sent back as history. `tests/test_assistant_copy_edit.py` holds the
wiring; the behaviour was watched in a browser with the model stubbed, on
`/chat` and in the dock, where Escape closes the editor and not the dock.

**Conversations are kept, in the browser** (2026-11-12, at the owner's
asking; `apps/web/src/lib/chat-recents.ts`, `assistant-recents.tsx`). "New
conversation" and a reload both discarded the conversation and nothing could
bring it back. Each settled conversation is now saved to `localStorage`, "New
chat" leaves the last one in a Recents list, and one or all can be deleted
after a second click. What must not be undone:

- **Nothing is sent.** No request carries a kept conversation. A reopened one
  goes to a model only as `ChatRequest.history`, by the three rules above,
  because what is kept is the turns as they were on screen with their
  `mailInContext` and `provider`.
- **The model picker and the mail box are not kept.** Both are decided again
  for each question.
- **A dock keeps its own.** A conversation about one application is listed
  only in that application's dock, and "delete all" says how many it removes
  that the list does not show.
- **Kept text is plain text in the browser's profile.** An answer that quoted
  recruiter mail is kept with the quote. Fifty conversations at most, the
  oldest dropped first; a store that is full or blocked is said in the status
  line.

`apps/web/tests/chat-recents.test.mjs` holds the rules and
`tests/test_chat_recents.py` the wiring. Watched in a browser with the model
stubbed, on `/chat` at 1280 and 390 pixels: keep, new chat, reload, reopen,
delete one, delete the open one, delete all, a broken store. Not watched in
the review dock.

Not done:

- **The API stores no conversation.** It is in the dock's state, and since
  2026-11-12 in the browser (below). The database holds none.
- **A follow-up is still searched as it is written.** "which of those are
  remote?" is not a postings question to the search, so it was answered from
  the carried-over postings alone. "which of those use Python?" also runs a
  fresh search for Python, and what that finds is listed beside them.
- **The local model was not asked.** One run, one model.
- **The two-message rule reads topics from the refusal's own word list**, so
  it misses what that misses.

## §17: live status updates, and the process boundary they had to cross

**Startup ordering, 2026-11-02.** CI intermittently timed out waiting for a
new application's `created` event. The ready frame could precede the watcher's
history query; an application committed in that gap could be marked as
already seen and never published. `StatusStream.wait_ready()` now gates the
initial counts read on completed history classification. The subscriber is
registered first, so later events are still queued normally. A regression
yields during priming and observes the counts-read ordering: it failed before
the barrier and passed afterwards, with all 57 focused status-stream and
assistant checks. Timeouts, the overlap window, cooperative shutdown and
post-commit publication were left alone.

`GET /events/applications` (`apps/api/routers/events.py`) streams application
status changes to the dashboard, which was `force-dynamic` and therefore only
as current as the last reload. The mechanics are in
`apps/api/status_stream.py`; the rest of this section is the part a later
change could quietly break.

**The events come from the log, not from the code that changes a status**, and
that is the whole design rather than an implementation detail. `transition()`
has three callers:

```text
apps/api/routers/applications.py   this process — approve, reject, OTP, manual submit
apps/worker/apply_job.py           the worker process
packages/inbox/route.py            the worker process
```

`make api` and `make worker` are separate processes. An in-process publisher —
the obvious build, and the one that demos perfectly — carries the owner's own
clicks and **nothing the machine does**: no parking at `needs_review`, no
failed run, no OTP request. Those are the events the dashboard exists to show,
and they are all written by the other process.

So the watcher tails `application_events`, which `transition()` writes in the
same transaction as the status change (§6), plus the `created` row the API
writes beside a new application. Three consequences worth keeping:

- The worker needs no change and cannot forget to publish.
- The stream cannot disagree with the database. A publish that happened beside
  a transaction that rolled back is not a state this can reach.
- There is one publication path, so an API-originated change cannot arrive
  twice.

`_announce()` in the applications router is **latency, not delivery**: it wakes
the watcher so a click does not wait for the next tick, and the watcher still
reads the committed row itself. Deleting every call to it costs a second and
loses nothing. It is called *after* the commit for the reason §15 records the
doorbell learning — announcing inside the transaction announces a change that
may still roll back — and `test_the_stream_is_only_ever_woken_after_a_commit`
reads the source to hold that ordering, because no runtime assertion can see
the difference on a transaction that happens to commit.

**Postgres `LISTEN/NOTIFY` is the obvious upgrade and was not taken.** It is
not an external service and would cut the latency to nothing, but it needs a
dedicated raw connection and a reconnect loop for a single local reader. A
one-second tick on one user's dashboard is not a problem anyone has. Redis and
Kafka are refused outright (§11).

Four properties that are easy to undo:

- **Every event carries the whole counts map.** The client assigns a snapshot
  rather than applying a delta, so a missed frame costs one update's staleness
  instead of permanent drift that nothing on the page could detect.
- **Every status is present in that map, including the zeroes.** A key that
  appears only when non-zero is exactly how `/tracker` dropped five of seven
  columns (§15).
- **Nothing polls while nobody is looking.** The watcher starts on the first
  subscriber and is cancelled by the last unsubscribe, so this feature costs
  an owner who never opens the dashboard nothing at all.
- **The stream is never the source of truth.** If it never connects, or drops
  and cannot return, the page shows the server render — what it did before any
  of this existed. The fallback is the old behaviour, not a degraded mode.

**The cursor is deliberately sloppy, and has to be.** `ApplicationEvent.at` is
`func.now()`, the *transaction* clock — the same fact §15 records breaking a
notification test. Events in one transaction share a timestamp, and a long
transaction commits after a short one that started later, so a strict
high-water mark would step over rows for ever. The watcher re-reads a small
overlap window each tick and discards ids it has already sent, which fails
toward a duplicate rather than a dropped transition. A duplicate changes
nothing on screen; a dropped one is a dashboard that is quietly wrong.

**Two things were only findable by loading the page**, and both had a green
suite behind them.

*A server component cannot hand a function to a client component.* The first
draft passed the pipeline's pill renderer and the headline's markup as render
props, which is ordinary React and fails in Next with "Functions cannot be
passed directly to Client Components" — a 500 on the whole route. `tsc` was
clean and the linter was happy. The components render their own markup now,
importing `StatusPill` directly.

*And the dashboard proxy compressed the stream.* This is the one worth
remembering, because the endpoint was provably correct the whole time. Next's
dev proxy re-encodes proxied responses and a compressor buffers, so the browser
connected, fired `open`, and then sat there receiving nothing — the page showed
"Updating live" beside counts that never moved. Measured through the dashboard
against the same endpoint, varying only the header every browser sends:

```text
curl -N                                          -> 124 bytes, the ready frame
curl -N -H 'Accept-Encoding: gzip, deflate, br'  ->  10 bytes, a gzip header
the same, direct to FastAPI (no proxy)           -> 124 bytes
```

`Cache-Control: no-transform` is the fix — the standards-compliant way to tell
an intermediary not to re-encode a body (RFC 9111 §5.2.2.6). It lives on the
response rather than in `next.config.ts` because it is a property of this body,
not of the dashboard: turning compression off globally would slow every other
page to rescue one route. `test_the_response_refuses_to_be_compressed` asserts
the header, since the behaviour belongs to a proxy that is not in the test
process — and a header nobody checks is exactly how this went missing.

The live proof, in a real browser with no reload: DOM `running 2, queued 2`, a
transition written by a *separate process*, DOM `running 3, queued 1`.

**A client disconnect can poison a pooled database connection**, and the
failure surfaces nowhere near the cause. Found by CI on this very PR, which is
the only reason it was found at all.

Starlette's `BaseHTTPMiddleware` — which `LocalhostOnlyMiddleware` is — cancels
the downstream task when the client goes away, and a browser goes away from a
stream whenever a tab closes or a page navigates. Unshielded, that cancel can
land *inside* the session's teardown: SQLAlchemy is part-way through returning
the connection to the pool, `do_terminate` is interrupted, and the next thing
to check that connection out gets `InterfaceError: connection is closed`.

What CI actually reported was a `TRUNCATE` failing in an unrelated fixture, two
tests after the one that caused it — a test whose only crime was closing the
response as soon as it had read the headers. Nothing in that traceback named
this route, the stream, or the client that left.

Two changes, and both are the same lesson:

- **The initial counts read is shielded** (`asyncio.shield(_read_counts())`),
  so the checkout, the query and the connection's return all complete even
  when the caller has gone. The frame is then delivered to nobody, which is
  correct — nobody is listening. Shielding only the *query* would leave the
  return exposed, which is the part that actually breaks.
- **The watcher is asked to stop, never cancelled.** `unsubscribe` used
  `task.cancel()`, which can arrive between sending a query and reading its
  result. It sets a flag and the wake event instead; the watcher exits at the
  top of its loop, having finished whatever poll was in flight. It costs
  nothing — the event is already set, so there is no sleep to wait out.

The local suite was green on both gate-0 runs before this and red in CI,
because the test that triggers it is the one added last. Worth remembering as
a shape rather than an incident: **a streaming endpoint runs on a task the
client can cancel, so anything it does to shared state has to be able to finish
without it.**

**`ASGITransport` cannot test this.** httpx builds the response only after the
ASGI app returns (`_transports/asgi.py` collects `http.response.body` into a
list), so the `client` fixture every other API test uses hangs at `__aenter__`
on an endpoint that never returns — before a single assertion runs.
`tests/test_status_stream.py` runs uvicorn on an ephemeral port inside the
test's own event loop instead: same process, so the patched sessionmaker still
applies, and real sockets, so incremental delivery and client disconnect are
the real thing. Disconnect is what stops the watcher, so mocking it would have
left the one property nobody would notice failing untested.

### The assistant's answer is a stream too

Added 2026-10-07. `POST /chat` sends nothing until the model has finished, so
the dock sat empty while the local model read the prompt and then wrote at
about 12 tokens a second. `POST /chat/stream`
(`apps/api/routers/chat_stream.py`) sends each piece as it is written, one
JSON object to a line, and closes with the reply `/chat` returns. The dock
reads it (`apps/web/src/lib/chat-stream.ts`).

Seen in a real browser through the dashboard's proxy, local model, the owner's
data. "What needs me?", model not yet loaded: first words at 11.3 s, finished
at 19.9 s, the text longer at 41 of 42 samples in between. A second question
with the model warm, asked by `curl` with a browser's `Accept-Encoding`: first
byte at 0.5 s, finished at 6.3 s, 68 pieces, not compressed. The model writes
no faster. What changed is when the first word shows.

Everything above about streams applied again, and four things are new:

- **The rules before the model are `/chat`'s own functions.** `prepare`,
  `provider_for` and `did_not_answer` in `routers/chat.py` are called by both
  routes: the §2.2 refusal, the crawl command, the provider checks and the
  no-fallback errors (§14). A refusal or a command is one closing frame and no
  model. `test_the_closing_frame_is_the_reply_the_plain_route_gives` compares
  the two replies whole.
- **Citations arrive last.** They are read out of the finished text (§14), and
  a label can be split across two pieces. The dock replaces what it showed
  while the answer was written with the finished reply.
- **The first piece is waited for before the response starts.** Until then
  there is a status code to answer with, so "Ollama is not running" is the
  same error, with the same message, that `/chat` gives. After that a failure
  is an `error` frame and there is no closing reply: half an answer is not
  listed with sources under it.
- **A reader who leaves stops the model.** Closing the stream closes the
  connection to Ollama, which stops writing. The route takes no request
  session: everything is read first, on a session opened and closed inside
  one shielded awaitable, for the reason the status stream shields its read.

  Two holes in that were found by review the same day, and both had passing
  tests around them. `stream_text` iterated the provider's stream without
  closing it, and closing a generator does not close the one it is reading
  from, so the connection stayed open until the garbage collector reached it;
  the test that existed closed the provider's stream directly. And the dock's
  fetch had nothing to abort it, so leaving the page left the browser reading
  and the model writing. The wrapper closes what it wraps now, and the dock
  withdraws its question when it unmounts. The second is held in source only:
  it was not watched in a browser.

Only the two Ollama providers stream. Gemini, Anthropic, OpenRouter and the
stub have no `stream` method, and `stream_text` sends their answer as one
piece, so a cloud answer still arrives all at once.

Not done: a model that is still being loaded sends nothing for as long as the
load takes, which is what the proxy's 330 s limit is for. And during the live
check the machine went to 17% free once, with the model, the API, the
dashboard and a headless browser all running, and the guard unloaded the
model; the second question's 30 s to first word includes that reload and is
not a measurement of the route.

## From §22: A question that names a kind of job

### `make api` could not survive its own reload

Found while building the above, and it looked like a hang in the code being
edited. `make api` ran uvicorn with `--reload` then; a reload asks the old worker
to stop, uvicorn waits for open connections to close, and the dashboard holds
one that never does: the live status stream (§17). With any dashboard tab
open, the first saved file left the API accepting nothing. Its event loop was
idle in `kevent`, one connection sat on port 8000, and `/health` timed out.

`--timeout-graceful-shutdown 3` bounds the wait.
`tests/test_dev_api_reloads.py` holds it. A server started before the change
keeps the old behaviour until it is restarted.

**Since 2026-12-28 only `make api-dev` reloads.** `make api` restarted four times
that evening on files whose contents had not changed, only their metadata; the
checkout is in a folder iCloud syncs, which is the likely cause and was not proved.
A restart ends a running exam or practice interview. So `make api` has to be
restarted by hand after an update, and an update is not live until it is.

## §26: what checking the assistant's wiring found

On 2026-10-06 every path the assistant has was run against the owner's
database: the fields the dashboard reads against the ones the API sends,
sixteen questions through `retrieve()`, thirteen through `/chat` on the local
model, each provider, and one through the dashboard's proxy. The fields agree,
the refusal, the crawl command, the four buttons and the application context
answered correctly, and the counts matched the database. Four things did not.

- **A citation in round brackets did not count.** Qwen3 writes "(P1)". An
  answer resting on four postings had all five filed under "not cited".
  `cited_labels` reads brackets holding labels and nothing else, so "(the P2
  band)" is still prose.
- **"skill" was searched for.** The owner typed "any companies required skill
  of kafka list them". The word is in 9.6% of descriptions, under the 30% that
  drops a common word, and in 0.00% of titles. A posting that says "skill" and
  nothing of Kafka took one of the five places. It is a framing word now, with
  "skills", "skilled", "needs", "needed", "needing" and "them" (§22).
- **"software engineer jobs in London" opened with three roles in San Jose.**
  Two causes. A place named in a question was only a keyword, matched the same
  in a location field as in a list of an employer's offices: a term in the
  location now counts twice, as one in the title does. And a posting whose
  whole title is in the question goes first, which for a question about
  software engineers is every posting titled "Software Engineer": when
  something more was asked and some of the role's postings say it, a posting
  goes first for its title only if it is one of them.
- **A remote role in India was inside the search area.** Its location field
  says "Remote" and its title says "(India)". A field that names no place is
  no evidence, and `area_exclusion` kept it: 50 open postings, one of them
  among five answers about Kafka. When the field is silent the title is read,
  and only for a place abroad. This is the one rule (§15), so the feed and the
  scoring gate read it too.

On the 112 benchmark questions (52 of the 56 postings still open) the right
posting was in the five shown for 39 natural questions against 38, and for 2
paraphrased against 2.

Seen and left alone:

- **The employer's own repeats take places among the five.** Roku lists
  "Software Engineer" in San Jose three times, as three requisitions. §25
  leaves them as rows. Owner decision 2026-11-19: collapse exact repeats in
  assistant presentation, with the newest representative, listing count and locations.
- **"jobs at ZEIT" says there are none.** The row was set aside for Vercel's
  board (§25) and the assistant does not follow that to Vercel.
- **The picker offers providers that are not set up.** Anthropic has no key
  and `ollama_cloud` answered 402. Both fail with the provider's reason.
- **Qwen3 volunteered a list of "skills not on the résumé"** under a question
  about roles with AI in the title. The question is not a gap question and
  the context held no gap section: the model's own framing of a requirements
  excerpt.

Found by the pull request, not by this check: a secret scanner failed #125 on
one line of `tests/test_data_api_builder.py`, the expected output of the
connection-string builder, with a made-up username and password written out
as one string. The test assembles them now, and this paragraph does not quote
the line, since the scanner reads prose as well.

## §27: what the model is handed, and what the reply says for itself

What the model is handed, and what the reply says for itself:

- **The gap table's heading says what it was counted over**, with the two
  larger numbers it is not a count of. Prompt `assistant.system` is **v6**:
  this and §14's conversation memory were written as two v5s, and the merge
  is the version that carries both paragraphs.
- **Under each posting, how it asks for a skill the question named**
  (`matching/evidence.py`): required, preferred, named under no heading, or
  one of several options, with the posting's own line. Of the five shown for
  "Which jobs use Kafka?" one requires it.
- **`grounded` says context was supplied, not that the answer was checked.**
  `unsupported_citations` is the one check made, and the `postings_*` counts
  keep five numbers apart. A cited label that exists is not a supported
  claim.
- **A local model that fails says which way**: `ModelUnreachable`,
  `ModelMissing`, `ModelTimedOut`. None of them falls back.

### Two things the merge with `main` left between its halves

Found on 2026-10-12 by reading #140 after it landed. Each half was right
where it was written. The fault was at the join, and no test spanned it.

Added to the root file's §27 on `main` after these notes were moved; the
other of the two is in `.claude/rules/assistant-search.md`.

- **A posting read again from an earlier answer was supplied.** #136 gives
  the model the postings its earlier answers cited, labelled after the ones
  found now. The citation check knew only the ones found now, so "the one
  from before [P6]" was reported as a source the model made up, and the dock
  said so under the answer. `unsupported_citations` and `postings_supplied`
  count both. `tests/test_chat_grounding.py`.

### Explicit required-skill answers

A single-skill requirement question uses the shared skill vocabulary across
all matching postings before choosing examples. Counts keep direct demands,
alternatives, preferences, mentions and unread sources separate. The shared
facts renderer answers on both routes without a provider. Its level, area,
place and coverage notices also apply to these counts.

Selected stale requirements are refreshed from their source descriptions in
memory. No request backfills stored postings. Missing source text remains
unknown. Extractor v3 reads Essential headings and preserves alternatives
before quote truncation; a direct requirement can supersede an alternative.

### Remote counts retain their predicate

`postings_work_mode` records an applied remote constraint. The prompt, typed
count scopes and facts renderer repeat it, including mode-only searches that
name no company. Plain and streaming count answers use the same renderer.

### A count is answered in code, later in a chat too (2026-12-24)

"how many posting on AI Engineer" was answered in code as a first question and
sent to the model as a second one, which came back as eight raw source blocks:
the direct path was closed to any chat with an earlier turn.
`chat_facts.is_self_contained_count` reads the question's own words. One that
names its jobs is counted in code with no model call, history or not; one that
points back ("how many of those", "how many are in Texas?") keeps its path.
The exact title's own count leads, the related titles follow, and coverage
comes last. The dashboard folds "Source text" blocks under one control; the
reply and what is copied are unchanged.

### Ratios, comparisons and rankings are counted too (2026-12-24)

Owner: the chat should answer "mostly all questions" the way it answers a
count. `packages/matching/stat_question.py` reads a question into a typed plan
(`stat_plan.py`; two counts in one question in `two_counts.py`) of `StatsRequest`s, `posting_stats` counts it, `chat_stats.py` words it: ratios,
shares, "compare", "which companies have the most", breakdowns, first seen this
week, pay, best paid, required skills, and a follow-up on any of them.

- **A question is read whole or not at all.** A word the parser does not know
  means no plan and today's path, never a near match.
- **A follow-up reads the owner's previous question, never an earlier answer.**
- **The counter and the chat use the same facts.** `posting_stats` had dropped
  the board's country, state and remote fields and counted 263 where the chat
  counted 264.
- "ML engineer" and "machine learning engineer" are one title
  (`roles.full_title`).
- "How many jobs did I apply to" is about the owner's applications. It had been
  answered with every open posting.
- Pay reads only a yearly USD range the posting lists, and says how many do.
  §2.2 still refuses the owner's own salary.

### The chat's own model reads a count the rules cannot (2026-12-24)

Owner: paraphrased questions are read by Qwen4 inside the harness. Rules alone
had 23 of 91 sealed questions right. The rules still go first, and an ordinary
count calls no model. For the rest, `count_reading.py` asks the model the chat is
set to, never another, to fill a form (`packages/matching/question_form.py`).

- **The model reads and never counts.** `form_check.py` holds the form to the
  owner's words and to the names in the database: a value they did not say, or a
  known title, place or employer the form left out, is told back once and then not
  counted. The reply says a model read the question.
- **Only questions are sent**, none that `chat_history.remember` holds back, and
  no posting, count or application.
- **With no model the rules' reply stands**, which names what was not read.
- **"How many" that nobody could read is refused, not guessed.** The reply starts
  "I did not count" and names the words it could not read
  (`chat_stats.answer_stat_question`). It never goes on to an answer written
  from a few search results.
- **A question that names its own jobs is read alone** (`leans_back`), so an
  earlier filter cannot narrow it.
- **The owner's applications are a status the model picks** from a fixed list
  (`own_count_of`). One that also names a job or an employer goes to the fuller
  path, which has the list.

`tests/test_count_reading.py`. Score a change on questions it was not written
for: rules tuned on 91 questions had all of those right.

### Posting answers select evidence before display

When no deterministic answer applies, a posting question can ask the selected
provider only for allowed source IDs. The response must be one strict JSON
object. Extra keys, duplicate or unknown IDs, trailing prose and oversized
responses fail closed. The server copies source excerpts inside fences and
renders count, scope and omission notices itself. It does not treat a valid ID
as proof of relevance. Invalid output or abstention shows a conservative
evidence fallback without another provider call.

**Then a sentence on each chosen job, from Kaggle only** (owner, 2027-01-01).
"Find two machine learning engineer jobs in California and say in one sentence
each what they need" took 30 s and returned the counts and eight raw excerpts.
`chat_prose.py` asks the same provider once more, with the question and the
chosen jobs' own text. What has to hold:

- Code prints the title, company and citation. The model writes only
  `{"id", "says"}`, as strict JSON; any other shape leaves the excerpts, as before.
- Each sentence is checked against its own job: every number, tool and name has
  to be in that text, nothing preferred may become required, no one of several
  choices may become the only one, and a "not needed" stays one
  (`why_unsupported`). A job whose sentence fails is named without one. It is
  a check on facts, not proof of a good summary.
- The model is told which tools are only preferred or examples (`_softer`),
  because two of the first three sentences it wrote got that wrong.
- A long posting is cut by line, not by position: lines naming what was asked,
  then the requirements, then the start (`relevant_part`).
- The number asked for ("find two", "top 5") caps the choice in code
  (`answer_shape.asked_number`), and the reply says when fewer fit.
- A question that asks for words about each job (`asks_for_words`) is neither
  listed in code nor refused as an unreadable count. A count still is a count.
- A graph answer stays in code's words, and `CHAT_KAGGLE_PROSE=false` turns
  the sentences off. Ollama and other providers never write them.

The counts go under "Search details:", which the chat page folds away with the
source text (`lib/reply-blocks.ts`). `tests/test_kaggle_prose.py`,
`tests/test_chat_short_answers.py`, `tests/test_answer_shape.py`.

**The fallback cites nothing** (2026-12-14). It shows the closest eight
excerpts under "No answer to the requested task was established", and they
used to be marked cited, so an abstention read as eight citations of postings
the model had just said do not answer. On the 50-question A1 benchmark
(Kaggle Qwen4, 2026-12-14) 8 answers took the fallback and all 8 failed. Seven
had no right posting: #1, #2, #6, #133 and #256, whose postings had closed, and
#464 and #467, which are not about the database. The model had said "none" on
each, and each was scored as citing wrong postings. Rescored from the same
replies with the fallback uncited, main goes from 38 to 45 of 50 with no model
call added; the eighth, #254, has a right posting the search did not find. Only
a validated selection marks a source cited now. The fallback's excerpts stay
listed, and their text names the source in plain words ("Source text from P1,
not cited"), so the text and the metadata agree: the first version cleared the
metadata and left "[P1]" in the text, which codex-1's independent check found.
A graph's relationships are computed from the owner's skill graph, not
retrieved, and keep main's fallback, cited, with their gap drill-downs.
`test_only_a_selected_posting_is_cited`,
`test_a_graph_abstention_keeps_showing_its_computed_relationships`.

Plain and streaming routes call the same selection function. The streaming
route sends no partial model selection or factual prose; validation finishes
before its closing reply. Provider failures retain the existing error and
no-fallback behavior.

Selection context contains postings and their computed evidence notices,
including freshly reread earlier postings. It excludes mailbox, application,
resume and prior model-written prose. Context packing budgets this exact
prompt; removed excerpts disappear from both the allowed catalogue and quote
fallback. The response's citation metadata comes from validated source labels,
not citation-like text inside source quotes.

**The selection protocol is its own prompt** (2026-11-02): `assistant.selection` v1,
sent only by `selected_reply`; `assistant.system` is v10 without it. In v9 the
protocol was a paragraph of the one prompt every question was sent with, and said
it took precedence over the answer format: the Kaggle Qwen models answered "Have I
had any replies?" and a skills-gap question with `{"ids": []}`, and the dock sent
those back as history. An ordinary answer that is only `{"ids": [...]}` is now
refused on both routes (`selection_instead_of_answer`), and an earlier one is not
remembered. `tests/test_chat_selection_prompt_split.py`.

Application, recruiter-mail, rate and skill-gap conversations retain their
existing paths. The selection protocol does not establish semantic accuracy;
manual source review and useful-answer coverage remain evaluation requirements.

### Qwen query model lifetime and search notices (2026-11-02)

With `CHAT_QWEN_SEARCH` on, `prepare` asks retrieval to release its question
embedder (`keep_alive="0"`) before an Ollama chat answer needs the memory.
Kaggle and other explicitly selected remote answer providers leave the local
query embedder warm. The query itself stays local regardless of answer provider.
With the setting off the original retrieve call is retained.

A query embedding failure is a search limitation, never an answer-provider
fallback. The context names the keyword search and its reason; `reply_for`
also prefixes the finished reply with that notice so fixed, selection and
streamed answers cannot silently lose it. Qwen and uncovered lexical coverage
are separate counts in the postings context. Provider privacy, recruiter-mail
consent and citation/evidence selection rules remain unchanged.

Switching from a remote search to a local **non-search** question also releases
any warm query model: `query_vectors.unload_embedder` inspects Ollama first and
releases only the configured query model, never loading an absent one. This
runs only when a local model answer is needed; computed answers still work
with Ollama down. Its regression failed before the lifetime check was added.


### Review correction: one release, no release error replacing an answer (2026-11-02)

Retrieval keeps the query embedder warm across a question's embeddings and
releases it once afterward for local chat. Discovery now needs just one Qwen
embedding; mixed mode uses lexical ranking for keywords. If a
local non-search answer follows a remote search, `prepare` still releases the
warm query model. Both paths use `chunk_search.release_embedder`: failure logs
`query_embedder_release_failed` and continues. An unavailable daemon reaches
the provider's established `ollama serve` remedy, not a release ApiError.
Remote answers retain the configured keep-alive. Tests use fake embeddings,
a fake down provider and a fake release; no Ollama or network is contacted.

## The live interview (2026-12-15)

`/interview/live` is `routers/interview_live.py`, `interview_live_audio.py`
and `interview_live_review.py`. The engine is `packages/interview/live/`.
Rules a later change could quietly undo, each held by a test:

- **No answer reaches Kaggle during an interview** (owner, 2026-12-15).
  Follow-ups come from the local templates. With `remote_ai`, the posting's
  questions at start are the one call (`test_interview_live_remote.py`).
- **A review sends only the answers the owner ticked, as the owner saw them.**
  `GET …/review/preview` builds each answer's exact user prompt and never
  builds a provider: `review.outbound` masks the answer and question values
  (never the prompt's keys, review 66: a contact named "Jordan Answer") with
  the wrapper's own function and readable labels (`review.ShownRedactor`),
  cuts at a word's end, and masks again until masking each value changes
  nothing. The `revision` fingerprints the serialized prompt. `POST …/review`
  reads the contacts once, under the session lock: that snapshot masks every
  answer, and it refuses, before any provider exists, an id that is not an
  answer of the session, a repeated id, and a revision that is not what it
  would send now (review 53: an edit after the preview was sent unseen;
  review 59: a contact added since). It then sends each prompt unchanged
  through the wrapper in check mode against the same snapshot
  (`protect_provider(..., snapshot=contacts)`), which reads none, checks every
  prompt's values before the first is sent, and refuses where it would mask.
  A contact added while the calls run does not change them (the lead's
  decision, review 66: the owner approved those strings); the next preview
  masks it. Cutting before masking settles, a second contact read, or sending
  without check mode, lets the notebook receive text the owner never saw. `protected.flag_reason` only pre-unticks: it is a filter,
  not a gate, so a ticked flagged answer is sent. Making it a gate again, or
  sending the preview's candidates instead of the ticked ids, breaks the
  owner's decision (`test_interview_live_review.py`). A note is a category, a
  status and a vetted phrase: the reply has no `evidence` field, and a note
  carrying one is refused (review 59: a quote of a pay sentence slipped past
  every filter). It is checked again whenever it is read back
  (`vetted.read_back` in `store.notes_of`, and `_cached_report`): an older
  build stored an excerpt after the phrase, so a model note keeps its phrase
  and nothing after it, and a cached report whose notes change is rebuilt
  (review 66, `test_interview_live_review_read_back.py`). The answer is
  `reviewed` in `ReviewResult` only with a stored note
  (`test_interview_live_review_payload.py`).
- **A posting question has its own validator** (`allowed_posting_question`):
  four fixed shapes, nothing about the candidate's past, no doubt about §2.2.
  The follow-up validator lets "the team you led" refer back to an answer;
  a posting question has no answer to refer to (review 53).
- **The review router is included before `interview_live`.** Its
  `POST /sessions/{id}/{action}` matches `/review` too and refuses it as an
  action (`test_the_review_route_is_reached_before_the_session_actions`).
- **A review's notes live on the answer's turn**, so the rebuilt report keeps
  them and a correction drops only that answer's (`correct_turn` keeps
  measured notes only).
- **Readiness never contacts Kaggle.** `GET /interview/live/readiness` reads
  the local connection file and says `unchecked`. A `health()` call there
  reaches the notebook every time the screen opens, before any consent
  (`test_readiness_with_kaggle_configured_never_builds_a_provider`).
- **Expiry is one predicate, read in the guard.**
  `interview_live_guard.EXPIRED` decides when a session is over, and the audio
  guard refuses an expired session even before a request has settled it. Each
  route needs its own guard: audio refuses on expiry, finalize keeps the
  deadline answer, and `next` settles before refusing. Sharing one guard
  across them broke one of these each time (`tests/test_interview_live_races.py`).
- **A stopped session holds no audio** (retention audit, brief 60). The
  transcriber cannot list a session's answers, so
  `routers/interview_live_buffers.py` remembers every answer id the audio
  route admitted. Pause, finish, expiry (every settle, the history list's
  included), delete, and an upload the guard refuses as not active each
  discard all of them through `discard`, after the commit. An unknown session
  is refused without a close: closing a made-up id records it, and enough of
  them push live sessions out of the registry (brief 64). An upload reads the session's epoch
  before the guard reads the table (`arrival` is listed first among the audio
  router's dependencies) and is admitted only after its body arrives, if no
  close moved the epoch meanwhile. Moving `arrival` after the guard, or
  admitting before the body is read, lets an upload that passed the guard
  before a delete start a buffer after it. A decoder failure in finalize still
  keeps the audio while the session is active (the contract's bounded retry);
  the idle sweeper stays as the backstop (`test_interview_live_retention.py`).
- **A database failure on a route that saves an answer, a checkpoint or a
  report never reaches the server's traceback.** `database_failures`
  (`routers/interview_live_failures.py`) turns any `SQLAlchemyError` but
  `IntegrityError` into `internal_error` ("nothing was saved") raised `from
  None`, and logs the exception's class and the ids. Without it the generic
  handler re-raised, and uvicorn printed the INSERT's `[parameters: ...]`:
  the spoken answer. It is listed first among a route's dependencies, so a
  session check that fails in the database is mapped too; the audio routes
  carry it for their check (brief 64). A new route that writes a turn or a
  report joins the list in `test_every_route_that_saves_an_answer_checkpoint_or_report_maps_database_errors`.
