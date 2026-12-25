# Notes on matching, the feed and the search area

Moved here from the root `CLAUDE.md` on 2026-10-11, word for word, so they
load only when work touches this directory. "§N" below is a section of
the root file, which keeps every heading and says where each section went.

- The assistant's search (`retrieve.py`, `rerank.py`, `roles.py`, `gaps.py`, `evidence.py`, `chunks.py`) is in `.claude/rules/assistant-search.md`, which loads with those files.
- Hybrid retrieval, `hybrid.py` (§19), is in `docs/CLAUDE.md`.
- `skill_vocab.find_skills` and `eligibility.read_posting` run their patterns through the Rust
  matcher (`pattern_set.py`) when `make rust` has installed it, and through `re` otherwise, with the same answers (`pattern_search.py` is the
  reference). A new skill must stay in the syntax `pattern_search.py` takes, or its vocabulary
  goes back to `re`: `rust/CLAUDE.md`.
- The saved skill graph, `skill_links.py` (`make skill-links`, 2026-11-18): posting, project and
  base résumé links to vocabulary skills, what each link means, when each is written, and why a
  refresh skips postings a crawl holds, are in that module's docstring. A link must say what
  `fresh_requirements` and `skill_evidence` say (`tests/test_skill_links.py`); after an
  extractor version bump every posting is stale until `make skill-links` runs.

## From §15: What the gates do and do not prove

### Remoteness was allowed to override the region

The owner's search area is one sentence — **California on-site or remote, the
rest of the United States remote only, nothing abroad** — and until now no
single place in the code held it.

`filters.location_matches` was the hard filter that decides whether a `Match`
row is written at all, and it began `if is_remote(posting): return True`. So
the word "remote" anywhere in a location bought a posting past the region
check entirely. Against the twelve crawled postings the one survivor for a US
profile was **`Canada - Remote (ON, AB, BC, or NS Only)`**; `Remote (India
only)` and `Remote - EMEA` pass the same way. A remote job the owner is not
eligible to hold is still a job they cannot hold, so remoteness is the wrong
thing to short-circuit on.

The other half of the filter compared the posting against `profile.location`
as a substring, which §1 rules out directly: a search area is the owner's
input, not a reading of their profile. It also answered the wrong question —
"is this near where I live" rather than "did I ask to see this" — and made
moving house silently rewrite the feed.

`locality.reachable` was meant to be the single statement of the area, with
the scoring gate (`filters.location_ok`) and the feed (`search.matches`) both
calling it. ~~Neither did~~ — each kept its own copy and `reachable` had no
caller. Corrected 2026-10-02: see *Three rules for one area* below.
`Settings.search_remote_outside_california` supplies the standing preference
and `?remote_outside_california=false` turns it off for one call, which is
what relocating would want. It is a separate setting from `search_us_only`
because it is separately reversible.

Three findings came out of pointing it at real data rather than fixtures:

- **A bare "Remote" was classified as probably-foreign.** `locality_of` had no
  case for a location that names a working mode and no place, so "Remote" fell
  through to `UNPLACED` — the class the corpus says is foreign — and `us_only`
  dropped it. That is the commonest way a *domestic* board writes exactly the
  job the owner is looking for. A mode-only string is now `UNKNOWN`, which is
  what it means: no evidence about where. `UNPLACED` **is now kept too** —
  see the merge note at the end of this section.
- **"distributed systems" meant remote work.** `distributed` was in the remote
  vocabulary and that vocabulary was matched against the *description*, so any
  posting mentioning distributed systems read as offering remote work — and
  under the area rule that converts an on-site role in any state into a
  reachable one. On the twelve crawled postings the old vocabulary called
  **7 of 12 remote and the new one calls 4**; all three that flipped mention
  "distributed", and one of them — `Sr. Manager, Field Engineering`,
  `Northeast - United States` — was kept by the area filter purely on that
  misreading. A location field is a declaration about the job and prose is
  not, so the two now have separate vocabularies: the body needs "distributed
  team", "work from anywhere", or "remote" proper.
- **There were two definitions of remote.** The feed read the description with
  an on-site override; the scoring gate read only title and location. Under
  this rule that disagreement is the difference between a kept job and a
  dropped one, so `locality.reads_as_remote` is now the only definition and
  both call it.

On the twelve crawled postings the area keeps **none of them**, and that is the
right answer rather than a regression: the board is a Palantir sweep with no
Californian and no US-remote roles on it — every posting is abroad or on-site
in another state. Worth stating plainly, because "0 kept" and "the filter is
broken" look identical from the summary line.

Two things this did **not** fix, filed rather than papered over:

- ~~`rescore` leaves a `Match` row behind when a posting newly fails a hard
  filter, so its own "top 1" still prints the Canadian role it just
  excluded.~~ Fixed: `score_and_store` withdraws the stale row and `rescore`
  reports the count, so the live run now reads "0 kept (12 excluded by a hard
  filter, 1 withdrawn)" above "top 0" rather than above the role it excluded.

  Withdrawn **only when the row holds nothing of the owner's**. `decision` is
  their swipe and `tailored_resume_id` is a résumé some provider call already
  paid for; deleting either to tidy up a score would throw away the more
  valuable half of the row to fix a cosmetic one. Those rows stay, and the
  read-time filter goes on hiding them —
  `test_a_decided_match_is_kept_even_when_it_stops_qualifying` holds that line.
- ~~The US city and non-US city lists in `locality.py` are hand-written, so a
  posting in a US city on neither list reads as `UNPLACED` and is dropped.~~
  Measured and closed twice over — the lists were extended, and then
  `UNPLACED` stopped being dropped at all, which removes the failure mode
  rather than narrowing it. The lists are still hand-written and still matter
  for *precision*: an unplaced Californian city is kept, but as a maybe rather
  than as California.

### Merging with the country fix that landed on main

Two sessions fixed the same filter from different ends, and the merge is worth
recording because each caught what the other could not see.

**main had the better data.** It ran against a real crawl of all 119 companies
and found that `location_matches` was a substring test: the owner's profile
reads `san fransico , ca,usa`, and `ca` is inside `canada`, `costa rica` and
`vancouver` and inside none of `united states`. Every Canadian role passed as
Californian while American ones were dropped — the top of the feed was four
Elastic roles in Canada and a finance manager in Costa Rica. It also found
`Spain (Remote)`, `United Kingdom (Remote)` and `Republic of Ireland (Remote)`
sitting in the top three, and two Synthesia roles located simply `Europe`. Its
`locality.py` gained thirty-odd countries plus continents and blocs, and
deliberately left out `georgia`, `panama`, `lebanon` and `jordan` because
those names are American places and rule 1 runs before any state *name* is
read.

This branch had only the twelve-posting Palantir sweep, so none of that was
visible here.

**Three things were reconciled rather than picked:**

- **`UNPLACED` is kept.** main's argument — only an explicit foreign signal
  should exclude, a city no rule recognizes should be ranked down rather than
  hidden — is right, and its own country work is what makes it right: most of
  what used to land in `UNPLACED` now lands in `ELSEWHERE`. It also dissolves
  the 143-missing-cities problem instead of managing it.
- **The region rule stays, because the owner asked for it.** main read *which
  part* of the US as a ranking question, which is correct in general and is
  what `locality.rank` already does. The owner overrode it: on-site outside
  California is a move, not a commute. `remote_outside_california=False`
  restores main's reading exactly, and the test that used to assert it now
  asserts both halves.
