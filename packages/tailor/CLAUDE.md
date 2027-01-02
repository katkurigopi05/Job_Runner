# Notes on résumé tailoring

Moved here from the root `CLAUDE.md` on 2026-10-11, word for word, so they
load only when work touches this directory. "§N" below is a section of
the root file, which keeps every heading and says where each section went.

## From §7: LLM provider abstraction

### Comparing two models on one posting

`/review` has a **Compare models** panel: it tailors the same posting with the
local model and with the cloud one and shows both, each with its rewrite count,
its guard-refusal count, and a button that makes it the document to upload.

It exists because §7 made the provider settable without making it *decidable*.
Answering "is the cloud one better for this résumé and this job" meant editing
`.env`, re-running, and holding the first result in your head.

Three properties are load-bearing:

- **On demand.** Each remote side is another §2.8 upload of the owner's résumé.
  Running both on every application would double that on every application,
  including the ones rejected at review. The tailoring cache is consulted per
  provider, so comparing a posting twice sends nothing.
- **Both sides are guard-checked before either is shown.** A comparison offers
  each column as something the owner may choose and send. An unvetted draft
  presented that way is a fabricated bullet with a button under it. The refusal
  counts are shown per side — a model that keeps trying to invent should not
  look identical to one that does not.
- **A side that cannot run is a reported column, not a missing one.** No key,
  spent allowance, Ollama not started: each becomes a candidate carrying the
  reason. A comparison silently missing half of itself reads as a verdict on the
  half that is there. `CannotCompare` is separate and covers the case where
  there was never anything to compare — no base résumé, no posting text —
  because a precondition is not a model outcome.

Selecting is restricted server-side to the two versions actually compared. This
sets the file an employer receives, and "any résumé id this candidate owns" is a
wider door than the screen needs.

**It did not always set that file.** Selecting wrote `tailored_resume_id` and
approving then re-entered `_tailor`, which reattached the default provider's
cached document over it — so the column the owner picked was shown here and the
other one was sent. The choice is pinned now; see §15, *The owner's choice at
review was discarded on the way to the employer*.

**The remote side is nameable per comparison.** `cloud` on the compare request
picks it for that run only; omitted, it is whatever real tailoring would use.

This exists because the default could not answer the question for OpenRouter.
§7 keeps `openrouter` out of `QUALITY_ORDER`, so the only way to make it the
cloud column was `LLM_TASK_TAILOR=openrouter` — which also redirects every real
tailoring call. The owner had to *adopt* a provider in order to evaluate it,
which is the friction this panel exists to remove, pointing the wrong way: the
provider hardest to name is the one whose output most deserves a look first.

It is not a back door into §7. Only a provider with a key configured may be
named, so pasting a key is still what makes a route reachable at all; nothing
routes to OpenRouter by default; and naming one here moves no setting, so the
next application tailors exactly as it did before. That is the same shape as
§14's per-question provider choice in `/chat`. The picker states where the
résumé goes for each option, and says outright that OpenRouter forwards to an
upstream it cannot name — §2.8 permits this upload, it does not excuse making
the recipient invisible at the moment of choosing.

**A provider that never answered is not a guard refusal.** Found on the first
real local-vs-cloud run. `tailor_bullet` keeps the original line for either
reason and set `rejected_reason` for both, so `summarize` counted them
together — and the comparison rendered "1 refused by the guard" for a model
that had returned a 404 and never written a word. On a screen whose entire
purpose is judging two models against each other, that is the wrong verdict
about the wrong subject: "the guard refused this" describes what a model tried
to write, and a transport error describes the network. `provider_failures` is
counted and displayed separately, and the column says so.

Tuning any of these against the guard's own pass rate is the trap in
`docs/REFERENCE.md` §3.6: it optimises the one referee we control, and a
rewrite can satisfy the guard while reading worse. Change one only with a
second measure reported beside it.

## From §15: What the gates do and do not prove

### Reusing posting analysis for project selection

On 2026-11-27, reusing a posting's terms and parsed requirements per project
brought median project preview time from 307 ms to 17 ms and batch project
filtering from 238 ms to 16 ms across 120 live postings. Bounded token
memoization brought a single `job_terms` call from 1.61 ms to 0.57 ms on average
across 3,002 postings. Keep the cached terms and requirements immutable and
return fresh lists and dicts to callers. Preserve ties in first-seen order and
the original phrase substring matches, including matches inside compounds.

### The ATS score was reading the sales pitch

Found by running the guard and the ATS scorer over a rewritten résumé against
the real crawled postings in `tests/fixtures/golden/`, which is the first time
either had been pointed at one.

§7 makes the ATS keyword score the *independent second measure* — the referee
that is not the fabrication guard's own pass rate. On the Palantir Forward
Deployed Software Engineer posting it was measuring nothing. `job_terms` ranks
by frequency and keeps forty; in 5,912 characters of narrative, `Python`,
`Java`, `C++` and `TypeScript/JavaScript` appear exactly once each in a single
line naming the stack, while `world`, `problems`, `believe` and the company's
own name recur throughout. The top forty held every one of the latter and none
of the former, so a tailored résumé was being scored against a vocabulary
containing no skills at all — and the rewrite's measured gain was, correctly
and uselessly, zero.

The fix is in `ats._requirements_text`, which cuts to the posting's own
requirements section before the terms are counted. Across the twelve golden
postings, prose terms fell from **17% to 8%** of the vocabulary and the term
count *rose* (372 → 419): it is finding more real terms, not merely filtering.
On the worst posting it went 43% → 8%. One posting got worse (6% → 11%), which
is recorded rather than averaged away.

Two things about where the fix lives:

- **On the measurement side only.** `job_terms` output is also
  `TermReport.missing`, which `rewrite.vet` treats as vocabulary a rewrite may
  not borrow. Narrowing *that* removes words the model may then introduce
  unchallenged, so the guard rail is untouched and only the scorer's view of
  the posting changed. `ats.py` already drew that line; this stays behind it.
- **Headings rather than a technology list.** Ranking known technologies above
  prose was tried first and is worse twice over: a second skill vocabulary
  drifts against the alias table, and no list recognizes the skill it has not
  heard of — which is the term a posting is most worth reading for. All twelve
  golden postings carry a requirements heading. A posting without one falls
  back to being read whole, exactly as before.

### A Skills list moved technologies between employers

The same session, the same method. §2.1 says a rewrite may inject keywords
"already supported by that résumé entry **or a shared source section**", and it
separately forbids borrowing one entry's skill onto another. A Skills list makes
those two clauses contradict each other, and the second one was losing: every
technology named in Skills was indexed as shared, so it supported a claim on
*any* employer.

Scoped to an employer that never touched it, `Built Python services on
Kubernetes` passed while the Skills section existed and was correctly refused
when that section was deleted. Same claim, same scope, opposite verdicts,
decided by an unrelated part of the document.

`SourceCorpus.supports` now withdraws a shared token when some entry claims it.
The three cases, which are the whole design:

- **In this entry** — supported, as before.
- **In Skills only, claimed by no entry** — supported anywhere if it is a field
  or a way of working. A product is not, since 2026-12-24 (owner): on ten real
  postings the rewriter put Snowflake on two projects that never used it.
  `listed.py` says which is which: `skill_vocab.GENERAL` for the skills it
  knows, and for the rest a listed name the rewrite writes with a capital
  inside the line. A product the owner did use has to be written under that
  entry, or its repository linked, before a rewrite may say it.
- **In Skills *and* in another entry** — refused here. The résumé has already
  said where it belongs, and "the owner knows this" is not "the owner did this
  here".

On a two-job fixture it withdraws 13 of 34 shared tokens — the technologies —
and leaves 21, being contact details, education, and the skills the résumé
never attributed to anything. The full suite including Gate 3 passes unchanged,
so this refuses claims that were wrong rather than claims that were working.

### Phase 3 scope Gate 3 does not cover

§9 Phase 3 lists two things beyond what Gate 3 tests. Both are now built, and
both stay recorded here rather than being deleted: the gate still does not
cover either, so "Gate 3 passes" continues to mean less than "Phase 3 works".

