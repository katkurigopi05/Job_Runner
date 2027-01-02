---
paths:
  - "packages/matching/retrieve.py"
  - "packages/matching/rerank.py"
  - "packages/matching/roles.py"
  - "packages/matching/gaps.py"
  - "packages/matching/evidence.py"
  - "packages/matching/chunks.py"
  - "packages/matching/chunk_vectors.py"
  - "packages/matching/query_vectors.py"
  - "packages/matching/chunk_search.py"
  - "apps/api/routers/chat*.py"
  - "tests/test_chat*.py"
  - "tests/test_retriev*.py"
  - "tests/test_qwen_search.py"
---
# Notes on the assistant's search

Moved here from the root `CLAUDE.md` on 2026-10-11, word for word, so they
load only when work touches the files named above. "§N" below is a section of
the root file, which keeps every heading and says where each section went.

## From §14: The assistant

### Retrieval: answering questions about the postings themselves

The context above was fixed — counts, profiles, one application, three
replies — so "which open roles use Kafka?" had nothing to be answered from.
`packages/matching/retrieve.py` finds the postings a question is about and
the chat route puts them in the context as `[P1]`…`[P5]`, with an excerpt,
the company, and the owner's application status if there is one. The model
is told to cite them; the reply's `sources` marks which it did, read out of
the text rather than taken on the model's word, and the dashboard lists the
cited ones first. It used to list only those; §20 records why it no longer
does.

Four things are load-bearing, and the first two were each found by running
it against the owner's database rather than by reading it:

- **It only searches when the question is about postings** — a job word, or
  a registry company named in full. The first version always searched, and
  "what needs me?" came back with five HelloFresh customer-care roles from
  Manila. Corpus rarity cannot make this call: "me", "waiting" and "replies"
  are rare in job postings precisely because postings do not talk that way.
  A question that is not searched says so in the context
  (`POSTINGS: not searched`), for the same reason withheld mail does.
- **Keywords decide relevance; embeddings only decide order.** A pure
  vector search for the Kafka question returned one posting mentioning Kafka
  and four sharing "open" and "roles". Now a posting must contain one of the
  question's distinguishing terms — IDF-weighted, word-bounded so "rust" is
  not "trust" — and vectors re-order those matches by RRF. The keyword scan
  reads every open posting, including the 6,833 of 19,018 with no usable
  vector, which no vector search can see; in the fusion such a posting takes
  the middle vector rank rather than none, or the best keyword match could
  drop out of the top five for lacking an embedding. (The commit that added
  this called all 6,833 unembedded. 6,769 are; the other 64 carry a vector
  with no `embedding_model` stamp, so no question can be encoded into their
  space and they are skipped the same way.)

  Framing words are never search terms, and rarity cannot be trusted to
  remove them: "me" is in 1.9% of postings, and "Show me forward deployed
  engineer jobs." came back as five Pleo postings saying "Show me the
  benefits!". So the question's framing ("which open roles") and the asker
  ("show me", "find", "I'm looking for") are listed explicitly.

  Vectors answer alone only when the question has *no* distinguishing term —
  "any data engineering roles?", where both words are in most postings. Never
  when the terms matched nothing: bge-small's similarity is almost never zero,
  so "roles using Zig?" would otherwise get the five nearest postings whether
  or not any says Zig.
- **One vector search per embedding space, never across.** The owner's
  database held 10,185 bge-small vectors and 2,000 `lexical-idf@2` ones side
  by side. The question is encoded once per space, each space is searched
  only against its own rows, and a space nothing can encode into — a retired
  model, idf weights from a superseded revision — is counted as unsearchable
  rather than approximated.
- **Coverage is part of the answer.** "None found" over every open posting
  and over a vector-reachable sixth of them are different answers, so the
  context states how many were searched and the model is told to repeat it.

**§2.8 is unchanged.** The question is embedded locally, and nothing in
retrieval calls a provider. What it adds to the context is employers' public
posting text plus the owner's own application statuses, which go wherever
the rest of the context goes under the per-question provider choice above.
Recruiter mail gating is untouched.

**Chunks, not one vector per posting** (2026-10-01). A posting's single
vector covers what bge-small reads, its first 512 tokens, and postings run to
a median 5,874 characters with the requirements last. Of the 143 postings
that mentioned RAG, the mention fell inside the embedded window in 27, and a
semantic search for "RAG" found none of them in its top 50. The fix is the
owner's own DP-800 recipe (`AI_GENERATE_CHUNKS`, fixed 500-character chunks
overlapping by 25 percent, 125 characters; read as 25 characters until
2026-11-06, see the end of this file): `matching/chunks.py` splits each open posting,
`posting_chunks` stores one `halfvec(384)` per chunk, and search ranks a
posting by its best chunk. Measured before building, chunking took "RAG" from
0/10 to 4/10 in the semantic top ten; float16 halved the vectors (124 to 62
MB) at the same top-10 precision.

Four things are load-bearing:

- **Keywords still decide relevance.** Chunk ranks feed the same RRF, last,
  so they override a posting's one-vector rank, never the keyword pool. The
  DP-800 hybrid (top 15 from each side, unioned) put "Supervisor Sanitation"
  second for "RAG": bge-small reads it as the cloth.
- **Offsets, not text.** A chunk is `(start, length)` into the normalised
  description, plus the `content_hash` it was cut from. A chunk whose hash no
  longer matches its posting is ignored by search and replaced by the next
  pass, never read at the wrong place.
  A posting with no text keeps no chunks at all (2026-11-02): one that loses
  its description, or that the backfill leaves without one, has its chunks
  deleted by the next pass, so the index holds only postings with text.
- **Only Qwen chunk vectors (since 2026-11-22).** Chunks were embedded with
  bge-small, its queries carrying bge's search prefix, until the owner
  replaced it with Qwen3-Embedding-4B (see the section of that date). The
  pass now cuts offsets only, whatever `EMBEDDING_BACKEND` says.
- **384 dimensions, not DP-800's 1536.** That is Gemini's embedding size;
  using it here would send every posting chunk and every chat question to
  Google, ending the property that retrieval runs on this machine.

The matching pass after each crawl chunks up to 500 new postings;
`make chunk-postings` clears a backlog.

**Questions that name a company or a title** (2026-10-01). Measured on 18
questions built from the owner's data, 10 found what they named. Now 17;
the eighteenth names a company with nothing open, and the context says
"no open postings at Mistral AI" rather than leaving the model to read
silence as no match. Four rules:

- **A bare title is a postings question** when every word of it is in some
  open posting's title. That keeps "did the hiring manager reply?" out, as
  does treating "hiring manager" as a person rather than the job word
  "hiring".
- **A company has aliases**: the bracketed name on its own ("CoreWeave"),
  the name without it ("Weights & Biases"), and either without a suffix like
  AI or Labs when what remains is in at most 2% of postings. "Mistral" names
  Mistral AI; "together" does not name Together AI.
- **A title match counts twice** in the keyword score.
- **A posting whose whole title is in the question goes first**, longest
  title first, two words at least, found by its own lookup so it never loses
  its place in the 30-posting keyword pool. "Director, IT Operations" needed
  it: "it" is a stopword and dozens of Director titles tied ahead.

**The search area applies here too** (2026-10-02). The feed kept to the
owner's area — its top 200 were all in the Bay Area — while the chat search
read a posting's location only to print it: 11 of 25 answers to five
ordinary questions were in London, Tokyo, Singapore, Toronto and Stockholm.
Now 0 of 25. Three rules:

- **The feed's rule, not a copy.** `locality.area_exclusion` (first written
  in `search.py`) is the one statement of the area; the scoring gate, the
  feed and `retrieve` all call it, so they cannot drift. `SEARCH_US_ONLY=false`
  turns it off for the feed and the chat. See §15, *Three rules for one area*.
- **Filtered before the pool is cut.** With the area on, the keyword scan
  reads 120 matches rather than 30 and the area cuts them back, so a foreign
  posting never takes a place in the re-ranking an in-area one could have
  had. The vector-only path widens the same way.
- **Waived when the question names a place outside it**, read by
  `locality_of`: "jobs in London" is a question about London. And what the
  area left out is stated in the context, so "jobs at Faculty" gets "no open
  postings at Faculty in the search area; 20 left out" rather than reading
  as a company that is not hiring.

Measured live on 2026-09-30, llama3.1 answered the Kafka question citing five
postings that all mention Kafka. A search costs 0.1–0.9s against 19,018
postings; the first call in a process also loads bge-small, about 4s, in a
worker thread so the event loop is not held. The keyword scan is two passes —
one combined regex, then per-term scoring over a materialised CTE of the
matches — because one regex per term over every row took 3.1s for eight
terms against 0.8s this way. There is no vector index on
`description_embedding`, so the vector half is an exact scan — if an ivfflat
index is added, the per-space filter makes it approximate.

## §20: what asking the assistant real questions found

On 2026-10-03 the assistant was asked real questions against the owner's
database, first with llama3.1 and then with Nemotron on OpenRouter, and every
cited posting was checked against its stored text. Search was mostly right.
What reached the model was not, and the dock hid what the model then missed.
Six defects, each with a test.

**The excerpt hid the evidence, and this was most of it.** Both models "under-
cited" — llama3.1 cited 2 of 5 Kafka postings and answered "no roles use Zig"
over the one posting that does. The models were answering correctly from what
they were handed: `excerpt()` showed the asked-about word in **88 of 140**
retrieved postings that contain it (30 technology questions). Two causes:

- It scored windows on the question's own words, including ones the search
  drops for being in most postings. "use" is in 57%, so "easy to use" tied
  with the window naming Kafka, and the earlier one won. It now scores on the
  terms the search used.
- Windows started only at sentence boundaries. A requirements list without
  full stops left Starburst's "Production RAG pipeline" 1,247 characters from
  the nearest start. Windows may now also start a little before each match.

After: **140 of 140**, and no posting where the old excerpt had the word and
the new one lost it. On the same question Nemotron went from citing 3 of 5 to
5 of 5.

**Asking verbs were searched for.** "mention" is in 1 open posting and "RAG"
in 134, so "Which roles mention RAG?" ranked "be sure to mention that bonfires
are your jam" first. The §14 framing list now carries the asking verbs —
mention, say, talk about, refer, contain, involve, ask — each measured rarer in
postings than a typical subject.

**The dock listed cited postings only.** §14's reasoning, that listing the rest
would present context as evidence, holds for what sits under the answer, so
cited postings still do. The rest follow under "not cited in the answer". With
the old rule, a model that overlooks or denies a posting leaves nothing on
screen to contradict it.

**Citations the parser could not see.** Nemotron writes `【P1】` and opens list
lines with `- P1:`. Both now count; a bare `P1` mid-sentence still does not.

**"What needs me?" missed the forms waiting to be finished by hand.** The
context carried counts by status, and `failed: 4` cannot say that three were
`manual_completion_required`. A `WAITING ON YOU` section now uses
`notify.needs_owner`, the doorbell's own definition, so the two cannot drift.