- **A bare `United States` is not "outside California".** main's test caught
  this: `UNITED_STATES` covers both `Austin, TX` and a bare `United States`,
  and the region rule was dropping the second. `locality.names_us_region`
  separates them — a location that names no region is no more evidence than
  silence.

### The city lists failed closed, and California was the worst of it

Filed as a footnote to the search area and measured immediately after, because
"a domestic city that is missing fails closed" turned out to describe most of
California. Of 205 Californian cities, **143 did not classify** as Californian
from a bare name — Santa Ana, Stockton, Chula Vista, Palm Springs, Beverly
Hills among them. Under the area rule that is precisely an on-site Californian
job, the one category the owner most wants, dropped in silence.

Three distinct failures, which is why counting them separately mattered:

- **Simply absent** — `Santa Ana` → `UNPLACED` → dropped.
- **Claimed by a substring of another US city** — `Manhattan Beach` matched
  `manhattan` and `La Mesa` matched `mesa`, so both read as `UNITED_STATES`.
  Right country, wrong state, and on-site outside California is dropped.
- **Claimed by a foreign city** — `Dublin` → `ELSEWHERE`.

The first two are now fixed: 135 Californian and 37 other US city names added,
and 177 of 178 unambiguous Californian cities place correctly (Menifee was the
one that got away in the first pass and is in too).

The third is deliberately *not* fixed. `Dublin`, `Ontario`, `Orange`,
`Fairfield`, `Norwalk`, `Westminster`, `Brentwood`, `Carson`, `Davis`,
`Martinez` and a dozen more are real Californian cities whose bare name reads
as somewhere else at least as often. Adding them trades a missed job for a
false positive, and here the false positive is worse: it puts a Dublin,
Ireland role in a feed whose on-site tier is supposed to mean California. Every
one of them classifies correctly the moment a board writes ", CA", which is how
the smaller ones are almost always written. `_AMBIGUOUS_CALIFORNIA_CITIES`
records the decision so the next reader knows it was one.

Two things worth keeping visible:

- **The non-California half matters only because of remote.** An on-site job
  in Bentonville is dropped by the area rule regardless. But `UNPLACED` is
  dropped *even when remote*, so a missing US city name costs exactly the
  remote roles the owner would take. 42 of 88 checked names were missing.
- **A de-duplication pass silently moved `richmond` and `santa rosa` out of
  California.** A name in both a Californian list and the US list is
  unreachable in the second, since California is checked first — so removing
  "the duplicate" removed the live one and both cities became merely American.
  `test_no_city_is_claimed_by_two_lists` now fails on that, which is how it
  was caught.

This does not make the approach right. Hand-written lists are still the reason
a city can be missing at all, and the honest fix is a real place-name dataset
rather than a longer tuple. What changed is the size of the hole and whether
a regression in it is visible.

### Three rules for one area, and a list read as one place

Found 2026-10-02 by running every open posting's location through the rules
then live: 5,948 postings, 1,133 distinct strings. The paragraph above said
`locality.reachable` was the single statement of the area. It had no caller.
The scoring gate and the feed each kept a copy, and the chat search had none
(§14), so three surfaces read the area three ways.

**The copies disagreed on 107 postings.** The gate kept a place no rule
recognized (`UNPLACED`), as this file says it should; the feed dropped it, as
its own field note said. Thirteen of the 107 were "SF Office".

**A list was read as one place.** `locality_of` classifies the whole field and
its first decisive rule wins, so one `, ON` condemned "San Francisco, CA;
Pittsburgh, PA; Toronto, ON; Dallas, TX" as foreign.

**And the vocabularies had gaps** that only the real corpus shows:

- accents: "Zürich" and "Malmö" never met `zurich` and `malmo`;
- `\b` after a full stop needs a word character next, so "U.S. Remote" never
  matched `_US_COUNTRY_RE`, and nor did "Remote-United-States";
- a state code with no comma ("Remote - OR", "UT - Cottonwood Heights");
- a foreign city beside its own country's code where that code is also a
  state's: "Toronto, CA" was California and "Berlin, DE" was Delaware;
- provinces by name, and placeholders like "N/A" read as places.

The fix, in `locality.py`:

- **`area_exclusion` is the only rule**, built on `reachable`, and the gate,
  the feed and the chat search all call it.
- **Each listed office is judged on its own** (`locations_in` splits on `;`,
  `|`, and "or", but not `, OR`, which is Oregon). An office in the area keeps
  the posting; otherwise an explicit signal (on-site in another state, or
  abroad) excludes it; otherwise it is kept. A remote option listed beside
  American offices is remote within the country ("Houston, TX or Remote").
- **The vocabulary gaps are closed**, each with a real string as its test, and
  the strings that must *not* move are tested beside them: "Dublin, CA",
  "Paris, TX", "Vancouver, WA", "Portland, OR".

Measured after: 0 disagreements, and `UNPLACED` from 107 postings to 22
(regions that include the US, such as "North America", and three stragglers).
The feed and the chat keep 92 more postings, American jobs they had been
dropping, and drop 3 foreign ones they had kept. The scoring gate, which had
kept every unrecognized place, keeps 20 more and drops 38: Malmö, Zürich,
Frankfurt, "Toronto, CA" and the like, plus on-site Wichita and Chicago.

**What keeps it right is `make audit-locations`**, not the vocabularies. They
are hand-written and will have gaps again; a gap does not raise, it keeps a
foreign job or drops a local one and the feed looks the same. The command is
read-only and prints the unrecognized places and the strings most likely to be
misread. Run it after a crawl that adds boards, and add what it finds to
`locality.py` with its string in `tests/test_location_area.py`.

### The labeling loop, and the bias it had to avoid twice

`docs/BACKLOG.md` P1 — "the one that matters most", and the blocker under
every ML claim in this repo. Every relevance label here is a `FIXTURE`: a
posting and a grade written together, beside the code that reads them. That is
why `docs/ML_EVALUATION.md` refuses to name a production ranking candidate,
and why §15 above says Gate 5 does not answer the question it was written to
ask.

`/label` is the screen that changes it. A real crawled posting, a 0–3 grade,
exported as `Provenance.OWNER` by `make export-labels kind=owner`.

**The design decision worth recording is what it is *not*.** The obvious build
is `/swipe` with four buttons instead of two. `packages/matching/feedback.py`
already names two weaknesses in swipe-derived labels, and that build fixes
exactly one of them:

- a swipe is **binary**, so it cannot tell "would apply" from "would drop
  everything for" — which is precisely what NDCG's `2**rel` gain exists to
  reward;
- a swipe is **taken in feed order**, so it is only ever recorded for postings
  the ranker already surfaced. Nothing it buried is ever labeled, and the model
  ends up graded on its own shortlist.

A four-point scale on the same feed fixes the first and leaves the second
untouched — while stamping the result `owner`, the provenance a benchmark
trusts *most*. That is worse than not fixing it at all, because the bias stops
being visible. A `FEEDBACK` label announces its own narrowness; an `OWNER`
label carrying the same narrowness does not.

So `packages/matching/active.py` draws from three streams:

- **uncertain** — scored near the middle of the *observed* range. Read rather
  than assumed: §15 records that the shipped `min_match_score` of 0.75 was
  unreachable when the first real run over 10,922 postings peaked at 0.271, so
  a midpoint hardcoded at 0.5 would call nothing uncertain and this stream
  would silently return empty.
- **unseen** — crawled but never scored for this profile, including postings a
  hard filter dropped. These have no `Match` row at all, so they can never be
  swiped, and before this they could never be labeled either. They are the only
  labels that can measure what the ranker is missing.
- **confident** — its own top picks. If those grade 0, the problem is not the
  threshold and no amount of boundary sampling will show it.

Four things are load-bearing:

- **`PostingLabel` is its own table, not a column on `Match`.** A `Match` row
  exists only for a posting that cleared the hard filters and got scored.
  Keying on (profile, posting) instead is what makes the unseen stream
  storable at all.
- **The stream is recorded per label.** It is the audit trail for the bias:
  a corpus that turns out to be all `uncertain` has the shortlist problem
  back, and after the fact that is otherwise unknowable. `/labels/summary`
  says so outright when no unseen grade exists yet.
- **A scored posting can never be recorded as `unseen`.** Found by a test:
  the first classifier fell through to `unseen` for any score far from the
  midpoint, so the summary would have reported a shortlist-only corpus as
  having escaped the shortlist — the one wrong answer that column exists to
  prevent. `unseen` now means one thing only: the ranker never scored this.
- **A short stream does not backfill from the others.** On a database with
  nothing unscored the unseen quota goes unfilled rather than being handed to
  `uncertain`. Backfilling would quietly return an all-shortlist batch, which
  is this bias arriving through the back door.

**What is not done, and no code can do it.** The corpus is empty. Grading is a
person reading real postings. P1's "done when" is now ≥100 labels *across more
than one stream* — the count alone was never the property that mattered.

### Every path read one résumé, and two of three were unreachable

`docs/BACKLOG.md` P2, and the smallest real defect in the register. Every path
read `profile.base_resume_id`: upload a backend résumé, a data one and an ML
one, and the application always starts from whichever the profile happens to
point at.

Silent, which is what makes it worth recording rather than just fixing.
Nothing raises, nothing is logged, and the tailorer does its whole job — the
guard runs, the projects are selected, the diff renders. It rewrites the wrong
document well, and the employer receives a competent ML résumé for a backend
role. The only way to notice is to remember which résumé the profile points
at.

`packages/matching/pick_resume.py` scores each of the owner's base résumés
against the posting and takes the closest. Four things are load-bearing:

- **Tailored rows are excluded.** They live in the same table, and a résumé
  already bent toward another job is the one selection that would be actively
  harmful. `tailored_for_posting_id` is the discriminator — `publish.py` sets
  it on every tailored row including the uncacheable ones where
  `tailored_key` is NULL, `revise.py` carries it across an owner's edit, and
  it is a foreign key, so a tailored résumé always names a posting that
  exists and can never read as an upload by accident.
- **A win inside the noise is not a win.** Two résumés for adjacent roles
  score within thousandths of each other on most postings, and letting that
  decide would change the document an employer receives between two runs of
  the same posting. Below `MIN_MARGIN` the profile's own `base_resume_id`
  wins — the owner's standing choice is the tie-break, not the float.
- **The choice is recorded and then reused.** Approving a parked application
  re-enters the pipeline from the top, so re-deciding would let an upload
  between the two runs swap the document the owner reviewed. Same defect as
  `resume_pinned`, one screen earlier.
- **It takes the posting's text, not a `Posting`.** The apply pipeline hands
  `_tailor` a parsed page rather than a stored row — the parameter is `Any`
  for that reason — so depending on the model would have failed on the one
  caller that matters. Two existing tests caught it.

`/review` names the résumé it started from, its reason, and the runners-up
with their scores. A selection with no alternatives shown is unauditable, and
this decides which document an employer reads first.

The cover letter is written from the same document. A letter drafted off a
different résumé than the one attached would contradict it.

#### Requirements backed first (2026-11-21)

Similarity reads prose, and a posting states its stack in a line or two, so
`choose_base_resume` now asks first which readable base résumé backs the most
of the posting's direct requirements (`skill_links.direct_requirements`: the
graph's own reading, required, not one choice among several, quoted; résumé
skills by `gaps.resume_skills`, what `link_resume` saves). A whole requirement
more decides; between résumés that back the same number, similarity and the
noise rule above decide as before, and with no direct requirement read,
similarity decides alone. Sendability is still settled first, so a stub that
lists every tool cannot win on coverage either. The review screen shows
"Backs N of M required skills — not on it: …" and each runner-up's coverage.

Measured read-only on 200 in-area IT postings, 2026-11-21, with the profile's
v14 as standing choice: the pick changed on 11 (6%), every one v14 to v15 and
one more requirement backed; postings fully backed 107 to 112, mean share
backed 75% to 76%. Small because only v14, v15 and v2 pass the sendability
gate and they list nearly the same skills. `tests/test_pick_resume_coverage.py`.

#### A base per role, and the nearest role's (2026-12-04)

The owner keeps one base résumé per role (`Resume.role`, set with
`PUT /resumes/{id}/role`). Among the résumés that back the most direct
requirements, the posting's role decides before similarity, because the role
bases share most of their text and sit inside `MIN_MARGIN` of each other.
Owner, the same day: "if any new role appears it should pick similar or
nearest role". So a role base is chosen whenever one is on file, from the
nearest tier that has one (`nearest_role.nearest_roles`): the title's own
role, a role named past its qualifiers, a related role, the nearest roles for
its IT group (`GROUP_ROLES`), and past those the most similar role base. The
general base is chosen on coverage, or when no role base is on file. The
review screen's reason names the tier. `tests/test_nearest_role.py`,
`tests/test_pick_resume_role.py`.

### One regex was answering three questions about work authorization

Also reported from the source, also confirmed by running it. `filters.py` had a
single pattern list for sponsorship, and it was wrong in both directions at
once:

```text
"We do not offer visa sponsorship."                    kept      (wrong)
"We cannot sponsor now or in the future."              kept      (wrong)
"Candidates with or without sponsorship ... apply."    EXCLUDED  (wrong)
"US citizens only."                                    kept, unflagged
```

The first two are false negatives, and they are the *commonest* English form of
a refusal: the list matched literal phrases like `unable to sponsor` and never
learned negation, so `do not offer` sailed through. The third is the expensive
error — `without sponsorship` is a substring of `with or without sponsorship`,
a phrase that exists to say sponsorship is **not** a barrier, so the postings
that go furthest out of their way to welcome the owner were the ones excluded.

`packages/matching/eligibility.py` reads the posting instead of scanning it,
and four rules shape it:

- **Silence is not an answer.** A posting that never mentions sponsorship has
  said nothing — not "available", not "none". §2.2's caution about work
  authorization applies to reading as much as to answering.
- **Ambiguity is not an answer either.** `with or without sponsorship`, and a
  posting that both refuses and offers, are `AMBIGUOUS`. Neither excludes: a
  hard filter needs evidence, and a contradiction is not evidence.
- **Citizenship is a separate fact.** "US citizens only" is not a statement
  about sponsorship. A permanent resident needs no sponsorship and still fails
  it, and no employer generosity fixes it. It gets its own verdict and its own
  exclusion reason.