- **Cover letter.** ~~Nothing calls it.~~ Wired. `apps/worker/apply_job.py::_cover_letter`
  writes one, `Application.cover_letter_ref` is written, and
  `tests/test_apply_cover_letter.py` asserts the wiring the module's own tests
  could not: that the letter is written *before* `adapter.fill`, and that it
  reaches the field. `tests/test_greenhouse.py` types it into the real fixture
  textarea, because a letter written, vetted, stored and then not typed is the
  same defect as the résumé that was never uploaded.

  Three things are deliberate. **The form is read first** — the questions
  decide whether a letter is written at all, because most postings never ask
  for one and a provider call for a field that does not exist buys nothing.
  **A refusal is recorded, not swallowed** — the guard offers no fallback
  here, so `review_json["cover_letter"]` carries the reason; a form that asked
  and got nothing otherwise looks identical to a form that never asked, and
  writing it by hand is the owner's call. **A resumed run reuses the stored
  letter** rather than writing a second one: any real provider returns
  different prose the second time, and the owner approved a specific letter.

  Wiring it surfaced a defect in the module that no test could see from
  inside. `cover.py` strips the greeting before sifting — `_GREETING` exists
  precisely so "Dear Hiring Manager," stops being read as a claim about a
  `Manager` — and then `write` joined it back on before calling `vet`, which
  runs the guard over the whole letter again. So the strip was undone one line
  later and the refusal came back. Every test in `test_cover_letter.py` built
  letters with no greeting, so all of them passed while the most common
  opening a model produces was refused on its first four words. `vet` now
  strips the addressing itself, which covers both callers. §2.2 and the length
  bound still judge the whole letter: the scaffolding is exempt from tracing
  to the résumé, not from the salary rule.
- **Caching of tailored versions.** Built — `packages/tailor/cache.py`. The
  condition it was waiting for arrived: `LLM_PROVIDER=gemini` with a key set,
  and tailoring text now leaves the machine. Keyed on the source résumé, the
  posting's `content_hash`, `TAILOR_SYSTEM.digest`, the attached project ids,
  and the provider and model — everything that changes the output, because a
  cache keyed on less serves a résumé written for a different job and nothing
  about it looks wrong. A posting with no `content_hash` is not cached at all
  rather than keyed on something weaker.

  Worth being honest about how much it currently saves: **very little.** With
  one profile, no two postings sharing a `content_hash`, `pending()` already
  skipping tailored matches, and `_prepared_resume` already reusing within an
  apply, there is no live path that re-tailors the same posting. It is
  insurance for when there are several profiles, and for a re-run after a
  partial failure.

  The measured duplication is somewhere else. The audit trail's heaviest day —
  204 uploads against a ceiling of 200 — carried only **69 distinct payloads**,
  and 189 of the 204 were `tailor.system`, and none of it persisted. That is
  `packages/tailor/evaluate.py`, an offline harness with no session, re-run
  over the same fixtures. This cache does not touch it and should not; a cache
  there is the follow-up that matches the evidence.

  This paragraph used to reach that conclusion by way of "the database holds
  one résumé and no tailored ones", which is no longer true: on **2026-09-12**
  it holds **6 résumés — 2 base, 4 tailored** — against 1 profile and 1
  candidate. The conclusion is unaffected, because what makes the cache
  near-useless today is the one profile and no two postings sharing a
  `content_hash`, not the row count. The sentence is corrected rather than left
  to be believed.

Gate 3 passed without either of them for as long as neither existed, because
it tests fabrication and the PDF round trip — the part with consequences — and
it still does not test either now that both are built. The cover letter has
its own tests rather than a gate. Recorded here so a green Gate 3 is not read
as more than it checks.

### Editing the résumé on the review screen

The review screen showed the attached document and could not change it. A
tailored bullet that read wrong left two options — reject the application, or
send it anyway — and editing the base on the résumés page did not help, because
a résumé already tailored for this posting is not the base.

`POST /applications/{id}/resume/edit` is the smaller path, and
`packages/tailor/revise.py` is the reason it is not a second implementation:
both edit routes render the PDF, rebuild `raw_lines`, and version rather than
mutate through one function. A second copy of that sequence is how one of them
ends up storing `parsed_json` with no file — invisible until an employer
receives the old PDF.

**Scoped to the application, and that is the whole design.** The edit lands on
`tailored_resume_id`; the profile's base moves only if the owner ticks the box.
On this screen the subject is one employer, and a résumé written for one posting
is a poor starting point for the next — adopting it silently would make every
future application inherit this job's phrasing from a screen that never
mentioned them. `ApplicationResumeEdit.adopt` defaults to `False` for that
reason, and is a separate schema from `ResumeEdit` precisely so the two
defaults can disagree.

Parked only. A `running` application is mid-fill in a browser and a `submitted`
one has already sent its file; editing either changes a screen without changing
anything an employer sees.

The guard is not applied to the owner's own edit, and that is deliberate — the
same reasoning `packages/tailor/edit.py` already records. §2.1 constrains the
*model*, not the owner writing their own history. `raw_lines` is rebuilt so a
fact the owner adds is source text for the next tailoring pass, rather than
something the guard refuses on their behalf.

**Over MCP the author is a model, so there the guard runs.** `edit.py`'s
reasoning turns on who is typing, and a tool call inverts that: an unguarded
résumé write handed to an assistant is exactly the door §2.1 closes — it would
let a model put an employer, a credential or a metric onto a document going to
a real employer under the owner's name, checked by nothing.

The API cannot tell a person from a model, so the caller declares it:
`ApplicationResumeEdit.guard`, off for the dashboard, and sent `true` by
`apps/mcp/server.py` with no parameter that could say otherwise. A settable
guard would be an opt-out from a non-negotiable by argument, which is the same
shape as the `.env` opt-out §7 refuses; `test_the_tool_cannot_turn_the_guard_off`
holds the tool's schema to it.

Only *added* lines are checked. The guard is strict enough that some genuine
source text does not survive a round trip, so re-judging carried-over lines
would refuse edits that changed nothing. The check is document-wide rather than
scoped to one employer's entry — an added line has no entry to be scoped
against yet — so cross-entry borrowing is not caught on this path and callers
should not assume it is. `packages/tailor/revise.py::guard_edit` says so at the
point it matters.

A refusal is not a verdict on the fact. If the owner says it is true, the answer
is for them to type it on `/review`, where the edit is theirs — not for an
assistant to reword it past the check. Both the tool docstring and
`docs/USAGE.md` say that, because it is the one place this design could
otherwise push a model toward laundering a claim.

`GET /applications/{id}/resume` exists for the same reason `revise.py` does:
"which résumé is attached" now has three readers — the review screen, the MCP
tools, and the uploader — and a client working it out for itself is how a screen
ends up describing a document other than the one being sent.

### What the first real comparison showed about the tailorer

The compare panel's first live run — llama3.1 against openrouter, on a real
Cloudflare posting, both sides answering with zero provider failures — reported
ollama 11 rewrites against 25 guard refusals, and openrouter 12 against 1. Read
straight, openrouter won decisively. The content said otherwise, and three
defects behind that reading are now fixed.

**A skills line is a list however long it runs.** `classify` consulted
`_is_list` only *after* the length fallback, so `Languages  Python, TypeScript,
Rust, C, C++, Java, ...` was nineteen words and therefore "prose". It went to
the model, which returned `Using tools, I have experience with Python and
GitHub Actions.` — a list rewritten as a sentence, naming fewer things than it
started with. Two of them also carry a category label, which hid them from the
plain comma test as well: splitting `Data, DevOps & Tools  Qdrant (Vector DB),
Docker, ...` on commas puts the label and the first entry in one long fragment.
`_is_labelled_list` splits at the column gap first.

Moving the list test ahead of the length test is only safe because the verb
test already ran, and because `_is_list` now requires no terminal full stop —
otherwise a real bullet built from short clauses would be filed as a stack and
silently skipped, which CLAUDE.md already records as the harder failure to
notice. On the owner's résumé this took the lines sent to the model from 37 to
16, and every one of the 16 is prose.

**A rewrite nobody can see was being counted as a rewrite.** `changed` was
`candidate.strip() != bullet.strip()`, so a colon added to `Core CS  Data
Structures` and two spaces removed from `Cloud Data Warehousing & BI Analytics
[GitHub]` both counted. Three of openrouter's reported 12 were of that kind;
nine were real. `is_substantive` compares the lines with punctuation dropped and
spacing collapsed, and a cosmetic answer now keeps the source line so the
document and the count agree. Case is deliberately *not* folded — a model
lowercasing a technology name has changed something worth showing.

**Deleting a true thing is not fabrication, and nothing was checking for it.**
Every test in `guard.py` reads the output and asks whether it says something the
source does not; none reads what is missing. Both models dropped
`(Pillow/Tkinter)` from the same bullet and neither was refused, so the résumé
came out of tailoring with fewer of the keywords an ATS scans for.
`packages/tailor/technologies.py` reads the technologies the résumé lists for
itself — the skills section and the stack line under each project — and `vet`
refuses a rewrite that drops one.

Scoped to *listed* technologies rather than to names, because
`extract_entities` reads `Filtered`, `Provisioned` and `Designing` as proper
nouns and rejecting every dropped one would refuse the re-emphasis §2.1 permits.
Presence is decided through the alias table, so expanding `CI` to `continuous
integration` keeps the term — that is a rename, not a deletion. A flat corpus
has no inventory and disables the check rather than guessing one.

**What none of this fixes.** Both models still write worse bullets than the
source in places — openrouter inserted `using forecasting and clustering tools`
into a Tableau line and turned `vector retrieval pipeline` into `vector
retrieval data pipeline`. The refusal count measures how hard a model pushed
against the guard, not whether the résumé got better, and tuning against it is
the trap `docs/REFERENCE.md` §3.6 names. These three changes make the counts
mean what the screen says they mean; they do not make either model good.