**Green-card holders were read as excluded.** "U.S. citizenship or permanent
residency" and "U.S. citizenship or U.S. permanent resident" both read as
citizens-only: "residency" is not "resident" plus a suffix, and the second
"U.S." stopped the gap at its full stop. Letting the gap cross any full stop
was tried first and swept CoreWeave's export-control clause, on 103 postings,
into a residency rule — its options (B) and (C) admit people who are not US
persons. The gap now crosses only a "U.S." in front of the noun, and that
clause is pinned as unstated. Exactly 3 open postings changed verdict. The 48
"U.S. Person" export clauses already read as citizens-or-residents before this
change were not revisited; refugees and asylees qualify under that definition
too.

### Text, semantic and hybrid retrieval, measured

The shipped hybrid lets keywords decide relevance and vectors only order the
matches (§14). That cannot reach a posting worded differently from the
question, so it was measured against the alternatives, offline, on the live
corpus:

| | known item, natural (MRR) | known item, paraphrased (MRR / Hit@20) | judged P@5 |
|---|---|---|---|
| text only | 0.645 | 0.106 / 25% | **90%** |
| semantic (bge-small chunks) | 0.581 | **0.335** / 50% | 65% |
| hybrid, shipped | **0.756** | 0.147 / 31% | 82% |
| hybrid, RRF union | 0.632 | 0.291 / **56%** | 80% |

Known item: 16 random in-area postings, a question per posting written by
Nemotron in two forms, the second forbidden from reusing the title or any
technology or product name. Judged: 8 open questions, the top 5 of every mode
pooled, shuffled and graded 0–2 by Nemotron from two windows of each posting.

Read it as: the shipped design is right when the question names its subject,
and blind when it does not; semantic search reaches paraphrases and pays for it
in near-topic noise ("fraud detection for payments" returned a Security
Incident Responder). **Nothing was changed on the strength of this**: 16 and 8
questions, one free model as writer and judge, and the "natural" questions
nearly all named a company, which only the shipped path filters on. It is the
evidence for a decision, not the decision.

### The assistant reads the owner's résumés, as skills

"What am I lagging on?" is now answered from a count. `matching/gaps.py` reads
the skills on every **base** résumé with `skill_vocab` — the same vocabulary
`requirements.py` reads postings with at ingestion — and counts the skills the
owner's top 100 open matches require or prefer that no résumé lists. On the
owner's database on 2026-10-03: Go required by 12 of 100, Kubernetes by 8,
then Elasticsearch, GCP, Terraform, Azure, Kafka and Linux; Python (20), machine
learning (13), LLMs (12) and SQL (10) already on the default résumé. 44 ms.

Four rules carry the weight:

- **Only demands count.** A skill named under no requirements heading is
  `unclassified`, and `requirements.py` records that it is not a demand.
- **One count per posting, at its strongest.** Required and preferred in one
  posting is one required.
- **Tailored résumés are not read, and skipped matches are not targets.** One
  was bent toward a single posting; the other the owner already declined.
- **Only skill names and counts reach the model.** The chat context can go to a
  remote provider, and §2.8 permits one résumé upload, tailoring. A skill list
  is the smallest thing that answers the question; a test asserts a distinctive
  résumé sentence never appears in the prompt. The provider warnings in the
  picker now say the skill list is sent.

The section is added only to questions about gaps, skills or the résumé. The
prompt (`assistant.system` v3) tells the model that a skill missing from the
résumé is what the résumé does not show, not proof the owner lacks it, so it
must not suggest adding one unless the owner says it is true — §2.1 applied to
advice.

One limit, seen live: for "What am I missing for Kafka jobs?" each retrieved
posting carries what it asks for and what no résumé lists, and Nemotron
answered from the overall table instead, citing none of them.

### Words in the column and words not in it

A confusion matrix over 300 words in 5 rounds: half sampled from in-area
postings' own text (rare, mid and common), half dictionary words in no open
posting. Top 5 of each mode, against the in-area postings containing the word:

| | recall | specificity | precision@5 | recall, rare words |
|---|---|---|---|---|
| text | 1.00 | 1.00 | 1.00 | 1.00 |
| semantic | 0.41 ± 0.08 | **0.00** | 0.19 ± 0.04 | 0.22 |
| hybrid, shipped | 1.00 | 1.00 | 1.00 | 1.00 |
| hybrid, RRF union | 1.00 | **0.00** | 0.62 ± 0.02 | 1.00 |

The keyword modes score 1.00 partly by construction, since the truth here is
the word's presence, which is what they match on. What the test does establish:
the shipped search never invents results for a word in no posting, because §14
does not let vectors answer when the terms matched nothing; semantic search
cannot say "none" — all 150 absent words got five results — and finds a rare
word one time in five. A union hybrid inherits that. So the paraphrase gain
measured above can only be had where keywords matched something; pooling must
never fill an empty keyword result.

## §21: a second model re-orders the assistant's search

`packages/matching/rerank.py`. The assistant's chunks are embedded with
bge-small because it is fast, and it was the weakest of four models measured
on 2026-10-05. Qwen3-Embedding-0.6B re-scoring the best chunk of the top 30
results took the right posting into the top five for 77% of test questions
against 64%, nearly what re-embedding the whole corpus with it gets (80%),
with nothing to backfill. `docs/ML_EVALUATION.md` has the tables.

**Those numbers were a simulation, and the live search did not repeat them.**
It is switched off on the owner's machine as of 2026-10-05. The 77% came from
re-scoring the top 30 of a pure bge-small vector search over a 1,000-posting
pool. The shipped search is not that: keywords choose the candidates and
order them, with title matches counted twice (§14), and the re-ranker replaces
that order. Run through the real `retrieve()` over all 10,589 open postings,
same 56 postings and 112 questions:

| in the five shown | re-ranker off | re-ranker on |
|---|---|---|
| question names the job | 70% | 64% |
| question paraphrases it | 7% | 7% |
| median time per question | 0.5 s / 0.8 s | 2.1 s / 2.4 s |

On the questions that name the job it moved the right posting down on 11 and
up on 4, some of them a long way (rank 2 to 21). On the paraphrased ones the
right posting was never in the list for 47 of 56, and a stage that only
re-orders cannot fix that. So it cost 1.6 s a question and bought nothing
measurable. Three questions separate 70% from 64%, so "worse" is not
established; "no better" is. The code stays, off by default as it always was.
What the paraphrased row needs is candidates the keywords did not find, which
is a change to §14's rule and not a model.

Five properties a later change could quietly break:

- **It only re-orders.** It is handed what the search found and returns the
  same postings in a new order. §14's rule stands: keywords decide what is
  relevant. `test_it_never_adds_a_posting_the_search_did_not_find` holds it.
- **Off unless a model is named.** `CHAT_RERANK_MODEL` ships empty, so a fresh
  checkout neither downloads 1.2 GB nor holds 0.7 GB in the API process. The
  owner's `.env` named `Qwen/Qwen3-Embedding-0.6B` until the live measurement
  above, and is empty again. `conftest._no_reranker`
  blanks it for the suite, for the reason `_lexical_embedder` exists: a suite
  whose verdict depends on the developer's `.env` is not testing the code.
- **A failure leaves the search's order.** No model, a load error, an encode
  error: the assistant answers from the first-stage order and the reply's
  `postings_reranked_by` is null. It never falls back to another model.
- **A posting asked for by its title stays first**, and a question that only
  names a company is not re-ranked. "jobs at Astranis" says nothing to order
  by: on the live database it shuffled one company's postings by their
  likeness to its name and took 1.5 s to do it.
- **It stays on this machine.** The model is local, like the rest of
  retrieval, so §2.8 is unchanged and nothing new leaves.

It adds about 1.3-1.8 s to a question (30 chunks at 19 a second on the M4's
GPU) and holds two models in the API process, bge-small and the re-ranker:
free memory went from 58% to 42% with both loaded. The pool is
`CHAT_RERANK_POOL`, 30; 100 measured no better.

**The feed is untouched.** `Match.score` is still the cosine `rubric.py` and
§19 defend. §19's "no cross-encoder reranker" was about the feed and about an
*unmeasured* stage; this one is the assistant's, and measured first. Measured
in simulation, that is, which is the lesson of this section: §19 asked for a
measurement before a ranking stage ships, and a measurement of something other
than the shipped path did not count as one.

### A cross-encoder, and the one place the keyword rule gives

Added 2026-10-08, after a second forum reply suggested re-ranking bge-small's
top 50 with a cross-encoder. `CHAT_RERANK_MODEL` may now name one: a model
that reads the question and one passage together and scores whether the
passage answers it. The model named says which kind it is
(`rerank._is_cross_encoder`), so there is no second setting to disagree with
the first. Off as shipped, and off on the owner's machine until they say.

Measured in three steps, each on the 49 of the 56 benchmark postings still
open. Natural questions, right posting in the five shown:

| | in the five | first |
|---|---|---|
| bge-small's vector search alone, its top 5 / its top 50 | 23 / 37 | |
| simulation: the search's list and the vector top 50, judged and fused | 45 | 30 |
| the real `retrieve()`, no re-ranker | 37 | 22 |
| the real `retrieve()`, the cross-encoder only re-ordering | 38 | 26 |
| the real `retrieve()`, with candidates added | 40 | 26 |

Live, the right posting ranked higher on 15 questions and lower on 1 (MRR
+0.089 [+0.043, +0.145]). The Qwen re-ranker above moved it down on 11 and up
on 4. Questions that paraphrase a posting did not move: 2 of 49 to 3.
`cross-encoder/ms-marco-MiniLM-L-12-v2` (33M parameters) and
`BAAI/bge-reranker-base` (278M) gave the same counts in simulation, so the
small one is what was run live. `docs/ML_EVALUATION.md` has the tables.

A model of this kind is used differently from the one above, in three ways:

- **It reads the title, company and place over the chunk.** With the chunk
  alone, which is what the Qwen re-ranker read, it made the same questions
  worse than no re-ranker: 24 to 28 of 49 in simulation. A chunk is 500
  characters from the middle of a posting and almost never says what the job
  is called.
- **Its order is fused with the search's**, not put in its place, and its
  rank is among everything it judged. The first build took the candidates it
  rejected out before ranking. That was not what had been measured, and it
  was one question of the 40.
- **It is handed up to 50 postings the keywords did not find**
  (`CHAT_RERANK_WIDEN`), the nearest by bge-small, and keeps one only when it
  scores it above zero. That is its own line for "this answers the
  question". A likeness has no such line, so the first kind is handed none.

The third loosens §14, where keywords decide what is relevant, and §20 is why
it is held narrowly. `tests/test_chat_cross_encoder.py` holds each of these;
every one was broken in turn and caught, nine of nine:

- **Added to what the keywords found, never in its place.** A question about
  a word in no posting is still answered with nothing and the model is not
  asked: 50 of 50 live with it on. For 40 words a few postings do contain,
  126 postings were shown and one did not say the word.
- **Never to a role's own list** (§22), **past the search area, or past a
  named company.**
- **A model that fails adds nothing.** An unjudged candidate is the
  near-topic posting the rule exists to keep out.
- **`CHAT_RERANK_WIDEN=0`** is the cross-encoder with §14 as it was. Most of
  the gain is there: first place is 26 either way.