- **Nothing is inferred from an absence.** No OPT or STEM-OPT acceptance, no
  E-Verify participation, no history of sponsoring. A feed that labelled a job
  "OPT-friendly" because the posting happened not to mention visas would be
  inventing the one fact an applicant cannot afford to be wrong about.

`profiles.citizenship_status` is the profile half, and it is deliberately
**not** `work_auth`. §2.2 keeps that field verbatim for forms; this one is a
search filter (§1: the owner's input, not a reading of their profile) and is
never typed onto an application. NULL is what every existing row gets and means
unstated — the filter then *surfaces* an explicit restriction rather than
excluding on it, because dropping a posting on a field nobody filled in hides
real jobs, and parsing a legal status out of free text to decide which jobs the
owner ever sees would be the §1 violation in the other direction.

The feed shows the verdict with the posting's own sentence, every time,
including when the answer is "Unknown — verify with employer". A card that
carried an authorization line only when a restriction was found would teach the
reader that a missing line means "fine".

One incidental find, from a test rather than from reading: `Must be a U.S.
Citizen or Green Card holder.` split at the full stop in `U.S.`, so the
citizens-and-residents rule — which needs both halves in one clause — never
fired and the posting read as citizens-only. A permanent resident would have
been excluded from a job that names them.

### A posting could demand ten years and nothing would notice

`docs/BACKLOG.md` P7, and the half of it that is buildable offline. `Posting`
records no experience requirement at all, so a role asking for ten years
reached the feed ranked by cosine similarity alone — and §15 already records
what a cosine cannot do here: `filters.seniority_ok` exists because a Junior
Backend Engineer with an excellent technology match ranks in the top ten on
title and body similarity, and no amount of scoring refuses a rung.

`packages/matching/experience.py` reads the demand. **The split is the point,
not the number**: a years line under "Minimum qualifications" and the same line
under "Things we love" are different facts, and only a `MANDATORY` one is
allowed to exclude. `filters.experience_ok` checks it against
`profiles.max_required_experience_years`, and `rubric._experience` is where a
preferred demand the owner is under lowers a dimension rather than hiding a job.

Measured on 2026-11-28, the experience portion of a full rescore fell from
10.2 s to 3.9 s over 49,703 open postings. The reader checks for `year` or
`yr` before the years regex and still reads intervening headings before any
demand. Scoring passes the same immutable reading to the rubric. At the feed's
200-card limit, the experience read fell from about 60 ms to 36–38 ms.
The read-only comparison kept the original demand order, quotes, headings and
rubric results, and confirmed the chunk offsets for 20,573 descriptions.

Measured on the twelve real crawled postings in `tests/fixtures/golden/`, which
is where the rules came from rather than the other way round:

| | |
|---|---|
| postings stating a years requirement | 7 of 12 |
| demands found | 9, **all 9 classified** — none left ambiguous |
| ranges | read at the lower bound: `8–12+ years` is eight, `10-15 years` is ten |
| prose mentions of a year | "A Year at Palantir", "Come join us for a year" — neither is a demand |

Four decisions carry weight:

- **The smallest mandatory demand binds, not the largest.** One posting lists
  "8-10 years of experience in Strategic Finance" and "2+ years of investment
  banking"; this module cannot tell a conjunction from an alternative, so it
  keeps the posting at 2 and shows both. Hiding a job the owner might hold is
  invisible, which is the same asymmetry `locality.py` settled for an unplaced
  city.
- **Neither a connector nor an experience noun is sufficient.** `3+ years field
  experience` never says "years of" and `2+ years of investment banking` never
  says "experience", so a line counts when an experience noun follows nearby
  **or** the line opens with its years phrase — which is how a qualification
  bullet is written and is not how prose mentions a duration ("able to commit
  to 2 years in the role"). Lines are read one at a time so a duration cannot
  borrow the next bullet's noun.
- **An unrecognised heading clears the previous one.** Without that reset a
  years line under "Benefits" or "Pay Range Transparency" — both real headings
  from this corpus — inherits `MANDATORY` from a requirements list several
  screens above, and the filter excludes on a perk.
- **Three of the seven needed heading wording taken from the corpus.** `What We
  Look For`, `What you bring to the table` and `Your background looks something
  like this` were all unrecognised at first and read as `AMBIGUOUS`, which never
  excludes — so the filter would have looked armed and done nothing. Palantir's
  pairing is the one worth remembering: `What We Value` is the nice-to-have
  list and `What We Require` is the requirement, and the first reads like a
  statement of principles.

`tailor/ats.py::_REQUIREMENT_HEADING` is deliberately not reused. It answers
where the requirements *start* — it matches "What You'll Do" on purpose — and
cannot say whether a heading is asking or wishing, which is the only thing this
module wants from one.

**Nothing here touches the scorer.** `Match.score` stays the cosine for the
reason `rubric.py` gives at length, so the preferred half costs a visible
dimension and not a place in the feed. Tuning the ranking function here would
invalidate Gate 5 and bury the reason in a float.

#### Two filters the owner could not set

Found while wiring this one, and it is the defect §15 already records for
`citizenship_status` — a column, a schema, a filter and tests, with no control
anywhere, so the filter could never fire on real data.

**`target_seniority` had shipped exactly that way.** It has a measured payoff —
P@10 from 0.900 to 1.000 on the Gate 5 set — and the only way to set it was
curl or the MCP tools. `/profile` now has both controls, in a fieldset of their
own headed "Which postings you see", because §1's distinction deserves to be
visible on the screen: these narrow the feed and are never typed onto an
application.

Two details in the form are load-bearing:

- **The bound cannot go through the form's empty-string mapping.** `Number("")`
  is 0, and 0 is a real answer here — "only roles that ask for no experience"
  is what a new graduate wants — so a blank box mapped through it would become
  the strictest filter in the app rather than no filter at all.
- **The CHECK constraint is declared on the model as well as in the
  migration**, because `alembic check` is a gate and a constraint the models do
  not know about reads as schema drift.

`tests/test_experience_requirements.py` is in `GATE5_TESTS`. Its positives are
verbatim from the crawled corpus; what the corpus cannot prove is stated in the
module docstring rather than implied — **no posting in it puts a years line
under a nice-to-have heading**, so the PREFERRED path is exercised with real
heading wording around a constructed placement, and the filter's refusal to
exclude on it is argued rather than observed in the wild.

## §18: the feed could not be asked the one question that decides eligibility

`eligibility.py` has read sponsorship and citizenship out of a posting since it
replaced the single regex that was answering three questions (§15). The verdict
reached the match card and stopped there. `FILTER_KEYS` had 22 entries covering
location, seniority, pay, skills, education and freshness, and **none for work
authorization** — so the owner could read "states it does not sponsor" one card
at a time across a feed drawn from 14,892 postings, and could not ask the feed
for it.

This is the same defect §15 records twice for `citizenship_status` and
`target_seniority` — a column, a schema, a filter and tests with no control, so
it could never fire on real data — arriving through the other door. Here the
reading fires on every card and there was nothing to act on it with.

`sponsorship=available` and `exclude_citizenship_restricted` are the filters.
Five things are load-bearing:

- **An unknown is never a pass** (§16). `UNSTATED` is a posting that said
  nothing and `AMBIGUOUS` is one that said something unresolvable. Neither is
  an offer, and treating either as one would invent the fact `eligibility.py`
  exists to refuse to invent — one layer above the module that refuses it.
- **`include_unknown_sponsorship` is how the question is usually asked.** An
  explicit offer is rare, so `available` alone hides most of the corpus. With
  the switch the filter drops only a stated refusal, which is what someone who
  needs sponsorship actually wants day to day. Both halves are one key plus
  one switch rather than two vocabularies, because that is the idiom every
  other unknown-averse filter in `search.py` already uses.
- **Citizenship gets its own switch, not a sponsorship value.** A permanent
  resident needs no sponsorship and still fails "US citizens only", and no
  employer generosity fixes it. Collapsing them would rebuild the one-regex
  problem at the filter layer. It has no `include_unknown_*` twin on purpose:
  it excludes on a restriction the posting stated outright, so silence already
  keeps the posting and there is no unknown for a switch to widen.
- **The verdict is read only when asked for.** `authorization_reasons` returns
  before touching the posting when neither filter is set, because reading it
  scans the whole description and the dashboard's default request asks for
  neither — the cost the keyword filter is already guarded against, which
  §15 records falling from 2.5s to milliseconds.
- **It is a feed filter, not the scoring gate.** `filters.sponsorship_ok`
  already drops refusals when `Profile.needs_sponsorship` says the owner needs
  it, and that decides whether a `Match` row exists. This is the owner asking a
  question of the feed today. §1 keeps those separate and so does this.

**The verdict is read on every request, so it has to be cheap** (2026-11-27). Over the
8,579 matches the sponsorship and citizens-only filters cost 5.0 s a request, and
`read_posting` was 64% of it. It now checks the posting, then each sentence, for its topic
words first, and runs its patterns only where they can match: 0.72 s with the Rust matcher,
2.2 s without, verdicts identical on all 20,573 open postings. A new citizenship pattern
must contain a word `_CITIZENSHIP_WORDS` lists, or be added there.

`sponsorship` is a vocabulary rather than a boolean for the reason
`target_seniority` is a `SeniorityLevel`: a typo that reads as "no preference"
leaves the feed looking filtered with nothing to explain it. `sponsorship=yes`
is a 400 naming the accepted values.

**Three lists have to agree for a filter to work at all** — the bar writes a
key, `matches/page.tsx` forwards it, the API accepts it — and
`test_every_control_the_filter_bar_renders_reaches_the_api` holds all three.
Measured while adding this: no control was being dropped, so the test pins a
property that was true rather than fixing one that was broken. Five backend
keys (`us_only`, `remote_outside_california`, `allow_unknown_location`,
`allow_unknown_seniority`, `include_closed`) have no control and are reachable
only through a saved search or the API — deliberate, and the reason the test
asserts the bar's keys are a subset rather than asserting the lists are equal.

Where the idea came from is worth recording, because it was not a gap anyone
here had noticed. A friend of the owner's posted a four-agent LangGraph
architecture for a job assistant, and its worked example was *"Find Python jobs
in California that match my resume and explicitly offer sponsorship."* Three of
its four agents are things this repo does without a model, and its verification
agent answers a question `rubric.py` does not have — nothing here generates a
match explanation, so there is nothing to verify. What the post was worth was
the sentence: it asked the feed something the feed could not be asked.

**An assistant could not ask it either** (2026-10-07). The MCP tools reached
applications, résumés and the posting search, and nothing reached `/matches`,
so that sentence put to Claude Code had no tool to call. `my_matches` is the
feed over MCP. Three things about it:

- **It sends only what it was given.** Several of the feed's defaults are the
  owner's standing preferences (the search area is one), and a tool that sent
  its own default for each would overrule them without anyone having asked.
- **Its filters are held to the route's signature**
  (`test_every_filter_the_tool_takes_is_one_the_feed_reads`). FastAPI ignores
  a query parameter it does not know, so a filter spelt wrong in the tool
  would be sent, dropped, and read as no preference.
- **A match is cut to fifteen fields.** The feed's row carries the rubric, the
  legitimacy findings and the parsed requirements; ten of those would be most
  of a model's context. The tool's description also says the score is low by
  construction and not a percentage, which §15 found the dashboard getting
  wrong.

It reads and never writes: recording a decision on a match is still the
owner's, on `/matches` or `/swipe`.

## The keyword filter reads words, not letters (2026-10-20)

Asked for "software engineer ai", the feed's keyword filter, a substring test,
answered badly either way it was typed. As one keyword the role table read
"software engineer" and dropped "ai": 542 results, mostly not AI. As two, "ai"
matched inside "maintain" and "container". `keywords.py` replaced it. What a
later change could undo:

- **A keyword is whole words**, case aside, plural allowed: "ml" is not in
  "HTML", "go" is not in "Google", "c" is not in "C++".
- **Several words match as written; only a title also takes them near each
  other** (within `NEAR`, any order: "AI Software Engineer", "Software
  Engineer, AI Platform"). Nearness was tried in descriptions too, and over
  the live feed it matched one company's boilerplate ("open source software
  engineers and AI agents rely") on 20 unrelated postings, and words either
  side of a full stop.
- **A role name plus words finds the role's other titles only when the title
  says the words** ("Member of Technical Staff, AI Engineering", not "Member
  of Technical Staff - Inference").
- **A description is never split into words whole.** That cost 2-3.6s per
  search over the feed's 4,543 postings. A pattern finds where the keyword
  might stand and only a window around it is read; the pattern checks the
  character before a word *after* the word, which made it 3-30x faster with
  identical matches. A search costs 0.14-0.29s against 0.07-0.15s before.
- **The card's hits are read again for the page**, not carried out of the
  filter: grouping can put a different listing of the same job on the card.

Over the 4,543 open matched postings, before and after:

| Search | Before | After |
|---|---|---|
| `software engineer ai` | 542 | 50, every one an AI software role, all on the title |
| `software engineer, ai` | 927 | 538 |
| `ai` | 4,533 | 3,269 |
| `ml` | 1,574 | 497 |
| `go` | 4,090 | 1,344 |
| `react` | 276 | 197 |
| `software engineer` | 928 | 705 |
| `kafka`, `c++` | 81, 221 | unchanged |
| `machine learning` | 354 | 359 ("machine-learning" now counts) |

`software engineer` lost 229 postings that only ever said "software
engineering". That is the narrowing working, not a loss: the role filter is
the question "is this job a software engineer job".

## Postings with no description jammed the embedding batch (2026-10-26)

The owner asked why new postings were not all embedded. Of 19,768 open
postings, 8,382 had no vector: 7,846 Workday postings with no description
(the list endpoint returns none; the bounded detail pass fills them later)
and 536 older postings that had text.

`postings_needing_embedding` selected open postings with no vector, newest
first, 2,000 a pass. `embed_postings` skips a posting with no description, so
those never got a vector and were selected again on every pass: all 2,000
places, measured. Only postings newer than the jam got through, which is why
a crawl's new postings were embedded and the 536 never were. A Workday
posting whose description arrived later from the detail pass waited behind
the same jam.

The selection now requires a description, the rule `embed_postings` and
`chunks.chunk_postings` already used. On the live database the next pass
selects exactly the 536. `tests/test_incremental_matching.py`.

## Refused postings jammed the scoring batch (2026-11-28)

The scoring twin of the jam above. `postings_needing_scoring` took the newest open
postings a profile had no `Match` row for, 2,000 a pass, and `score_and_store`
writes no row for a posting a hard filter refuses, so every pass took the same
refused postings again. Measured read-only on the live database: 41,251 open
postings had no `Match` row, the newest 2,000 were all refused (612 on seniority,
459 on sponsorship, the rest mostly the search area), and **11,631 that pass every
hard filter were behind them, never scored**. The feed held 8,579.

A refusal is now a `MatchCheck` row (`match_checks`), and the selection passes over
a posting whose check still holds. What a later change could undo:

- **Not a zero-score `Match`.** `active._unseen` is "no Match row", the one
  labelling stream that can measure what the filters drop, and zero-score rows
  would empty it while `/labels/summary` still said the corpus had escaped the
  shortlist (`test_a_refused_posting_is_still_unseen_for_labelling`).
- **A check expires with what decided it.** It must agree with the profile's
  `filters_digest` (the fields in `FILTER_INPUTS`, `search_remote_outside_california`,
  the seniority applied, and the source of every module in `FILTER_MODULES`, so a
  new place in `locality.py` reaches the postings it refused) and with the posting:
  `content_hash`, and the location columns the filters read beside it, which a
  backfill can change without the hash. Without the expiry this is the same bug
  facing the other way. Source scans hold both lists to `filters.py` and its imports.
- **No `content_hash`, no check.** Nothing could then say the posting changed, so
  it is taken every pass, as before. None of the 49,703 open postings lacked one.
- `full=True` ignores checks, as it ignores matches.

After the migration the first passes write the checks, 2,000 a pass newest first,
about 21 passes to reach every refused posting; the count of unmatched, unchecked
open postings should then stay near the size of a crawl.
`tests/test_scoring_backlog.py` (gate 5).

## A match is scored again when its text changes (2026-11-30)

The other half of the selection above: it took only postings with no `Match`, so a
posting first scored on its title (Workday, Oracle and Rippling lists carry no
description) kept that score after its text arrived, from a crawl's five detail pages
or `make backfill-descriptions`, whose own docstring says it scores what it fills. On
2026-11-30 two backfills left 287 matches scored before their text. Rescored, 11
failed a hard filter the text revealed (required years, sponsorship) and were
withdrawn; the 276 kept had had no body similarity in their score.

`Match.content_hash` is the posting's hash the score was computed from, and the pass
takes a match whose hash differs. What a later change could undo:

- **NULL means not known**, so rows from before the column are scored again once
  (the migration writes no backfill: the posting's current hash would claim every
  old score was made from today's text).
- **A refused match the owner decided on keeps its row** and its old hash; the
  `MatchCheck` written beside it is what stops the pass taking it again.
- **A posting with no hash never makes its match stale**: nothing could say it
  changed, and a decided, refused one would be taken every pass.

### Requirement evidence version 3

`required_skills.py` handles explicit, single-skill demand questions separately
from mention ranking. Its full candidate scan uses `skill_vocab` spellings,
including aliases, applies existing area/level/place rules, then classifies
requirements before selecting examples. An unread source prevents an exact
required total. Compound skill or role questions retain existing retrieval.

`requirements.py` records option status before truncating quotes, recognizes
Essential headings through the shared experience reader, and compares skill
clauses independently. Current stored readings are reused. Stale readings are
re-extracted in memory where source text exists; no live backfill is automatic.

### Place and remote intent

Recognized Bay Area names are consumed as regional constraints before choosing
search subjects. Their full original surfaces still prefer the named city;
sharing the word San does not make San Jose a San Francisco match.

An explicit remote work request filters every candidate path before selection
and full-set counts. Its percentage denominator remains all in-area postings.
Requirement and sponsorship paths retain the same mode constraint. The shared
locality reader rejects technical and negative remote mentions; negative
metadata overrides weaker company prose. Counts describe work-mode evidence,
not an independent verification of applicant eligibility.

## Opt-in Qwen search (2026-11-02)

`CHAT_QWEN_SEARCH` defaults to false. `chunk_search.py` owns the chunk space
and its ranking query. Qwen compares only its stamped vectors; postings without
a current Qwen row are reached by their one posting vector (they kept their
bge-small chunks too until those went on 2026-11-22). Ranks, never distances, merge the spaces. Closed postings,
stale offsets and the existing company/area/place/level predicates still apply.

A failed local question embedding returns the original bge-small search with
its reason on `Retrieval.embedding_fallback`. The chat context carries that
reason, and reply construction repeats it in code, including fixed and evidence
selection replies. Coverage reports Qwen and bge-small fallback separately.
The optional semantic-candidate experiment uses the selected spaces; Qwen mode
never fills an empty keyword result. The original setting-off behavior stays
unchanged, including the existing semantic experiment.

Tests use synthetic 384- and 2,560-wide vectors and patch the query embedder.
The session fixture keeps a developer's opt-in from loading a model in the
ordinary suite. The feed, matching scores, ingestion and workers are unchanged.

The real-search measurement and recommendation are in
`.claude/rules/assistant-search.md`, dated 2026-11-02. Reranking only: natural
44/56 → 43/56, paraphrased 4/56 → 5/56 in the five shown. Qwen plus semantic
candidates: 45/56 and 15/56, with warm medians 6.58/6.83 s versus 1.59/1.94 s.
Both switches stay off by default; new semantic finds need grades before
promotion. Question-by-question results are in `docs/evaluations/qwen-*.csv`.


`CHAT_QWEN_ONLY` (2026-11-17, owner's request) makes Qwen the only model: it also orders
keyword matches, bge-small is never loaded or scanned, and a question it cannot embed is
refused rather than searched with bge-small. Details: `.claude/rules/assistant-search.md`.

### Owner review: exact Qwen discovery only (2026-11-02)

The earlier Qwen keyword reordering is superseded. Keywords retain bge-small;
Qwen is lazy discovery, with one materialized distance scan and a grouped best
span per open/current posting reused within that question. The materialized
scan avoids the current-hash join's bad row estimate and vector PK lookups.
No cross-question cache or ANN query/index is shipped. Model lifetime belongs
to the question scope; local release happens once and failure warns rather
than replacing the provider error.

Final affected tests: 916 passed; lint, formatting and mypy passed. Controlled
copy evaluation: natural top-five 44 → 46 and paraphrased 4 → 12 with semantics;
listed paraphrased 10 → 31. Other semantic finds are ungraded. Qwen alone
changes 0/195 saved heads, semantics 125/195. Warm semantic medians 7.02/7.40 s
versus the fresh 3.41/4.22 s baseline still miss the added-1.5-second goal.
Keep both flags off for now; if enabling discovery, enable both together.
The owner already imported live vectors: activation is settings plus API
restart. Full method, old/new numbers and the copy-only HNSW probe are in
`.claude/rules/assistant-search.md`; old CSVs remain historical evidence.

### Accuracy-fix integration (2026-11-04)

The conditional remote-role percentage and quantified framework-choice fixes
were integrated with current `main`, including Qwen discovery and exact-city
filters. The existing posting-share regression first reproduced a
`ValueError` because `_matching_totals` now returns four fields. Read its
`total` attribute while retaining the role population, company, seniority,
city and open-posting constraints. Framework alternatives still use extractor
version 4 and preserve separate direct requirements. Stored postings, frozen
evaluation labels and the shipped search defaults were left alone.

## A description offers remote work only by saying so (2026-11-04)

The 500 paraphrased questions found 72 of their 500 target postings on-site outside California
and kept in the search area because their description said "remote" somewhere. Over all 16,251
open postings with text, 1,020 were kept that way. The words were a hybrid schedule ("onsite
Tuesdays through Fridays, with the flexibility to work remotely on Mondays"), a perk ("Remote
workspace stipend", "four weeks per year of fully remote work"), pay fine print ("Maryland,
Colorado, Washington and remote workers"), boilerplate, a scam warning about "remote interviews",
an FAA "Remote Pilot Certificate", "remote attestation", or LinkedIn's `#LI-Remote` tag.

`locality._declares_remote` now wants the description to say this role is remote:
`_REMOTE_DECLARED_RE` ("Work location: Remote", "This full-time position is remote", "a fully remote
position", "can be performed remotely", "Remote: Available for candidates outside these
locations", "a remote-first company", "Other locations are remote", "a home-based role"), or an
offer that ends its sentence ("You can work remotely.", "WFH is available."), which "work
remotely on Mondays" and "Work From Anywhere 4 weeks per year" do not. A pay table's "If this role is remote" is
removed first, and a declaration narrowed to one place in the words after it ("within 50 miles of
Washington, DC", "based in Dallas") does not count, since the owner cannot take it from
California. A location or title still declares a working mode with `_REMOTE_RE` alone.

A bare "CA" listed beside a Canadian province code is Canada (`_canada_by_its_parts`): Iron
Mountain writes country | region | city, and "CA | BC | Burnaby" was California.

Measured read-only on the live database, 19,245 open postings: 973 left the search area and 3
joined; 2,336 postings no longer read as remote and 33 newly do (wording the old rule missed, such
as "can be performed remotely"). Of the 72 suspect 500-set targets, 70 left the area; the other 2
declare remote work. In a random 25 of the lost remote readings, 23 were the kinds above; the 2
real ones ("a fully-remote company", "Other locations are remote") are now patterns.

**It has to be cheap, because it is read on request** (2026-11-27). `_declares_remote` was
1.6 ms a description, and the assistant's "how many remote jobs" reads 16,195 of them: 31 s a
question, as long again the second time, since the 4,096-entry cache evicted each verdict before
it was asked for again. It now screens each description first, and caches 65,536 verdicts. With the Rust matcher the
screens are looser forms of the three patterns that `loosen.py` derives from them, so a new
alternative is screened with no list to update: "how many remote jobs" 4.1 s the first time,
2.9 s after, the feed's first load 0.3 s. Without it, a word every `_REMOTE_DECLARED_RE`
alternative needs (`_DECLARATION_WORDS`): 11.0 s and 2.9 s. Verdicts identical on all 20,573
open descriptions either way. A new alternative must still contain one of those words, or add
it there, for the reader without Rust.

What a later change could undo:

- **The same reader serves the feed, the scoring gate and the assistant's "remote" filter**
  (`reads_as_remote`), so "remote backend jobs" now finds fewer postings, by design.
- **`#LI-Remote` is not a declaration.** It is how a recruiter files the posting on LinkedIn,
  and on these boards it marks home-based territory roles ("Territory Manager - Nashville").
- **Not caught:** "remote work may be available for highly qualified candidates" is left out on
  purpose, and so is a role whose only evidence is wording no pattern lists. A "home-based
  role" counts, as `tests/test_remote_work_evidence.py` already held, territory roles included.
  `tests/test_remote_declared.py` holds both directions.


## Location vocabulary audit (2026-11-18)

Read-only `make audit-locations` over 53,790 open postings on main:
UNPLACED 12,847 -> 12,576 (1,837 -> 1,825 distinct labels), text-based search
area 26,354 -> 26,083. The eight regression labels are Chihuahua, DLF CYBERCITY
12B, Cork, Ranjangaon, Baja, Guangzhou Juncheng, Gratkorn and Sysco Regina.
The patterns also settle four related labels: total 271 newly excluded postings.
All four Sysco Regina postings now classify abroad. This is the audit's text
classification, not a claim to have rewritten existing structured source facts.
No live rows or settings were changed. Count-only labels and employer site
names with no geographic evidence remain unknown; US state qualifiers and a
California office beside a foreign office still keep their normal precedence.

A US state immediately before the country takes precedence over an
ambiguous city name. City, county, country addresses count as outside
California only for recognized non-California counties when the city is
not a known California place. A repeated US country suffix can separate
comma-delimited offices so a California office still keeps the posting.

Primary provenance for the less obvious site labels:
- Sysco Regina: https://www.sysco.ca/location/regina
- Ranjangaon: https://www.jabil.com/global-entities.html
- Gratkorn: https://www.nxp.com/company/about-nxp/worldwide-locations/austria:AUSTRIA
- DLF block 12B: https://www.dlf.in/offices/pdf/magazine/DLF-Offices-Pulse-vol-7.pdf
- Guangzhou: https://www.nxp.com/company/about-nxp/worldwide-locations/greater-china:CHINA

These are the foreign labels in the audit's initial 25 most frequent unplaced
strings, plus the owner's Regina example. The 1,825 remaining labels are not
all foreign: count labels, US places, ambiguous names and unreviewed foreign
places still need source evidence. `tests/test_location_area.py` covers each
added label, remote foreign rejection, mixed offices, and unchanged unknowns.

## §16: additions of 2026-09-14, and what must not be undone

Moved here from the root `CLAUDE.md` on 2026-10-26, word for word, so it
loads only when work touches this directory. The root file keeps the
section heading and its safety rules.

Built against `docs/PROJECT_AUDIT_2026-09-14.md`. Each line is a property a
later change could quietly break.

- **Unknown is never satisfied.** No pay, a figure with no period, a skill
  outside a requirements heading, or no education: each fails its filter
  unless its `include_unknown_*` switch is set. Extractor v2 exists because
  sampling the live corpus found benefit budgets read as pay and `€95.000`
  read as 95; 6,465 of 14,892 postings state pay after the fix.
- **Search preferences are not profile answers.** `search_preferences` is its
  own table and `FILTER_KEYS` refuses anything the feed does not read.
- **Merging is conservative.** Never across companies, never within one
  source, never with differing requisition ids, never after an owner split.
  Grouping adds a link; no posting, match or application row changes. Storage
  is a separate rule: one company's listings with the same title, place and
  text word for word are one post, stored once (owner, 2026-12-07;
  `packages/crawler/copies.py`), so grouping never sees those twins.
- **Base and personalized scores stay separate.** `Match.score` is never
  rewritten; `personalized_score` is computed on read and every adjustment is
  explained. `/ranking/evaluation` reports no learned model and refuses
  promotion below 100 owner grades from two streams.

## Lexical embedder, IDF and scoring passes (2026-11-28)

Over the 49,703 open postings (20,573 with descriptions, 126.8 MB, stamped `lexical-idf@2` at
revision 3), a 2,000-posting matching pass spent 2.8 s in `LexicalEmbedder.encode` and 10.2 s
in `score_posting`, `DocumentFrequencies.from_texts` took 16.1 s, and full-corpus encoding took
25.9 s. Under the profiler (`rust-anything profile`), `score_posting` tokenized each description
four to five times and the profile on every posting (27%), scanned `siblings` linearly in
`legitimacy._reposting` (17%, quadratic on `make rescore`), hashed every token occurrence with
sha256 in `_bucket` (7%), recomputed `math.log` per occurrence in `DocumentFrequencies.weigh`/`idf`
(10%), and scanned `_proper_nouns` twice per posting (7%).

Five pure-Python changes cut those passes with zero bit changes (`tests/test_lexical_speed.py`):

- `_bucket_for(token, dim)` is memoized (`maxsize=131_072`, above the ~70k corpus vocabulary);
- `DocumentFrequencies.idf_table()` builds per-term and unseen IDF floats once on first lookup;
- `_THOUSANDS_RE` matches `,` before its lookbehind, `_tokenize_tuple` caches 512 immutable token
  tuples (`tokenize` still returns a fresh `list`), and `keyword_overlap` reads title and body
  tuples separately instead of concatenating and re-tokenizing;
- `_proper_nouns_cached` caches 512 immutable sets (`_proper_nouns` still returns a fresh `set`);
- `legitimacy.sibling_index` groups sibling ids by `(company_id, lowered_title)` once in
  `score_and_store`, turning `_reposting` from $O(N^2)$ to $O(1)$.

Measured read-only on the live corpus: 2,000-posting `encode` 2.79 s → 1.86 s, 20,573-posting
`encode` 25.94 s → 15.36 s, 49,701-doc `from_texts` 16.10 s → 10.44 s, and 2,000-posting
`score_and_store` CPU 10.18 s → 4.40 s (a 2,000-posting pass 13.0 s → 6.3 s). Every token list,
70,320-term DF count, and IEEE-754 float64 vector (`0 / 20,573` packed-byte mismatches) is
identical to the frozen oracle, and 500 sampled live rows match their stored `pgvector` float32
bytes.

What a later change could undo:

- **Float addition order in `encode_one` is part of the vector.** `Counter(_tokenize_tuple(text))`
  iterates in first-seen token order; sorting terms or parallelising bucket accumulation changes
  rounding under the same `lexical-idf@2` stamp.
- **Keep this in Python rather than Rust** unless a new stamp is chosen on purpose: Python's
  `str.lower()` uses Python 3.12's pinned Unicode 15.0 tables while `rustc` stable tracks newer
  Unicode releases, and `f64::ln` is not guaranteed 0-ULP identical to `math.log` across macOS and
  Linux `libm`.
- **Cached helpers must return immutable values**, copying to `list`/`set` at the public boundary
  so callers that mutate a return value cannot poison the cache.

## The job-health warning says only what was seen (2026-12-23)

It showed on 50,345 of 71,484 open matches. 43,020 were jobs whose
description had never been read, called "0 words; too short", and two open
jobs with one title were called reposted. It now shows on 1,441.

- **A description not read is `unread`**, a tier of its own: not a doubt, and
  not a pass. The Matches page and the shared copy show nothing for it.
- **Listed again** means the same company, title and place, with an earlier
  listing that closed within 90 days before (`REPOST_WINDOW`). The scorer
  asks for the closed ones by itself (`score.closed_listings`): its batch is
  the open postings, so it could never see them.
- **A warning with nothing to list is not shown** (`fit._live_doubts` and
  `LegitimacyPanel`, which say the same).
- **`make refresh-job-health`** reads the stored matches again and changes
  that one key. It counts, and writes only with `write=1`.

## A closing date only when the posting states one (2026-12-23)

`closing.closing_date` reads "apply by", "applications close" and the like,
with only filler between those words and the date. No year, two different
dates, "at least until", a start date, or a day over 400 days ahead gives
none. It is read when the Matches row is built, 16 ms for 50 rows, and shown
only: it never scores, orders or filters. Of 33,632 open postings with text,
191 state one and 15 close within a week; 22 read by eye were all right.
`tests/test_closing_date.py`.

## The jobs the hard filters hide can be looked at (2026-12-23)

`/hidden` counts and lists `match_checks`, the refusals the matching pass
keeps, by kind: place, sponsorship, citizenship, clearance, level, experience
(`hidden.kind_of` reads the filters' own words, and an unknown one is
`other`). It reads only. IT roles by default, in the counts and the list
alike: that day 1,071 hidden for place, 678 for clearance, 672 for
sponsorship, of 15,295, 1,214 and 2,111 in all. A refusal written in new words
needs its line in `kind_of`; `tests/test_hidden_jobs.py` holds it to
`apply_filters`' real output.

## The rule is strict: California, or US-remote (2026-12-24)

Owner: "make it has a rule california anymode and us remote only". Until then the area
kept what it could not place (`UNKNOWN`, `UNPLACED`, a bare "United States"), as the
sections above say; those reasons still explain the lists, not the rule. On 13,522 open IT
postings the loose reading kept 12,174 and the rule keeps 10,041. Of the 2,133 it leaves out,
672 name only the country, 281 a US place without a word on remote, 158 nothing, and the
rest a place no rule reads, mostly abroad. No posting the loose reading left out came in.

What must hold:

- `area_exclusion(allow_unknown_location=False)` is the rule, and every reader passes
  `Settings.search_unstated_location` (shipped false). Only the crawler's store decision
  passes True, so a job appears once its page says it is remote.
- **The first pass reads no description.** `prose_can_keep(reason)` names the reasons a
  description can undo. A reader that skips it drops jobs that are remote only in their text.
- One American office that is remote is enough. Where some offices say remote, only those
  count: "Remote - Poland; New York, NY" is on-site here. "Remote (North America)" counts.
  The owner asked for this the same day: a job may list other countries, "but mainly it
  should be available in US". Of 96 open IT jobs that name both, 71 are in.
- `postings.is_remote` counts when it is true and the title and location do not say on-site
  or hybrid. False outranks the description, never a location that says remote.
- "United States" with a Californian city in the title is that city.
- A Californian city missing from the lists in `locality.py` is now a job not shown. Add it.
- The test suite runs on the loose reading (`conftest.LOOSE_AREA`), because most of its
  postings give no location. `tests/test_search_area_everywhere.py` runs each reader strict.

## A job whose place is only "Remote" has to name the US (2026-12-24)

Owner: "for 1730 remote check if they mention US again then hide them". The
strict rule read a bare "Remote", "Worldwide" or "Global (Remote)" as US remote.
Of 1,730 such open jobs that never said "United States" or "USA", 1,088 name it
another way ("US", a state, a large city, a US time zone, or what only a US
employer offers, such as a 401(k)) and stay. 642 (202 IT) do not and are
hidden, 319 of them with no description yet.

- **`us_mentions.names_us` reads the title and the description**, and the
  board's country field counts too. Case decides most of it: "ABOUT US" is a
  heading, "PT" is physical therapy, and "outside the US" is not a mention.
- **It never admits a job placed abroad or on site.** It is asked only where
  the place names nowhere (`remote_without_a_place`).
- **The first pass reads no description, so its reason has to be one
  `prose_can_keep` accepts.** The two totals in `retrieve.py` skipped any body
  with no word of remote work in it; for these the place already said remote,
  so that shortcut does not apply to them.
- **The job page is still read** (`may_be_in_area`). Asked the area rule
  alone, a job with no text would be left unread and stay hidden for good.
- The crawler stores these as before.