## A rewrite that dropped a number

Added 2026-10-13, after the notes above were moved here. The owner asked for
one résumé tailored for one posting with the scores before and after. Eight
rewrites were accepted, no keyword was gained, the recruiter score fell from
57% to 51%, and two of the eight had lost figures: a model's test score and
the span of its data from one bullet, a count from another. *Deleting a true
thing is not fabrication* had been closed for technologies (above) and not
for numbers.

`packages/tailor/figures.py` reads the figures a bullet states, and
`rewrite.vet` refuses a rewrite that leaves one out or alters it. What a
later change could quietly undo (`tests/test_figures_not_dropped.py`):

- **It runs last.** Every rewrite refused before it existed is refused for
  the reason it always was; this only refuses what used to be accepted. A
  rewrite that drops a technology and a number is still "drops 'pytest'".
- **A value, not a spelling.** `1,000`, `1000` and `1k` are one figure, and
  so are `30%` and `30 percent`, `12 million` and `12M`. `30%` and `30` are
  two: the fabrication guard strips the sign and reads both as 30, so this is
  the only check that sees that change.
- **A year is not a figure.** The guard reads a bare 19xx or 20xx as a year,
  and this reads it the same way unless the text marks a count (`2,000`,
  `2000+`, `over 2000`, `2000 requests per second`). A bare `2000 requests`
  reads as a year. Phone numbers, addresses, links and page numbers are
  masked; a digit inside a name (`EC2`, `GPT-4`) is the name's.
- **The number is on the result and not in the log.**
  `BulletRewrite.dropped_figures` and `rejected_reason` name it;
  `tailor_rejected` logs a count (§10).

Measured on the rewrites already stored in the owner's résumés, as the
second measure §7 asks for: of 16 rewrites three other models had written
and the old guard accepted, it refuses none; of the eight in the run that
prompted it, it refuses the two that lost figures.

Seen and left alone, because both fail towards the résumé's own bullet: the
recombination check refuses `1000 billing records` for `1,000 billing
records`, and the fabrication guard refuses `1k` as a number the source does
not have. Not covered: a unit written apart from its number (`30 ms` to
`30 seconds`), a number the source wrote as a word, and a résumé edit made
over MCP, where `revise.guard_edit` reads only the lines that were added.

## Revising only where a term can be gained, and reading the PDF back

Added 2026-10-13, at the owner's asking, from their fork of `ai-job-search`
(`.claude/commands/apply.md`, step 5d): sort a posting's keywords against
the CV four ways, then check them against the PDF's extracted text. A model
does the sorting there. Here it is computed.

Why it was worth building. Rewriting all sixteen bullets for one posting
gained no keyword, and could not have: `ats.score` counts a term the résumé
backs under any alias, and the guard refuses a term it does not back. Sorted
against that posting with no model called, 13 of its 36 terms are stated, 21
are gaps, and one bullet has anything to gain ("user interface" for the `UI`
it says).

`targeted.py`, `practices.py`, `verify.py`, `scripts/tailor_targeted.py`.
What a later change could quietly undo (`tests/test_targeted_tailoring.py`):

- **No opportunity, no call.** The provider is not built, and the report says
  "no supported keyword gain available".
- **Only the bullets with evidence are sent**, with their terms and the
  evidence, and not the posting.
- **`rewrite.vet` is unchanged and still decides.** On top of it a targeted
  revision may take no word out of the bullet (`taken_away`), which is what
  holds units, model names and dates, and every posting term the bullet was
  not sent for is off limits to it. So a term goes only where its evidence
  is, and a side project's tool does not become an employer's claim.
- **One repair, then the bullet is the résumé's own.**
- **Nothing is attached, cached or selected.** The script publishes a version
  with no key and touches no match and no application.
- **Like is compared with like.** A tailored résumé's `raw_lines` are still
  the source's (`apply_rewrites`), so `verify.read` scores a copy whose text
  is its sections; and the PDF comparison renders the base with the same
  template instead of reading the owner's uploaded file.

**`practices.py` is a §2.1 decision.** `aliases.py` refuses a tool and its
practice as an alias, and that stands. This is one way, in the bullet that
names the tool, with the tool still in the sentence, and only in the targeted
path: the ordinary rewrite still refuses "automated testing". One row, which
the owner asked for by name. A second row is a decision of the same kind.

Found on the way:

- **`borrowed_terms` missed a term that ended a sentence.** The guard's token
  pattern keeps the full stop, so "…in Python for payments." did not borrow
  "payments". Fixed, in the ordinary path too (`tests/test_keywords.py`).
- **The fabrication guard reads "automated" and "testing" as ordinary
  English.** What refuses the phrase in the ordinary rewrite is the off-limits
  list, and only when the posting's top terms include it.
- **#157 and #158 failed together.** A test that came with #157 held that the
  guard accepts a cut-off bullet that lost its number; #158 refuses it. #158's
  checks had run before #157 merged. The test now uses a fragment that kept
  its number.

Not done, and worth knowing:

- **The scan score falls when a term is gained below the top of the page.**
  It is a share of matched terms, so the report flags it. Nothing at the top
  changed.
- **The term list is noisy.** It is `ats.score`'s own, and for that posting
  it holds "how", "internal" and the company's name. They are gaps and stay
  gaps; one ("how") is "supported" by a GitHub project whose description uses
  the word.
- **A synonym in the skills list only** is reported and not revised: a skills
  line is a list and no model is asked to rewrite one.
- **The ordinary pipeline was not changed here.** Apply and the nightly batch
  rewrote every bullet when this was written. Switching them is a decision
  about what gets attached to an application;
  `docs/TARGETED_TAILORING_INTEGRATION.md` says where that stands.

## The same day's corrections to the targeted revision

Added 2026-10-13, after #159 merged, at the owner's asking.

**pytest evidence is a statement, not a name.** `practices.py` shipped with
thirteen test runners and read the practice into any bullet that named one.
The row is pytest now. `affirmed_in` wants the bullet to say the tool was
used for tests or checks, with nothing near denying it and nothing before it
making it a plan; a list item is not a statement however the line opens
(`Testing: pytest, Playwright` is a bullet to `bullets.classify`). The skills
list is no longer a source. `tests/test_practice_evidence.py`.

**A kept revision keeps the claim's scope.** `brought_in` refuses any word
that is neither the bullet's nor a target's ("across the company" is ordinary
English to the guard), and `stands_beside` wants the practice next to its
tool and not after an "and" or a "not". A third check, that the revision
still affirms the tool's use, was written and removed: nothing could reach it.

**Grammar is no term** (`ats._GRAMMAR`). "how" was one of the posting's 36
"requirements". Over 300 open postings 190 scored terms were closed-class
words. On the measurement side only: `keywords._STOPWORDS` is the guard's.

**Half a word is no support** (`keywords._stands_in`). `_supported` looked
for a term anywhere in the résumé's text, so "user experience" was backed by
the `ux` in "Linux", "RESTful APIs" by "Random Forest" and "code" by
"cross-encoder". This was the guard's input and not only a score: supported
terms are offered to the model as safe and left off the off-limits list. The
full rewrite published as v11 wrote "user experience" into a bullet about a
command-line tool for that reason. v11 is attached to nothing.
`tests/test_keyword_noise.py`.

For that posting the scorer's list went from 36 terms to 35, and the base
résumé backs 12 of them where it had been credited with 15.

Left as found: `C#` is two characters and was never a term; the scorer does
not count "engineers" as backed by "engineer" and the targeted classifier
does; the employer's own name is still a term.

The plan for putting the targeted revision behind apply and the nightly
batch is `docs/TARGETED_TAILORING_INTEGRATION.md`, which also says how much
of it is built.

## The face, and fitting a résumé to its pages

Added 2026-10-18, at the owner's asking, after a look at what Tsenta's app
offers: five faces, a "One page" toggle and justified text. `style.py`;
`tests/test_resume_style.py`.

Two defects it answers. The owner's `v4/tailored.pdf` ran to three pages with
7 lines on the third, and `layout.py` could only report it. And the template
asked for "DejaVu Sans", which this Mac does not have, so every PDF printed in
Helvetica while the stylesheet said otherwise.

What a later change could quietly undo:

- **The default style is the template as it was, character for character.**
  `RESUME_CSS` is `resume_css(ResumeStyle())`, and the test compares it with
  the old literal. Every page-layout fixture counts lines on that document.
  `AssemblyOptions.fit` is off for the same reason: a bare `assemble_pdf` is
  the template. Tailoring, an edit at review and the cover letter take the
  face and fitting from settings (`publish.house_options`).
- **Fitting changes spacing and size, never a word.** Steps in `FIT_STEPS`,
  spacing before type, down to `FIT_FLOOR`: 9.5pt body, 1.2 line spacing,
  0.5in margins. A target the floor cannot reach keeps the ordinary type and
  says so: squeezing to the floor and still running over costs the reader
  and buys nothing. Cutting stays the owner's call, on the review screen.