Why 45 became 40: the simulation re-ordered everything, and the search puts a
posting asked for by its title first (§14). In four questions five or more
postings go first for their title alone and the one the question was written
from is not among them. In two of those the model put it first of the rest.
That rule is the owner's and was left alone.

Not measured: the time on the GPU inside the API process. The live run was on
the CPU. With the API and dashboard running the machine starts near 62% free,
and a second process using the GPU went under the 55% floor the run was held
to. There it added a median 1.2 to 1.6 s a question and held 0.97 GB; only
re-ordering added 0.6 s. Offline on the GPU the model scored 246 pairs a
second, and a question is about 80 pairs.

Seen and not fixed: "…bare metal for AI-native firms?" is read as naming the
company Native AI, which has nothing open, so that question is answered with
nothing whatever the re-ranker.

## §22: a question that names a kind of job

The owner asked the assistant "any jobs with job types AI engineer" on
2026-10-05. It listed three postings titled exactly "AI Engineer", a director
of programme management, and said no requirements were listed. In the search
area 61 postings were that role. Four causes, each with a test in
`tests/test_chat_role_questions.py`:

- **"types" was the search term.** "AI" is in 81% of postings and "engineer"
  in 39%, so §14's rarity rule dropped both and searched on the one word left.
  "type", "types", "kind" and "kinds" are framing words now.
- **Only a whole title in the question was found by title.** A named role is
  now looked up through `matching/roles.py`, the table the feed's role filter
  uses, so "AI engineer" finds "Staff AI Engineer" and "Machine Learning
  Engineer" and not a Product Manager posting that mentions one. The words
  that named the role are not searched for; what is left of the question
  ("using Kafka") is searched among that role's postings, and if none says it
  the role alone is the answer. Since 2026-10-20 the ones that say it are
  listed first and the rest of the role after them, never dropped (below).
- **Nothing said there were more.** `Retrieval.role_total` is how many open
  postings in the area carry the title. The context tells the model the
  number; the reply carries every further match as `more_sources`, and the
  dock lists them ten at a time or all at once (the 100 cap that was here
  went on 2026-11-02, below).
- **The excerpt was the employer's pitch.** Found by title, a posting has no
  term to quote on, so `excerpt` took the first 600 characters. With nothing
  to quote it now starts at the requirements heading, when
  `experience.heading_kind` finds one (1,057 of 1,500 sampled postings).

Three things to keep:

- **Five is what fits in a prompt, not the answer.** `more_sources` exists for
  every search, not only role questions. They were never shown to the model,
  so they carry no citation label and are never marked cited.
  Five is the local model's window (OLLAMA_NUM_CTX=4096), and its prompt
  must not grow. Kaggle's model reads 131,072 tokens, so a question it
  answers is searched for fifteen (`chat.KAGGLE_PASSAGES`,
  `chat.passages_for`); every other provider's search call is unchanged
  (2026-12-14, owner-approved). Measured offline on the 50 A1 questions:
  the ranking, every count and the full list are identical, the first five
  are the same postings, and the local prompts are byte-identical. A right
  answer is now among what Kaggle is shown for 22 of 24 answerable
  questions, not 19: #252, #253 and #257's targets were ranked 8th, 6th
  and 7th. Its selection prompts went from a median of 1,271 to 2,767
  Qwen3 tokens (largest 3,141). A facts answer that lists postings lists
  fifteen for Kaggle too, and the list under it is ten shorter.
- **A posting the area leaves out is counted once**, by id. One posting can be
  found by its role and by its exact title; the first version counted it
  twice, and two of the area tests caught it.
- **Roles outside the table are not helped.** "Product manager jobs" is still
  a keyword search. The table is nine engineering and data roles, and it also
  feeds scoring and Gate 5, so extending it is a change of its own.
  (2026-12-04, owner's request: business / systems analyst and solutions /
  forward-deployed engineer joined, so a base résumé for each can be picked
  by title. 94 and 241 open titles; one moved from software engineer. "Show
  me forward deployed engineer jobs." became a role question; four of its
  top five are the same. The owner's profile names neither role, so no
  score moved.)

Measured on the live database: the owner's question now returns role
"machine learning engineer", 61 in the area, five shown and 56 listed, in
about 1.9 s with the re-ranker on. Role matching reads every open title and
costs 0.1-0.2 s, including the 1,027 software-engineer postings.

### One role, several kinds of title

The owner asked for the heading to read "AI / ML engineer", "if the
description is the same". It is not, measured on the in-area postings on
2026-10-06, 18 titled AI engineer against 39 titled machine learning engineer:

| names the skill | AI-titled | ML-titled |
|---|---|---|
| LLMs | 50% | 33% |
| machine learning | 39% | 97% |
| PyTorch | 17% | 69% |
| TensorFlow | rare | 41% |
| TypeScript | 17% | rare |

Their skill profiles are 0.80 alike. Machine learning engineer and data
scientist score the same 0.80, and the table keeps those two apart. Small
samples, so a direction rather than a measure: here "AI engineer" mostly means
building with LLMs and "ML engineer" mostly means training models.