- **A spill is up to a quarter of a page** (`SPILL_SHARE`), wider than the
  6 lines `layout.py` reports as thin. The `v4` résumé's 7 lines were one
  over that, and one step pulled them back to two pages at 10pt.
- **The gap under a bullet is part of the style.** Fixed at 3pt while
  everything else tightened, it held a bullet-heavy page to 14% more lines
  at the floor, short of a 7-line spill on page 2.
- **Only faces macOS installs are offered.** fontconfig answers Calibri with
  Verdana and Garamond with Times New Roman.
- **A face is checked in the PDF, by letters.** WeasyPrint names an embedded
  font after its family, so Times New Roman arrives as
  `Times-New-Roman,-Bold`. A prefix check written against Georgia passed and
  read Times as not installed on the owner's résumé. The test asks every
  face fontconfig has, with fontconfig as the judge, because asking
  `face_available` would skip exactly when the check is wrong. A face that is
  not embedded falls back to the default face and the note says which one
  was asked for.
- **How a stored résumé was set is recorded** beside `MODE_STAMP`, as
  `STYLE_STAMP`: the face, the sizes and the note. Not yet shown on the
  review screen.

Not taken from Tsenta: justified text (uneven word spacing for no parsing
gain) and its "Aggressive tailoring … may stretch the truth" mode, which is
§2.1's line.

## The compact layout (2026-12-10)

The owner asked for the layout of a résumé prompt nine friends were placed
with: one page, Times New Roman at 8.4pt on 9.4pt leading, 0.55in sides and
0.38in top and bottom, dates flush right, no en or em dashes.
`RESUME_LAYOUT=compact`; `tests/test_resume_compact_layout.py`.

The order is from the owner's newer prompt (2026-12-31) and replaced the first
one, which had Skills above Experience: Header, Summary, Education,
Experience, Projects, Technical Skills, Certifications. The contact line is
city, phone, email, links.

What a later change could quietly undo:

- **It is a second layout, never a change to the template.** The standard
  style is still the old template character for character, and outside
  compact `ResumeStyle` still refuses anything under `READABLE_LIMITS`
  (9.5pt) and a top and bottom margin of its own. Only a style marked
  `compact` goes below.
- **Compact is not squeezed.** Its numbers are the prompt's, already below
  the ordinary floor, so `fit_to_pages` reports a compact spill and how many
  lines would have to go instead of tightening. It ignores
  `RESUME_MAX_PAGES`: it is one page or it says so.
- **Dashes are typography.** `AssemblyOptions.plain_dashes` sets en and em
  dashes as hyphens in the rendered page only. The stored résumé keeps its
  own text, and the guard reads that.
- **Its margins are exact.** The template leaves the body's own 8px margin,
  which put text 6pt inside the page margin; compact zeroes it.
- **No section is dropped.** `COMPACT_SECTIONS` is the prompt's order, then
  every other section in `SECTION_ORDER`'s order.

- **The city is the résumé's own** (`Contact.location`, every layout), read
  from the contact line or typed in the editor, never from the posting: a
  location the owner does not live in is a false fact. It is left out of the
  cover letter's prompt (`cover.source_text`), since `llm.privacy` masks names,
  emails and phones but not a city.
- **A project's address is last on its tools line**: `Python, FastAPI |
  github.com/owner/repository`, set as a link. `bullets.split_address` is the
  one reader of that shape. Without it `classify` called the line a title, and
  the guard, the page cut and the project order each saw a second project
  (`tests/test_resume_city_and_project_links.py`). `project_order.blocks` has its own
  doubt about a link under a title, and until 2026-12-31 it read the address
  as one, so ordering was silently off for every résumé that had addresses.

Not taken from the prompt: fixed bullet counts (padding
to a count invents; cutting to one is the owner's call).

What running it showed: every role base résumé (v32-v41) runs 75 to 86 lines
in compact, against about 61 on a page, so each comes out at two pages with
16 to 28 lines over. The layout cannot fix that, so what goes on the page is
chosen (`one_page.py`, `tests/test_resume_one_page.py`):

- **Nothing is written.** A Skills row is kept or left off whole: the four the
  posting's asked skills fall in most, in the owner's order. A library in
  `PYTHON_LIBRARIES` moves beside a plain "Python" as "Python (pandas,
  NumPy)", spelled as the owner spelled it; never one inside brackets. A
  project is left off whole, the one the posting draws on least first, the
  lowest among equals, never below `MIN_PROJECTS` (2), and then each one
  taken off before the last is tried back in so a large project leaving does
  not strand a page with room. Experience is never cut.
- **What was left off is said**, in the render's note and so in
  `STYLE_STAMP`. The note is not yet on the review screen.
- **What is stored is what was rendered.** `publish_tailored` stores the
  one-page résumé as `parsed_json`, so an edit at review edits the page the
  employer gets; `raw_lines` stay the source's, so the guard's sources do
  not shrink. Only tailoring selects: an edit at review and a Studio draft
  are set compact and left as the owner wrote them, with a spill note.
- **Bold is typography.** `AssemblyOptions.emphasis` bolds the posting's
  asked skills in bullets and the summary, in the résumé's own spelling,
  at most three a line, never inside a hyphenated name ("T-SQL"), never in
  Skills rows or stack lines.
- **The PDF is read back against the page** (`dispatch.hold_to_pdf`), the
  résumé `publish_tailored` stored, and a gained term is held to it only
  where that page says it. Held to the whole résumé, every project left off
  read as lost figures and technologies, and in targeted mode no compact
  document would ever have been attached.
- **A posting with nothing to gain still gets its page.** Apply used to send
  the base résumé when a targeted run had no bullet to revise and no project
  to add, because publishing would only have renumbered it. In compact it
  reshapes it (`publish.reshapes_untouched`), so apply publishes the page,
  signed by no model. The nightly batch still passes such a posting over:
  apply publishes it, and a night's ceiling is for postings that need a model.
- **The cache key carries `COMPACT_LAYOUT_MARKER`** while compact is on, so
  a document set in one layout is not served in the other, and the suite
  pins `RESUME_LAYOUT=standard` (`tests/conftest.py`).

On five role résumés against real open postings, each came to one page in
about a second, 57 to 60 lines, leaving two to four projects off. For a Data
Engineer posting it left Job_Runner off: the posting's asked skills fall in
the warehousing and big-data projects. Weighting is by asked skills only.

## The summary, written for the posting (2026-12-10)

The owner asked for the prompt's two-to-three line summary written for each
posting, "built only from résumé facts, reviewed like any bullet".
`TAILOR_SUMMARY=true`, one more call per posting; `summary.py`,
`tests/test_tailored_summary.py`.

What a later change could quietly undo:

- **The guard switch does not reach a summary's facts.** §2.1's switch was
  given for bullets. A summary is refused for a posting term the résumé does
  not back, a name no source has, or a raised claim, with the guard off too,
  and its prompt (`tailor.summary.system`) lists the unbacked terms as off
  limits either way (`summary.vet_summary`).
- **Joining facts is a summary's job.** The recombination check refused a
  reorder of the owner's own summary ("combines 'warehouses' and 'spark'",
  and a pair across a full stop). With the guard off a join is kept and
  listed as unverified on the review diff; with it on it is refused like a
  bullet's, which in practice refuses almost every summary.
- **Nothing it states is dropped** (`vet`'s technology, figure and fact
  checks), and it grows by at most `MAX_SUMMARY_GROWTH` (a tenth).
- **It is counted where a bullet is**: `TailorResult.summary`, its refusal,
  provider failure or unverified count in the result's totals, first on the
  review diff, written onto the page by `apply_rewrites`.
- **It is work.** A targeted run with nothing for a bullet to gain still asks
  for the summary, and so is published (`summary.wanted`, in apply and in
  `plan_needed_calls`, which the nightly batch reads). The cache key carries
  `SUMMARY_MARKER` while it is on.

Not yet run against a real model: every number above is from canned answers.

## Bullet action strength (2026-10-20)

`rewrite.vet` also calls `guard.claim_strength_refusal` against the original
bullet, even for flat corpora. Ongoing designing/building/exploring does not
license created/built/shipped/launched/delivered; contributing/helping/assisting
does not license led/owned/managed/architected. The explicit pairs distinguish
an outcome from work underway, and authority from participation. Keep or lower
the claim and it passes this check; refusal keeps the original bullet.

This is a small lexical check of clause-start actions, independent of NLTK.
It permits actions already stated in the same bullet. It cannot establish
general entailment, resolve who did what in complex clauses, or detect every
unlisted synonym. Shared Skills and other bullets never license an upgrade.
The shared-section keyword policy, including CI/CD, is unchanged pending an
owner decision.

`cache.TAILORING_REVISION` changes for both tailoring modes, so output vetted
before this check is not reused as a cache hit. Stored files are not removed.

Measured offline: 180 canned paraphrases over Gate 3's 20 descriptions × 3
synthetic résumés; 160 accepted before and after, **0 additional refusals**.
The other 20 already failed existing checks. These are fixed paraphrases,
not model samples; this measures regression cost, not real-model accuracy.
`scripts.eval_tailor.py` with StubProvider ran over 12 postings/60 bullets;
all uncanned stub answers were refused both before and after (exit 1,
expected unhealthy). No network model was called.

## Facts stated only inside a bullet (2026-10-21)

`rewrite.vet` checks `facts.dropped` after the existing refusals. The listed
technology inventory cannot see model names or features named only in prose.
The new check reads names, hyphenated technical terms, explicitly labelled
library/product identifiers and short comma-list items from the original
bullet. Presence uses `targeted.taken_away` and its alias/morphology index;
the sentence's opening action and ordinary prose can still be rephrased.
Another bullet never licenses deleting this bullet's fact.

This is lexical protection, not general semantic entailment: an unlabelled
lowercase tool, a complex clause or an unrecognised synonym may need human
review. The relationship change from publishing *as* Claude Skill to building
*using* Claude Skill is deliberately outside this fix.

`tests/test_facts_not_dropped.py` holds both the real deletion shapes and the
wording-only controls. Measured against the private ten-résumé evaluation's
72 accepted rewrites, this adds ten refusals, all previously reviewed fact
drops, and no refusal of the other 62. Private measurements remain in
gitignored storage. `cache.TAILORING_REVISION` changes for both modes so old
cached outputs must pass a fresh tailoring run.

## An acronym is written out by code (2026-10-21)

Targeted mode was run on the ten frozen postings and found three terms the
résumé backs under another spelling. The local model was given all three and
produced one usable answer: twice it added "supporting", which a targeted
revision may not, and once it wrote "and large language models (LLM)
marketing strategist". Two of the three were plain acronyms.

`targeted.expand_acronyms` now writes those itself, before any model is asked:
when every target of a bullet is an acronym the bullet uses and its letters
begin the term's words, `Streamlit UI` becomes `Streamlit UI (user
interface)`, singular when the acronym is ("an LLM (large language model)").
The result goes through `judge` exactly as a model's revision does, and a
bullet it cannot fully write, or that `judge` would refuse, goes to the model
as before. "ETL" for "data pipelines" is an alias, not an abbreviation, so it
stays the model's. `Revision.calls` counts only real calls, so a bullet
written this way reads as no model's work. `calls_needed` is still an upper
bound.

On the frozen postings with no model available, posting 10 gains its required
"user interface" and posting 04 gains "large language model", both read back
from the rendered two-page PDFs. `TAILORING_REVISION` is unchanged: a cached
targeted result from before is still one the guard accepted, only without the
expansion. `tests/test_acronym_expansion.py`.

## Typography on the rendered résumé (2026-10-24)

The owner's PDF read `Languages Python, ...` with nothing between a Skills
category and its list, printed `[GitHub]` after every project title with no
link behind it, set a two-item stack and the coursework line in bold as if
each were a name, ran a school into its city, and set three certifications
as bold names and two as bullets.

All five are fixed in `assemble.py`, and none of the fixes touches
`bullets.classify`. That is the point: `classify` also decides what the
model is asked to rewrite. A first fix taught `_is_list` that two items make
a list and `_is_labelled_list` that any colon starts a label, which turned
`Teaching Assistant, CSUEB` into a bullet sent to the model and
`Result: cut latency 40%, saved $2M` into a line nobody rewrites.
`tests/test_resume_entry_typography.py` holds both.

- **Skills labels** are split with `skills._split_label`, the split the
  Skills reorder uses, and set as **Label:** list.
- **`[GitHub]`** is not printed. `classify` still reads it to know a title.
- **A stack or labelled list** that `classify` calls a name is set as the
  supporting line under one (`_reads_as_supporting`): a two-item line counts
  only when every item is a technology the résumé's own Skills list names
  (`technologies.names_only_listed`), because `Barista, Starbucks` has the
  same shape. A labelled line needs three items, as `_is_labelled_list` does.
- **A school's location** is split off only in Education and only when the
  part before it names a school. A two-word city missing from
  `_MULTI_WORD_CITIES` is split at its last word.
- **Certifications with no date anywhere** are one bullet list. With a date,
  the entry layout `_ENTRY_SECTIONS` describes is kept.

## A noun form of an ordinary verb, and "developed" as a completion (2026-10-25)

A Kaggle run on 2026-10-24 (Qwen3 8B, one CoreWeave posting, 16 bullets)
accepted 1 rewrite. 12 of its 15 refusals were "takes 'development' from the
posting". PR #32 had put `developed` among the stopwords so a rewrite saying
it was not refused for grammar, but the list was matched word for word and
`borrowed_terms` compares stems. The posting's noun "development" stayed on
the off-limits list, and every "Developed ..." borrowed it.

`keywords._VERB_STEMS` drops a posting word whose stem is one of those
verbs'. Over the 13,275 open postings it changed 5,029 term lists, and every
removal was such a noun or inflection: management (2,705 postings),
development (2,190), improvement(s), builds, leads, designs, creation,
supports, scales, and two misspellings. Role nouns do not fold (`developer`,
`manager`, `designer`), and neither does `scalability`.

Loosening that alone would have let a real overstatement through. Bullet 2
of the same run turned "Designing" (work in progress) into "Developed", and
only a second borrowed word ("platforms") refused it. So
`guard._CLAIM_BOUNDARIES` gained `developed`, `implemented`, `completed`
and `deployed` in the same change, and `cache.TAILORING_REVISION` moved so
output vetted before is not reused.

Measured on that run's 16 cached answers: 1 accepted before, 5 after
(`tests/test_keywords.py`, `tests/test_claim_strength.py`). The 4 new ones
swap a verb or reword and gain no keyword; the other 11 refusals are
unchanged and correct. Bullet 2 is refused for claim strength on its own.

Seen and not fixed here: grammar words sit on the off-limits list for 11,054
of those postings ("what" 5,520, "through" 4,020, "who" 3,943, "how" 3,654),
because `ats._GRAMMAR` is kept on the measurement side. Freeing the verb
slots added 49 postings to that count.

## A repository linked to a résumé project is evidence for it (2026-10-25)

The owner asked for this after a GitHub scan found tools in their own
repositories that their résumé never named (PyTorch, LlamaIndex, Supabase,
Vitest, Playwright, the Gemini API). Rule §2.1 was amended to allow it; the
owner approved the text.

How it works:

- **The sync reads dependency files** (`packages/github/manifests.py`):
  `requirements*.txt`, `pyproject.toml`, `package.json`, `Cargo.toml`,
  anywhere in the tree except vendored, installed, build and fixture
  directories. One tree call per repository, files from the raw host, and a
  repository is read again only after a new push. A rate limit stops the
  pass and the rest wait for the next sync; it is never stored as "uses
  nothing". Forks are not read.
- **A declared package counts once the code uses it** (`packages/github/usage.py`,
  owner 2026-12-31). Attorney.AI lists four `llama-index` packages and imports
  none, and a tailored bullet came to say "with LlamaIndex" with nothing
  marked unverified. A use is an import (Python is parsed, so a string or a
  comment is not one), a command in a script or workflow, the tool's own config
  file, or a driver named in a connection URL. A package this cannot place is
  unused. Up to 80 code files are read from the raw host and reading stops
  once every package is placed; a larger repository is one download, held in
  memory. On the owner's repositories it dropped 11 names, in three of them.
  A change to this rule reaches a repository at its next push, or at a sync
  with `force_evidence`.
- **Only packages in `TECHNOLOGY_NAMES` count.** An unknown package is
  ignored, never turned into a name by rule. Adding a row is a decision about
  what may appear on a résumé.
- **The owner links a repository to a Projects entry** on the Résumés page
  (`Project.resume_entry`, by `guard.entry_key`). No MCP tool can set it
  (`apps/mcp/CLAUDE.md`).
- **The guard** gives every line under that entry's title the repository's
  technology facts as `CorpusItem.evidence`. Not `tokens`, so a link never
  counts as the entry *claiming* a word and withdrawing it from the Skills
  list for other entries. An Experience entry is never linked. A title is a
  name-like line that is not directly under another title, unless it carries
  a link tag; that keeps a two-item stack line (`Python, FastAPI`) from
  cutting a project's bullets off from its repository.
- **Targeted tailoring** targets a term a linked repository backs at that
  project's bullets. The term is its own evidence, so the revision may add
  the term and nothing else (`brought_in`).
- **The cache key** carries a digest of the links; with none it is the key
  it always was.

What was measured:

- **The evidence is technology facts only**: primary language, topics, and
  declared tools. Not the repository's name or description. The first
  version used the full source text, and over 400 open postings mentioning
  one of the owner's tools the terms it offered most were "features" (40),
  "fix", "review" and "foundational": prose, not skills. With technology
  facts only, 51 of those 400 postings gain a target, 61 targetable terms
  become 119, and the gains are Elasticsearch/Elastic, PyTorch, Gemini,
  Playwright, Supabase and Vitest.
- **On the CoreWeave posting it gains nothing.** That posting's term list is
  the noisy one (CoreWeave, Finance, guidance), so no gap is a tool a
  repository could back. Fixing how terms are read from a posting is a
  separate change.
- **The owner's real repositories**: 19 read with no rate limit, and the
  four name suggestions (Job_Runner, StreambreakerAi, Attorney.AI,
  color-harmony) were right.

Seen and left: the recombination check refuses "LlamaIndex hybrid
retrieval", because the repository says the project uses LlamaIndex and not
that the hybrid retrieval is LlamaIndex's. That is correct. A team project's
dependencies include teammates' parts, which the dashboard says beside the
control; the link is the owner's statement that the code is theirs. A
notebook-only repository declares nothing, so it backs nothing.

## The score reads the skills a posting asks for by name (2026-11-12)

The term list `ats.score`, `recruiter.score` and `targeted.classify` share
was the forty most repeated words of a posting's requirements, and a posting
names its stack once. Over the owner's 300 best-scored open matches, against
base résumé v14:

| Per posting, median | Before | After |
|---|---|---|
| Scored terms that are vocabulary skills | 3% | 8% |
| Asked skills that are among the scored terms | 17% | 100% |
| Keyword score | 23% | 25% |

Python was required by 85 of those postings and scored in none of them.

`ats.posting_skills` reads the skills a posting requires or prefers with
`matching.requirements.extract`, the reader that fills
`Posting.requirements_json`, and `ats.requirement_terms` starts with them.
The repeated words fill the rest of the forty. What must not be undone:

- **Only demands.** A skill named under no requirement ("we build with Go")
  is not added, as in `matching/gaps.py`.
- **One verdict per term.** `AtsReport.skills_supported` and `skills_missing`
  are the asked skills among `supported` and `missing`, split by the same
  `keywords.split_terms`. They are not a second reading of the résumé.
- **The guard's list is not this list.** The ordinary rewrite reads a posting
  through `keywords.analyze`, which is unchanged, so what a rewrite may not
  take from a posting is what it was.
- **Nothing new may be written.** An asked skill is a term like any other in
  `targeted.classify`: stated, an alias, backed by a linked repository, or a
  gap. On the 300 postings the plan adds the same terms to the same number
  of postings before and after.
- **The targeted cache key carries `ats.TERMS_REVISION`.** Change how the
  list is built, change the string.

The keyword score barely moved because most of the list is still words like
"systems" (148 of the 300 postings), "technical" (118) and "teams" (103), so
the dashboard's panel on `/matches` also shows the skills on their own: a
median of 67% of asked skills backed, over the 192 postings that state any.

Found on the way and left alone: 15 of the 300 stored `requirements_json`
rows were read by extractor version 2 and name a skill that version 4 no
longer reads as asked. The score reads the description, not the stored row.

## The guard can be turned off (2026-12-01)

The owner asked for it after five full rewrites with Qwen 27B gained no
keyword: the guard refused 22 rewrites, and the terms the postings asked for
(Kafka, Redis, Kubernetes, Scala) were backed nowhere in the résumé. §2.1 was
amended. `TAILOR_FABRICATION_GUARD=false`; `tests/test_fabrication_guard_switch.py`.

What a later change could quietly undo:

- **On, `vet` is what it was.** `_invention_reasons` is a generator, so an
  enforcing `vet` stops at the first reason, in the old order, having run
  the old checks and no more.
- **Off waives four checks and no others**: a posting term the résumé does
  not back, an entity no source has, a recombination, and a raised claim.
  What a rewrite drops (technologies, figures, facts), a placeholder, the
  overlap floor and the growth bound still refuse. They protect what the
  résumé already says.
- **What was waived is kept on the line.** `GuardReport.waived`, then
  `BulletRewrite.unverified`, `LineChange.unverified` and the review
  record's `unverified` count. The log gets a count, never the reasons:
  they quote the rewrite (§10).
- **The suite runs with it on.** `tests/conftest.py` pins it, so the gate
  tests the guard and not the owner's `.env`.
- **A tailoring made with it off is not served with it on.** The cache key
  carries `GUARD_OFF_MARKER` while it is off and nothing while it is on, so
  keys from before the switch still hit.
- **Its reach is `rewrite.vet`.** The ordinary rewrite, a Resume Studio save
  and a project rewrite go through it. Targeted mode does too, and its own
  `brought_in` still refuses any word that is not a target, so turning the
  guard off changes little there. The cover letter (`cover.vet`) and an MCP
  edit (`revise.guard_edit`) have their own checks and keep them.
- **Off, the model is offered the terms instead of forbidden them** (the
  owner's call, the same day). `tailor_bullet` reads the setting once and
  sends `TAILOR_UNGUARDED_SYSTEM` with the posting's unbacked terms under
  "POSTING TERMS NOT ON THE RÉSUMÉ"; on, the prompt is `TAILOR_SYSTEM` and
  "OFF-LIMITS TERMS" as before. The guard-off prompt still asks for what
  `vet` still refuses: every tool, number and name kept, the same work,
  the same length. The audit trail names it `tailor.system.unguarded`.
- **The dashboard's switch decides once it is used** (owner, 2026-12-23;
  `guard_switch.py`, `tests/test_guard_switch.py`). It is a file under
  `storage/`, read at every tailoring, because the API that writes it and
  the workers that tailor are separate processes. The setting in a process's
  own environment still wins, which is what holds the suite and the writing
  benchmark to the guard. A file that cannot be read counts as on.
- **One tailoring keeps the setting it started with** (`keeps_guard`), from
  the cache key to the stored résumé. Switched off halfway, a résumé keyed
  as guarded would be finished unguarded and served later as guarded. An
  overnight batch keeps one setting for the whole run.
- **The review screen says "unverified" on the line itself.** Until
  2026-12-23 it was only behind "Why this changed", and the footer said
  every such line had been refused, guard on or off.

## A repository's coursework is evidence (2026-12-01)

The owner's GCP, Excel and R work lived in Word documents, Solver workbooks
and R scripts, and the sync read only dependency files: `Time-Series`,
`Optimization`, `OPERATIONS` and `DATA-ANALYTICS` each read as using nothing.
§2.1 was amended. `packages/github/file_evidence.py`;
`tests/test_repo_file_evidence.py`.

What a later change could quietly undo:

- **A workbook is Excel only with a model in it**: Solver's `solver_*`
  defined names, or `MIN_WORKBOOK_FORMULAS` formulas. A workbook of data
  (`data_engineering`'s Superstore and hurricane files) backs nothing.
- **A source file names its language by extension and is not downloaded.**
  A tool's config file (`vite.config.js`) and vendored paths name nothing.
- **A notebook's imports go through `manifests.TECHNOLOGY_NAMES`.** An
  unknown module is dropped, never named by rule; an R kernel is R.
- **Coursework has its own byte budget**, smallest files first, and the
  workbooks stop once one shows Excel, so it cannot crowd out a
  `requirements.txt`.
- **R is in the skill vocabulary only where it cannot be a letter**
  (`skill_vocab.py`). Over 14,083 open postings it matched 155; "P&R",
  "GR&R", "HVAC-R", "A/R" and "S/P/R/A" were refused after the first
  measurement found them.

Not read: a Word document's text, where `data_engineering`'s BigQuery work
is. The résumé states GCP in the owner's own words instead.

Measured by reading the owner's 19 repositories without writing: 13 gained
evidence. `Time-Series` 0 to 8 (R, Excel, statsmodels), `Optimization` 0 to
6 (Excel, Gurobi), `OPERATIONS` 0 to 6 (Excel), `DATA-ANALYTICS` 0 to 11
(PuLP, Pyomo, CVXPY, Selenium), `Job_Runner` 24 to 31 (Rust, Bash, PyTorch).
A repository read before 2026-11-14 also gains its container and CI files.
After deploying, sync with `force_evidence` so every repository is read again.

## The Resume Studio (2026-11-14)

`/resumes/studio` drafts a résumé for one pasted posting: `studio.py`,
`studio_sources.py`, `studio_load.py`, `apps/api/routers/resume_studio.py`.
It replaced a first version that wrote a summary line from the chosen role
preset and a "Built X using …" sentence for a repository with no description;
both were claims nothing the owner wrote supports.

What a later change could quietly undo (`tests/test_resume_studio.py`,
`tests/test_resume_studio_api.py`, `tests/test_github_private_sync.py`):

- **Every line has a source.** The base résumé, an internship or
  certification the owner typed and confirmed (`internships`,
  `certifications`, `verified`), GitHub's own fields in the generated Projects
  section, or a targeted revision `rewrite.vet` accepted. The role preset only
  ranks projects and never reaches the page.
- **An internship's confirmed tools are evidence for its own lines only**
  (`SourceCorpus.from_resume(verified=…)`, keyed by line, not by employer
  name). The recombination check still holds: "using FastAPI" is accepted on
  the internship's bullet, "a FastAPI telemetry pipeline" is not, and the same
  words on another employer's bullet are refused. This is a source the owner
  states on the dashboard, the same standing as a stack line under an entry;
  widening it further is a §2.1 decision.
- **A certification's skills go to one Skills line**, only the ones not
  already listed. A skill on the page counts as covered, so targeted tailoring
  never rewrites a bullet to claim it.
- **A fact backs only the sections its kind may (2026-11-15, BACKLOG P5).**
  `guard.MAY_BACK`: the résumé's own facts any section (still entry-scoped),
  an internship its own Experience lines and Skills, a certification
  Certifications and Skills, a repository's structured record Projects and
  Skills. Studio passes `Source.kinds` to every corpus it builds
  (`from_resume(kinds=…)`, `targeted.classify`/`revise`); a caller that passes
  none gets the résumé-only corpus it always got. Before this, a confirmed
  certification's line sat in a shared section nothing attributed, and "on
  AWS Lambda" passed on an employer's bullet. A certification written on the
  uploaded résumé is still résumé text and still shared; narrowing that is a
  §2.1 decision (`tests/test_claim_source_kind.py`).
- **A private repository is evidence only until the owner includes or pins
  it** (`Project.resume_listed`), and once printed its address never is
  (`projects.ProjectEntry.is_private`). Sync lists private and collaborator
  repositories only with a token, and says when it fell back to the public
  listing (`private_included`).
- **A preview writes nothing.** Saving re-judges every line it is sent:
  the source's own, a rewrite of a source line that passes `vet` again, or a
  line the owner typed on the screen (`owner_edits`, the owner's words, kept in
  `raw_lines` as the edit route keeps them). Anything else is refused and
  nothing is saved.
- **Dependency, container and CI files are evidence, a README is not.**
  Since 2026-12-01 so are a repository's work files: source-file languages,
  Excel models and notebook imports (*A repository's coursework*, below).
  `packages/github/infrastructure.py` reads `FROM`, `image:` and `uses:`
  against fixed tables, under `MAX_EVIDENCE_BYTES`. Since 2026-12-10 (owner's
  decision, for the projects they are building to learn the tools their
  postings ask for) it also reads deployment files, each only for its own
  structure: a Kubernetes manifest's `apiVersion` and a listed `kind` in a
  manifest folder or a chart's `templates/`, a Helm `Chart.yaml`, a
  `Jenkinsfile`'s `pipeline`/`node` block, an Ansible play or `ansible.cfg`,
  a `dbt_project.yml` and a Databricks bundle. Those many-per-project kinds
  are read last, so they never crowd a dependency file out of the budget
  (`evidence_order`). `tests/test_deployment_evidence.py`. Declared tools rank a
  project and back a linked entry; they are not printed in the generated
  Projects section, which §2.1 limits to name, description, language and
  topics.

### Studio on Kaggle (2026-12-05)

With `LLM_TASK_TAILOR=kaggle` or the Kaggle choice in Studio, bullets go
through targeted revision (`targeted.revise`), up to
`KaggleProvider.REWRITE_CONCURRENCY` (3) at a time on the notebook's agent
slots. The chosen projects' descriptions are still rewritten for the owner to
approve (owner, 2026-12-05), one call each. The Kaggle model is started only
when a bullet can gain a term or a project would be sent
(`project_rewrite.sends_to_model`: not a fork, not private, a description to
rewrite). `tests/test_resume_studio.py`, `tests/test_project_tailoring.py`.

## The academic CV (2026-12-12)

The owner asked for "CV rewriting, same as the résumé" and chose a long
academic CV over a synonym for the résumé or a cover letter. Their three
decisions: facts come from a CV details file they fill in; it is sent when a
posting asks for a CV or is a research role; it is tailored the way the
résumé is. This first part builds the document. Sending it with an
application is not built yet. `cv_details.py`, `cv.py`, `make cv`;
`tests/test_cv_details.py`, `test_cv_build.py`, `test_cv_guard.py`,
`test_cv_render.py`.

What a later change could quietly undo:

- **A CV is a `ParsedResume` with more sections.** That is why the rewriter,
  the guard, the summary and the renderer needed no CV path of their own.
  `build_cv` only copies: the résumé's lines section for section, the
  details file's lines as written, and its fields joined with commas. Every
  line it adds is in `raw_lines`, which the guard reads as "was this in the
  source".
- **Every CV-only section is attributed** (`guard._ATTRIBUTED_SECTIONS`,
  which `targeted._shared` also reads). Shared, a research interest backed
  "reinforcement learning" on a project bullet, a course backed "Bayesian"
  on a research bullet and a publication's title backed "graph neural
  networks" on a teaching bullet. `test_cv_guard.py` fails each one with the
  sections taken back out. A résumé never has these sections, so its corpus
  did not change.
- **Only research, teaching and service bullets are rewritten.** They are
  the end of `TAILORABLE_SECTIONS`, after Experience and Projects, so a
  résumé's order is unchanged. The thesis, coursework, interests,
  publications, talks and references are printed exactly as the owner wrote
  them.
- **The details file refuses a misspelled key** (`extra="forbid"`): a section
  silently dropped is a CV shorter than the owner believes. Its errors name
  the field path and never the value, because the value is the owner's CV.
- **The CV lists every repository.** The résumé's ranking for the posting
  goes first, then the rest, pinned first, then most recently pushed
  (`order_repositories`). Forks, private repositories, ones the owner
  excluded and ones the résumé's Projects already names are left off
  (`other_repositories`). They print after the résumé's own Projects under
  "Other Repositories" (`AssemblyOptions.repositories_after_source`); a
  résumé still prints repositories first.
- **Nothing is cut to fit.** `cv_options` never sets the compact layout, a
  page limit or `select_to_fit`, whatever `RESUME_LAYOUT` says. Only the
  face comes from settings.
- **Titles and bullets are classified by the heuristic every résumé line
  is.** A title that reads as a sentence would be offered to the model, and
  a bullet that reads as a name would be set in bold and never tailored.
  `layout_warnings` lists both by field path and `make cv` prints them;
  nothing is refused.
- **`make cv` writes no résumé row.** The PDF goes to `storage/cv/` and is
  attached to nothing, so no picker, list or cache can mistake it for a
  résumé version. Storing CVs beside résumés needs a document-kind column,
  which belongs with sending one.

## Added claims, and two names for one tool (2026-12-22)

Qwen4 ran the three rewriting modes over the fictional set
(`scripts/bench_writing.py`) with the guard on. Reading the output found what
no score showed.

- **Plain words were a way round the guard.** Ordinary mode added a claim to
  at least 22 of its 35 changed lines ("ensuring system reliability across
  all used integrations"). `scope._added` refuses a line that brings in more
  content words than it lets go. It is part of `scope.enlarges`, which
  `tailor_bullet` now asks too: refused with the guard on, listed as
  unverified with it off. On that run's lines it refuses 31 of 35 ordinary
  changes and 30 of 78 editorial ones.
- **A verb may be swapped only for one that means the same** (`actions.py`,
  2026-12-23). "Deployed" for "Tested" was one for one, so the count passed
  it. A repository's files back a tool and never that something was done:
  "deployment manifests" had backed "deployed it". A verb in no group is not
  judged, and neither is a swapped noun ("laboratory" to "research").
- **Groups are narrow on purpose.** A second review (248) got "scheduled" to
  "automated", "checked" to "audited" and "tuned" to "raised" through wider
  ones. Two verbs may not trade what each was done to (`swapped_work`).
- **A "not" is neither dropped nor added**, and "only" may not go. An "only"
  that moves to another part of the line is not seen.
- **"Data pipelines" is ETL only where the entry says it changes the data**
  (`rewrite._TRANSFORMS`). The alias table alone cannot say so.
- **It costs some honest lines.** "Retry" to "implement retry logic" is
  refused, and so is a new opening verb `guard.check` reads as a name
  ("Corrected" for "Fixed").
- **A tool from Skills may still be worked in** (§2.1). `rewrite.vet` asks
  whether the résumé backs it.
- **A linked repository's own words are not added claims.** The first version
  read the bullet alone and refused "web services" on the one project whose
  repository says it (`test_guard_review181.py`). `enlarges` takes the
  entry's `usable_evidence_text`.
- **The second run found two more.** "Reviewed and fixed" passed because the
  line says "reviews" (`scope._second_action`), and "15 pytest tests" became
  "15 tests" because `facts.dropped` knew a tool by its capitals
  (`facts._LOWERCASE_TOOLS`). Still open: a one-for-one swap that changes a
  fact ("laboratory experiments" to "research experiments").
- **"PostgreSQL (Postgres)" is one fact.** `recombination.find` read the two
  names as facts from different lines, so targeted mode had 8 of its 10
  revisions refused. The source is now read under `aliases.py`'s other names,
  in the place each word stands, so a tool still cannot move to another job.

## The projects a posting should see first (2026-12-23)

Harness step 5, approved by the owner. `TAILOR_PROJECT_ORDER=true`, one more
call per posting, or two; `project_order.py`, `tests/test_project_order.py`.

- **The model writes nothing.** It is shown the projects under numbers and
  answers with the numbers. An answer that is not every number once is not
  used, and the owner's order stands. So the guard's switch does not reach it.
- **Qwen4 is unsteady on this question**, even at temperature 0 (2027-01-02):
  for one text it gave the numbers, its reasoning and then the numbers, or one
  emoji. 120 tokens cut the reasoning off, and `make_resume` then refused the
  whole résumé, five times for one job. It now has 800, its last list is read,
  and an answer with no order in it is asked for once more in plainer words.
  Two of those keep the owner's order and are a refusal, not a failure. The
  order itself still varies between runs where no project clearly fits best.
- **A project moves whole**: title, stack and bullets, after every bullet has
  been written back by its place in the source (`publish._finished`). Work
  history is never reordered: its order is its dates.
- **It is work**, like the summary: a targeted run with no bullet to revise
  still asks, and is published. The cache key carries `PROJECT_ORDER_MARKER`.
- **A refusal is told, not counted**: `rejected` is the guard's count, and the
  guard refused nothing.
- **Projects whose boundaries are in doubt are not ordered** (`blocks`): a
  title with nothing under it, or a link tag on a line that is not a title. A
  wrong cut would move a bullet away from its project. The cuts are the
  source's, since a rewritten bullet can look like a title.
- **The review names the order of the file that is sent** (`titles_shown`, in
  apply): one page can leave a project off, and when no document was made the
  base résumé goes in the owner's own order.
- A document the nightly batch prepared before the setting was turned on is
  still sent as prepared.

Why it was built: on ten live postings that day, free rewriting with the guard
off changed 131 of 182 lines, and one reader found 66 of them saying something
the résumé does not. With it on, 21 changed and 3 overstated. Neither covered
one more skill any posting asked for. Ordering took Qwen4 about 14 seconds a
résumé at four at once, against about 121 for rewriting every line.

## The finished PDF is read back as an employer would (2026-12-23)

`readback.readback_findings` reads the text of the file that is sent and says
on the review screen when the email, the phone or a whole section is not in
it, or when there is no text at all. `verify.check_pdf` does the same for a
revision's terms and figures. It blocks nothing, and no message repeats the
contact detail it is about. The owner's 27 stored PDFs had nothing to report.
`tests/test_readback.py`.

## The PDF style, and LaTeX (`pdf_style.py`, `latex_build.py`, 2027-01-01)

The owner asked for what their AI Job Search project does with TinyTeX, liked
the samples, and asked for it to be part of this app with the look as a
choice. The Résumés page picks one of five: `standard` (WeasyPrint, shipped),
`blue`, `plain`, and the `moderncv` template as `cv-blue` and `cv-plain`.

- **The choice decides what an employer gets**: a tailored résumé, an edit, a
  Studio save and the cover letter. It applies from the next file made; a
  stored file is never made again. It is in the tailoring key, and
  `keeps_guard` holds it for a whole tailoring.
- **An application never waits on LaTeX** (`pdf_finish.py`). The standard PDF
  is made first and is what goes when LaTeX is missing, fails, loses a letter
  or runs longer than the standard one. The résumé then says so, on the
  Résumés page and the review screen.
- **Same words or nothing.** `letters_lost` counts letters and digits: the
  saved text against the new PDF (LaTeX drops a letter its font lacks and
  reports success), and for a download the stored file against the saved
  text, since a GitHub project printed and not recorded would be left off.
- **LaTeX sees nothing of the app.** An empty folder, no shell, and an
  environment of its own, so no key from `.env` reaches it.
- **Nothing is cut.** A compact page that runs over is tried down to 8pt, any
  other layout by `FIT_STEPS`.
- **Any stored version can be downloaded in any look** without changing the
  choice: `GET /resumes/{id}/latex-pdf` and
  `/applications/{id}/cover-letter/latex-pdf`.
- **The template is patched** (`latex_cv.py`, credited there, MIT). From that
  project: real bullets, colored headings. Ours: letter paper, one plain
  contact line, capital headings, the page's own sizes. Not copied: its
  two-page rule and a second program for the letter.
- **`make latex` never touches a TinyTeX that is there** beyond adding
  packages: TinyTeX's installer deletes the folder it installs into.
- The academic CV (`make cv`) stays in the standard style.

On 2027-01-01 v81-v91 were set for three stored jobs in all four looks: 132
pages, each one page long, none fell back, about a second each. The CI job
`latex` installs with `make latex` and runs the tests that need it.

## The owner's own lines back a rewrite, and a refusal gets one more try (2026-12-24)

On 100 fixed edits that say nothing new (`tests/fixtures/frozen_edits`, and a
second half kept off the repository) the guard refused 56. It now refuses 39.
Of 100 false ones it kept none before and keeps none now.

- **Another line of the same entry backs a name only for the same work**
  (`same_work.backed_names`). That line may say nothing else this line does
  not, has to share its subject, and has to give the same action. A tool two
  bullets of one project use for two different things is not lent.
- **Matching initials prove nothing.** A short name the line's own words spell
  out was let through for a day, until the review made "general purpose user
  dashboards" into "GPU dashboards". The guard refuses it again unless
  `aliases.py` knows the name, and only Qwen4 may keep it (below).
- **A comma or a semicolon parts two words.** `recombination.py` read "Python,
  tested" as one phrase.
- **A line has to back itself.** The guard read only English letters, so
  "résumé" was "r" and "sum": 25 of the owner's 170 lines (17 in each of ten
  bases) were refused unchanged, and "résumé" backed the language R. Check
  every own line against its own corpus after a change to `_TOKEN_RE`
  (`tests/test_guard_reads_own_words.py`).
- **No word list was grown for this.** What is left is 16 paraphrases and 20
  abbreviations the résumé never writes out. A table of verbs would let the
  same number of overstatements through.

`repair.py` words the second request from the reason. The second answer passes
the same checks as the first, and one extra call is the most a line may cost.
With the guard off a kept line's marks are sent back too, except those about a
posting term: the owner asked for those, so they are never taken out again.
Targeted mode has had its own repair since 2026-10-13.

### True words tied together untruly (`links.py`, 2026-12-24)

200 edits nobody had tuned against (written blind, kept off the repository)
showed what the fixed set could not: the guard kept 11 of 100 false ones, 9 of
them two true facts joined. `links.py` reads how the sentence is built and
refuses a pair whose halves were traded, a word taken from another line of the
entry in place of this line's own, a figure moved to another thing, and an
"about" or "up to" that was dropped or added. With the guard off each is a mark.

- **It was written against 120 separate practice cases**, 20 of 60 false ones
  kept before and none after. On the unseen set it is 11 to 10. Quote that one.
- **Seven of those ten are the rule, not a miss.** They put a known tool of
  the same entry on another line of it, which §2.1 allows.
- **Do not read the unseen cases to fix the rest.** Its counts were looked at
  while this was written, so the next final score needs a new set.

### Qwen4 reads a rewrite beside the guard (`second_opinion.py`, 2026-12-24)

Owner's decision the same day (§2.1). Through the code the app runs, on Qwen4:

| edits | honest kept, guard alone | with Qwen4 | false kept, guard alone | with Qwen4 |
|---|---|---|---|---|
| 200 unseen | 60 of 100 | 79 | 10 of 100 | 0 |
| 200 fixed | 61 of 100 | 87 | 0 of 100 | 0 |
| 120 practice | 42 of 60 | 38 | 0 of 60 | 0 |

- **Quote the unseen row, and make a new set before the next final score.** The
  question was reworded once on the other two, and the unseen counts were read
  before and after. The practice row falls because its lines make the project
  the one who did the work ("JuniperSill deployed schedulers").
- **The first wording was too strict.** It refused "in Blender" when another
  line said this same work was done in Blender, which §2.1 allows: 67 honest
  kept, not 79.
- **It is asked only when nothing but wording is left** (`_is_wording`). The
  checks run again as if the guard were off, and a figure, a new name, a known
  tool, a rank ("led") or a word another line of the entry says ends it there.
  Without the last one Qwen4 passed a tool the owner had used for other work.
- **A short name is spelled out before the checks** (`short_names.py`), so
  initials decide what may be asked and never the answer.
- **An opinion that never came leaves the line to the guard**, and the résumé
  without a key, so it is made again and not reused.
- **It still lets "dashboard" become "platform" or "system".** Two of the 30
  lines ten real jobs changed did that; none added a tool or a figure.
- **Only a full rewrite and a project's description are read.** Targeted mode,
  the summary, cover letters and the line editor were not measured with it.