So the role is *named* "AI / ML engineer" (`roles.display_name`, also the
feed's dropdown) and *listed* the way the owner then suggested, "like a
dictionary":

- **Each kind of title is a heading with its postings under it.** A kind is
  the alias a title was recognised by (`roles.kind_of`): on the corpus, AI
  engineer 18, machine learning engineer 41, deep learning engineer 1, applied
  ML engineer 1. Nothing is invented; a title worded "Agentic AI Engineer"
  would be listed under AI engineer the day one is crawled.
- **The kind that was typed goes first**, then the others by size. Asked for
  "AI engineer", the eighteen are not behind forty-one that happen to be newer.
  The candidates are ordered by kind before the re-ranker, so its thirty
  places go to what was typed, and again after it, so it orders within a kind
  and not across.
- **Counts are of the role, not of the page.** `Retrieval.kinds` is counted
  over every in-area posting of the role; the reply's `matched_kinds` and the
  context line carry it, so the model can say "18 AI engineer and 41 machine
  learning engineer" while being shown five.
- **Related roles are links, never results.** `roles.related_to` names
  neighbours (data scientist and data engineer for this one) and the dock
  links them to the feed. Their postings are not mixed in, and the alias
  table, which also feeds scoring and Gate 5, is untouched. (A title search
  lists the *same* role's other titles after its own since 2026-10-20, under
  "related:". That is not a neighbour, and the rule stands.)

Not done, and the measurement is the argument for it: splitting the row into
two roles. That changes the feed's filter, the scorer's title match and the
Gate 5 set, so it is a change of its own.

### A word too common for descriptions, looked for in titles

The owner asked "any roles with AI" on 2026-10-06 and was shown a data-centre
hardware engineer, an internal-communications role and an account associate,
all at OpenAI. "AI" is in 81% of descriptions, so §14's rule dropped it as a
term; with no term left the search fell back to vectors, and the nearest
things to the two letters "AI" are employers with AI in their name.

The same words are rare where a posting names itself:

| | descriptions | titles |
|---|---|---|
| AI | 81.0% | 4.5% |
| data | 75.7% | 3.8% |
| security | 35.5% | 3.0% |
| product | 69.3% | 7.2% |

So when nothing in a question is rare enough to search descriptions for, and
no role from the table was named, its words are looked for in titles
(`retrieve._title_word_hits`), and the result is the same dictionary: 222
postings for "AI" in the owner's area, AI engineer 18 first, then applied AI,
AI security engineer, applied AI architect, then kinds that carry the word in
a qualifier (software engineer 32, for "Software Engineer, AI Infrastructure").

Five things to keep:

- **Only when there is no keyword.** "AI roles using Kafka" is still a search
  for Kafka. Keywords decide relevance whenever there is one (§14).
- **Only if a title has every word.** Otherwise the old search stands, vectors
  included. `test_no_title_with_the_word_falls_back_to_the_old_search`.
- **Word forms are compared by stem, on both sides.** `tokenize` keeps
  "engineering" and "engineer" apart, and "data engineering roles" is asking
  for data engineers. `_stem` only has to be consistent, not correct.
- **A kind is a known role, or a title two postings share.** A title the role
  table recognises is the kind it names. One it does not is its own words with
  the level and qualifiers off ("product manager"); a one-off goes under
  "other titles", or 157 postings with 98 distinct titles would be 98 headings.
- **The headings are ordered for the reader**: more of what was asked first
  ("product manager" before "engineering manager"), then a kind the table
  knows before a family of titles, then by size, one-offs last.

This also reaches roles the table does not hold. "product manager jobs" was a
keyword search with both words dropped; it is 247 titles now, product manager
147 and product marketing manager 47.

### Words that join a role to its subject

The owner asked "any jobs role based on ai" on 2026-10-06 and was shown one
posting, "Enterprise Sales Executive, AI Solutions - US-Based", where "any
roles with AI" lists 222. `tokenize` drops "on" and keeps "based", and the
title search above wants every word asked for in the title.

"based" is in 0.18% of the owner's titles and 70% of their descriptions. The
same held for the other connectives measured that day: "focused", "require",
"use", "include", "within", "relevant", "specific", "driven" and their forms,
each in under 0.05% of titles. They are framing words now (`_FRAMING_WORDS`),
the list §14 keeps for words rarity cannot be trusted to remove.

It fixed a second fault with the same cause. The ones in under 30% of
descriptions were being searched for there: "roles focused on security"
dropped "security" (36%) as too common and returned postings that say
"focused". It lists 153 security titles now.

Left out on purpose: "field" (1.2% of titles, Field Engineer), "area" (Area
Manager) and "level". Unchanged: a question with a rare word is still a
keyword search, so "roles requiring Kafka" returns what "Which open roles use
Kafka?" does. `tests/test_chat_connecting_words.py` holds all of it.

## §27: routing

Routing, each from one word (`tests/test_chat_intent_routing.py`,
`tests/test_retrieval_names.py`):

- **"artificial intelligence" is read as "AI"** (`_SPELLED_OUT`). Only that
  pair: no title spells it out and "AI" is never searched for in
  descriptions, so nothing is lost one way round. "machine learning" and "ML"
  are both in titles and are not in the table.
- **A first-person question about applications is not a search for a
  title.** "review" is in a title and "waiting" is in none, so one wording of
  "what needs my review" was searched and the other was not. It needs the
  noun ("applications", not "apply"), a word for where one stands, and the
  first person: two of the three are in "Applications Engineer I", and with
  the verb counted "jobs I can apply to that use a message queue" lost
  "queue".
- **"target" is a framing word**, and **a question that names nothing is not
  searched** (`Retrieval.unnamed`). It used to be reported as "searched 0 of
  11,147, 11,147 not searchable yet". One that names nothing and asks *how
  many* gets the totals (`Retrieval.totals`, 2026-11-02): all open postings,
  their companies, and the search area's count, the percentage denominator's
  own rule. "how many job posting are available" had been answered "I can't
  give a total" by the Kaggle 27B, correctly, from a context that held none.
  `tests/test_chat_open_posting_count.py`.
- **A company's name is its words in order.** "AI-native" is not Native AI.
  A common word after "at" is a name only where a name would stand: "at
  fast-growing firms" is not Fast.
- **A gap question is about the owner** (`chat.asks_about_gaps`). The gap
  words alone put the résumé's skills into the context of "Which jobs require
  Python skills?", and sent them to a remote provider when one was picked.
- **A rare word names a company with nothing open only after "at"**
  (`_only_others_say_it`, 2026-10-12). The owner asked "any posting on
  postman" and "any posting mentioned postman" and was told there were no
  open postings at Postman: a company on the sheet with no board, and a tool
  32 open postings at 20 other employers name. The word is searched for, and
  the context still says the company of that name has nothing open
  (`Retrieval.not_hiring`), so both readings are answered. "jobs at Postman"
  is still the company. A company with a posting open is unchanged, and so is
  a word no posting says. On the registry that day 213 one-word names were of
  this kind, "Index", "Assembly", "Drop" and "Pick" among them, with SAP,
  Zendesk and DoorDash. Not fixed: "post man" typed as two words, and a tool
  named like a company that *is* hiring ("managing Okta administration" is
  still Okta's own postings).
- **A message that is only a pleasantry is not searched** (`_PLEASANTRY`,
  2026-12-14). "Good morning!" was: some titles say "Morning", so every word
  of it was in one title. It is matched against the whole message, so "Good
  morning! Any Python jobs?" is still a search. Company names are read
  first, so an employer called "Good Afternoon" is still found.
- **A letter's opening is not a job opening** (`_LETTER_OPENING`, the same
  day). "opening" is a job word, so "How do I write a strong cover letter
  opening?" was searched and the model handed 30 postings. "cover letter
  opening", "opening paragraph" and the like are taken out before the job
  words are read, as "hiring manager" is. Not "opening line": "Any opening
  line cook shifts?" is a job. "Any openings for Python?" and "Which jobs ask
  for a cover letter?" are still searched.

  Both were found by the 50-question A1 benchmark, where the model chose no
  posting for either. Across the 1,487 distinct saved questions (the
  benchmark's 500, the paraphrased 500 with its 15 trap wordings, the fresh
  300, the judged set and both retrieval sets) the two rules match 4, all in
  the benchmark's non-database group; "hello" and "Thanks, that's all for
  now" were already not searched. The rules were written knowing those
  questions, so they are general forms, not their wordings. codex-1's
  independent check found the two exceptions above before this merged.
  `tests/test_chat_small_talk.py`.

## §27: the semantic experiment

The semantic experiment, still off (`CHAT_SEMANTIC_CANDIDATES`):

- **What the keywords found keeps its order.** A posting whose title holds
  two of the question's search terms, and three quarters of whose own search
  words the question says, is held where it is
  (`ANCHOR_TITLE_TERMS`, chosen on dev questions and then run on 80 others;
  `ANCHOR_TITLE_SHARE`, 2026-12-14, below);
  semantic candidates merge by rank below it. Held only when a second list
  or a second model could move it, so with both off the order is the keyword
  order. Two always: letting a question's only search term be enough held
  thirty Network Engineer titles ahead of a Customer Experience Manager
  role, because "network" was the one word rare enough to search for.
- **Two words are not a name (2026-12-14).** Two terms alone held any title
  sharing two ordinary words with a question that describes a job. On 300
  paraphrased questions written from postings with Qwen vectors (the RAG
  comparison's fresh set, 2026-12-13), every posting above the target was
  often one held this way (26 of them on one question), and switching the
  hold off took MRR from 0.661 to 0.809. A title is now held only when the
  question also says three quarters of the title's own search words
  (`ANCHOR_TITLE_SHARE`). Those are read as a question's are
  (`_title_words`: framing words out, and words in more than 30% of
  postings), and counted against every word the owner typed, a place or a
  work mode included: "incident commander jobs in San Jose" names a title
  ending "San Jose" by four of its five words.
  - **Chosen on the odd-numbered half of those questions only.** They are all
    paraphrases, so the hold can only cost there, and MRR rose with the share
    up to holding nothing: 0.618 at the old rule, 0.742 at 0.75, 0.761 with
    nothing held. The line comes from the owner's own question, "What
    Support Engineer I weekend shift roles are open?". It says four of the
    five words of "Support Engineer I (FC, Weekend Shift)", or three of four
    when "engineer" is over the 30% line (39% in October, 15% now). 0.75 is
    the highest share that holds it either way.
  - **Held out, the even half:** MRR 0.703 to 0.843 (+0.140 [+0.088,
    +0.193], 44 better, 7 worse); with nothing held, 0.857. All 300: 0.661
    to 0.793, first place 161 to 209, in the five shown 248 to 272.
  - **`make eval-retrieval`:** 3 of its 80 cases are still open; the same
    ranks with the old rule and the new one.
  - **The saved questions** (`seeds/chat_judgment_questions.json` and
    `seeds/retrieval_questions.json`, 195): 83 ordered heads of five change.
    Read one by one: 15 better, 17 worse, 51 neither. The worse ones are
    mostly questions that name a job (15 of 17), in two ways. A short title
    the question covers by chance is still held while longer ones are let
    go, so it moves to the top ("Security Engineer" for a presales engineer
    at a network security company). And the role asked for, in titles with
    more words than the question says (a team, a schedule), is no longer
    held, and the merge lets in postings that share nothing with it. Neither
    can be measured against a known target here: the saved questions'
    postings have closed. `tests/test_chat_semantic_candidates.py` holds the
    owner's question, a paraphrase sharing two title words, and the San Jose
    question; each failed before.
- **The second model reads the title above the chunk.** A chunk never
  contains it. `main` reached the same conclusion from its own measurement
  and drew the line one step finer (§21): a model that *judges* reads the
  title, company and place over the chunk, and a model that scores likeness
  reads the chunk alone, which is the arrangement the 2026-10-05 numbers were
  taken on. That is what is in the tree, and
  `tests/test_chat_cross_encoder.py` holds both halves.
- **No similarity cut-off.** There is no graded set to find one on.

### Two things the merge with `main` left between its halves

Found on 2026-10-12 by reading #140 after it landed. Each half was right
where it was written. The fault was at the join, and no test spanned it.

Added to the root file's §27 on `main` after these notes were moved; the
other of the two is in `apps/api/CLAUDE.md`.

- **A title is held from a likeness model, not from one that judges.**
  Holding was measured with the embedding re-ranker. #139 measured the
  cross-encoder being shown every keyword match under its title, its order
  fused with the search's. Merged, the title was held from the judge too: a
  third arrangement nobody ran. Each kind now does what it was measured
  doing. `tests/test_chat_cross_encoder.py` holds both.

## Two things a question asks that are read, not searched for

Added 2026-10-13, after the notes above were moved here. `docs/RAG_PIPELINE.md`
has the measurements; this is what a later change could quietly undo.

**"Which jobs sponsor?"** (`matching/sponsored.py`, #155.) "jobs that sponsor
H-1B" had listed five postings that all say they do not: the word was the
search. A question asking which postings sponsor is answered from what each
posting states, read by `eligibility.py`.

- **A posting that does not say is not an offer.** 4,855 of 5,204 in-area
  postings say nothing. They are counted and not listed.
- **The owner's own question is still refused.** "Do I need sponsorship?" is
  §2.2 and reaches no search. A negated question is left to the search as it
  was.

**A level** (`matching/level.py`, #156.) "entry level software engineer jobs"
listed three senior postings and "internships in data science" nothing.

- **A title's level is the feed's** (`filters.detect_seniority`); a
  question's is a shorter list. "architect", "director", "lead" and
  "associate" are a level in a title and the job in a question, so a question
  that says one is naming a title.
- **The level's words are not search terms**, and a question that is only a
  level ("internships") is still a question about postings.
- **A title naming another level is never listed.** One naming none is left
  out and counted, or listed after with `CHAT_ALLOW_UNKNOWN_SENIORITY=true`.
  Nearly half the in-area titles name none, so the count is part of the
  answer either way.
- **The level is applied before the cut to thirty**, with "Sr." counted as
  "Senior". Each of those was a benchmark target lost when it was not.

`tests/test_chat_sponsorship.py` and `tests/test_chat_seniority.py` hold them.

## A filter runs before the cut

Added 2026-10-18, Phase 5 of `docs/HARNESS_AUDIT_2026-10-15.md` (finding F,
"filter-before-limit starvation"). Each pool above was read to a fixed size,
best first, and only then asked about the area or the level: 120 keyword
matches for the area, 500 for a level, 500 for a sponsorship question, the
newest 30 whole titles, the nearest 200 chunks, the nearest 40 posting
vectors. More dropped candidates than that, all ranked above one kept, and
the kept one was never read. The answer said "none in the search area" or
"0 state they sponsor".

`_read_until` (ids in order) and `_nearest_kept` (chunks by distance) read
the old size first and then on, doubling, until enough candidates are ones
the filters keep, or there are none left. `tests/test_retrieval_candidate_limits.py`
aims one test at each pool, and each failed before the change.

What a later change could undo:

- **The old size is read first, whatever it holds.** A search that was not
  short reads exactly what it did, so its counts and order are unchanged.
- **Every posting read is returned, kept or not.** The area's "left out"
  count and the level's count are of what was read, as they always were; a
  longer read makes them larger and nearer the truth.
- **A level counts only titles at that level**, not the ones naming none
  that `CHAT_ALLOW_UNKNOWN_SENIORITY` keeps. Those are listed after, so they
  cannot fill the thirty in place of one at the level.
- **A sponsorship question reads every posting that says its word**, as the
  role and mention paths already did. Its counts are of that set.
- **A question asked only by a title abroad is still a question.** The
  whole-title lookup returns what it read, abroad included, so the gate that
  asks whether anything was named is unchanged.

Measured on the live database on 2026-10-18 in one read-only snapshot, the
old and new search over 216 everyday questions (30 skills in seven forms,
six with no rare word): 176 unchanged, 5 empty answers now answered (four
sponsorship questions and "internships using kubernetes"), 20 more with a
different five, 2 reordered, 13 with only their counts changed. No question
shows fewer postings, and no posting the old search showed is missing from
the new answer or its further list. The changes are in junior, entry-level,
internship and sponsorship questions, where the filter keeps few: "junior
python jobs" found 4 at the level and now 34. The known-target benchmark
(`make eval-retrieval`) is identical on both sets. Median time 0.56 s to
0.58 s, slowest 1.5 s to 1.2 s. The report is
`docs/harness-audit/phase-5-retrieval.md`.

## Grading the search, before changing it

Added 2026-10-19, Phase 5 part 2. A change to how the search ranks or what
it returns is measured against the owner's grades, not only the
known-target benchmark: `make score-judgments` (dev questions; the held-out
half is read once, when a change is decided). The frozen questions are
`seeds/chat_judgment_questions.json` and a new question is a new set version.
A new search mode is added to the set's `modes` and pooled with
`make judge-pool-write` before it is scored, or its new finds score as
misses. What the pieces are and what must not be undone:
`docs/harness-audit/phase-5-retrieval.md`, part 2.

## The exact jobs first, then the rest (2026-10-20)

The owner asked "any software engineer roles in AI" and got 614 software
engineer postings, opening with three titled exactly "Software Engineer" at
Roku. The role was read and "AI", in 81% of descriptions, was dropped as a
term. Asked how it should work, the owner said: the exact roles first, the
related ones after them, and do not drop the rest, because a list cut to what
matched is where a missed job hides. `matching/tiers.py` does it, and
`tests/test_chat_tiers.py` holds it:

- **A role question that asks for more is listed in tiers**, each its own
  heading: the role's postings with the rest of the question in the title
  ("software engineer (AI in the title)"), then those whose description
  mentions it when it is rare enough to search for ("mentions Kafka"; never
  "AI"), then the rest of the role. On the live database: 52 of 614 software
  engineer postings have AI in the title; 54 mention Kafka.
- **The model is handed the first tiers only**, when there are any, and told
  how many there are and not to count the rest as having the word
  (`chat._beyond_the_role_line`). The owner's list carries every tier.
- **A title search lists a role named with the word after its own titles.**
  "AI engineer" names the AI / ML engineer role, so "any roles for AI" lists
  277 titles with AI and then 43 "Machine Learning Engineer"-like titles
  without it, under "related:". `postings_related_total` keeps them out of
  the count of titles with the word.
- **No tier is capped.** One cap of 100 for the whole list let the 277 fill
  it and the related were never listed; a cap per tier followed, and since
  2026-11-02 there is none (below).
- **The mentions keep the keyword scan's order.** Fused in the role's
  newest-first order, "software engineer jobs in London" dropped from a
  relevant posting first to third in the owner's grades.

Measured before merging, against `main`: the known-target benchmark is
identical on every set, held out included. On the graded dev questions, 20 of
21 return what they did. The one that moved, "software engineer jobs in
London", now opens with two London software engineer postings with London in
the title that were not in the pool when it was graded, so they score as
misses: MRR 0.532 to 0.488 and nDCG@8 0.446 to 0.428 for the shipped mode,
P@5 and R@5 unchanged. They need grading before the numbers mean more.


## A name tokenizing cuts down, and a shortened name (2026-10-21)

Asking the assistant real questions on 2026-10-21 found two company-name
misreadings, both in `retrieve._named_companies`:

- "Show me data engineer jobs in the bay area" answered 0. Tokenizing turns
  "At-Bay" into `bay` ("at" is a stopword), so the question was about At-Bay,
  which has no data engineers; without the place it finds 71. A hyphenated
  name that tokenizing cuts a piece off (`_loses_a_piece`: At-Bay, T-robotics,
  C-Zero, n-Join and four more on the registry) now names its company only as
  written: with its hyphen in any case, or spaced as the registry capitalizes
  it ("At Bay"), so "keep cloud costs at bay" is not about At-Bay.
- "What jobs does Snowflake have open?" listed Fivetran, GitLab and Iterable
  postings as Snowflake's. "Snowflake" did not name Snowflake Computing (157
  open): "computing" is not a suffix, and the word is in 3.3% of postings,
  over the 2% a shortened name needs. Adding "computing" everywhere would
  make "normal" name Normal Computing, and lifting the 2% would make "jobs
  that use Snowflake" a question about the employer, though Snowflake is on
  the owner's résumé. So a one-word shortened name up to 10% of postings
  (`_framed_alias`) counts only where the question asks about an employer
  (`_EMPLOYER_FRAMES`: "at X", "X's", "does X have", "X hiring", "X jobs")
  and the company has postings open.

Over all 208 saved questions (both benchmark sets and the judged set) plus
the day's, six readings changed, each the intended one: the two above, "Grafana
jobs" and "Nasdaq jobs" now name their employers, "T-robotics roles" names
T-robotics, and "keep cloud costs at bay" names no one. "Postings that
require Snowflake experience" and "jobs that use Grafana" still name no
company. `make eval-retrieval` is identical before and after on the same
corpus. The Bay Area ranking-only limitation is addressed below. Still open:
a shortened name over
10% ("Scale" for Scale AI) is still not a name. `tests/test_retrieval_names.py`.

### An explicitly named Bay Area is a filter

Read `locality_of(question)` once. `BAY_AREA` (including its cities) narrows
role, title, keyword and vector candidates before the cut, using the existing
office splitting and locality classifier. A city still receives the location
ranking weight within the region; this is not city-only filtering. United
States questions retain their previous behavior, and a place abroad still
waives the standing search area.

**Any other Californian city filters the same way, and the state's name is not
a search word** (2027-01-01). "data analyst jobs in Los Angeles" searched
descriptions for "los" and "angeles", and "in California" put first the
postings whose text says "California", usually a pay notice. A city comes from
`locality._CALIFORNIA_CITIES`, which leaves out names shared with other states
(Ontario, Orange). The state alone filters nothing: its jobs are listed before
the remote ones. `tests/test_chat_short_answers.py`.

**How to answer is not what to search for** (2027-01-01). "two", "one
sentence each" and "one line each" were searched as subjects, so postings that
say "sentence" came first. `answer_shape.without_answer_shape` removes them as
phrases, because "sentence transformers" is a tool and "two years" a
requirement. A number is a count only after a word that asks for one ("find
two", "top 5"): "One Man Plant Building Engineer" and "Account Executive 4"
are titles. "explain", "compare", "describe", "summarize", "briefly", "each"
and "their" are framing words.

Only a positively placed Bay Area office qualifies. US-remote jobs with no such
office, and missing/unrecognized locations that the standing area allows, are
omitted and counted as **remote or unplaced roles not listed**. This is a
deliberate product choice, separate from the standing area. The context states
the applied region, the narrower count, and the count before narrowing. Counts
over vector candidates are explicitly qualified as covering retrieved
candidates, not the complete match set. No model is asked to count.

## Counts for a simple search (2026-10-21)

One distinguishing term, or an employer with no extra search subject, now
gets an exact count beyond the ranked pool. The keyword ranking is explicitly
read with `limit=None`; its displayed head and order stay unchanged. Totals
load title/location/company metadata first. Without an explicit region filter,
only postings excluded as
on-site outside California need descriptions rechecked: remote
prose can admit them under the ordinary `area_exclusion` rule. The totals
apply the same area/level predicates as ranking and count companies by id.
Company-only totals read all open ids at the named employers, without a text
scan. Other searches retain the unknown-total wording.

Bay Area questions additionally recheck descriptions of otherwise-kept,
known non-Bay locations to count remote work stated only in prose. Missing or
unrecognized locations can be counted as unplaced from metadata alone. Prose
does not establish a Bay Area office.

`Retrieval.match_total`, `company_total` and `matched_term` reach both the
context and reply/dock. These are mentions, never a claim that every matching
posting requires a skill. The unchanged ranked list is shown separately;
experimental semantic candidates need not say the counted term. No model
counts postings or companies.

Geography and metadata verdict caches are bounded. The remote-prose cache
keeps only SHA-256 digests and booleans, not descriptions; edits get a fresh
classification. An on-site marker is checked before scanning body prose.

Only the two-word phrase **right now** is framing, after company recognition;
standalone **right** remains searchable, including **right to work**. Company
name recognition is unchanged. `tests/test_retrieval_totals.py` covers the
full set beyond 120 rows, selective body reads, mixed remote/on-site postings
sharing metadata, phrase framing, and the existing unknown-total cases.

Count questions also remove **how many** and question phrases such as **what's
the percentage**, rather than treating them as extra skills. A bare
`percentage` used as a subject is preserved. The role table recognizes
`AI/ML Engineer`, `AI / ML Engineer`, and `AI ML Engineer` as one AI/ML role;
the slash in that compound name does not begin a title qualifier.

Only a percentage request with a complete matching count scans the denominator:
all open postings under the same area/place rule, including descriptions that
establish an otherwise excluded job is remote. The denominator has no role,
company or level restriction; its scope is stated. This accounting uses a
separate place filter so it cannot alter the query's omitted-role counts.
Ordinary role queries do not pay for the denominator scan. No model performs
division. `tests/test_chat_posting_share.py`.

## "Software jobs" is a kind of job (2026-11-02)

Asked "software job roles", the assistant searched for the word: 3,920
postings that mention "software", a UX designer of scientific software in
the first five and a software-asset-management lead in the list. Nearly every
employer calls itself a software company, so the mentions are noise. When
"software" (optionally with "engineering" or "development") before a job
noun is all a question asks, it is read from titles, the way "any roles with
AI" is (`retrieve._job_type_words`): 1,100 titles in the area, software
engineer 808 first, then the role's titles without the word (member of
technical staff and the like) under "related:". The qualifier is not required
in the title, so "software development jobs" lists "Software Developer".

What was measured and left alone, on the live corpus in one read-only
snapshot: all 207 benchmark and judged questions are unchanged.

- **The role table was tried first.** Mapping the word onto it made
  "backend roles" 32 postings where the keyword search had 642, because
  "Software Engineer, Backend" is not a backend-engineer title to the table.
- **"backend" and "frontend" stay keyword searches.** Their titles already
  came first, and a description saying "backend" is often a backend role
  titled "Software Engineer".
- **With anything else asked** ("software jobs using Kafka", "software jobs
  at Stripe") the search is unchanged.
- **Said after the job noun it is the same question** (2026-11-02): "any jobs
  on software engineering" had found the phrase in descriptions and opened
  with "Manager, Software Engineering" and a lead data scientist. "on", "in",
  "for" and "about" are read; "jobs in software testing" still searches,
  because "testing" is asked too. None of the 195 saved questions use it.
- **One employer's repeats still take places among the five** (§26): Process
  Street lists "Senior Software Engineer | Remote | AI SaaS Software Role" six
  times. **Owner decision, 2026-11-19: collapse.** Presentation groups listings
  only when company_id, normalized title, and the digest of whitespace-normalized
  description agree. The group keeps its first search rank and displays the newest
  listing, its listing count, and distinct locations. Both the five excerpts and
  the further list use the same groups; source-search counts remain listing counts.

`tests/test_chat_job_type_words.py`.

## Every posting is listed (2026-11-02)

The owner asked for software jobs and said the list "should show every
single role". A reply listed the five the model read and at most 100 more:
892 software titles stopped at 105, and a search by mention listed the 30 it
ranked of the 1,619 it counted for "python jobs", with no way past either.

- **Every list carries everything its count covers.** Title, role and tier
  lists drop the cap. A simple search lists every posting `_matching_totals`
  counted, after the ranked ones, in the keyword ranking's order; an
  employer's in newest-first order. The head of each list, and what the model
  is shown, are unchanged.
- **The count and the list are one set.** `_Totals.kept` is what was
  counted, so a listed posting is never one the area or the level left out.
- **Only metadata is read for the rest** (`_listed`: title, company, place,
  link, 1,000 ids a query). No description, no excerpt.
- **The dock adds "show all"** beside "show next 10".

Measured on the live database: "python jobs" lists 1,619 (390 KB), "which
roles use Kafka" 156, "product manager jobs" 3,976 (about 1 MB, the largest
seen), with search times unchanged. A compound search ("python jobs using
Kafka") has no exact count and still lists what it ranked.
`tests/test_chat_lists_every_match.py`.

## Qwen chunk vectors, stored beside bge-small's (2026-11-02)

The owner embedded the whole index with Qwen3-Embedding-4B on a Colab TPU v5e-1
(224,361 chunks, 27 minutes). Over all 16,306 postings it put the posting a
question was written from in its top five for 35 of 56 natural questions and 10
of 56 paraphrased ones, where bge-small found 21 and 2; question by question it
ranked the target higher on 32 and 45. The same questions embedded on the Mac
with the 4-bit build through Ollama found 34 and 11, at 0.1-0.2 s a question.
The run and its numbers: `storage/embed_rank_bench/whole_index_2026-11-02/`.

`posting_chunk_vectors` holds them, one row per chunk and model, 2,560 wide.
**Nothing searches them yet**; that is a later change, measured first.

- **A vector goes only onto the text it was made from.** `make
  import-chunk-vectors` writes a posting's vectors only when its chunk rows
  are current and cut exactly the exported text; anything else is skipped and
  counted. Dry-run on the live database: all 16,251 open postings matched.
- **A chunk's vectors go with it** (`ON DELETE CASCADE`), so re-chunking or
  pruning a posting cannot leave a vector behind.
- **Default storage, measured.** `STORAGE PLAIN` kept each vector inline: a
  full scan about 40% faster warm, but one vector per 8 KB page, 1.75 GB
  against 1.3 GB. Revisit when search speed is measured on the real table.
- The vectors file stays out of git and iCloud (`vectors.nosync/`).

`tests/test_chunk_vectors_import.py`, `tests/test_migration_posting_chunk_vectors.py`.

**A question's Qwen vector is made on the Mac** (`query_vectors.embed_question`),
through the Ollama daemon the local chat model uses, with the 4-bit build
`QUERY_EMBED_MODEL`. Live on 2026-11-02: 2.3 s for the first question (loading),
0.11 s after, `make query-embedder-check`. What holds:

- **The question never leaves the machine.** An `OLLAMA_BASE_URL` that is not
  loopback, or a `:cloud` model, is refused before anything is sent
  (`audit.is_loopback`, `audit.is_cloud_model`, shared with `privacy.py`).
  So it stays local when Kaggle answers too, and does not depend on Kaggle.
- **Worded as measured**: `QUERY_PREFIX` in front of the question.
- **No guessing**: another width, a zero vector or a non-finite value is a
  `QueryEmbeddingError` naming the fix (`ollama serve`, `ollama pull …`).
- **`keep_alive` per call.** Five minutes by default (about 2.5 GB held);
  "0" unloads at once, for when the local chat model needs the memory.
**New postings get Qwen vectors in batches** (`make export-chunk-vectors-pending`; `it=1`
for IT titles only, after `make check-titles`: root CLAUDE.md §1).
Every crawl adds postings after the whole-index run; until they have Qwen vectors
the search ranks them with bge-small. The export writes exactly the open postings
whose current chunks are missing one, whole, so the vectors file lines up with
their chunks; a posting not yet chunked from today's text is counted and left
for the matching pass. `scripts/colab/qwen_embed_batch.ipynb` embeds the file on
a Colab TPU with the whole-index run's settings (bfloat16, left padding,
last-token pooling, unit length), which `tests/test_qwen_batch_notebook.py`
holds, and `make import-chunk-vectors export=… vectors=…` attaches them with
the same text check. When Colab has no TPU free, the same notebook runs on a
Colab GPU (owner, 2026-12-09; `tests/test_colab_notebook_tpu_or_gpu.py`):
bfloat16 where the GPU has it natively (A100, L4), float16 on a T4, which the
import's comparison with stored vectors checks. On the live database on
2026-11-03: 16,251 covered, nothing pending (4 s to count). `tests/test_chunk_vectors_export.py`.

## Original Qwen implementation at 2f87d89 (2026-11-02)

`CHAT_QWEN_SEARCH=false` remains the default. The opt-in search uses the local
Qwen question vector and `posting_chunk_vectors`; bge-small handles postings
without current Qwen rows. `chunk_search.py` owns the shared query, model/text
predicates, disjoint coverage and rank merging. The keyword, title, company,
area, place, level, sponsorship and required-skill rules remain in force.

Measured the real `retrieve()`, never a pure vector simulation, on a restored
copy of the live database. No production writes, migrations or imports were
performed. The copy held 19,300 open postings: 16,306 with searchable text and
224,361 imported Qwen chunks, including the 55 closed benchmark targets restored
from the public export. Their unavailable locations were left unknown and
inserts use default timestamps: this compares modes on one controlled copy,
not current live-corpus hit rates. All three modes read the same copy; the search area
was applied and the optional second-stage reranker was off.

One target per question: 56 natural and 56 paraphrased questions from
`storage/embed_rank_bench/embed_rank/pool.json`. Five other appropriate jobs
still count as a target miss; these are known-item ranks, not relevance grades.
Times include real local embedding, warmed before each mode, on the owner's
shared Mac. Local chat answers would additionally reload the query model when
`keep_alive="0"` is required; that cold cost is not represented here.

| Mode | Natural in 5 / listed | Paraphrased in 5 / listed | Median s, natural / paraphrased |
|---|---:|---:|---:|
| bge-small, shipped | 44/56 / 54/56 | 4/56 / 10/56 | 1.59 / 1.94 |
| Qwen, reranking only | 43/56 / 54/56 | 5/56 / 10/56 | 2.08 / 2.39 |
| Qwen + semantic candidates | 45/56 / 54/56 | 15/56 / 31/56 | 6.58 / 6.83 |

Semantic finds beyond each question's one known target are **ungraded**;
15/56 in five and 31/56 listed do not grade the other retrieved postings.

Against bge-small, per-question target rank (higher / lower / unchanged):

- **Qwen only:** natural 7 / 9 / 40; paraphrased 7 / 1 / 48.
- **Qwen + semantic candidates:** natural 8 / 10 / 38; paraphrased 27 / 3 / 26.

Regression: all 195 distinct saved questions from
`seeds/chat_judgment_questions.json` and `seeds/retrieval_questions.json` were
asked in each mode. The ordered five shown changed on
178/195 with Qwen only and
179/195 with Qwen + semantic candidates.
Changed does not mean better. A sample of public titles and excerpts was read:
Qwen-only promoted Fireworks pricing roles for “jobs using PyTorch” on founder
boilerplate and moved the known weekend Support Engineer from rank 2 to 7 behind
other shift work. “Kafka”, fraud/payments, Astranis, junior Python, remote
backend and grounding questions were also inspected. Semantic additions need
fresh relevance grades; the original pool does not grade all their new finds.

No query embedding failed in this measurement. Synthetic tests separately
prove the missing-Qwen bge-small path (chunks and posting vectors), current-text
and model stamps, coverage, interleaving, constraints and the rare-term guard.
A `QueryEmbeddingError` returns the original search and records its reason on
`Retrieval`; both prompt context and the finished reply state the bge-small
fallback. This is never an answer-provider fallback. Ollama answers request
`keep_alive="0"`; explicitly remote answers leave the local embedder warm.

Activation remains the owner's decision after reading these results. The owner
already ran the migration and imported 223,576 vectors on the live database on
2026-11-02. Activation now means choosing the two settings in `.env` and
restarting `make api`; neither migration nor import needs repeating. This PR
does no production writes. The new-posting export/Colab/import pipeline is PR 4.

**Recommendation:** leave both `CHAT_QWEN_SEARCH` and
`CHAT_SEMANTIC_CANDIDATES` off for now. Reranking alone does not establish an
improvement (one fewer natural hit, one more paraphrased hit). Semantic discovery
recovers eleven additional paraphrased targets, but costs about five seconds per
question and its new finds need relevance grades. It exceeds the promotion allowance of one extra second in
`score_judgments.THRESHOLDS`. The implementation is available for an explicit
experiment; these numbers do not promote it as the default.

Per-question ranks and warm timings are committed in
`docs/evaluations/qwen-search-2026-11-02.csv`; the 195 ordered-head comparisons
are in `docs/evaluations/qwen-saved-questions-2026-11-02.csv`. Blank rank cells
mean the target was not listed, not a closed target (all 56 were restored).

The canonical `make eval-retrieval` was also run in all three modes. Of 80
cases, 17 are open/in-area, 62 gone and one outside the area. Dev has just one
target: natural in five 1/1 in every mode; paraphrased 0/1, 0/1, 1/1. Held-out
natural in five: 12/16, 12/16, 11/16; paraphrased: 5/16, 4/16, 6/16. Listed
held-out natural: 14/16 throughout; paraphrased: 6/16, 6/16, 10/16. No rules or
thresholds were tuned from those held-out results.

`make score-judgments` also completed on the copy with Qwen off, using the
harness's existing shipped / semantic / cross-encoder modes. Of 330 saved grades,
33 were by the owner and 297 by Claude. Dev P@5 was .187 / .240 / .227;
MRR .288 / .379 / .336; median seconds .63 / .64 / .99. Only 22% / 29% / 29%
of retrieved results were judged in that old pool. These are baseline harness
results, not grades for the new Qwen candidates; the sparse coverage cannot
justify promoting them. Both the manual Qwen-only and semantic samples retained
fraud/payments and employer constraints; semantic PyTorch results also included
a pricing role on founder boilerplate. New finds need pooled judgments.


## Qwen discovery after owner review (2026-11-02)

This supersedes the original implementation and recommendation details above.
Both flags still default to false. `CHAT_QWEN_SEARCH` now selects Qwen for
**discovery only**: semantic candidates, the vector-only path, and the optional
judge's additional candidates. Keyword matches retain the shipped bge-small
ordering and spans. An empty rare-term keyword result still cannot be filled.

Each question owns an `ExactRanking`. One materialized sequential scan computes
Qwen chunk distances; one grouped result keeps every open/current posting's
best span. The same compact in-memory ranking serves every discovery stage and
widening; it never survives the question. The materialization matters: the
current-hash join was estimated at about 12 rows and otherwise chose a vector
primary-key lookup for nearly every chunk. The final copy plan uses a vector
sequential scan and hash joins. Synthetic tests compare complete original/exact
rankings and spans; a real-copy check also matched the original exhaustive scan.

Embedding is lazy: a keyword-only question never loads Qwen. The scope keeps
local embeddings warm (`5m`) until its last embedding, then releases once for
local chat. Semantic discovery now needs only the full question's Qwen vector.
A release failure logs a warning and continues to the provider's own error;
a down daemon retains the `ollama serve` remedy. Remote answers retain the
configured keep-alive. Question-embedding failures still state the bge-small
fallback in context and reply.

Measured the real `retrieve()` on a fresh read-only copy of the same corpus,
restoring the same 55 public targets, with no live writes. All 56 targets were
present; 16,306 postings had 224,361 Qwen chunks. Restored locations remain
unknown and insertion timestamps default, as in the original controlled copy.
All 307 baseline ordered heads (112 pool plus 195 saved questions) matched the
previous copy. The optional second-stage reranker was off.

| Mode | Natural in 5 / listed | Paraphrased in 5 / listed | Warm median s, natural / paraphrased |
|---|---:|---:|---:|
| Shipped bge-small | 44/56 / 54/56 | 4/56 / 10/56 | 3.41 / 4.22 |
| Qwen discovery, semantics off | 44/56 / 54/56 | 4/56 / 10/56 | 3.53 / 4.30 |
| Qwen + semantic candidates | 46/56 / 54/56 | 12/56 / 31/56 | 7.02 / 7.40 |

**Semantic finds beyond each question's one known target are ungraded.**
12/56 in five and 31/56 listed do not establish relevance of the other finds.
Against this run's shipped baseline, target-rank wins / losses / unchanged:
Qwen alone 0 / 0 / 56 for each form; discovery with semantics natural
3 / 1 / 52 and paraphrased 26 / 4 / 26. The earlier semantic implementation
had 45/56 natural and 15/56 paraphrased in five; preserving bge-small keyword
order trades three previous paraphrased top-five hits for broader stability.
The adult-primary-care target returns to rank 1 (previous semantic 11), and
weekend Support Engineer to rank 2 (previous semantic 5).

Ordered heads changed on **0/195** saved questions with Qwen alone (previously
178/195), and **125/195** with semantics (previously 179/195). Changes are not
relevance grades. Per-question ranks, explicit wins/losses, timings and scan
counts: `docs/evaluations/qwen-discovery-review-2026-11-02.csv`; ordered saved
heads: `docs/evaluations/qwen-discovery-saved-2026-11-02.csv`. No embedding failed
in the 921 measured retrievals, and each timed question performed at most one
Qwen distance scan.

The 112 questions per mode were timed serially with warm applicable models.
The 195 saved questions were rank checks only: three SQL workers, one warmed
and serialized native encoder. Their concurrent times are not reported.
Intermediate unused-model-preload and nested-loop timing runs were discarded.
The fresh shipped baseline was slower than the original 1.59/1.94 s on this
shared Mac (heavy Chrome/VM activity and about 9 GB swap observed). Absolute
before/after wall times are not a controlled speedup comparison. The current
same-run semantic overhead is **+3.61/+3.18 s**, still above the +1.5 s goal.

**Recommendation for this exact implementation: keep both flags off.**
Qwen-only changes nothing for these keyword questions; enabling discovery means
using the two flags together. The latency goal is unmet and the non-target
semantic finds remain ungraded. The conditional HNSW experiment below measures
an alternative; it is not shipped or used by application retrieval.

The owner already migrated and imported 223,576 live vectors. Once this code is
available, activation is only setting `CHAT_QWEN_SEARCH=true` and
`CHAT_SEMANTIC_CANDIDATES=true` in `.env`, then restarting `make api`. Do not
repeat migration/import as activation steps. Workers and the crawl sweep remain
off; the new-posting export/Colab/import pipeline remains PR 4.

### Conditional HNSW measurement (2026-11-02, copy only)

Because the exact implementation missed the latency goal, built a temporary
`halfvec(2560)` cosine HNSW index on the marked evaluation copy only: pgvector
0.8.6, `m=16`, `ef_construction=64`; build 346.1 s,
1,530,789,888 bytes. Model unloaded before the build; serial maintenance
with 2 GB work memory avoided Docker's 64 MB shared-memory limit and graph
spilling. No schema migration or approximate application search is shipped.

Compared 112 public question vectors against full exact posting rankings.
The exact grouped ranking and spans matched the original exhaustive query for
all 16,306 postings. Each ANN query shortlisted up to 10,000 chunks,
then filtered current/open text, deduplicated postings and retained distance
order. Strict iterative scan used `max_scan_tuples=20000`.

| ef_search | Median ANN DB seconds | Mean posting recall@5 | @20 | @200 |
|---|---:|---:|---:|---:|
| 100 | 1.338 | 98.75% | 97.19% | 92.26% |
| 400 | 1.476 | 99.64% | 99.60% | 97.46% |
| 1000 | 1.445 | 100.00% | 99.91% | 99.38% |

The same probe's full exact grouped DB median was
1.016 s: this conservative 10,000-chunk ANN probe was slower than exact.
These are database-ranking timings only,
excluding embedding, keyword retrieval, hydration and chat. They are not an
end-to-end latency promise, and global posting recall does not establish recall
under company/area/level filters or semantic relevance. Per-question data:
`docs/evaluations/qwen-hnsw-review-2026-11-02.csv`.

The default planner did not choose HNSW. The experiment verified an HNSW index
scan with transaction-local custom plans and sequential/bitmap scans and sorts
disabled. Those diagnostic settings are not deployed; adding the index alone
would not give these results. The index belongs only to the disposable copy.

The owner's later PR comment reports a promising 1-bit shortlist with exact
re-scoring. That is separate evidence, not this experiment or shipped behavior.
The recommendation remains both flags off until latency and ungraded semantic
finds are addressed.

## Qwen through a 1-bit shortlist (2026-11-03)

Graded, Qwen + semantic candidates was 2.9 s slower a question than the shipped search, against the
owner's limit of +1.0 s. Profiled: 1.28 s was the exact scan of all 1.3 GB of Qwen vectors, 0.6 s the
keyword stage slowed by that scan evicting the cache, and about 0.7 s bge-small "without Qwen" scans that
found nothing because every posting had Qwen vectors.

- **`posting_chunk_vectors.embedding_bits`** is `binary_quantize(embedding)::bit(2560)`, a stored generated
  column (85 MB for the table), so it cannot disagree with the vector. Migration `e1a3c5e7f9b2`: 6 s on a
  copy of the owner's database.
- **`chunk_search.ShortlistRanking`** replaces the exact scan: Hamming distance on the bits picks at least
  `SHORTLIST_CHUNKS` (2,000) chunks, only those get exact cosine, best chunk per posting. Widening asks for
  four times the caller's window. Named postings and companies are scored exactly, without a shortlist.
  One shortlist per question, shared by its stages. Measured 2026-11-02: shortlists of 500, 2,000 and 8,000
  gave the exact top five on all 112 benchmark questions.
- **Coverage is counted once per question, first**, and when no open posting lacks Qwen vectors the
  bge-small fallback spaces are left out; with one uncovered posting they run as before.

On a copy of the live database, graded set (582 grades): `qwen_semantic` keeps its quality (dev nDCG@8
0.786 vs 0.788 before, P@5 0.880 both) and its median went from 3.79 s to **1.20 s** against shipped's
0.62 s (+0.58 s; held out +0.41 s). Against the 2026-10-19 thresholds, five of six now pass; "better" still
misses on the held-out half (+0.040 [−0.006, +0.103], 13 questions). `tests/test_qwen_bit_shortlist.py`,
`tests/test_migration_qwen_vector_bits.py`, and the full-coverage test in `tests/test_qwen_search.py`.

## A company name that is also a word (2026-11-04)

The 500 paraphrased questions (`docs/evaluations/paraphrased_questions_500.md`) found 15
wordings read as a hiring employer: "the ramp program" as Ramp, "front desk support" as Front,
"for current or recent students" as Current, "pay-later" as Later, "household humanoid robots" as
Humanoid, "a global payments company" as Global Payments. Each search then answered about that
employer only, and none of the 15 found its posting in either search mode. Frequency could not
tell these apart from brands others mention: "ramp" is in 4.1% of other employers' postings, the
same band as Stripe.

How others write the name can (`retrieve._written_as_a_word`). Over the open postings of every
other company: in lower case 77% of the time for "ramp", 94% "front", 85% "current", 99% "later",
80% "pilot", 89% "outreach", 95% "humanoid", 94% "scale", 99% "global payments"; 0-1% for OpenAI,
Anthropic, Stripe, Notion, Snowflake, Databricks, Figma and Plaid. A name written in lower case in
at least half of the postings that say it, and in at least 20, names its company only where the
question writes it as a name (`_names_it_as_a_word`): after "at", typed with a capital or ending
what is said; "Ramp's", "does Ramp have", "is Ramp hiring" in any case; "Ramp jobs" only with a
capital and not opening the question, because "current jobs" are jobs open now. The company's own
postings are left out of the count: Global Payments writes its own name 140 times.

A name of several words must also be said as written (`_said_as_written`): `tokenize` drops small
words from both sides, so "models at scale for an AI company" said `scale ai`.

What a later change could undo:

- **Lower-case "ramp jobs" no longer names Ramp.** Deliberate: the same frame read "current jobs"
  as Current. "jobs at ramp" still does, and "ramp" is then searched for as a word, which Ramp's
  own postings say.
- **One count per name and process**, about 0.4 s on 19,000 postings, kept in `_WORD_USAGE`
  (cleared at 4,096 entries). Only names a question already matched are counted.
- **Monte Carlo is not fixed.** Other postings write "Monte Carlo simulation" with capitals, so
  case cannot tell the method from the company.

Measured over all 710 saved questions (the graded set, the benchmark sets, the 500 and their 15
traps), read-only: 18 readings changed, every one a misread removed. 14 of the 15 traps, and four
in the older sets: "forward deployed engineer jobs" (graded set) had been read as a company called
Forward, "Front Desk roles" as Front, "vehicles sense surroundings" as Sense, "client event
outreach jobs" as Outreach. No question gained a company, and the seven still named are the ones
meant (Stripe, Astranis, Anthropic, Okta, Postman's not-hiring notice, and Monte Carlo).
`tests/test_retrieval_names.py`.

## A tool that is also an employer (2027-01-02)

"Show me two backend engineer jobs that use Redis" searched Redis's own three postings and found
none. Eleven companies in the registry are named like a tool in `skill_vocab.py`, six of them with
postings open (Databricks, MongoDB, Figma, Datadog, Docker, Redis). Neither how common the word is
nor its case can tell the two apart, since others write "Redis" with a capital too.

What the question does with the name can (`tool_mentions.is_named_as_a_tool`): after use, require,
need, want, know, mention or involve, after "experience with", or before "experience" or "skills",
it is the tool and no company is named. "jobs at Redis", "Redis jobs", "is Redis hiring", "I want
Redis" and "does Redis use Kafka" are still the employer, and every place the name is said has to
be the tool for it to count as one.

What a later change could undo:

- **It is not limited to the tools in the vocabulary.** Any company name said as something a job
  uses is read as the word ("programming in Delphi" had named a company called Delphi). Only "work
  with X" needs X to be a known tool, because people work with employers.
- **"designer roles using Notion" no longer names Notion**, deliberately.

Over 1,047 saved questions, read-only: three readings changed, each a company that was not meant
(Lotus Labs, Delphi, Pascal). `tests/test_tool_mentions.py`.

## Which new postings get Qwen vectors, and on what (2026-11-05)

The first full Workday crawl added 50,485 postings, 18,227 of them in the search area only because
their location reads "2 Locations". The owner: Qwen vectors are for California jobs in any working
mode and US jobs that are remote. `make export-chunk-vectors-pending` now exports only those
(`locality.california_or_us_remote`, `chunk_vectors.OWNER_AREA`): the area rule, then any California
office, else remote with every office in the US or unnamed. `all=1` exports everything. On
2026-11-05 that was 1,691 of 3,530 pending postings. Workday's "2 Locations" counts too, by the
owner's word ("if job show multiple location they will accept any location"); most of those have
no description until `make backfill-descriptions` reads their pages, so they wait for chunking.

A batch can be embedded on a Kaggle GPU (`scripts/kaggle/qwen_embed_batch_gpu.ipynb`) as well as a
Colab TPU. A T4 has no native bfloat16, so the Kaggle notebook embeds in float16, which could put new
postings on a different scale from the 223,576 stored vectors without anything failing. The export
therefore puts 10 postings that already have vectors first, and the import compares each re-made
vector with the stored one before it writes anything: below cosine 0.98 (`MIN_AGREEMENT`, chosen
before the first run) it raises `DisagreementError`, and it prints what it measured.

## Chunks overlap by 25 percent (2026-11-06)

`AI_GENERATE_CHUNKS`' `OVERLAP` is "the percentage of the preceding text" (Microsoft Learn), so the
DP-800 recipe's `OVERLAP = 25` is 125 characters of a 500-character chunk. The chunker read it as
25 characters (5%) from 2026-10-01. The owner caught it and asked for a measurement first.

Measured in a separate database (`jobrunner_overlap_bench`) with Qwen3-Embedding-4B in float16 on the
owner's Kaggle T4s: 398 of the 500 paraphrased questions whose postings were still open, over a pool
of those 392 postings, each ranked by its best chunk. The question carried production's Qwen prompt.

| overlap | chunks | first | top 5 | top 20 | MRR |
|---|---|---|---|---|---|
| 5% (25 chars) | 5,580 | 75.1% | 93.2% | 98.7% | 0.832 |
| 10% | 5,860 | 74.6% | 93.2% | 98.7% | 0.834 |
| 15% | 6,168 | 75.4% | 95.5% | 99.5% | 0.845 |
| 20% | 6,529 | 73.6% | 94.5% | 99.7% | 0.828 |
| **25% (125 chars)** | 6,931 | **77.9%** | **96.0%** | 99.2% | **0.860** |
| 30% | 7,372 | 75.6% | 95.7% | 99.0% | 0.841 |

25% against 5%: MRR +0.028 [+0.003, +0.053] (paired bootstrap), higher on 60 questions and lower on
38; the other four intervals include 0. bge-small showed no difference either way and was dropped
from the comparison at the owner's word. One pool, one question set, five settings compared, so the
lower bound is thin; the owner fixed 25% as the rule (root `CLAUDE.md` §14).

What a later change could undo:

- **A chunk records its overlap** (`posting_chunks.overlap`, migration `b5d7f9a1c3e6`; old rows 25).
  `chunk_postings` and the Qwen export treat a row cut at another overlap as stale, so old and new
  code can run side by side: whichever runs `chunk_postings` with today's `OVERLAP` re-cuts the rest.
- **Re-cutting deletes a posting's Qwen vectors** with its old chunks (`ON DELETE CASCADE`), so the
  switch is followed by a Qwen batch of every re-cut posting. About a quarter more chunks.

## Qwen only, by the owner's word (2026-11-17)

The owner asked why the search used bge-small when the Qwen vectors were there, and for the search
to use Qwen3-Embedding-4B only. With `CHAT_QWEN_SEARCH` on, bge-small still took part three ways: it
ordered every keyword match (the 2026-11-02 review above), it searched postings with no Qwen vectors,
and it took over the whole search whenever the question could not be embedded. That last one is what
the owner saw: Ollama was not running, and a question went out "searched with bge-small".

`CHAT_QWEN_ONLY` (off as shipped, implies `CHAT_QWEN_SEARCH`) removes all three. What a later change
could undo, each held by `tests/test_qwen_only_search.py`:

- **No other model is loaded or scanned.** No bge-small or lexical encoder is built, and no SQL
  touches `postings.description_embedding` (nor `posting_chunks.embedding`, until it was dropped
  on 2026-11-22).
- **Qwen orders the keyword matches**, by the question's one Qwen vector, the same one discovery
  uses: one embedding a question. A match with no Qwen vectors still counts, keywords decide
  relevance (§14), and takes the middle rank. This reverses the 2026-11-02 review's choice for
  this setting only: that review measured Qwen ordering as no better (natural 44/56 to 43/56,
  paraphrased 4/56 to 5/56) and changing 178 of 195 saved heads. The owner chose it knowing that.
- **A question Qwen cannot embed is refused, never searched another way**
  (`chunk_search.QwenSearchUnavailable`). The chat says the embedder's own reason, which names the
  remedy (`ollama serve`, `ollama pull …`), and that nothing was searched with bge-small and no model
  was asked. A question that searches no postings ("hello", a status question) is answered with Ollama
  down. One that does is refused even when the keywords matched ("jobs at Stripe"): the order
  shown is Qwen's, and there is none to give.
- **What Qwen cannot rank is counted, not searched**: `Retrieval.qwen_uncovered` is the open postings
  with a bge-small posting vector and no Qwen vector, and the context says keywords can find them but nothing ranked them
  by meaning. A vector-only question cannot reach them, and `unsearchable` counts them.

On the live database that day: 14,542 open postings in the owner's area had Qwen vectors, 45 did
not, and 1,833 were waiting to be chunked (`make export-chunk-vectors-pending dry=1`). The feed's
match scores are a separate system and still bge-small.

## One text is embedded once (2026-11-18)

Boards list one job many times word for word. On 2026-11-18, 1,502 open postings with Qwen vectors
repeated another's description (Accenture's "AI Native Software Engineer" 49 times), so about
23,000 vectors, 6% of them, had been made on a GPU for text already embedded. Of the 3,523
postings then waiting to be chunked, 243 repeated embedded text and 144 repeated each other.

- **The export sends each text once.** `pending()` leaves out a posting whose text another
  posting already has vectors for (`copyable`) and every repeat after the first in the batch
  (`repeats`); the notebooks are unchanged.
- **`copy_vectors` gives the repeats the same vectors, with no model**: only when the
  descriptions are equal and every chunk of the posting has a chunk of the donor at the same
  ordinal and offsets with a vector. All or nothing per posting; the oldest donor is used.
  `make import-chunk-vectors` runs it after each batch, `make copy-chunk-vectors` alone, both
  in the owner's area unless `all=1`.
- **The write checks the text again.** The pairs are read in one statement and written in
  another, and a crawl may edit either posting between them, so the insert itself requires equal
  descriptions, an open target, and both postings' chunks current. A same-length edit between
  the two would otherwise have put a vector on other text.
- **An export records its scope** (`"scope"` in the file), and the import copies as widely as
  the export left out: an `all=1` export's repeats are copied without `all=1` on the import.
- **A repeat is not always covered after one import.** When the posting the batch carried for
  its text was edited before the import, nothing is copied and the repeat goes in the next export.

`tests/test_chunk_vector_copies.py`.

## bge-small's chunk vectors removed (2026-11-22)

The owner asked to replace bge-small's chunk work with Qwen3-Embedding-4B. Chat had searched only
the Qwen vectors since `CHAT_QWEN_ONLY`, and the bge-small vectors and their HNSW index took 767 MB
of `posting_chunks` (307 MB and 460 MB). Migration `fd52bc47f90b` drops them; run
`VACUUM FULL posting_chunks` once afterwards, since a dropped column's space comes back only when
the table is rewritten. What a later change could quietly undo:

- **A chunk is offsets only.** `chunks.chunk_postings` cuts and embeds nothing, under any
  `EMBEDDING_BACKEND`; Qwen vectors arrive by `make import-chunk-vectors`. Cutting still deletes a
  stale posting's chunks, and their Qwen vectors with them.
- **A chunk space is Qwen's.** `chunk_search.ChunkSpace` has no bge-small form and
  `chunk_search.queries` takes no bge-small vectors. With `CHAT_QWEN_SEARCH` and not
  `CHAT_QWEN_ONLY`, a posting without Qwen vectors is still reached by its one posting vector
  (`retrieve._nearest`, `without_qwen`), and keyword matches are ordered by posting vectors only.
- **Semantic candidates need Qwen and a keyword match.** bge-small's chunk vectors once filled an
  empty keyword pool; nothing does now (`test_semantics_never_fills_a_missing_rare_word`).
- **Gone with them:** `VECTOR_BACKEND` (`pgvector_hnsw`, `redis_hnsw` for 384-wide chunks),
  `matching/vector_sync.py`, `make sync-vectors`, `make benchmark-vectors`. `vector_search.py`
  keeps the Redis helpers `qwen_redis` and interview evidence use. `QWEN_VECTOR_BACKEND` stays.
- Tests that searched by meaning use `tests/fake_qwen.py`: the lexical embedder padded to 2,560,
  for chunks and question alike.

## Corrective RAG, off as shipped (2026-12-15)

`CHAT_CRAG` (`matching/crag.py`, called from `chat.prepare` through `chat.corrective`).
Before Kaggle answers a posting search, one Kaggle call grades the postings it is about to be
shown: correct, ambiguous or incorrect. Correct puts the postings it names first. Ambiguous
searches again with the grade's rewrite, runs BM25 over open postings for its terms, and fuses
both with the original by reciprocal rank. Incorrect does the same without the original, and a
second call checks the new list. If that finds no match, the reply is main's reply for a search
that found nothing, with nothing cited. Ported from agy-1's prototype (a3f85e0).

Measured 2026-12-15 on the 500 (`scripts/run_assistant_benchmark.py`, Kaggle Qwen4, 4 slots,
same day and postings as main): **424 against main's 412**, 18 questions won and 6 lost (exact
McNemar p = 0.023). Medium +5, tough +6, not in the data +2, easy -1. It cost 1.08 extra calls
and about 1,660 extra tokens a question, and the median answer took 18.5 s against 16.5 s. It
ran on 176 questions, declined on 108, and never fell back. Four losses named a posting where
none was open; two showed the right posting without citing it. That run was c22189c, before the
review fixes. The shipped code (00469eb, review fixes in) scored **426**, against the same main
run: 20 won and 6 lost (p = 0.009), medium +7, tough +6, not in the data +1, easy 0; against
c22189c it ties (9 won, 7 lost, p = 0.80). Calls and tokens a question were the same (1.08,
about 1,660); its median answer took 28.0 s, a slower Kaggle session than the earlier runs'.

What a later change could quietly undo:

- **Off is today's behaviour, call for call.** No provider is built and the search is returned
  as it came.
- **Chat only, Kaggle only.** `retrieve()` is untouched, so MCP `search_postings`, counts and
  the feed are too. It runs only when Kaggle answers, and its calls go to the provider object
  `provider_for` returned, which the answer then reuses (§14: local unless the owner chose
  Kaggle, and no fallback). With Ollama or any other provider selected it does not run.
- **The posting search only.** §2.2 refusals, commands, greetings, counts, totals and other
  answers rendered in code return or are rendered first. A follow-up question is left to main.
- **It grades what Kaggle is shown**, all fifteen (`KAGGLE_PASSAGES`), not the prototype's
  five. An "incorrect" grade over the top five would drop or decline over postings ranked 6 to
  15, the ones #421 widened the list to reach.
- **The model sees the question and each posting's title, company, location and excerpt**,
  never résumé text, recruiter mail, profile answers or the owner's application status.
- **At most two extra calls, each bounded** (`GRADE_TOKENS`, `VERIFY_TOKENS`). A failed or
  malformed reply (an LLMError, bad JSON, an unknown grade or label) keeps the search as it
  was and logs `crag.fell_back`. Logs and the `RAG_TRACE_LOG` trace (calls, tokens and
  timings per question, written only when the variable names a file) hold no posting text.

`tests/test_crag.py`.
