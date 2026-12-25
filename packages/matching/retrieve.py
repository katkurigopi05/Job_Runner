"""Find the postings a chat question is about.

The assistant (CLAUDE.md §14) answers from context it is handed, and until
this module that context was fixed: status counts, profiles, one application,
three replies. A question about the postings themselves — "which open roles
use Kafka?" — had nothing to be answered from, so the honest reply was "I do
not know" and the likely one was invented. This is the retrieval half of
retrieval-augmented generation: the postings a question is about go into the
prompt with a label the model cites.

## Only when the question is about postings

"What needs me?" is about the owner's applications. The first version of this
searched anyway and handed the model five HelloFresh customer-care roles from
Manila, because a nearest-neighbour search always returns its nearest few.
Corpus rarity cannot tell the two kinds of question apart — "me", "waiting"
and "replies" are rare in job postings precisely because postings do not talk
that way — so the gate is the question's own words: it names jobs, roles,
openings or the like, or it names a company in the registry. Otherwise the
context says the postings were not searched, rather than saying nothing, so
the model cannot read the silence as "no matches".

`CHAT_SEMANTIC_CANDIDATES` is an opt-in experiment: keyword searches also
admit neural chunk candidates before ranking. It can recover paraphrases
with no keyword overlap, and can also admit unrelated results. Company and
area filters still apply; explicit role/title pools are not widened.

What the keywords found keeps the order it has with the experiment off. A
posting whose title holds two of the question's search terms, and three
quarters of whose own title words the question says, keeps its place
outright (`_named_by_its_title`), and the semantic candidates are merged by
rank with the rest, below it. The first version merged the two whole lists as
equals, and a question that named a job by its title lost that job from the
five shown. `docs/ML_EVALUATION.md` has both measured.

## Keywords decide what is relevant; embeddings decide the order

Measured on the owner's database on 2026-09-30, a pure vector search for
"Which open roles work with Kafka?" returned one posting that mentions Kafka
and four that share only "open" and "roles" with the question. So relevance is
decided by the words: a posting must contain one of the question's
distinguishing terms, weighted by how rare the term is across the corpus
(`idf.DocumentFrequencies`), matched on word boundaries so "rust" does not
match "trust". This scan reads every open posting, including the third of the
corpus with no usable vector — none yet, or one with no model stamp — which no
vector search can see.

Embeddings then re-order those matches, fused with the keyword order by
Reciprocal Rank Fusion. They answer alone only when the question has no
distinguishing term to search for ("any data engineering roles?" — both words
are in most postings). Never as a stand-in when the terms matched nothing:
bge-small's similarity is almost never zero, so "roles using Zig?" would get
the five nearest postings whether or not any of them mention Zig.

## One vector search per embedding space

`description_embedding` does not hold one kind of vector. Each row is stamped
with the model that produced it (`embedding_model`) and, for the weighted
lexical embedder, the corpus statistics it was weighted by
(`embedding_revision`). The owner's database held bge-small and
`lexical-idf@2` vectors side by side, because the matching pass re-embeds in
batches, and a cosine across the two does not fail — it returns a plausible
number. So the question is encoded once per space, each space is searched only
against its own rows, a space nothing here can encode into is left out, and
results from different spaces are combined by rank, never by distance.

## What stays on the machine

The question is embedded locally — lexical hashing or bge-small — and nothing
here calls a provider. The postings returned are employers' public text; where
they go next is the chat route's decision, made under the same per-question
provider choice as the rest of the context.

There is no vector index on the column, so every vector search is an exact
scan. If an ivfflat index is added, a filtered search becomes approximate and
can return fewer rows than asked for.
"""

from __future__ import annotations

import asyncio
import re
import threading
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any, NamedTuple

import structlog
from sqlalchemy import ColumnElement, Float, and_, case, exists, func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.config import get_settings
from packages.core.models import Application, Company, Posting
from packages.matching import chunk_search, idf, skill_links, tiers
from packages.matching.chunk_search import Space
from packages.matching.eligibility import Sponsorship
from packages.matching.embed import (
    Embedder,
    LexicalEmbedder,
    SentenceTransformerEmbedder,
    get_embedder,
    tokenize,
)
from packages.matching.level import (
    AskedLevel,
    LevelCount,
    asked_level,
    at_the_level,
    sift,
    standing,
)
from packages.matching.locality import (
    Locality,
    area_exclusion,
    bay_area_city_names,
    bay_area_place_spans,
    has_unplaced_location,
    locality_of,
    names_bay_area_office,
    names_city_office,
    prose_can_keep,
    reads_as_remote,
    remote_without_a_place,
)
from packages.matching.location_fields import OfficeFacts, office_facts
from packages.matching.required_skills import (
    RequiredSkillCount,
    demand_class,
    fresh_requirements,
    requested_skill,
)
from packages.matching.rerank import Reranker, fuse, get_reranker, reorder
from packages.matching.retrieval_trace import stage, traced
from packages.matching.roles import (
    alias_label,
    canonical,
    display_name,
    kind_of,
    named_in,
    related_to,
)
from packages.matching.roles import normalize as role_words_of
from packages.matching.skill_vocab import Skill
from packages.matching.sponsored import (
    MENTIONS as SPONSORSHIP_MENTIONS,
)
from packages.matching.sponsored import (
    SponsorshipCount,
    asking_words,
    asks_which_sponsor,
    sentence_that_says_so,
    verdict,
)

log = structlog.get_logger(__name__)

#: How many postings go into the prompt. Each carries an excerpt, and the
#: local model's context window is the binding constraint: five excerpts is
#: roughly 800 tokens, which leaves room for the rest of the context and the
#: answer in Ollama's default window.
DEFAULT_LIMIT = 5

#: Characters of description quoted per posting. Enough for a requirements
#: paragraph; not so much that five of them crowd out the question.
EXCERPT_CHARS = 600

#: Keyword matches handed to the re-ranking. Larger than `DEFAULT_LIMIT` so the
#: embeddings have something to re-order; small enough that the re-ranking
#: query stays a lookup by id.
KEYWORD_POOL = 30

#: Postings looked up at a time when a list goes past what the search ranked.
LIST_BATCH = 1000

#: Keyword matches read first when the owner's search area applies, before the
#: area cuts them back to `KEYWORD_POOL`. On the owner's database 11 of 25
#: answers were abroad, so filtering the 30 best would leave the re-ranking
#: about half a pool. When this many still keep fewer than thirty, more are
#: read until they do (`_read_until`): 120 foreign postings above the one here
#: are otherwise an answer of "none in the search area".
_AREA_POOL = 4 * KEYWORD_POOL

#: The same widening for the vector-only path, as a multiple of the answer.
_AREA_WIDEN = 8

#: Terms searched for per question. A question naming more than eight
#: distinguishing things is rare; a pasted paragraph is not, and every term is
#: one more regex over every open posting.
MAX_TERMS = 8

#: How many of the question's search terms a posting's title must hold for the
#: posting to keep its keyword place when a second list or a second model
#: could move it (`_named_by_its_title`). Chosen from 1, 2 and 3 on the 104
#: benchmark questions and then checked on 80 others (`docs/ML_EVALUATION.md`,
#: 2026-10-10): at 1 a paraphrase holds whatever shares a word with it by
#: chance, and at 3 a short title that the question spells out is not held.
#:
#: Two always, including for a question with one search term. Letting the
#: only term be enough was tried and measured on the three benchmark
#: questions that have one: in each the lone term was incidental ("network"
#: in "Customer Experience Manager roles at a global network security
#: company", whose other words are all too common to search for), and it
#: held thirty Network Engineer titles ahead of the job that was asked for.
ANCHOR_TITLE_TERMS = 2

#: And the share of the title's own search words the question must say
#: (`_named_by_its_title`, 2026-12-14). Two terms alone held any title that
#: shares two ordinary words with a question that describes a job: on 300
#: paraphrased questions it held postings ahead of the one described, and
#: switching the hold off took MRR from 0.661 to 0.809. A title's search words
#: are read as a question's are (`_title_words`).
#:
#: Three quarters, chosen on the odd-numbered half of those questions. They
#: are all paraphrases, so there the hold can only cost, and MRR rose with the
#: share up to holding nothing (0.618 at the old rule, 0.742 here, 0.761 with
#: none held). What sets the line is the owner's own question: "What Support
#: Engineer I weekend shift roles are open?" says four of the five search words
#: of "Support Engineer I (FC, Weekend Shift)", and three of four when
#: "engineer" is over the 30% line, as it was in October. 0.75 is the highest
#: share that holds it either way. `.claude/rules/assistant-search.md` (§27).
ANCHOR_TITLE_SHARE = 0.75

#: The fusion constant from the RRF paper (Cormack et al., 2009), and the value
#: the owner's own Attorney.AI uses. Borrowed, not tuned: there are no labels
#: for chat retrieval to tune it on.
RRF_K = 60

#: A cosine distance of 1 is a similarity of 0: for a lexical vector, not one
#: term in common. That is no match, and a top-k search would hand it to the
#: model anyway. A definition rather than a tuned threshold, so exactly 1. It
#: only ever bites on lexical vectors — bge-small puts nearly everything above
#: zero — which is why the vector-only path is reserved for questions with no
#: term to search for, rather than trusted to filter itself.
_NO_OVERLAP = 1.0

#: Words that say a question is about postings. Plurals included by hand:
#: `tokenize` drops "job", "role" and "position" as stopwords, so the gate reads
#: the raw words instead.
_POSTING_WORDS_TEXT = """
job jobs role roles posting postings position positions opening openings
vacancy vacancies hiring hire hires listing listings employer employers
company companies
"""
_POSTING_WORDS = frozenset(_POSTING_WORDS_TEXT.split())

#: Words that frame a question rather than describe what it is looking for.
#: "Which open roles use Kafka?" is looking for Kafka; searching for "open"
#: as well matches a quarter of the corpus.
#:
#: The second line is the asker and the asking. Corpus rarity cannot remove
#: these: "me" is in 1.9% of postings, so it scores as distinctive, and "Show
#: me forward deployed engineer jobs." came back as five Pleo postings saying
#: "Show me the benefits!".
#:
#: The third and fourth lines are what the question says a posting does with
#: its subject, and the same trap one word along: "mention" is in 1 open
#: posting and "RAG" in 134, so "Which roles mention RAG?" ranked a posting
#: saying "be sure to mention that bonfires are your jam" first. Each of these
#: is rarer in postings than a typical subject.
#:
#: The last line is the owner asking about themselves, measured the same way on
#: 2026-10-04: "missing" is in 98 open postings and Kafka in 124, so "What am I
#: missing for Kafka jobs?" ranked "missing" first and found no Kafka job. Left
#: out on purpose: "lag" (Kafka postings say "consumer lag") and "cv" (computer
#: vision); "learn" and "improve" are in most postings and dropped anyway.
#: The question's own grammar went with it: "am" from "What am I…" matched
#: "I am" and AM for account manager, so the auxiliaries are framing too.
#:
#: And "type" and "kind": the owner asked for "jobs with job types AI
#: engineer" on 2026-10-05. "AI" is in 81% of postings and "engineer" in 39%,
#: so "types" was the one word left to search on, and it found a director of
#: programme management.
#:
#: The line after it is what joins a role to its subject: "roles *based on*
#: AI", "*focused on* security", "that *require* Kafka". This comment used to
#: say "use", "require" and "include" were left out as common enough to cost
#: nothing. That was true of "use" (59% of postings) only while descriptions
#: were all that was searched. The owner asked "any jobs role based on ai" on
#: 2026-10-06 and got 1 posting where "any roles with AI" got 222: `tokenize`
#: drops "on" and keeps "based", and the title search (below) wants every word
#: asked for in the title. Each of these is in under 0.2% of titles. And
#: "require" (23%), "focused" (25%), "relevant" (27%) and "specific" (28%) sit
#: under the 30% cut-off, so they were searched for in descriptions: "roles
#: focused on security" lost "security" (36%) and found postings that say
#: "focused". Left out on purpose: "field" (1.2% of titles, Field Engineer),
#: "area" (Area Manager) and "level", which says something about the job.
#:
#: And "target": the owner's own matches, in their words. "Which skills am I
#: missing for my target jobs?" was a search for "target" on 2026-10-10, the
#: one word left, and came back as growth-marketing and sales postings that
#: say "target audience". It is in 18.6% of descriptions and one title of
#: 11,147.
_FRAMING_WORDS_TEXT = """
which what who where when how any anything there some open available
current currently apply applied application applications
me my mine myself us show find list give tell get see look looking search
want need interested something
mention mentions mentioned mentioning say says said saying talk talks talking
about regarding related relating refer refers referring referencing contain
contains containing involve involves involving ask asks asked asking
missing lacking lack lacks lagging gap gaps weak weakness weaknesses upskill strengths
qualify resume resumes résumé résumés
am was were been do does did done should could would can shall might must had
im ive ve whats whom whose ought
type types kind kinds
based base use uses used focus focused focuses focusing require requires
required requiring include includes around within such relevant specific
oriented centric driven
skill skills skilled needs needed needing them
target targets targeted targeting
"""
_FRAMING_WORDS = _POSTING_WORDS | frozenset(_FRAMING_WORDS_TEXT.split())

#: Chunks read first per chunk-level search before keeping the best per
#: posting. A posting has about fourteen, so this leaves room for `limit`
#: distinct ones. Where the area or a level decides which count, the window
#: widens until enough do (`_nearest_kept`).
_CHUNK_POOL = 200

#: Chunks read first when a model that judges is handed the postings nearest
#: the question (`_nearest_unfound`). Enough for a few hundred distinct
#: postings: the area keeps about half of what is found, and the nearest are
#: often the ones the keywords already have. Widened as `_CHUNK_POOL` is.
_WIDEN_CHUNKS = 1500

#: Words a company name may drop and still name it: "Mistral" for Mistral AI,
#: "1X" for 1X Technologies.
_COMPANY_SUFFIXES_TEXT = "ai labs lab technologies technology inc corp corporation ltd llc"
_COMPANY_SUFFIXES = frozenset(_COMPANY_SUFFIXES_TEXT.split())

#: How rare the rest of the name must be across postings for it to stand
#: alone. "mistral" is in under 1% of postings; "together", the rest of
#: Together AI, is in a large share, and "how do teams work together" must not
#: filter the search to one company.
_SHORT_NAME_MAX_SHARE = 0.02

#: Above `_SHORT_NAME_MAX_SHARE` and up to this share of *other* companies'
#: postings, a one-word name still means its company when that company has
#: postings open: an employer others mention, not an ordinary word. Measured
#: 2026-10-05: OpenAI 6.6%, Anthropic 4.7%, Stripe 4.4%, Ramp 4.1% elsewhere,
#: against `robotics` 7.4% for a company with nothing open, and "power",
#: "change", "matter", "based" at 18% and up.
_MENTIONED_NAME_MAX_SHARE = 0.10

#: What else a shortened name may drop, but only where the question asks about
#: the employer (`_framed_alias`): "Snowflake" for Snowflake Computing. Not in
#: `_COMPANY_SUFFIXES`, where "normal" would name Normal Computing in any
#: question about normal working hours.
_FRAMED_SUFFIXES = _COMPANY_SUFFIXES | frozenset({"computing"})

#: How a question asks about an employer rather than a word, `{w}` the word:
#: "jobs at Snowflake", "Snowflake's", "does Snowflake have", "is Snowflake
#: hiring", "Snowflake jobs". "Postings that require Snowflake" is none of them.
_EMPLOYER_FRAMES = (
    r"(?:\bat|@)\s+{w}\b",
    r"\b{w}['’]s\b",
    r"\bdoes\s+{w}\s+(?:have|hire|offer|post|list)\b",
    r"\b{w}\s+(?:is\s+|are\s+)?hiring\b",
    r"\bis\s+{w}\s+hiring\b",
    r"\b{w}\s+(?:jobs?|roles?|openings?|positions?|postings?|careers?|opportunities)\b",
)

#: A name other employers write in lower case in at least this share of the
#: postings that say it, and in at least `_ORDINARY_MIN_POSTINGS` of them, is an
#: ordinary word to them. Measured on the owner's open postings, 2026-11-03:
#: "ramp" 77%, "front" 94%, "current" 85%, "later" 99%, "pilot" 80%,
#: "outreach" 89%, "humanoid" 95%, "scale" 94%, "global payments" 99%; OpenAI,
#: Anthropic, Stripe, Notion, Snowflake, Databricks, Figma, Plaid 0-1%.
_ORDINARY_SHARE = 0.5
_ORDINARY_MIN_POSTINGS = 20

#: The frames of `_EMPLOYER_FRAMES` that ask about an employer whatever case its
#: name is typed in. "X jobs" is not one for a name that is also a word:
#: "current jobs" are jobs open now. "at X" has its own test (`_after_at_as_a_name`).
_UNMISTAKABLE_FRAMES = _EMPLOYER_FRAMES[1:5]

#: `_written_as_a_word`, by (name, company): the corpus moves slowly, and a
#: question should not pay for the same count twice in one process.
_WORD_USAGE: dict[tuple[tuple[str, ...], uuid.UUID], bool] = {}
_WORD_USAGE_MAX = 4096

_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_HIRING_MANAGER = re.compile(r"\bhiring managers?\b")
#: "My job applications" is about applications. "job" there says what kind,
#: and alone it made the question one about postings.
_JOB_APPLICATION = re.compile(r"\bjobs?\s+(applications?)\b")
#: "Opening" is a job word, and also the start of a piece of writing: "a
#: strong cover letter opening", "the opening paragraph". That one is not a job
#: opening, as a hiring manager is not a hiring post. "How do I write a strong
#: cover letter opening?" was searched on 2026-12-14 for this word alone. Not
#: "opening line": a kitchen has one ("Any opening line cook shifts?").
_LETTER_OPENING = re.compile(
    r"\b(?:(?:cover\s+)?letters?|r[ée]sum[ée]s?|e-?mails?|pitch(?:es)?|speech(?:es)?)"
    r"\s+open(?:ing|er)s?\b"
    r"|\bopen(?:ing|er)s?\s+(?:paragraphs?|sentences?|statements?|remarks?)\b"
)
#: A whole message that is only a greeting, thanks or goodbye names nothing
#: to search for. "Good morning!" was searched on 2026-12-14: some titles say
#: "Morning", so it read as a bare title. Matched against the whole message,
#: so "Good morning! Any Python jobs?" is still a search, and only after
#: company names are read, so an employer called "Good Afternoon" is found.
#: Matched against the message with its whitespace collapsed (`_is_pleasantry`),
#: so the pattern holds single spaces only: overlapping whitespace quantifiers
#: made the first version quadratic on a long run of spaces (CodeQL
#: py/polynomial-redos, PR #421).
_PLEASANTRY = re.compile(
    r"(?:(?:hi|hello|hey)(?: there)?|good (?:morning|afternoon|evening|night)"
    r"|thanks|thank you|bye|goodbye|see you)"
    r"(?: ?,? (?:so much|a lot|again|that'?s all(?: for now)?))*"
    r"(?: ?[.!?])*",
    re.IGNORECASE,
)


def _is_pleasantry(text: str) -> bool:
    """The whole message is a greeting, thanks or goodbye. Linear in its length."""
    return _PLEASANTRY.fullmatch(" ".join(text.split())) is not None


#: One thing under two spellings, each rewritten to the one titles use.
#:
#: Measured on the owner's 11,147 open postings on 2026-10-10: no title says
#: "artificial intelligence" and 510 say "AI". So "Any jobs based on AI?" was
#: a title search and listed 240, and "Which roles focus on artificial
#: intelligence?" was a keyword search on two words rare enough to look for
#: ("artificial" 8.3% of descriptions, "intelligence" 24.4%) and returned
#: Governance Intelligence, Customer Intelligence and a marketing manager.
#:
#: Only this pair, because only this pair can be rewritten one way round and
#: lose nothing: "AI" is in 81% of descriptions, so it is never searched for
#: there, and no title spells it out. "machine learning" and "ML" are not
#: here. Both are in titles (138 and 64) and "ml" is rare enough to be
#: searched for in descriptions, so rewriting either would stop finding the
#: postings that use the other.
_SPELLED_OUT = ((re.compile(r"\bartificial[\s-]+intelligence\b", re.IGNORECASE), "AI"),)

#: The owner asking about their own applications: the noun and a word for
#: where one stands, said in the first person. "me" counts here, unlike in
#: the chat route's rule for protected answers: "applications waiting on me"
#: is the owner's queue. All three, because two are in a job title:
#: "Applications Engineer I" has the word and the numeral.
#:
#: The noun and not the verb. "Which jobs can I apply to that use a message
#: queue?" is about jobs, and with "apply" counted it was searched without
#: "queue". The cost is "jobs I applied to that are waiting on my review",
#: which is still searched for "waiting" and "review".
_APPLICATION_NOUNS = frozenset({"application", "applications"})
#: Not the "I" of "I/O".
_FIRST_PERSON = re.compile(r"\b(?:i(?!/)|i'm|im|i've|ive|my|me|mine|myself)\b")

#: What such a question says about an application, and not about a posting:
#: where it stands. "How many applications need my review, and which jobs use
#: Kafka?" is looking for Kafka. Left alone in any other question, where
#: "code review" is something a job can involve. "queue" and "wait" are not
#: here at all: a job uses one and involves the other, and neither is the
#: name of a place an application stands (`queued` and `waiting` are).
_APPLICATION_STATE_TEXT = """
review reviews reviewed reviewing waiting pending queued status
statuses approve approved approval parked submit submitted
"""
_APPLICATION_STATE = frozenset(_APPLICATION_STATE_TEXT.split())

_RAW_WORD = re.compile(r"[a-z0-9+#.]+")
_SENTENCE_START = re.compile(r"(?<=[.!?;])\s+")
#: Question framing is stripped as phrases, after company recognition. "right"
#: in "right to work" and "percentage" as a subject remain searchable.
_PERCENTAGE_REQUEST = re.compile(
    r"\bwhat(?:['’]s|s)?\s+(?:is\s+)?(?:the\s+)?percent(?:age)?\b", re.IGNORECASE
)
# An explicit population changes the denominator: "of data engineer roles
# are remote" asks about those roles, while "of jobs are remote data engineer
# roles" and a trailing "what's the percentage" retain the corpus population.
_REMOTE_ROLE_SHARE = re.compile(
    r"\bpercent(?:age)?\s{1,8}of\s{1,8}(?P<population>[^\n?!]{1,200}?)"
    r"\s{1,8}(?:are|is)\s{1,8}(?P<mode>(?:fully\s{1,8})?(?:remote(?:[ -]only)?|wfh))\b",
    re.IGNORECASE,
)
_FRAMING_PHRASES = re.compile(
    rf"\bright\s+now\b|\bhow\s+many\b|{_PERCENTAGE_REQUEST.pattern}", re.IGNORECASE
)
#: A word that says what kind of job, with a job noun after it: "software
#: jobs", and the same with "engineering" or "development" between. Not
#: "roles that mention software" or "software testing tools", where the
#: word is a subject.
#:
#: Only "software", measured on the live corpus on 2026-11-02: nearly every
#: employer calls itself a software company, so its 3,920 description
#: mentions were noise, and its 1,100 titles are the answer. "backend" and
#: "frontend" were measured too and left out: their keyword search already
#: put their titles first, and a description saying "backend" is often a
#: backend role titled "Software Engineer" (642 mentions against 93 titles).
_JOB_NOUN = r"(?:jobs?|roles?|positions?|openings?|opportunit(?:y|ies)|vacanc(?:y|ies))"
_JOB_TYPE_PHRASE = re.compile(
    rf"\b(software)(?:\s+(engineering|development))?\s+{_JOB_NOUN}\b", re.IGNORECASE
)
#: The same said after the job noun: "any jobs on software engineering",
#: "roles in software development". Asked on 2026-11-02, the first found the
#: phrase in descriptions and opened with "Manager, Software Engineering" and a
#: lead data scientist. "jobs in software testing" is matched here too, and
#: stays a word search because "testing" is asked for as well (`retrieve`).
_JOB_TYPE_AFTER_NOUN = re.compile(
    rf"\b{_JOB_NOUN}\s+(?:on|in|for|about)\s+(software)(?:\s+(engineering|development))?\b",
    re.IGNORECASE,
)
#: Where the postings are kept, which names no job. "How many jobs are available
#: in our data base" searched for "data" on 2026-12-08 and listed data roles
#: instead of the count. Only after a preposition and a determiner, so
#: "database administrator" and "jobs that mention databases" are searched.
_STORAGE_PHRASE = re.compile(
    r"\b(?:(?:stored|saved|kept)\s{1,8})?(?:in|from|inside|within)\s{1,8}"
    r"(?:our|the|my|this|your)\s{1,8}"
    r"(?:data\s{0,8}base|db|system|app|data\s{0,8}set|records?|job\s{0,8}runner)s?\b",
    re.IGNORECASE,
)
#: The same said without "our", at the end of a question: "how many sde jobs in
#: db" counted postings mentioning "db" on 2026-12-23. Read only where the rest
#: still asks for something (`_without_storage`), so "jobs in database" is
#: searched.
_STORAGE_LAST = re.compile(
    r"\b(?:in|from|inside|within)\s{1,8}(?:data\s{0,8}base|db)\s{0,8}[?.!]{0,8}\s{0,8}$",
    re.IGNORECASE,
)
#: In a count of postings, whether they have a description is about the
#: collection and names no job: "how many of them have a description".
_DESCRIPTION_WORDS = frozenset({"description", "descriptions"})
_DESCRIPTION_FRAMING = _DESCRIPTION_WORDS | {"with", "without", "no", "have", "has"}
#: Asking for a number of postings rather than for postings.
_HOW_MANY = re.compile(
    r"\bhow\s+many\b|\btotal\s+(?:number|jobs|postings|roles)\b|"
    r"\bcount\s+(?:the\s+)?(?:jobs|postings|roles)\b",
    re.IGNORECASE,
)


def _without_storage(question: str) -> str:
    """The question without the words for where the postings are kept."""
    kept = _STORAGE_PHRASE.sub(" ", question)
    asked = _STORAGE_LAST.sub(" ", kept)
    return asked if _HOW_MANY.search(asked) or named_in(asked) else kept


#: Characters read either side of a work-mode word. Every repeat in
#: `_remote_work_spans` is bounded too (`_GAP`, `_WORD`), so a question of
#: 4,000 spaces costs what a short one does: unbounded `\s+` searches here were
#: CodeQL `py/polynomial-redos` alerts on #230 and #233. The longest phrase a
#: pattern can match is about 160 characters, so the window loses nothing.
_WORK_MODE_CONTEXT = 200
_GAP = r"\s{1,8}"
_WORD = r"[\w'-]{1,40}"


def _remote_work_spans(question: str) -> tuple[tuple[int, int], ...]:
    """Explicit work-mode framing, rather than every use of the word remote.

    Roles use the existing alias reader. Unknown technical phrases and negated
    requests stay lexical, just as negated seniority requests do.
    """
    aliases = {alias for values in named_in(question).values() for alias in values}
    level = asked_level(question)
    levels = "|".join(re.escape(word) for word in (level.words if level else ()))
    level_prefix = rf"(?:(?:{levels}){_GAP}){{0,3}}" if levels else ""
    negated = re.compile(
        rf"\b(?:not|no|non|except|excluding|without|other{_GAP}than|cannot|can't)"
        rf"(?:[ \t]{{1,8}}{_WORD}){{0,3}}[ \t-]{{0,8}}$",
        re.I,
    )
    jobs = r"(?:jobs?|roles?|positions?|postings?|openings?)"
    spans: list[tuple[int, int]] = []
    for match in re.finditer(
        rf"\b(?:remote(?:[ -]only)?|wfh|work{_GAP}from{_GAP}home)\b", question, re.I
    ):
        before = question[max(0, match.start() - _WORK_MODE_CONTEXT) : match.start()]
        after = question[match.end() : match.end() + _WORK_MODE_CONTEXT]
        if negated.search(before) or re.match(
            rf"{_GAP}(?:(?:is|are){_GAP})?(?:not|never)\b", after, re.I
        ):
            continue
        if re.match(
            r"[ -]{1,8}(?:sensing|procedure|access|desktop|monitoring|control|execution)\b",
            after,
            re.I,
        ):
            continue
        surface = match.group().lower()
        before_jobs = bool(re.match(rf"{_GAP}{jobs}\b", after, re.I))
        after_jobs = bool(
            re.search(
                rf"\b{jobs}{_GAP}(?:(?:(?:that|which){_GAP})?are{_GAP})?$",
                before,
                re.I,
            )
        )
        before_role = any(
            re.match(rf"{_GAP}{level_prefix}{re.escape(alias)}\b", after, re.I) for alias in aliases
        )
        before_qualified_jobs = bool(
            re.match(rf"{_GAP}(?:[\w+#.-]{{1,40}}{_GAP}){{1,6}}{jobs}\b", after, re.I)
        )
        work_clause = bool(
            re.match(rf"{_GAP}work\b", after, re.I)
            and re.search(
                rf"\b(?:allow|allows|offer|offers|support|supports){_GAP}$",
                before,
                re.I,
            )
        )
        if (
            surface != "remote"
            or before_jobs
            or after_jobs
            or before_role
            or before_qualified_jobs
            or work_clause
        ):
            spans.append(match.span())
    return tuple(spans)


#: "How many jobs did I apply to?" has neither of the nouns above, and was
#: answered with every open posting in the database (2026-12-24).
_COUNTS_OWN_APPLICATIONS = re.compile(
    r"\bhow many\b[^?.!]{0,60}\b(?:did|have) i\b[^?.!]{0,30}\bappl(?:y|ied)\b"
)


def asks_about_own_applications(question: str) -> bool:
    """The shared first-person application-status routing rule (§27)."""
    if _COUNTS_OWN_APPLICATIONS.search(question.lower()):
        return True
    words = {word.rstrip(".") for word in _RAW_WORD.findall(question.lower())}
    return bool(
        words & _APPLICATION_NOUNS
        and words & _APPLICATION_STATE
        and _FIRST_PERSON.search(question.lower())
    )


class _Hit(NamedTuple):
    posting_id: uuid.UUID
    title: str | None
    location: str | None
    url: str
    description: str | None
    company: str | None
    country_code: str | None = None
    state_code: str | None = None
    is_remote: bool | None = None
    locations_json: list[dict[str, Any]] | None = None


def _hit_remote(hit: _Hit) -> bool:
    if hit.is_remote is not None:
        return hit.is_remote
    return reads_as_remote(title=hit.title, location=hit.location, description=hit.description)


_sentence_transformer: SentenceTransformerEmbedder | None = None
_sentence_transformer_failed = False
#: Encoding runs in a worker thread (see `retrieve`), so two questions at once
#: could otherwise both load the model.
_load_lock = threading.Lock()


@dataclass(frozen=True)
class Passage:
    """One retrieved posting, as the model and the dashboard see it."""

    #: What the model cites: "P1", "P2" …
    label: str
    posting_id: uuid.UUID
    title: str
    company: str | None
    location: str | None
    url: str
    excerpt: str
    #: The owner's application for this posting, if there is one.
    application_status: str | None
    #: The kind of role its title names ("AI engineer"), when a role was asked for.
    kind: str | None = None
    listing_count: int = 1
    locations: tuple[str, ...] = ()
    #: Presentation only; preserves which tiers may enter the model prompt.
    tier: int = 0


@dataclass(frozen=True)
class Listed:
    """A match that did not fit in the prompt: enough to list and link, no excerpt."""

    posting_id: uuid.UUID
    title: str
    company: str | None
    location: str | None
    url: str
    kind: str | None = None
    listing_count: int = 1
    locations: tuple[str, ...] = ()
    #: Presentation only; preserves which tiers may enter the model prompt.
    tier: int = 0

    #: Internal evidence for promotion into the five excerpts after collapsing.
    excerpt: str | None = None


@dataclass(frozen=True)
class PostingShare:
    matching: int
    open_total: int
    scope: str

    @property
    def percentage(self) -> float | None:
        return round(100 * self.matching / self.open_total, 2) if self.open_total else None


@dataclass(frozen=True)
class OpenTotals:
    """Every open posting, for "how many jobs are there?", which names nothing else."""

    open_total: int
    companies: int
    #: Under the search area's rule, as a percentage's denominator is counted.
    #: None when the area is off.
    in_area: int | None
    #: Counted only when asked: open postings with no description, in all and
    #: under the area's rule, and by the board they came from, largest first.
    without_description: int | None = None
    in_area_without_description: int | None = None
    missing_by_board: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True)
class Retrieval:
    #: False when nothing was searched: the question was not about postings,
    #: or (`unnamed`) it was and named nothing to look for.
    attempted: bool
    #: Presentation counts for the returned ranked/further list, not corpus totals.
    job_total: int | None = None
    listing_total: int | None = None
    passages: tuple[Passage, ...] = ()
    #: Open postings the search could reach. The keyword scan reaches all of
    #: them; a vector-only search reaches the ones embedded in a space this
    #: process can encode into.
    searched: int = 0
    #: Open postings it could not: no vector, or a vector nothing here can
    #: encode a question into. "Nothing found" means less when this is large.
    unsearchable: int = 0
    #: Registry companies the question named, so "nothing found" can say
    #: "no open postings at Mistral AI" rather than leave the model to guess.
    companies: tuple[str, ...] = ()
    #: Exact in-area totals only for one distinguishing term or a company
    #: with no additional subject. These count mentions, not requirements,
    #: using the same area and level predicates as the search.
    required_skill: RequiredSkillCount | None = None
    match_total: int | None = None
    company_total: int | None = None
    matched_term: str | None = None
    #: Supplied only for a requested percentage with a complete matching count.
    share: PostingShare | None = None
    share_requested: bool = False
    #: Registry companies whose one-word name the question says and was not
    #: taken to be about: they have nothing open, and other employers'
    #: postings say the word (`_only_others_say_it`). "any posting on postman"
    #: is a search for the word; the context still says Postman is not hiring.
    not_hiring: tuple[str, ...] = ()
    #: The owner's search area in words, when it was applied.
    area: str | None = None
    #: The area is on, but the question named a place outside it.
    area_waived: bool = False
    #: Postings that matched the question and were left out for being outside
    #: the area. "None at Faculty" and "none at Faculty where you search" are
    #: different answers.
    outside_area: int = 0
    #: An explicit Bay Area question narrows the standing search area.
    place_name: str = "Bay Area"
    place_total: int | None = None
    place_counts_complete: bool = False
    search_area_total: int | None = None
    remote_or_unplaced_not_listed: int = 0
    #: Explicit work-mode constraint, classified by the same rule as the feed.
    work_mode: str | None = None
    #: The model that re-ordered the top results, or None when none did: no
    #: model is configured, it failed, or there was nothing to re-order.
    reranked_by: str | None = None
    #: How many postings were found and put in order: `passages`, `more`, and
    #: any past `MORE_LIMIT`. Not how many match the question. The keyword
    #: scan keeps a pool and stops, so this is a floor, and the count of a
    #: role's or a title word's postings is `role_total` or `title_total`.
    ranked: int = 0
    #: How many of those the second model re-ordered.
    reranked: int = 0
    #: The kinds of job the question named, in words ("machine learning
    #: engineer"), from the same table as the feed's role filter.
    roles: tuple[str, ...] = ()
    #: Their table keys, for a link to the feed filtered the same way.
    role_keys: tuple[str, ...] = ()
    #: How many open postings in the search area carry such a title, or None
    #: when no role was named. The passages are the closest few of these.
    role_total: int | None = None
    #: Every further match after `passages`, in the same order. Five is what
    #: fits in a prompt, not what there is: the owner asked for every posting
    #: (2026-11-02), and the dashboard shows these ten at a time or all at once.
    more: tuple[Listed, ...] = ()
    #: The kinds of title that role is made of, each with how many open
    #: postings in the area carry it: the kind that was typed first, then by
    #: count. One role in the table is several kinds to the owner, and the two
    #: largest kinds of AI / ML engineer ask for different things.
    kinds: tuple[tuple[str, int], ...] = ()
    #: Neighbouring roles' table keys, for links to the feed. Never mixed in.
    related: tuple[str, ...] = ()
    #: The question's words that were looked for in titles, as the owner typed
    #: them, when nothing in it was rare enough to look for in descriptions.
    title_words: tuple[str, ...] = ()
    #: How many open postings in the search area have them in the title, or
    #: None when titles were not searched.
    title_total: int | None = None
    #: A title search's postings of a role whose name has the word and whose
    #: own titles do not ("Machine Learning Engineer" for "AI"), listed after
    #: the ones that do and not counted in `title_total` (`tiers.py`).
    related_total: int = 0
    #: What a role question asked beyond the role, as typed: "AI" in "software
    #: engineer roles in AI". The role's postings saying it in the title, and
    #: the ones whose description mentions it when it is rare enough to search
    #: descriptions for (None when it is not), are listed first; the rest of
    #: the role after them, never dropped (`tiers.py`).
    beyond_role: tuple[str, ...] = ()
    beyond_in_title: int = 0
    beyond_mentioned: int | None = None
    #: The question asks about jobs and names no role, skill, company, place
    #: or title: "any jobs?", "my target jobs". Nothing was searched. It used
    #: to be searched with an empty subject, which no vector can be made
    #: from, and reported as "searched 0 of 11,147, 11,147 not searchable
    #: yet": a corpus that could not be read, where the question was what
    #: had nothing in it.
    unnamed: bool = False
    #: An unnamed question that asked how many: the totals, counted in code.
    #: "how many job posting are available" was answered "I can't give a
    #: total" (2026-11-02): nothing was searched, so nothing was counted.
    totals: OpenTotals | None = None
    #: Set when the question asked which postings sponsor: what the postings it
    #: was about state, counted. The passages are then only the ones that state
    #: they do (`_stating_sponsorship`).
    sponsorship: SponsorshipCount | None = None
    #: Set when the question named a level ("senior", "entry level"): how the
    #: postings found stand against it by their titles (`matching/level.py`).
    level: LevelCount | None = None
    #: Qwen vector coverage; None when Qwen was not used.
    qwen_searched: int | None = None
    bge_fallback_searched: int = 0
    #: CHAT_QWEN_ONLY: no other model ordered or found postings, and how many
    #: postings bge-small has vectors for and Qwen has none, so nothing ranked
    #: them by meaning.
    qwen_only: bool = False
    qwen_uncovered: int = 0
    #: Why the opt-in Qwen query failed; surfaced in context and the reply.
    embedding_fallback: str | None = None

    @property
    def place_scope(self) -> str:
        return "the Bay Area" if self.place_name == "Bay Area" else self.place_name

    @property
    def place_office(self) -> str:
        return (
            "a Bay Area office"
            if self.place_name == "Bay Area"
            else f"an office in {self.place_name}"
        )


def _sentence_transformer_embedder() -> SentenceTransformerEmbedder | None:
    """bge-small, loaded once, or None if it cannot be.

    The stored vectors decide which encoder is needed, not
    `EMBEDDING_BACKEND`: a database embedded under one setting outlives a
    change to it. The configured embedder is reused when it already is
    bge-small, so the model is not held in memory twice.
    """
    global _sentence_transformer, _sentence_transformer_failed
    with _load_lock:
        if _sentence_transformer is not None or _sentence_transformer_failed:
            return _sentence_transformer
        configured = get_embedder()
        if isinstance(configured, SentenceTransformerEmbedder):
            _sentence_transformer = configured
            return configured
        try:
            _sentence_transformer = SentenceTransformerEmbedder()
        except Exception as exc:  # noqa: BLE001 - missing package or model
            _sentence_transformer_failed = True
            log.warning("retrieval_cannot_load_sentence_transformer", error=type(exc).__name__)
        return _sentence_transformer


def _encoders(
    spaces: list[tuple[str, int | None]],
    frequencies: idf.DocumentFrequencies,
    active_revision: int | None,
) -> dict[tuple[str, int | None], Embedder]:
    """An embedder for each space that can have a question encoded into it."""
    plain = LexicalEmbedder()
    weighted = LexicalEmbedder(frequencies=frequencies) if frequencies.usable else None

    encoders: dict[tuple[str, int | None], Embedder] = {}
    for model, revision in spaces:
        if model == plain.name:
            encoders[(model, revision)] = plain
        elif weighted is not None and model == weighted.name and revision == active_revision:
            # Only the active weights are stored; vectors from an older
            # revision were built under statistics that no longer exist.
            encoders[(model, revision)] = weighted
        elif model == SentenceTransformerEmbedder.name:
            loaded = _sentence_transformer_embedder()
            if loaded is not None:
                encoders[(model, revision)] = loaded
    return encoders


def _encode(
    encoders: dict[tuple[str, int | None], Embedder], subject: str
) -> dict[tuple[str, int | None], list[float]]:
    """The subject's vector in each space, leaving out any that come back zero.

    A zero vector has no direction: pgvector returns NaN for its distance
    rather than "far".
    """
    if not subject:
        return {}
    return {
        space: vector
        for space, encoder in encoders.items()
        if any(vector := encoder.encode([subject])[0])
    }


def _term_pattern(term: str) -> str:
    """A Postgres regex matching `term` as a whole word.

    `\\m` and `\\M` are word-start and word-end. They are only added beside a
    word character: "c++" ends in punctuation, and `\\M` after it would demand
    a word character that is never there.
    """
    escaped = re.escape(term)
    start = r"\m" if term[0].isalnum() else ""
    end = r"\M" if term[-1].isalnum() else ""
    return f"{start}{escaped}{end}"


def _search_area(place: Locality) -> str | None:
    """The owner's search area in words, or None when it does not apply.

    The feed's standing preference (`SEARCH_US_ONLY`), and on by default for
    the same reason. Waived when the question names a place outside it: "jobs
    in London" is a question about London, and answering "none" to it would
    be filtering out the thing asked for.
    """
    settings = get_settings()
    if not settings.search_us_only or place is Locality.ELSEWHERE:
        return None
    if settings.search_remote_outside_california:
        return "California in any working mode, and the rest of the United States remote only"
    return "the United States"


@dataclass
class _PlaceFilter:
    """Count matching in-area postings before narrowing them to Bay Area offices.

    IDs deduplicate the title, keyword and related-role paths. A remote job
    with an explicit Bay Area office is listed; other remote jobs are counted
    separately. Descriptions can establish remote work, never a Bay Area office.
    """

    cities: tuple[str, ...] = ()
    inside: set[uuid.UUID] = field(default_factory=set)
    bay: set[uuid.UUID] = field(default_factory=set)
    omitted: set[uuid.UUID] = field(default_factory=set)

    @property
    def name(self) -> str:
        return " or ".join(city.title() for city in self.cities) if self.cities else "Bay Area"

    @property
    def scope(self) -> str:
        return self.name if self.cities else "the Bay Area"

    def _matches(self, location: str | None, title: str | None) -> bool:
        return (
            names_city_office(location, title=title, cities=self.cities)
            if self.cities
            else names_bay_area_office(location, title=title)
        )

    def keeps(self, hit: _Hit) -> bool:
        return self._matches(hit.location, hit.title)

    def record(
        self, ident: uuid.UUID, title: str | None, location: str | None, description: str | None
    ) -> bool:
        self.inside.add(ident)
        here = self._matches(location, title)
        if here:
            self.bay.add(ident)
        elif has_unplaced_location(location) or reads_as_remote(
            title=title, location=location, description=description
        ):
            self.omitted.add(ident)
        return here

    def narrow(self, hits: list[_Hit]) -> list[_Hit]:
        return [
            hit
            for hit in hits
            if self.record(hit.posting_id, hit.title, hit.location, hit.description)
        ]


def _outside_area(hit: _Hit) -> bool:
    """The one rule (`locality.area_exclusion`), not a copy of it."""
    return (
        area_exclusion(
            hit.location,
            title=hit.title,
            description=hit.description,
            remote_outside_california=get_settings().search_remote_outside_california,
            allow_unknown_location=get_settings().search_unstated_location,
            country_code=hit.country_code,
            state_code=hit.state_code,
            is_remote=hit.is_remote,
            offices=office_facts(hit.locations_json),
        )
        is not None
    )


def _located_at(hit: _Hit, terms: list[str]) -> bool:
    """Whether the posting's location field holds one of the question's terms, as a word."""
    location = (hit.location or "").lower()
    return any(
        re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", location) for term in terms
    )


def _job_type_words(question: str) -> tuple[frozenset[str], frozenset[str]]:
    """The words of each job-type phrase, either side of the job noun, and its qualifiers.

    As `tokenize` writes them, so they compare with the search terms: "back
    end" is `back` and `end`, "software engineering" is `software` with the
    qualifier `engineering`.
    """
    words: set[str] = set()
    qualifiers: set[str] = set()
    phrases = (_JOB_TYPE_PHRASE, _JOB_TYPE_AFTER_NOUN)
    for match in (m for phrase in phrases for m in phrase.finditer(question)):
        words.update(tokenize(match.group(1)))
        if match.group(2):
            qualifiers.update(tokenize(match.group(2)))
    return frozenset(words), frozenset(qualifiers)


def _search_terms(
    question: str,
    frequencies: idf.DocumentFrequencies,
    *,
    exclude: set[str] | frozenset[str] = frozenset(),
) -> list[str]:
    """What the question is looking for, minus the words that frame it.

    With corpus statistics, a term in more than 30% of postings is dropped:
    "engineer" or "data" matches too much of the corpus to say which postings
    a question is about.

    At most `MAX_TERMS`, rarest first. Each term is a regex over every open
    posting, and a message may be 4,000 characters long.
    """
    skip = _FRAMING_WORDS | exclude
    terms = list(dict.fromkeys(t for t in tokenize(question) if t not in skip))
    if frequencies.usable:
        terms = [t for t in terms if frequencies.is_distinguishing(t)]
    # Stable, so without statistics (every idf equal) the question's order holds.
    return sorted(terms, key=frequencies.idf, reverse=True)[:MAX_TERMS]


def _company_aliases(name: str, frequencies: idf.DocumentFrequencies) -> list[tuple[str, ...]]:
    """The words that name a company, in the order it says them, each enough on its own.

    The full name; a bracketed alias as a name of its own ("Weights & Biases
    (CoreWeave)" is also "CoreWeave", and "Weights & Biases" without it); and
    either of those without a corporate suffix, when what remains is rare in
    postings. Without corpus statistics nothing is shortened.
    """
    aliases: list[tuple[str, ...]] = []
    for part in _name_parts(name):
        if _loses_a_piece(part):
            # Named only as written (`_written_names`).
            continue
        terms = tuple(dict.fromkeys(tokenize(part)))
        if not terms:
            continue
        aliases.append(terms)
        core = tuple(term for term in terms if term not in _COMPANY_SUFFIXES)
        if (
            core
            and core != terms
            and frequencies.usable
            and all(frequencies.document_share(t) <= _SHORT_NAME_MAX_SHARE for t in core)
        ):
            aliases.append(core)
    return aliases


def _name_parts(name: str) -> list[str]:
    """The name without its brackets, then what is in them: each a name of its own."""
    return [re.sub(r"\(.*?\)", " ", name), *re.findall(r"\((.*?)\)", name)]


def _loses_a_piece(part: str) -> bool:
    """Whether tokenizing cuts a piece off a hyphenated word of the name.

    "At-Bay" is `bay` once "at" is dropped as a stopword, and "T-robotics" is
    `robotics`: a fragment, and an ordinary word, standing for the whole name.
    "Data engineer jobs in the bay area" was read as a question about At-Bay
    and answered 0 (2026-10-21).
    """
    return any(
        len(tokenize(word)) < len([piece for piece in word.split("-") if piece])
        for word in part.split()
        if "-" in word
    )


def _written_names(name: str) -> list[re.Pattern[str]]:
    """A name tokenizing cuts down, as it has to be written.

    With its hyphen in any case ("at-bay"), or without it only as the registry
    capitalizes it ("At Bay"): "keep cloud costs at bay" is not about At-Bay.
    """
    patterns: list[re.Pattern[str]] = []
    for part in _name_parts(name):
        if not part.strip() or not _loses_a_piece(part):
            continue
        pieces = [[re.escape(p) for p in word.split("-") if p] for word in part.split()]
        hyphened = r"\s+".join("-".join(word) for word in pieces)
        spaced = r"\s+".join(r"\s?".join(word) for word in pieces)
        patterns.append(re.compile(rf"(?<![\w-])(?:(?i:{hyphened})|{spaced})(?![\w-])"))
    return patterns


def _framed_alias(name: str, words: set[str], frequencies: idf.DocumentFrequencies) -> str | None:
    """A one-word shortened name the question says, that names its company only as an employer.

    "Snowflake" for Snowflake Computing is in 3.3% of postings, nearly all of
    them about the product, so it is not a name everywhere (`_company_aliases`
    wants under 2%), and "What jobs does Snowflake have open?" listed Fivetran's
    and GitLab's (2026-10-21). Asked about the employer (`_EMPLOYER_FRAMES`) it
    names the company; "postings that require Snowflake" still means the product,
    which is on the owner's résumé. Up to `_MENTIONED_NAME_MAX_SHARE`, as for a
    one-word name, and the caller wants the company to have postings open.
    """
    if not frequencies.usable:
        return None
    main = _name_parts(name)[0]
    if _loses_a_piece(main):
        return None
    terms = tuple(dict.fromkeys(tokenize(main)))
    core = tuple(term for term in terms if term not in _FRAMED_SUFFIXES)
    if len(core) != 1 or core == terms or core[0] not in words:
        return None
    if frequencies.document_share(core[0]) > _MENTIONED_NAME_MAX_SHARE:
        return None
    return core[0]


def _asks_about_employer(word: str, question: str) -> bool:
    """Whether the question uses `word` as an employer's name (`_EMPLOYER_FRAMES`)."""
    escaped = re.escape(word)
    return any(
        re.search(frame.format(w=escaped), question, re.IGNORECASE) for frame in _EMPLOYER_FRAMES
    )


def _says(alias: tuple[str, ...], words: set[str], said: list[str]) -> bool:
    """Whether a question says a company's name: its words, side by side, in its order.

    Every word being somewhere in the question used to be enough. "Roles at an
    AI-native multimodal lakehouse company" holds both words of Native AI, so
    it was a question about Native AI, which has nothing open, and the answer
    was "no open postings at Native AI" over a posting second in the corpus
    for it. `said` is the question through `tokenize`, as the name is, so
    "Weights & Biases" and "Bank of America" still meet themselves.
    """
    if len(alias) == 1:
        return alias[0] in words
    width = len(alias)
    return any(tuple(said[at : at + width]) == alias for at in range(len(said) - width + 1))


def _said_as_written(name: str, alias: tuple[str, ...], question: str) -> bool:
    """A name of several words said with no other word between its words.

    `_says` compares the question and the name after `tokenize`, which drops
    small words from both, so "Bank of America" meets itself. It also made
    "models at scale for an AI company" say `scale ai` (2026-11-03). The words
    of one of the name's parts, with or without its corporate suffix, must
    run together in the question as they are written: the run `alias` was made
    from, so "Scale AI" is not let through by its shortened "scale".
    """
    asked = re.findall(r"[a-z0-9]+", question.lower())
    for part in _name_parts(name):
        raw = re.findall(r"[a-z0-9]+", part.lower())
        for run in (raw, [word for word in raw if word not in _COMPANY_SUFFIXES]):
            width = len(run)
            if not width or tuple(dict.fromkeys(tokenize(" ".join(run)))) != alias:
                continue
            if any(asked[at : at + width] == run for at in range(len(asked) - width + 1)):
                return True
    return False


async def _named_companies(
    session: AsyncSession,
    words: set[str],
    frequencies: idf.DocumentFrequencies,
    question: str = "",
) -> tuple[list[uuid.UUID], set[str], list[str], list[str]]:
    """Registry companies the question names, the words that named them, and their names.

    And, last, the names of companies it says without being about them: ones
    with nothing open whose word other employers' postings say
    (`_only_others_say_it`).

    A company counts when every word of one of its aliases is in the question
    (`_company_aliases`). Measured on the owner's questions: "jobs at Weights &
    Biases" and "anything at Mistral?" found nothing while only the full
    registry name counted. The words come back too, because a company's name
    is in every one of its postings and so cannot pick out the paragraph of
    any one of them.

    A one-word alias has to pass `_one_word_names_it` as well. The registry
    grew from about 180 curated names to 3,933 when the owner's sheet was
    imported, 108 of them one ordinary word ("Do", "Based", "Fast", "Join"),
    and "N Robotics" tokenizes to `robotics`: "robotics jobs" was read as
    "postings at N Robotics" and found nothing over 103 that say robotics.
    """
    employer_question = re.sub(
        r"^\s*(?:please\s+)?(?:(?:show|tell|give)\s+me\s+)?"
        r"(?:(?:what\s+(?:is\s+the\s+)?)?(?:percent(?:age)?|share|fraction|ratio)\s+of\s+)?",
        "",
        question,
        flags=re.IGNORECASE,
    )
    said = tokenize(employer_question)
    if employer_question != question:
        question = employer_question
        words = words.intersection(said)
    rows = (await session.execute(select(Company.id, Company.name))).all()
    matched: list[tuple[uuid.UUID, str, list[tuple[str, ...]]]] = []
    # Named exactly as written (`_written_names`), and by a shortened name used
    # as an employer's (`_framed_alias`), which also needs postings open.
    written: list[tuple[uuid.UUID, str]] = []
    framed: list[tuple[uuid.UUID, str]] = []
    for company_id, raw_name in rows:
        name = raw_name or ""
        hits = [
            a
            for a in _company_aliases(name, frequencies)
            if _says(a, words, said) and (len(a) == 1 or _said_as_written(name, a, question))
        ]
        if hits:
            matched.append((company_id, name, hits))
        elif any(pattern.search(question) for pattern in _written_names(name)):
            written.append((company_id, name))
        elif (word := _framed_alias(name, words, frequencies)) and _asks_about_employer(
            word, question
        ):
            framed.append((company_id, name))

    # Only companies named by nothing longer than one word need the check, and
    # only they need their own postings counted.
    doubtful = [cid for cid, _, hits in matched if all(len(a) == 1 for a in hits)]
    doubtful += [cid for cid, _ in framed]
    own: dict[uuid.UUID, int] = {}
    if doubtful and frequencies.usable:
        counted = await session.execute(
            select(Posting.company_id, func.count())
            .where(Posting.company_id.in_(doubtful), Posting.closed_at.is_(None))
            .group_by(Posting.company_id)
        )
        own = {company_id: count for company_id, count in counted.all()}

    named: list[uuid.UUID] = []
    naming: set[str] = set()
    names: list[str] = []
    not_hiring: list[str] = []
    for company_id, name, hits in matched:
        open_here = own.get(company_id, 0)
        if all(len(a) == 1 for a in hits) and not any(
            _one_word_names_it(a[0], open_here, frequencies, question) for a in hits
        ):
            if any(_only_others_say_it(a[0], open_here, frequencies) for a in hits):
                not_hiring.append(name)
            continue
        if frequencies.usable and not await _said_as_its_name(session, hits, company_id, question):
            continue
        named.append(company_id)
        naming |= set(tokenize(name or ""))
        names.append(name)
    for company_id, name in written:
        named.append(company_id)
        naming |= set(tokenize(name))
        names.append(name)
    for company_id, name in framed:
        if not own.get(company_id, 0):
            continue
        word = _framed_alias(name, words, frequencies)
        if word and not await _said_as_its_name(session, [(word,)], company_id, question):
            continue
        named.append(company_id)
        naming |= set(tokenize(name))
        names.append(name)
    return named, naming, names, not_hiring


async def resolve_company_name(
    session: AsyncSession, name: str
) -> tuple[tuple[uuid.UUID, ...], str] | None:
    """Resolve a complete employer name with the normal assistant's reader.

    Exact surface/alias consumption is stricter than free-form retrieval: a
    graph suffix may not hide additional words after a recognized employer.
    """
    frequencies, _ = await idf.load_active(session)
    question = f"jobs at {name}"
    words = {word.rstrip(".") for word in _RAW_WORD.findall(question.lower())}
    ids, _, names, _ = await _named_companies(session, words, frequencies, question)
    surface = " ".join(re.findall(r"\w+", name.casefold()))
    kept = []
    labels = []
    for ident, label in zip(ids, names, strict=True):
        surfaces = {" ".join(re.findall(r"\w+", part.casefold())) for part in _name_parts(label)}
        surfaces.update(" ".join(alias) for alias in _company_aliases(label, frequencies))
        if alias := _framed_alias(label, words, frequencies):
            surfaces.add(alias)
        if surface in surfaces:
            kept.append(ident)
            labels.append(label)
    return (tuple(kept), " or ".join(dict.fromkeys(labels))) if kept else None


async def _said_as_its_name(
    session: AsyncSession, hits: list[tuple[str, ...]], company_id: uuid.UUID, question: str
) -> bool:
    """A name others write as an ordinary word names its company only written as a name.

    "the ramp program", "front desk support", "models served at scale" and
    "a global payments company" each named an employer and filtered the
    search to it (2026-11-03). Every alias the question says must be one other
    employers write as a word for the question to need `_names_it_as_a_word`.
    """
    for alias in hits:
        if not await _written_as_a_word(session, alias, company_id):
            return True
    return any(_names_it_as_a_word(" ".join(alias), question) for alias in hits)


#: What ends a sentence, for `_nothing_follows`.
_SENTENCE_END = frozenset("?.!,;:")


def _nothing_follows(question: str, index: int) -> bool:
    r"""Whether `index` is the end of what was said, bar punctuation.

    This was `re.match(r"\s*(?:[?.!,;:]|$)", question[index:])`, and CodeQL
    reads that as a polynomial pattern on text it cannot vouch for: the slice
    copies the rest of the question for every "at" in it, and `\s*` is then
    scanned over the copy. Measured on 36,000 characters of "at fast" it ran
    in 2ms, so the quadratic was reachable only in theory — but a character
    walk is linear by construction and needs no argument, which is worth more
    here than the two lines it costs. Same answers: a run of space then
    punctuation, or the end of the string, and nothing else.
    """
    while index < len(question) and question[index].isspace():
        index += 1
    return index == len(question) or question[index] in _SENTENCE_END


def _after_at_as_a_name(name: str, question: str) -> bool:
    """`name` after "at", where a name would stand: typed with a capital, or ending what is said.

    Every place it follows "at", not the first: "at fast growing startups, or at
    Fast" says the word once as a word and once as the name.
    """
    words = r"[\W_]+".join(re.escape(word) for word in name.split())
    return any(
        after_at.group(1)[:1].isupper() or _nothing_follows(question, after_at.end())
        for after_at in re.finditer(
            rf"(?:\bat|@)\s+({words})(?![\w\u2010-\u2015-])", question, re.IGNORECASE
        )
    )


def _names_it_as_a_word(name: str, question: str) -> bool:
    """Whether a question uses a name that is also an ordinary word as the name.

    After "at" where a name would stand (`_after_at_as_a_name`); "Ramp's",
    "does Ramp have", "is Ramp hiring" in any case; and "Ramp jobs" only typed
    with a capital and not opening the question, since "current jobs" and a
    sentence's first word are not names.
    """
    if _after_at_as_a_name(name, question):
        return True
    words = r"[\W_]+".join(re.escape(word) for word in name.split())
    if any(
        re.search(frame.format(w=words), question, re.IGNORECASE) for frame in _UNMISTAKABLE_FRAMES
    ):
        return True
    for framed in re.finditer(
        rf"\b({words})\s+(?:jobs?|roles?|openings?|positions?|postings?|careers?)\b",
        question,
        re.IGNORECASE,
    ):
        before = question[: framed.start()].rstrip()
        if framed.group(1)[:1].isupper() and before and before[-1] not in _SENTENCE_END:
            return True
    return False


async def _written_as_a_word(
    session: AsyncSession, name: tuple[str, ...], company_id: uuid.UUID
) -> bool:
    """Whether other employers' postings write a company's name as an ordinary word.

    Counted over open postings of every other company: those saying the name
    in lower case against those saying it with capitals. Its own postings write
    it as a name and are left out ("Global Payments" 140 times). A web address
    or e-mail ("stripe.com", "@ramp") is neither. About 0.4 s on the owner's
    19,000 postings, once per name and process.
    """
    key = (name, company_id)
    if key in _WORD_USAGE:
        return _WORD_USAGE[key]
    lower = " ".join(name)
    capital = " ".join(word[:1].upper() + word[1:] for word in name)

    def written(phrase: str) -> str:
        words = r"[[:space:]-]+".join(re.escape(word) for word in phrase.split())
        return rf"(^|[^[:alnum:]./@_-]){words}([^[:alnum:]_]|$)"

    lowered, capitalised = (
        await session.execute(
            select(
                func.count().filter(
                    func.strpos(Posting.description_raw, name[0]) > 0,
                    Posting.description_raw.regexp_match(written(lower)),
                ),
                func.count().filter(
                    func.strpos(Posting.description_raw, capital.split()[0]) > 0,
                    Posting.description_raw.regexp_match(written(capital)),
                ),
            ).where(Posting.closed_at.is_(None), Posting.company_id != company_id)
        )
    ).one()
    ordinary = bool(
        lowered >= _ORDINARY_MIN_POSTINGS and lowered >= _ORDINARY_SHARE * (lowered + capitalised)
    )
    if len(_WORD_USAGE) >= _WORD_USAGE_MAX:
        _WORD_USAGE.clear()
    _WORD_USAGE[key] = ordinary
    return ordinary


def _only_others_say_it(word: str, own_postings: int, frequencies: idf.DocumentFrequencies) -> bool:
    """A rare word that names a company with nothing open, and that others' postings say.

    "postman" on 2026-10-12: a company on the owner's sheet with no board and
    no posting, and a tool 32 open postings at 20 other employers ask for.
    The word is in 0.12% of postings, so it read as the company's name, and
    "any posting mentioned postman" was answered "no open postings at
    Postman". A company with nothing open has nothing to show for its name;
    the postings that say the word are the only thing the question can find.
    """
    if not frequencies.usable or own_postings:
        return False
    return 0 < frequencies.document_share(word) <= _SHORT_NAME_MAX_SHARE


def _one_word_names_it(
    word: str, own_postings: int, frequencies: idf.DocumentFrequencies, question: str
) -> bool:
    """Whether a single word in a question means the company of that name.

    Judged by how common the word is in *other* companies' postings, since a
    company's own postings all carry its name:

    - rare elsewhere: it names the company ("Vanta", "Notion"), unless the
      company has nothing open and those others are all that say the word
      (`_only_others_say_it`). Then it is the company only after "at";
    - somewhat common: only for a company with open postings. "OpenAI" is in
      7.9% of postings and "Stripe" in 4.4%, mostly other employers naming a
      tool, and both are real employers here; `robotics` is in 7.4% and
      "N Robotics" has none;
    - common: only after "at" ("jobs at Based"), since "based", "fast" and
      "join" are in half the corpus. And only where a name would stand: typed
      with a capital, or ending what is said. "Governance teams at
      fast-growing tech firms" was a question about a company called Fast.

    Without corpus statistics there is nothing to judge by, and the word counts
    as it always did.
    """
    if not frequencies.usable:
        return True
    elsewhere = frequencies.document_share(word) - own_postings / frequencies.total
    if elsewhere <= _SHORT_NAME_MAX_SHARE and not _only_others_say_it(
        word, own_postings, frequencies
    ):
        return True
    if elsewhere <= _MENTIONED_NAME_MAX_SHARE and own_postings > 0:
        return True
    return _after_at_as_a_name(word, question)


async def _names_a_title(session: AsyncSession, subject: list[str]) -> bool:
    """Every word of the question is in the title of some open posting.

    How a bare job title is recognised: "Forward Deployed Engineer" names no
    job word and no company, and was not searched at all. Requiring every word
    in one title keeps the gate shut for "did the hiring manager reply?",
    whose words share no title.
    """
    if not subject:
        return False
    return bool(
        await session.scalar(
            select(
                exists().where(
                    Posting.closed_at.is_(None),
                    *(Posting.title.regexp_match(_term_pattern(t), flags="i") for t in subject),
                )
            )
        )
    )


async def _titles_in_question(
    session: AsyncSession,
    question: str,
    companies: list[uuid.UUID],
    *,
    counts: Callable[[_Hit], bool] | None = None,
) -> list[_Hit]:
    """Open postings whose whole title, words only, is in the question.

    Asked for by name, so they enter the pool whatever the keyword scores say.
    "Director, IT Operations" needed this: "it" is a stopword, and dozens of
    Director and Operations titles tied for the 30 keyword places ahead of
    it. Two words at least, or a posting titled "Engineer" would claim every
    question naming an engineer. Longest first, so the most specific wins.

    `KEYWORD_POOL` of them, or with `counts`, read on until that many count:
    the newest thirty with a title may all be abroad (`_read_until`).
    """
    asked = " " + " ".join(_NON_ALNUM.split(question.lower())).strip() + " "
    title = func.trim(func.regexp_replace(func.lower(Posting.title), "[^a-z0-9]+", " ", "g"))
    query = (
        select(Posting.id)
        .where(
            Posting.closed_at.is_(None),
            func.strpos(title, " ") > 0,
            func.strpos(literal(asked), func.concat(" ", title, " ")) > 0,
        )
        .order_by(func.length(title).desc(), Posting.first_seen_at.desc(), Posting.id)
    )
    if companies:
        query = query.where(Posting.company_id.in_(companies))
    if counts is None:
        query = query.limit(KEYWORD_POOL)
    ranking = list((await session.scalars(query)).all())
    return await _read_until(session, ranking, first=KEYWORD_POOL, counts=counts, want=KEYWORD_POOL)


@lru_cache(maxsize=50_000)
def _role_of(title: str) -> str | None:
    """`roles.canonical`, remembered: a role question reads every open title."""
    return canonical(title)


@lru_cache(maxsize=50_000)
def _kind_of(title: str) -> str | None:
    return kind_of(title)


#: The heading for titles that are one of a kind. A list of 157 postings with
#: 98 distinct titles is not a dictionary if every title is its own entry.
OTHER_TITLES = "other titles"


def _stem(word: str) -> str:
    """A word with its ending off, so a question and a title can agree.

    `tokenize` keeps word forms apart, and "data engineering roles" is asking
    for data engineers. Applied to both sides, so it only has to be
    consistent, not correct: "sales" and "sale" are one word here either way.
    """
    for suffix in ("ing", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


@lru_cache(maxsize=50_000)
def _title_stems(title: str) -> frozenset[str]:
    return frozenset(_stem(word) for word in tokenize(title))


async def _title_word_hits(
    session: AsyncSession,
    stems: set[str],
    companies: list[uuid.UUID],
    *,
    keep: Callable[[str], bool] | None = None,
) -> list[_Hit]:
    """Open postings whose title has every one of `stems`, newest first.

    For a question with no word rare enough to search descriptions for. "AI"
    is in 81% of the owner's descriptions and 4.5% of their titles, `data` 76%
    and 3.8%, `security` 36% and 3.0%: common where a posting talks, telling
    where it names itself. Reading 10,589 titles this way takes 0.05 s.
    """
    query = select(Posting.id, Posting.title).where(Posting.closed_at.is_(None))
    if companies:
        query = query.where(Posting.company_id.in_(companies))
    query = query.order_by(Posting.first_seen_at.desc(), Posting.id)
    ids = [
        posting_id
        for posting_id, title in (await session.execute(query)).all()
        if stems <= _title_stems(title or "") and (keep is None or keep(title or ""))
    ]
    found = await _hits_for(session, ids)
    return [found[posting_id] for posting_id in ids if posting_id in found]


async def _related_titles(
    session: AsyncSession,
    stems: frozenset[str],
    companies: list[uuid.UUID],
    *,
    found: list[_Hit],
    area: str | None,
    level: AskedLevel | None,
) -> list[_Hit]:
    """The titles of a role whose name has the words asked and that do not:
    "Machine Learning Engineer" for "any roles for AI", since "AI engineer"
    names that role. In the area and at the level asked, like the rest."""
    roles = tiers.roles_holding(stems, _stem)
    if not roles:
        return []
    have = {hit.posting_id for hit in found}
    related = [
        hit
        for hit in await _role_hits(session, roles, companies)
        if hit.posting_id not in have and not (area and _outside_area(hit))
    ]
    kept, _ = _at_level(related, level)
    return kept


def _family(title: str) -> str:
    """A title's own words as a heading: level and qualifiers off, no stray marks.

    `roles.normalize` leaves the full stop of "Sr." behind, which made a kind
    called ". product marketing manager" beside "product marketing manager".
    """
    words = [word.strip(".") for word in role_words_of(title).split()]
    return alias_label(" ".join(word for word in words if any(c.isalnum() for c in word)))


def _kind_labels(pool: list[_Hit]) -> dict[uuid.UUID, str]:
    """Each posting's heading in the dictionary of kinds.

    A title the role table recognises is the kind it names ("AI engineer",
    "software engineer"). One it does not is its own words with the level and
    the qualifiers off ("product manager"), when at least two postings share
    them, and `OTHER_TITLES` when it is the only one.
    """
    known = {hit.posting_id: _kind_of(hit.title or "") for hit in pool}
    family = {hit.posting_id: known[hit.posting_id] or _family(hit.title or "") for hit in pool}
    shared: dict[str, int] = {}
    for label in family.values():
        shared[label] = shared.get(label, 0) + 1
    return {
        posting_id: (label if known[posting_id] or (label and shared[label] > 1) else OTHER_TITLES)
        for posting_id, label in family.items()
    }


def _kinds(
    labels: dict[uuid.UUID, str], typed: Callable[[str], int], known: set[str]
) -> list[tuple[str, int]]:
    """The kinds with their counts, in the order the owner reads them.

    `typed` says how much of what was asked a heading holds, and more comes
    first: for "product manager", "product manager" before "engineering
    manager". Then a kind the role table knows before a family of titles, so
    "AI engineer" is ahead of "applied AI architect". Then by size. One-offs
    last.
    """
    counts: dict[str, int] = {}
    for label in labels.values():
        counts[label] = counts.get(label, 0) + 1
    return sorted(
        counts.items(),
        key=lambda item: (
            item[0] == OTHER_TITLES,
            -typed(item[0]),
            item[0] not in known,
            -item[1],
            item[0],
        ),
    )


def _as_typed(question: str, word: str) -> str:
    """A word in the owner's own capitals: "ai" was typed "AI"."""
    found = re.search(rf"(?<![A-Za-z0-9]){re.escape(word)}(?![A-Za-z0-9])", question, re.I)
    return found.group(0) if found else word


async def _role_hits(
    session: AsyncSession, roles: set[str], companies: list[uuid.UUID]
) -> list[_Hit]:
    """Open postings whose title names one of `roles`, newest first.

    By the alias table, so "Staff AI Engineer" and "Machine Learning Engineer"
    are both found for "AI engineer", and a Product Manager posting that only
    mentions one is not. Titles first, since reading 10,589 descriptions to
    keep 61 would be most of the search's time: 0.1 s this way on the owner's
    corpus, and 0.2 s for the 1,027 software-engineer postings.
    """
    query = select(Posting.id, Posting.title).where(Posting.closed_at.is_(None))
    if companies:
        query = query.where(Posting.company_id.in_(companies))
    query = query.order_by(Posting.first_seen_at.desc(), Posting.id)
    ids = [
        posting_id
        for posting_id, title in (await session.execute(query)).all()
        if _role_of(title or "") in roles
    ]
    found = await _hits_for(session, ids)
    return [found[posting_id] for posting_id in ids if posting_id in found]


async def _keyword_hits(
    session: AsyncSession,
    terms: list[str],
    frequencies: idf.DocumentFrequencies,
    companies: list[uuid.UUID],
    *,
    pool: int | None = KEYWORD_POOL,
    only: list[uuid.UUID] | None = None,
) -> list[_Hit]:
    """Open postings containing a question term, rarest matches first.

    The best `pool` of them, or every one with `pool=None`.
    """
    ranking = await _keyword_ranking(session, terms, frequencies, companies, limit=pool, only=only)
    return await _read_until(session, ranking, first=len(ranking))


async def _read_until(
    session: AsyncSession,
    ranking: list[uuid.UUID],
    *,
    first: int,
    counts: Callable[[_Hit], bool] | None = None,
    want: int = 0,
) -> list[_Hit]:
    """`ranking`'s postings in its order, read until `want` of them `counts`.

    The first `first` are read whatever they are, and then twice as many
    again each time, until enough count or the ranking runs out. Every
    posting read is returned, counted or not, so the caller's filters and
    their counts of what was left out work on it as on any pool.

    This is how a filter runs before a cut. A pool cut first and filtered
    after is a posting the filter would keep and the answer says does not
    exist. Reading `first` before anything else keeps a search that was not
    short exactly as it was.
    """
    read: list[_Hit] = []
    kept = 0
    start, size = 0, max(first, 1)
    while start < len(ranking):
        batch = ranking[start : start + size]
        found = await _hits_for(session, batch)
        hits = [found[posting_id] for posting_id in batch if posting_id in found]
        read.extend(hits)
        start += len(batch)
        if counts is None:
            continue
        kept += sum(1 for hit in hits if counts(hit))
        if kept >= want:
            break
        size *= 2
    return read


# A complete denominator revisits the whole corpus. A 4,096-entry cache
# evicted its own metadata before the next request and repeated every place
# parse. Keep it bounded, but large enough for an ordinary full-corpus scan.
@lru_cache(maxsize=32768)
def _metadata_area_exclusion(
    title: str | None,
    location: str | None,
    remote_outside: bool,
    allow_unstated: bool,
    country_code: str | None = None,
    state_code: str | None = None,
    is_remote: bool | None = None,
    offices: OfficeFacts = (),
) -> str | None:
    return area_exclusion(
        location,
        title=title,
        description=None,
        remote_outside_california=remote_outside,
        allow_unknown_location=allow_unstated,
        country_code=country_code,
        state_code=state_code,
        is_remote=is_remote,
        offices=offices,
    )


class _Totals(NamedTuple):
    total: int
    companies: int
    outside: int
    #: The postings counted, so the reply can list every one.
    kept: frozenset[uuid.UUID] = frozenset()


type LocationMetadata = tuple[str | None, str | None, bool | None, OfficeFacts]
type MetadataKey = tuple[str | None, str | None, str | None, str | None, bool | None, OfficeFacts]


@stage("metadata_totals")
async def _matching_totals(
    session: AsyncSession,
    posting_ids: list[uuid.UUID] | None,
    *,
    area: bool,
    level: AskedLevel | None,
    allow_unknown: bool,
    place_filter: _PlaceFilter | None = None,
    remote_only: bool = False,
) -> _Totals:
    """Count the keyword scan's complete match IDs, beyond its ranked pool.

    No second regex scan: word boundaries were already applied. Classify
    metadata first, then fetch descriptions only for on-site
    exclusions outside California, the only verdict prose can change.
    Counts use the search's own area and level rules, without reordering it.
    None selects every open posting for a requested percentage's denominator.
    """
    if posting_ids is None and place_filter is None and level is None and not remote_only:
        return _Totals(await _open_area_total(session, area=area), 0, 0)
    if posting_ids == []:
        return _Totals(0, 0, 0)
    query = select(
        Posting.id,
        Posting.title,
        Posting.location,
        Posting.company_id,
        Posting.country_code,
        Posting.state_code,
        Posting.is_remote,
        Posting.locations_json,
    ).where(Posting.closed_at.is_(None))
    if posting_ids is not None:
        query = query.where(Posting.id.in_(posting_ids))
    total, outside = 0, 0
    employers: set[uuid.UUID] = set()
    kept: set[uuid.UUID] = set()
    remote_outside = get_settings().search_remote_outside_california
    allow_unstated = get_settings().search_unstated_location
    eligibility: dict[MetadataKey, tuple[str | None, bool]] = {}
    structured: dict[uuid.UUID, LocationMetadata] = {}
    recheck: dict[uuid.UUID, tuple[str | None, str | None, uuid.UUID | None, bool]] = {}
    remote_recheck: dict[uuid.UUID, tuple[str | None, str | None]] = {}
    mode_recheck: dict[uuid.UUID, tuple[str | None, str | None, uuid.UUID | None]] = {}

    def count(
        ident: uuid.UUID,
        title: str | None,
        location: str | None,
        company_id: uuid.UUID | None,
        description: str | None = None,
    ) -> None:
        nonlocal total
        remote = structured[ident][2]
        if remote_only and not (
            remote
            if remote is not None
            else reads_as_remote(title=title, location=location, description=description)
        ):
            if description is None and remote is None:
                mode_recheck[ident] = (title, location, company_id)
            return
        if place_filter is not None and not place_filter.record(
            ident, title, location, description
        ):
            # Prose can establish that a known non-Bay Californian job is remote.
            if description is None and ident not in place_filter.omitted:
                remote_recheck[ident] = (title, location)
            return
        total += 1
        kept.add(ident)
        if company_id is not None:
            employers.add(company_id)

    for ident, title, location, company_id, country, state, remote, offices in (
        await session.execute(query)
    ).all():
        structured[ident] = (country, state, remote, office_facts(offices))
        key = (title, location, *structured[ident])
        if key not in eligibility:
            reason = (
                _metadata_area_exclusion(
                    title, location, remote_outside, allow_unstated, *structured[ident]
                )
                if area
                else None
            )
            place = standing(title, level) if level is not None else 0
            eligibility[key] = (reason, place < 2 or (allow_unknown and place == 2))
        reason, at_level = eligibility[key]
        if reason is not None and prose_can_keep(reason):
            recheck[ident] = (title, location, company_id, at_level)
            continue
        if reason is not None:
            outside += 1
        elif at_level:
            count(ident, title, location, company_id)
    if recheck:
        descriptions = await session.execute(
            select(Posting.id, Posting.description_raw).where(Posting.id.in_(list(recheck)))
        )
        for ident, description in descriptions.all():
            title, location, company_id, at_level = recheck[ident]
            # Without remote-work prose, this metadata exclusion cannot
            # change. Avoid re-parsing its geography in that common case.
            # A place that is only "Remote" waits on the US being named instead.
            if not remote_without_a_place(title, location, structured[ident][2]) and (
                structured[ident][2] is False
                or not reads_as_remote(title=None, location=None, description=description)
            ):
                outside += 1
                continue
            reason = area_exclusion(
                location,
                title=title,
                description=description,
                remote_outside_california=remote_outside,
                allow_unknown_location=allow_unstated,
                country_code=structured[ident][0],
                state_code=structured[ident][1],
                is_remote=structured[ident][2],
                offices=structured[ident][3],
            )
            if reason is not None:
                outside += 1
            elif at_level:
                count(ident, title, location, company_id, description)
    # A kept Californian/unknown location is not evidence of remote work.
    # Read only the missing descriptions, preserving independent verdicts for
    # postings sharing metadata; do not cap the complete matching ID set.
    pending_mode_ids = list(mode_recheck)
    for start in range(0, len(pending_mode_ids), 1000):
        descriptions = await session.execute(
            select(Posting.id, Posting.description_raw).where(
                Posting.id.in_(pending_mode_ids[start : start + 1000])
            )
        )
        for ident, description in descriptions.all():
            title, location, company_id = mode_recheck[ident]
            count(ident, title, location, company_id, description or "")
    if remote_recheck and place_filter is not None:
        descriptions = await session.execute(
            select(Posting.id, Posting.description_raw).where(Posting.id.in_(list(remote_recheck)))
        )
        for ident, description in descriptions.all():
            title, location = remote_recheck[ident]
            place_filter.record(ident, title, location, description)
    return _Totals(total, len(employers), outside, frozenset(kept))


async def _listed(session: AsyncSession, posting_ids: list[uuid.UUID]) -> tuple[Listed, ...]:
    """Postings to list after the ranked ones, in the order given.

    Title, company, place and link only: what the dashboard lists, and never a
    description, so a list of a few thousand is a few lookups by id.
    """
    rows: dict[uuid.UUID, Any] = {}
    for start in range(0, len(posting_ids), LIST_BATCH):
        result = await session.execute(
            select(Posting.id, Posting.title, Posting.location, Posting.url, Company.name)
            .outerjoin(Company, Company.id == Posting.company_id)
            .where(Posting.id.in_(posting_ids[start : start + LIST_BATCH]))
        )
        rows.update({row.id: row for row in result.all()})
    return tuple(
        Listed(
            posting_id=ident,
            title=rows[ident].title or "(untitled)",
            company=rows[ident].name,
            location=rows[ident].location,
            url=rows[ident].url,
        )
        for ident in posting_ids
        if ident in rows
    )


async def _open_totals(
    session: AsyncSession, *, area: bool, descriptions: bool = False
) -> OpenTotals:
    """Open postings, the companies they come from, and how many the area keeps.

    With `descriptions`, also how many have none, and from which boards.
    """
    open_total, companies = (
        await session.execute(
            select(func.count(), func.count(Posting.company_id.distinct())).where(
                Posting.closed_at.is_(None)
            )
        )
    ).one()
    in_area, in_area_missing = (
        await _open_area_counts(session, descriptions=descriptions) if area else (None, None)
    )
    if not descriptions:
        return OpenTotals(open_total=int(open_total), companies=int(companies), in_area=in_area)
    boards = await session.execute(
        select(Company.ats_type, func.count())
        .select_from(Posting)
        .outerjoin(Company, Company.id == Posting.company_id)
        .where(Posting.closed_at.is_(None), Posting.description_raw.is_(None))
        .group_by(Company.ats_type)
        .order_by(func.count().desc(), Company.ats_type)
    )
    missing_by_board = tuple((board or "unknown", int(count)) for board, count in boards.all())
    return OpenTotals(
        open_total=int(open_total),
        companies=int(companies),
        in_area=in_area,
        without_description=sum(count for _, count in missing_by_board),
        in_area_without_description=in_area_missing,
        missing_by_board=missing_by_board,
    )


async def _open_area_total(session: AsyncSession, *, area: bool) -> int:
    """The denominator needs a count, without IDs or employers for every row."""
    if not area:
        return int(
            await session.scalar(select(func.count()).where(Posting.closed_at.is_(None))) or 0
        )
    total, _ = await _open_area_counts(session, descriptions=False)
    return total


async def _open_area_counts(session: AsyncSession, *, descriptions: bool) -> tuple[int, int]:
    """Open postings the area keeps, and how many of them have no description.

    Group identical title/location pairs before reading metadata. A group whose
    on-site verdict prose can flip is still checked one description at a time:
    identical metadata does not mean identical remote-work evidence. Without
    `descriptions` the second count is 0 and the grouping is as it was.
    """
    columns = (
        Posting.title,
        Posting.location,
        Posting.country_code,
        Posting.state_code,
        Posting.is_remote,
        Posting.locations_json,
    )
    grouped = (*columns, Posting.description_raw.is_(None)) if descriptions else columns
    rows = await session.execute(
        select(*grouped, func.count()).where(Posting.closed_at.is_(None)).group_by(*grouped)
    )
    remote_outside = get_settings().search_remote_outside_california
    allow_unstated = get_settings().search_unstated_location
    total = without = 0
    pending: set[MetadataKey] = set()
    for row in rows.all():
        title, location, country, state, remote, offices = row[:6]
        count, missing = row[-1], descriptions and bool(row[6])
        facts = (country, state, remote, office_facts(offices))
        reason = _metadata_area_exclusion(title, location, remote_outside, allow_unstated, *facts)
        if reason is None:
            total += count
            without += count if missing else 0
        elif prose_can_keep(reason) and (
            remote is not False or remote_without_a_place(title, location, remote)
        ):
            pending.add((title, location, *facts))
    if not pending:
        return total, without
    locations = {key[1] for key in pending if key[1] is not None}
    clauses: list[ColumnElement[bool]] = [Posting.location.in_(locations)]
    if any(key[1] is None for key in pending):
        clauses.append(Posting.location.is_(None))
    texts = await session.execute(
        select(*columns, Posting.description_raw).where(Posting.closed_at.is_(None), or_(*clauses))
    )
    for title, location, country, state, remote, offices, description in texts.all():
        office_data = office_facts(offices)
        if (title, location, country, state, remote, office_data) not in pending:
            continue
        if not remote_without_a_place(title, location, remote) and not reads_as_remote(
            title=None, location=None, description=description
        ):
            continue
        if (
            area_exclusion(
                location,
                title=title,
                description=description,
                remote_outside_california=remote_outside,
                allow_unknown_location=allow_unstated,
                country_code=country,
                state_code=state,
                is_remote=remote,
                offices=office_data,
            )
            is None
        ):
            total += 1
    # A description that reads as remote is a description: nothing missing here.
    return total, without


@stage("keyword")
async def _keyword_ranking(
    session: AsyncSession,
    terms: list[str],
    frequencies: idf.DocumentFrequencies,
    companies: list[uuid.UUID],
    *,
    limit: int | None = None,
    only: list[uuid.UUID] | None = None,
) -> list[uuid.UUID]:
    """Every open posting containing a question term, rarest matches first: ids.

    Ids, so a caller that filters can read as far down as its filter needs
    (`_read_until`). Scoring has to reach every match to order them, so the
    whole order costs what its head did.

    Two passes, because the obvious single query cost 3.1s for eight terms on
    the owner's 19,018 postings: Postgres rebuilt the concatenated text and ran
    one regex per term on every row. Here one combined regex finds the matches,
    the matched text is materialised once, and the per-term scoring runs only
    over those rows — 0.8s for the same eight terms.
    """
    if not terms:
        return []
    searchable = func.concat_ws(
        " ", Posting.title, Posting.location, Company.name, Posting.description_raw
    )
    anywhere = "(?:" + "|".join(_term_pattern(term) for term in terms) + ")"
    found = (
        select(Posting.id.label("posting_id"), searchable.label("doc"))
        .outerjoin(Company, Company.id == Posting.company_id)
        .where(Posting.closed_at.is_(None), searchable.regexp_match(anywhere, flags="i"))
    )
    if companies:
        found = found.where(Posting.company_id.in_(companies))
    if only is not None:
        # A role was named: its postings are the ones being asked about.
        found = found.where(Posting.id.in_(only))
    # MATERIALIZED, or Postgres may inline the CTE and rebuild `doc` per term.
    matched = found.cte("matched").prefix_with("MATERIALIZED")

    # A term in the title counts twice: "Forward Deployed Engineer - India"
    # lost to a Director role that only mentioned those words, when the
    # question was the title itself.
    score: ColumnElement[float] = literal(0.0, Float)
    for term in terms:
        weight = frequencies.idf(term)
        hit = matched.c.doc.regexp_match(_term_pattern(term), flags="i")
        in_title = Posting.title.regexp_match(_term_pattern(term), flags="i")
        # And twice in the location: "software engineer jobs in London"
        # returned roles in San Jose whose employer lists a London office. A
        # word in that field is the posting saying where it is.
        in_location = Posting.location.regexp_match(_term_pattern(term), flags="i")
        score = (
            score
            + case((hit, weight), else_=0.0)
            + case((in_title, weight), else_=0.0)
            + case((in_location, weight), else_=0.0)
        )

    query = (
        select(Posting.id)
        .join(matched, matched.c.posting_id == Posting.id)
        .order_by(score.desc(), Posting.first_seen_at.desc(), Posting.id)
        .limit(limit)
    )
    return list((await session.scalars(query)).all())


def _space_filter(model: str, revision: int | None) -> list[ColumnElement[bool]]:
    return [
        Posting.closed_at.is_(None),
        Posting.description_embedding.is_not(None),
        Posting.embedding_model == model,
        Posting.embedding_revision.is_not_distinct_from(revision),
    ]


@stage("dense")
async def _nearest(
    session: AsyncSession,
    space: tuple[str, int | None],
    vector: list[float],
    limit: int,
    companies: list[uuid.UUID],
    *,
    counts: Callable[[_Hit], bool] | None = None,
    want: int = 0,
    without_qwen: bool = False,
) -> list[_Hit]:
    """The nearest open postings in one space, sharing at least something.

    `limit` of them. With `counts`, read on past `limit` until `want` of them
    count, for the reason `_nearest_kept` does, and every posting read is
    returned.
    """
    distance = Posting.description_embedding.cosine_distance(vector)
    window = limit
    while True:
        query = (
            select(
                Posting.id,
                Posting.title,
                Posting.location,
                Posting.url,
                Posting.description_raw,
                Company.name,
                Posting.country_code,
                Posting.state_code,
                Posting.is_remote,
                Posting.locations_json,
            )
            .outerjoin(Company, Company.id == Posting.company_id)
            .where(*_space_filter(*space), distance < _NO_OVERLAP)
            .order_by(distance, Posting.id)
            .limit(window)
        )
        if without_qwen:
            query = query.where(~chunk_search.has_qwen())
        if companies:
            query = query.where(Posting.company_id.in_(companies))
        hits = [_Hit(*row) for row in (await session.execute(query)).all()]
        if counts is None or len(hits) < window:
            return hits
        kept = 0
        for index, hit in enumerate(hits):
            kept += int(counts(hit))
            if kept >= want and index + 1 >= limit:
                return hits[: index + 1]
        window *= _WIDEN_BY


@stage("dense")
async def _order_in_space(
    session: AsyncSession,
    space: tuple[str, int | None],
    vector: list[float],
    among: list[uuid.UUID],
) -> list[uuid.UUID]:
    """`among`, restricted to this space, nearest first."""
    distance = Posting.description_embedding.cosine_distance(vector)
    rows = await session.scalars(
        select(Posting.id)
        .where(Posting.id.in_(among), *_space_filter(*space))
        .order_by(distance, Posting.id)
    )
    return list(rows.all())


_chunk_filter = chunk_search.chunk_filter
_chunk_ranking = stage("chunks")(chunk_search.chunk_ranking)


@stage("chunks")
async def _best_chunks(
    session: AsyncSession,
    model: Space,
    vector: list[float],
    *,
    among: list[uuid.UUID] | None = None,
    companies: list[uuid.UUID] | None = None,
    limit: int = _CHUNK_POOL,
) -> list[tuple[uuid.UUID, int, int]]:
    """Postings by their best chunk, nearest first: `(posting_id, start, length)`.

    With `among`, only those postings are ranked: the keyword candidates.
    Without it, the nearest chunks of the whole corpus, then the best per
    posting, above a similarity of zero like `_nearest`.
    """
    best, _ = await _chunk_ranking(
        session, model, vector, among=among, companies=companies, limit=limit
    )
    return best


#: How much wider each look at the nearest chunks is than the one before.
_WIDEN_BY = 4


@stage("chunks")
async def _nearest_kept(
    session: AsyncSession,
    model: Space,
    vector: list[float],
    *,
    companies: list[uuid.UUID] | None,
    want: int,
    counts: Callable[[_Hit], bool],
    skip: set[uuid.UUID] | frozenset[uuid.UUID] = frozenset(),
    window: int = _CHUNK_POOL,
    at_least: int = 0,
) -> tuple[list[_Hit], dict[uuid.UUID, tuple[int, int]]]:
    """Postings by their best chunk, nearest first, until `want` of them count.

    Every posting read is returned, counted or not, with the chunk it is
    nearest by. `skip` is left out before anything is read or counted, and
    `at_least` postings are read whatever they are, as a pool of that size
    was read before.

    The nearest `window` chunks first, as `_best_chunks` reads them. When
    those hold too few postings that count, the window is widened until
    enough do or every chunk has been read. Two hundred chunks of postings
    abroad otherwise leave the posting here unread, and the answer says there
    is none in the search area.
    """
    hydrated: dict[uuid.UUID, _Hit] = {}
    while True:
        best, every = await _chunk_ranking(
            session, model, vector, among=None, companies=companies, limit=window
        )
        order = [(pid, start, length) for pid, start, length in best if pid not in skip]
        read: list[_Hit] = []
        spans: dict[uuid.UUID, tuple[int, int]] = {}
        kept = 0
        for index, (posting_id, start, length) in enumerate(order):
            if posting_id not in hydrated:
                # Read a batch ahead, not one posting per query.
                ahead = order[index : index + max(want, at_least, 1)]
                batch = [pid for pid, _, _ in ahead if pid not in hydrated]
                hydrated.update(await _hits_for(session, batch))
            hit = hydrated.get(posting_id)
            if hit is None:
                continue
            read.append(hit)
            spans[posting_id] = (start, length)
            kept += int(counts(hit))
            if kept >= want and len(read) >= at_least:
                return read, spans
        # A window holding fewer than `at_least` postings is all a pool of
        # that size ever had; it is widened only for want of ones that count.
        if every or kept >= want:
            return read, spans
        window *= _WIDEN_BY


@stage("hydrate")
async def _hits_for(session: AsyncSession, ids: list[uuid.UUID]) -> dict[uuid.UUID, _Hit]:
    rows = await session.execute(
        select(
            Posting.id,
            Posting.title,
            Posting.location,
            Posting.url,
            Posting.description_raw,
            Company.name,
            Posting.country_code,
            Posting.state_code,
            Posting.is_remote,
            Posting.locations_json,
        )
        .outerjoin(Company, Company.id == Posting.company_id)
        .where(Posting.id.in_(ids))
    )
    return {row[0]: _Hit(*row) for row in rows.all()}


def _chunk_excerpt(description: str, start: int, length: int) -> str:
    """The chunk that matched, marked where it was cut from a longer text."""
    from packages.matching.chunks import normalize

    body = normalize(description)
    text = body[start : start + length]
    return ("…" if start > 0 else "") + text + ("…" if start + length < len(body) else "")


def _rerank_pool() -> int:
    return max(0, get_settings().chat_rerank_pool)


def _widen_pool() -> int:
    return max(0, get_settings().chat_rerank_widen)


def _rerank_text(hit: _Hit, span: tuple[int, int] | None, *, named: bool = False) -> str:
    """What the re-ranker reads for a posting: its best chunk, or its opening.

    The chunk the first model ranked the posting by, because that is the
    arrangement that was measured. A posting with no chunks is read from the
    top, one chunk's worth.

    `named` puts the title, company and place on a line above it, for a model
    that judges. A chunk is 500 characters from the middle of a posting and
    almost never says what the job is called or who is hiring; a question
    usually does. Read without that line, a cross-encoder made the measured
    questions worse than no re-ranker (`rerank.py`).
    """
    from packages.matching.chunks import CHUNK_SIZE, normalize

    body = normalize(hit.description or "")
    start, length = span if span is not None else (0, CHUNK_SIZE)
    text = body[start : start + length] or (hit.title or "")
    if not named:
        return text
    heading = " | ".join(part for part in (hit.title, hit.company, hit.location) if part)
    return f"{heading}\n{text}" if heading else text


@stage("semantic")
async def _nearest_unfound(
    session: AsyncSession,
    chunk_vectors: dict[Space, list[float]],
    companies: list[uuid.UUID] | None,
    *,
    in_area: bool,
    found: set[uuid.UUID],
    in_place: Callable[[_Hit], bool] | None = None,
) -> tuple[list[_Hit], dict[uuid.UUID, tuple[int, int]]]:
    """The postings nearest the question that the keywords did not find, and
    the chunk each is nearest by. For a model that will judge every one.

    Held to what a keyword match is held to: a named company, and the owner's
    search area. One the area leaves out is not counted as left out. That
    count is of postings that matched what was asked, and these have not been
    judged yet.
    """
    want = _widen_pool()
    if want <= 0:
        return [], {}

    def counts(hit: _Hit) -> bool:
        return not (in_area and _outside_area(hit)) and (in_place is None or in_place(hit))

    spans: dict[uuid.UUID, tuple[int, int]] = {}
    per_space: list[list[_Hit]] = []
    for model, vector in chunk_vectors.items():
        # Read until `want` are in the area, not the first 200 and then the
        # area: those can all be abroad.
        read, nearest = await _nearest_kept(
            session,
            model,
            vector,
            companies=companies,
            want=want,
            counts=counts,
            skip=found,
            window=_WIDEN_CHUNKS,
        )
        per_space.append([hit for hit in read if counts(hit)])
        for hit in read:
            spans.setdefault(hit.posting_id, nearest[hit.posting_id])
    kept = chunk_search.interleave(per_space, key=lambda hit: hit.posting_id)[:want]
    return kept, {hit.posting_id: spans[hit.posting_id] for hit in kept}


@stage("rerank")
async def _reranked(
    reranker: Reranker | None,
    question: str,
    hits: list[_Hit],
    spans: dict[uuid.UUID, tuple[int, int]],
    added: list[_Hit] | None = None,
) -> tuple[list[_Hit], str | None]:
    """`hits` with its top `_rerank_pool()` re-ordered, and the model that did it.

    A model that scores likeness only ever re-orders what it was given
    (`rerank.py`), and reads the chunk alone.

    A model that judges reads each posting under its title, and its order is
    fused with the search's. It may also be handed `added`, postings the
    search did not find. One of those is kept only when the model scores it
    above zero, its own line for "this answers the question". What the search
    found stays whatever its score: keywords decided that (§14).

    Any failure leaves the search's own order with nothing added: the
    assistant has to answer either way, and an unjudged candidate is the
    near-topic posting the keyword rule exists to keep out.
    """
    head = hits[: _rerank_pool()]
    if reranker is None:
        return hits, None
    offered = head + (added or []) if reranker.judges else head
    if len(offered) < 2:
        return hits, None
    passages = [
        _rerank_text(hit, spans.get(hit.posting_id), named=reranker.judges) for hit in offered
    ]
    try:
        scores = await asyncio.to_thread(reranker.scores, question, passages)
        if not reranker.judges:
            return reorder(head, scores) + hits[len(head) :], reranker.name
        # Ranked among everything it judged, and only then are the added
        # postings it did not call an answer left out. Its opinion of a
        # keyword match is where that match stands among all of them.
        left_out = {
            hit.posting_id
            for hit, score in zip(offered[len(head) :], scores[len(head) :], strict=True)
            if score <= 0
        }
        fused = [
            hit for hit in fuse(offered, scores, ranked=len(head)) if hit.posting_id not in left_out
        ]
        return fused + hits[len(head) :], reranker.name
    except Exception as exc:  # noqa: BLE001 - search must not depend on the second model
        log.warning("rerank_failed", model=reranker.name, error=type(exc).__name__)
        return hits, None


def _fuse(keyword: list[uuid.UUID], by_space: list[list[uuid.UUID]]) -> dict[uuid.UUID, float]:
    """Reciprocal Rank Fusion of the keyword order with each posting's vector order.

    Every posting gets exactly two terms: its keyword rank, and its rank among
    the candidates in its own embedding space. A posting with no vector gets
    the middle rank for the second, not nothing. Scoring it on one term while
    the rest get two meant the strongest keyword match could fall out of the
    top five for the sole reason that the matching pass had not embedded it
    yet — a third of the corpus, on the owner's database.
    """
    neutral = (len(keyword) + 1) / 2
    vector_rank = {
        posting_id: rank for ranking in by_space for rank, posting_id in enumerate(ranking, start=1)
    }
    return {
        posting_id: 1.0 / (RRF_K + rank) + 1.0 / (RRF_K + vector_rank.get(posting_id, neutral))
        for rank, posting_id in enumerate(keyword, start=1)
    }


@stage("semantic")
async def _semantic_candidates(
    session: AsyncSession,
    chunk_vectors: dict[Space, list[float]],
    companies: list[uuid.UUID],
    area: str | None,
    in_place: Callable[[_Hit], bool] | None = None,
) -> tuple[list[_Hit], dict[uuid.UUID, tuple[int, int]], set[uuid.UUID]]:
    """Bounded neural candidates, sharing the search's company/area rules.

    `_best_chunks` also excludes closed postings and stale chunks. Lexical
    hashes cannot recover semantic paraphrases and are deliberately excluded.
    """
    spaces = list(chunk_vectors)
    away: dict[uuid.UUID, bool] = {}

    def counts(hit: _Hit) -> bool:
        away[hit.posting_id] = bool(area) and _outside_area(hit)
        return not away[hit.posting_id] and (in_place is None or in_place(hit))

    per_space: list[list[_Hit]] = []
    nearest: dict[uuid.UUID, tuple[int, int]] = {}
    for space in spaces:
        read, spans = await _nearest_kept(
            session,
            space,
            chunk_vectors[space],
            companies=companies,
            want=KEYWORD_POOL,
            counts=counts,
        )
        nearest.update(spans)
        per_space.append([hit for hit in read if counts(hit)])
    kept = chunk_search.interleave(per_space, key=lambda hit: hit.posting_id)[:KEYWORD_POOL]
    outside = {pid for pid, excluded in away.items() if excluded}
    return kept, {hit.posting_id: nearest[hit.posting_id] for hit in kept}, outside


def _title_words(title: str, frequencies: idf.DocumentFrequencies | None = None) -> list[str]:
    """The words a title would be searched by: read as a question's are.

    `_search_terms` without its cap: framing words out, and with corpus
    statistics, a word in more than 30% of postings ("engineer") too.
    """
    words = [t for t in dict.fromkeys(tokenize(title)) if t not in _FRAMING_WORDS]
    if frequencies is not None and frequencies.usable:
        words = [t for t in words if frequencies.is_distinguishing(t)]
    return words


def _named_by_its_title(
    hit: _Hit,
    terms: list[str],
    said: frozenset[str] | None = None,
    frequencies: idf.DocumentFrequencies | None = None,
) -> bool:
    """Whether the question names this posting by its title's words.

    Two of the question's search terms, as whole words (`ANCHOR_TITLE_TERMS`),
    and the question says three quarters of the title's own search words
    (`ANCHOR_TITLE_SHARE`). "What Support Engineer I weekend shift roles are
    open?" names "Support Engineer I (FC, Weekend Shift)" this way: `support`,
    `engineer`, `weekend`, `shift`, four of its five. A paraphrase that shares "weekend"
    and "shift" with "Weekend Shift Coordinator, Fulfillment Operations" does
    not: two of five. A posting named so keeps the place the keyword scan gave
    it. Semantic candidates are merged in below it, and the second model is
    not asked about it. A question with one search term names nothing this way.

    `said` is every word the question says, read before a place or a work mode
    is taken out of it to filter by, so "senior", "San Jose" and "remote" still
    count as said; without it, the terms.

    Not the same as `_titles_in_question`, which wants the whole title in the
    question and puts it first of all. This is the looser thing a person does
    when they describe a job by some of its title.
    """
    if len(terms) < ANCHOR_TITLE_TERMS:
        return False
    title = (hit.title or "").lower()
    held = sum(
        1 for term in terms if re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", title)
    )
    if held < ANCHOR_TITLE_TERMS:
        return False
    spoken = frozenset(terms) if said is None else said
    own = _title_words(hit.title or "", frequencies)
    return sum(1 for word in own if word in spoken) >= ANCHOR_TITLE_SHARE * len(own)


def _fuse_candidates(*rankings: list[uuid.UUID]) -> dict[uuid.UUID, float]:
    """Fuse independent candidate lists; a missing hit gets no invented rank."""
    scores: dict[uuid.UUID, float] = {}
    for ranking in rankings:
        for rank, pid in enumerate(dict.fromkeys(ranking), start=1):
            scores[pid] = scores.get(pid, 0.0) + 1.0 / (RRF_K + rank)
    return scores


#: Keyword matches read first for their level when a question names one.
#: Wider than `KEYWORD_POOL` for the reason `_AREA_POOL` is: what is cut off
#: before it is filtered is a posting the answer says does not exist, and of
#: thirty postings that say "backend" one was junior. Read on past it, as
#: `_AREA_POOL` is, until thirty are at the level.
_LEVEL_POOL = 500


def _at_level(
    hits: list[_Hit], level: AskedLevel | None, *, place_filter: _PlaceFilter | None = None
) -> tuple[list[_Hit], LevelCount | None]:
    """`hits` whose titles are at the level asked, and how all of them stood.

    Titles that name no level are left out or kept by the owner's setting
    (`CHAT_ALLOW_UNKNOWN_SENIORITY`); `retrieve` puts the kept ones last.
    """
    if place_filter is not None:
        # Omitted-region counts concern the same level, but the level's own
        # breakdown must describe only jobs in the region that was asked for.
        place_filter.narrow(_at_level(hits, level)[0])
        hits = [hit for hit in hits if place_filter.keeps(hit)]
    if level is None:
        return hits, None
    return sift(
        hits,
        level,
        allow_unknown=get_settings().chat_allow_unknown_seniority,
        title=lambda hit: hit.title,
    )


async def _stating_sponsorship(
    session: AsyncSession,
    question: str,
    *,
    frequencies: idf.DocumentFrequencies,
    companies: list[uuid.UUID],
    company_words: set[str],
    company_names: list[str],
    not_hiring: list[str],
    open_total: int,
    limit: int,
    area: str | None,
    place_filter: _PlaceFilter | None,
    remote_only: bool = False,
) -> Retrieval:
    """The postings that state they sponsor, for a question that asks which do.

    "jobs that sponsor H-1B" was a search for those words, and on the owner's
    database every one of the five shown stated that it does not. What a
    posting states is read by `eligibility.py`; this asks it.

    The postings the question is about are found by what else it names: a
    role's postings, the ones that say a word it asked for, or, naming
    nothing, every posting that mentions sponsorship at all. Each is read, and
    only an explicit offer is listed. Silence and a statement that cannot be
    resolved are counted and not shown: unknown is never a pass (§16, §18).

    The counts are of that same set, so the answer can say "one of four data
    engineer postings states it sponsors, one states it does not", which is
    the true answer when the list is short.
    """
    asked_roles = named_in(question)
    role_words = {
        word for aliases in asked_roles.values() for alias in aliases for word in alias.split()
    }
    terms = _search_terms(
        question, frequencies, exclude=company_words | role_words | asking_words(question)
    )

    mentions_only = False
    if asked_roles:
        pool = await _role_hits(session, set(asked_roles), companies)
        over = " or ".join(display_name(key) for key in sorted(asked_roles)) + " postings"
        if terms and pool:
            pool = await _keyword_hits(
                session,
                terms,
                frequencies,
                companies,
                pool=len(pool),
                only=[hit.posting_id for hit in pool],
            )
            over += " that say " + " or ".join(f'"{term}"' for term in terms)
    elif terms:
        # Every posting that says it, as a role's are all read above and every
        # mention below. An offer is rare (15 of 5,204 in the owner's area),
        # the counts are of this set, and a pool of 500 cut it short: an offer
        # below the newest 500 refusals was one the answer said did not exist.
        pool = await _keyword_hits(session, terms, frequencies, companies, pool=None)
        over = "postings that say " + " or ".join(f'"{term}"' for term in terms)
    else:
        mentions_only = True
        query = (
            select(
                Posting.id,
                Posting.title,
                Posting.location,
                Posting.url,
                Posting.description_raw,
                Company.name,
                Posting.country_code,
                Posting.state_code,
                Posting.is_remote,
                Posting.locations_json,
            )
            .outerjoin(Company, Company.id == Posting.company_id)
            .where(
                Posting.closed_at.is_(None),
                Posting.description_raw.op("~*")(SPONSORSHIP_MENTIONS),
            )
            .order_by(Posting.first_seen_at.desc(), Posting.id)
        )
        if companies:
            query = query.where(Posting.company_id.in_(companies))
        pool = [_Hit(*row) for row in (await session.execute(query)).all()]
        over = "open postings that mention sponsorship or a visa"

    inside = [hit for hit in pool if not (area and _outside_area(hit))]
    outside = len(pool) - len(inside)
    if remote_only:
        inside = [hit for hit in inside if _hit_remote(hit)]
    if place_filter is not None:
        inside = place_filter.narrow(inside)
    over += " in the search area" if area else ""
    if remote_only:
        over += " with remote work evidence"
    stated = {hit.posting_id: verdict(hit.description) for hit in inside}
    offering = [hit for hit in inside if stated[hit.posting_id] is Sponsorship.AVAILABLE]
    refused = sum(1 for value in stated.values() if value is Sponsorship.UNAVAILABLE)

    chosen = offering[:limit]
    statuses = await _application_statuses(session, [hit.posting_id for hit in chosen])
    return Retrieval(
        attempted=True,
        passages=tuple(
            Passage(
                label=f"P{index}",
                posting_id=hit.posting_id,
                title=hit.title or "(untitled)",
                company=hit.company,
                location=hit.location,
                url=hit.url,
                excerpt=sentence_that_says_so(hit.description),
                application_status=statuses.get(hit.posting_id),
            )
            for index, hit in enumerate(chosen, start=1)
        ),
        searched=open_total,
        companies=tuple(sorted(company_names)),
        not_hiring=tuple(sorted(not_hiring)),
        area=area,
        area_waived=area is None and get_settings().search_us_only,
        outside_area=outside,
        work_mode="remote" if remote_only else None,
        place_name=place_filter.name if place_filter is not None else "Bay Area",
        place_total=len(place_filter.bay) if place_filter is not None else None,
        place_counts_complete=True,
        search_area_total=len(place_filter.inside) if place_filter is not None else None,
        remote_or_unplaced_not_listed=len(place_filter.omitted) if place_filter is not None else 0,
        ranked=len(offering),
        more=tuple(
            Listed(
                posting_id=hit.posting_id,
                title=hit.title or "(untitled)",
                company=hit.company,
                location=hit.location,
                url=hit.url,
                excerpt=sentence_that_says_so(hit.description),
            )
            for hit in offering[limit:]
        ),
        sponsorship=SponsorshipCount(
            offered=len(offering),
            refused=refused,
            unstated=len(inside) - len(offering) - refused,
            over=over,
            mentions_only=mentions_only,
        ),
    )


async def _requiring_skill(
    session: AsyncSession,
    skill: Skill,
    companies: list[uuid.UUID],
    company_names: list[str],
    *,
    area: str | None,
    level: AskedLevel | None,
    allow_unknown: bool,
    place_filter: _PlaceFilter | None,
    open_total: int,
    limit: int,
    remote_only: bool = False,
) -> Retrieval:
    """Classify the uncapped keyword match set before selecting required examples."""
    # Reuse the extractor's vocabulary, including aliases such as K8s. A
    # raw-keyword scan cannot establish complete coverage for a canonical skill.
    searchable = func.concat_ws(" ", Posting.title, Posting.location, Posting.description_raw)
    query = select(Posting.id).where(
        Posting.closed_at.is_(None),
        searchable.regexp_match(
            skill.pattern.pattern, flags="i" if skill.pattern.flags & re.I else None
        ),
    )
    if companies:
        query = query.where(Posting.company_id.in_(companies))
    ids = list(
        (await session.scalars(query.order_by(Posting.first_seen_at.desc(), Posting.id))).all()
    )
    hits = await _read_until(session, ids, first=250)
    metadata: dict[uuid.UUID, tuple[dict[str, Any] | None, int | None, uuid.UUID | None]] = {}
    for offset in range(0, len(ids), 250):
        rows = await session.execute(
            select(
                Posting.id,
                Posting.requirements_json,
                Posting.requirements_version,
                Posting.company_id,
            ).where(Posting.id.in_(ids[offset : offset + 250]))
        )
        metadata.update(
            (ident, (stored, version, company_id))
            for ident, stored, version, company_id in rows.all()
        )
    inside = [hit for hit in hits if not (area and _outside_area(hit))]
    outside = len(hits) - len(inside)
    if remote_only:
        inside = [hit for hit in inside if _hit_remote(hit)]
    inside, level_count = _at_level(inside, level, place_filter=place_filter)
    counts = dict.fromkeys(("required", "options", "preferred", "named", "unread"), 0)
    required: list[_Hit] = []
    quotes: dict[uuid.UUID, str] = {}
    employers: set[uuid.UUID] = set()
    required_employers: set[uuid.UUID] = set()
    names: set[str] = set()
    # A posting linked from its current text by today's extractor is answered
    # by its saved link (`skill_links.py`); only the rest are read here.
    linked = await skill_links.linked_demand(session, [hit.posting_id for hit in inside], skill.key)
    for hit in inside:
        stored, version, company_id = metadata[hit.posting_id]
        if company_id is not None:
            employers.add(company_id)
        reading, quote = linked.get(hit.posting_id) or demand_class(
            fresh_requirements(stored, version, hit.description), skill
        )
        counts[reading] += 1
        if reading == "required":
            required.append(hit)
            quotes[hit.posting_id] = quote or ""
            if company_id is not None:
                required_employers.add(company_id)
            if hit.company:
                names.add(hit.company)
    chosen = required[:limit]
    statuses = await _application_statuses(session, [hit.posting_id for hit in chosen])
    return Retrieval(
        attempted=True,
        searched=open_total,
        companies=tuple(sorted(company_names)),
        match_total=len(inside),
        company_total=len(employers),
        matched_term=skill.label,
        required_skill=RequiredSkillCount(
            skill.label,
            counts["required"],
            counts["options"],
            counts["preferred"],
            counts["named"],
            counts["unread"],
            tuple(sorted(names)),
            len(required_employers),
        ),
        passages=tuple(
            Passage(
                f"P{index}",
                hit.posting_id,
                hit.title or "(untitled)",
                hit.company,
                hit.location,
                hit.url,
                quotes[hit.posting_id],
                statuses.get(hit.posting_id),
            )
            for index, hit in enumerate(chosen, 1)
        ),
        more=tuple(
            Listed(
                hit.posting_id,
                hit.title or "(untitled)",
                hit.company,
                hit.location,
                hit.url,
                excerpt=quotes[hit.posting_id],
            )
            for hit in required[limit:]
        ),
        ranked=len(required),
        work_mode="remote" if remote_only else None,
        area=area,
        area_waived=area is None and get_settings().search_us_only,
        outside_area=outside,
        place_name=place_filter.name if place_filter is not None else "Bay Area",
        place_total=len(place_filter.bay) if place_filter is not None else None,
        search_area_total=len(place_filter.inside) if place_filter is not None else None,
        remote_or_unplaced_not_listed=len(place_filter.omitted) if place_filter is not None else 0,
        place_counts_complete=True,
        level=level_count,
    )


@traced
async def retrieve(
    session: AsyncSession,
    question: str,
    *,
    limit: int = DEFAULT_LIMIT,
    free_embedder: bool = False,
    lexical_only: bool = False,
) -> Retrieval:
    """The open postings `question` is about, and how much of the corpus was read."""
    async with chunk_search.Question(free_embedder=free_embedder) as search:
        found = await _retrieve(
            session, question, limit=limit, search=search, lexical_only=lexical_only
        )
    from packages.matching.repeats import collapse

    return await collapse(session, found, question, limit)


async def _retrieve(
    session: AsyncSession,
    question: str,
    *,
    limit: int,
    search: chunk_search.Question,
    lexical_only: bool = False,
) -> Retrieval:
    wants_share = bool(_PERCENTAGE_REQUEST.search(question))
    asks_how_many = bool(_HOW_MANY.search(question))
    pleasantry = _is_pleasantry(question)
    question = _without_storage(question)
    for spelled_out, as_titles_say_it in _SPELLED_OUT:
        question = spelled_out.sub(as_titles_say_it, question)
    population = _REMOTE_ROLE_SHARE.search(question) if wants_share else None
    remote_share_roles = set(named_in(population.group("population"))) if population else set()
    # Trailing dots off, as `tokenize` does: "Show me remote jobs." ends in
    # "jobs.", and "I applied to Stripe." in "stripe.".
    words = {word.rstrip(".") for word in _RAW_WORD.findall(question.lower())}
    # "Hiring manager" is a person who replies, not a posting. Without this,
    # "did the hiring manager reply?" counted as asking about jobs.
    unframed = _JOB_APPLICATION.sub(
        r" \1 ", _LETTER_OPENING.sub(" ", _HIRING_MANAGER.sub(" ", question.lower()))
    )
    asks_about_jobs = bool({w.rstrip(".") for w in _RAW_WORD.findall(unframed)} & _POSTING_WORDS)
    # "Do I have any applications that need me to review them?" is about the
    # owner's applications. It named no job and no company, and was searched
    # anyway: "review" is in a title, and a question whose words are all in
    # one title is taken for the title (below). The same question worded
    # "waiting for my review" was not searched, since no title says "waiting".
    about_my_applications = asks_about_own_applications(question)
    aside = _APPLICATION_STATE if about_my_applications else frozenset()
    asks_descriptions = asks_how_many and bool(words & _DESCRIPTION_WORDS)
    if asks_descriptions:
        aside = aside | _DESCRIPTION_FRAMING
    # A level is read from titles and never searched for as a word: "junior"
    # in a description is "mentor junior engineers" in a senior posting.
    level = asked_level(question)
    level_count: LevelCount | None = None
    if level is not None:
        aside = aside | level.words
        asks_about_jobs = asks_about_jobs or level.implies_postings
    frequencies, active_revision = await idf.load_active(session)
    companies, company_words, company_names, not_hiring = await _named_companies(
        session, words, frequencies, question
    )
    if pleasantry and not companies:
        return Retrieval(attempted=False)
    # Every word the owner said, for whether the question names a title
    # (`_named_by_its_title`). A place and a work mode are taken out below to
    # filter by, and are still said: "incident commander jobs in San Jose"
    # names "Incident Commander Reliability San Jose" by four of its five words.
    said_words = frozenset(tokenize(question))
    mode_spans = _remote_work_spans(question)
    if population is not None and remote_share_roles:
        # The explicit predicate remains a work mode when a city or level
        # separates the role noun from "are remote" in the original question.
        mode = population.span("mode")
        if not any(start <= mode[0] and mode[1] <= end for start, end in mode_spans):
            mode_spans = tuple(sorted((*mode_spans, mode)))
    remote_only = bool(mode_spans)
    for start, end in reversed(mode_spans):
        question = question[:start] + " " + question[end:]
    # Read the question's place once. State/country questions retain their
    # existing behavior; a named city constrains offices to that city.
    place = locality_of(question)
    place_filter = (
        _PlaceFilter(cities=bay_area_city_names(question)) if place is Locality.BAY_AREA else None
    )
    place_surfaces: list[str] = []
    if place_filter is not None:
        # A place constrains the region, rather than becoming an additional
        # title/description subject. Retain complete surfaces separately so
        # "San" in San Jose cannot stand in for San Francisco when ranking.
        place_spans = bay_area_place_spans(question)
        place_surfaces = [question[start:end].lower() for start, end in place_spans]
        for start, end in reversed(place_spans):
            question = question[:start] + " " + question[end:]
    # Company recognition sees the question exactly as before. Only search
    # subjects lose this framing phrase, never the standalone word "right".
    question = _FRAMING_PHRASES.sub(" ", question)
    subject_terms = [t for t in tokenize(question) if t not in _FRAMING_WORDS and t not in aside]
    if not (
        asks_about_jobs
        or companies
        or remote_only
        or (not about_my_applications and await _names_a_title(session, subject_terms))
    ):
        return Retrieval(attempted=False)
    area = _search_area(place)
    allow_unknown = get_settings().chat_allow_unknown_seniority

    def in_area(hit: _Hit) -> bool:
        return not (area and _outside_area(hit))

    def in_place(hit: _Hit) -> bool:
        return in_work_mode(hit) and (place_filter is None or place_filter.keeps(hit))

    def in_work_mode(hit: _Hit) -> bool:
        return not remote_only or _hit_remote(hit)

    def prefer_place(hits: list[_Hit]) -> list[_Hit]:
        """Prefer the named city within the region, preserving all other ties."""
        if not place_surfaces:
            return hits
        return sorted(hits, key=lambda hit: not _located_at(hit, place_surfaces))

    def passes(hit: _Hit) -> bool:
        """Whether the area and the level asked would both keep it.

        Asked while a pool is read, so they cut what was read and never what
        was not: thirty postings abroad, or five hundred at another level,
        otherwise fill a pool and the answer says there is none.
        """
        if not in_area(hit) or not in_place(hit):
            return False
        if level is None:
            return True
        place = standing(hit.title, level)
        return place < 2 or (allow_unknown and place == 2)

    filtering = area is not None or level is not None or place_filter is not None or remote_only
    # Asked for by its whole title, whatever its words are: found before the
    # check below, so a posting titled "Open Application" is still a subject.
    titled = await _titles_in_question(
        session, question, companies, counts=passes if filtering else None
    )
    place_ids = {hit.posting_id for hit in titled} if place_filter is not None else set()
    only_place = place_filter is not None and not (subject_terms or companies or level)
    only_mode = remote_only and not (set(subject_terms) - company_words or level)
    only_constraints = only_place or only_mode
    # A level alone names something: "internships" is every intern posting.
    if not (subject_terms or companies or titled or level is not None or only_constraints):
        if asks_how_many and not about_my_applications:
            # Nothing to search for, and a number to give: the totals the
            # percentage answer divides by, under the same area rule.
            totals = await _open_totals(session, area=bool(area), descriptions=asks_descriptions)
            return Retrieval(attempted=False, unnamed=True, area=area, totals=totals)
        return Retrieval(attempted=False, unnamed=True)

    open_total = (
        await session.scalar(
            select(func.count()).select_from(Posting).where(Posting.closed_at.is_(None))
        )
        or 0
    )
    demand_terms = [term for term in subject_terms if term not in company_words]
    demanded = requested_skill(question, demand_terms) if not named_in(question) else None
    if demanded is not None:
        return await _requiring_skill(
            session,
            demanded,
            companies,
            company_names,
            area=area,
            level=level,
            allow_unknown=allow_unknown,
            place_filter=place_filter,
            open_total=open_total,
            limit=limit,
            remote_only=remote_only,
        )
    if asks_which_sponsor(question):
        # Answered from what postings state, and not from the words that ask.
        return await _stating_sponsorship(
            session,
            question,
            frequencies=frequencies,
            companies=companies,
            company_words=company_words,
            company_names=company_names,
            not_hiring=not_hiring,
            open_total=open_total,
            limit=limit,
            area=area,
            place_filter=place_filter,
            remote_only=remote_only,
        )
    # CHAT_QWEN_ONLY: no bge-small or lexical space is encoded or scanned.
    # Qwen orders what the keywords find and finds what they do not.
    settings = get_settings()
    qwen_enabled = not lexical_only and chunk_search.qwen_enabled(settings)
    strict = not lexical_only and settings.chat_qwen_only
    spaces = [] if strict else await _posting_spaces(session)
    if lexical_only:
        spaces = [space for space in spaces if space[0] != SentenceTransformerEmbedder.name]
    # Off the event loop: the first call loads bge-small, which takes seconds,
    # and every encode is CPU work. §10 wants nothing blocking a handler.
    encoders = await asyncio.to_thread(_encoders, spaces, frequencies, active_revision)
    # Encoded without its framing words, for the same reason they are not
    # searched for: a lexical vector of "which open roles" sits nearest to
    # whatever posting says "open roles", whatever it is about.
    subject = " ".join(subject_terms)
    vectors = await asyncio.to_thread(_encode, encoders, subject)

    # Chunk vectors (`matching/chunks.py`): one posting is about seventeen
    # 500-character windows, so a skill named in the requirements is visible
    # there and not to the posting's single vector. Chunks have Qwen vectors
    # only, made from the question when a stage first needs them (`discovery`).
    chunk_vectors: dict[Space, list[float]] = {}
    chunk_queries = chunk_search.ChunkQueries(chunk_vectors)
    discovery_queries: chunk_search.ChunkQueries | None = None

    async def discovery() -> chunk_search.ChunkQueries:
        nonlocal discovery_queries, chunk_queries
        if discovery_queries is None:
            discovery_queries = await search.queries(
                question,
                enabled=qwen_enabled,
                session=session,
                posting_spaces=list(vectors),
                strict=strict,
            )
            chunk_queries = discovery_queries
        return discovery_queries

    chunk_spans: dict[uuid.UUID, tuple[int, int]] = {}

    terms = _search_terms(question, frequencies, exclude=aside)
    if companies:
        # The filter already says "Stripe". Searching for it as well matches
        # every one of its postings equally, so the ones that say "remote" get
        # padded out with ones that do not. Kept only when it is all the
        # question asks, so "jobs at Stripe" still reads every Stripe posting.
        beyond_the_name = _search_terms(question, frequencies, exclude=company_words | aside)
        terms = beyond_the_name or terms
    else:
        beyond_the_name = terms

    # A kind of job that is all the question asks ("software jobs", "backend
    # roles") is read from titles below, as a word too common to search
    # descriptions for is. Searched in descriptions, "software job roles" was
    # 3,776 postings that mention the word, a UX designer among the first
    # five (2026-11-02). With anything else asked, the search is unchanged.
    job_type, job_qualifiers = _job_type_words(question)
    reads_titles = (
        bool(job_type) and not companies and set(beyond_the_name) <= job_type | job_qualifiers
    )
    if reads_titles:
        beyond_the_name = []

    # A kind of job, named: "AI engineer", "SRE". Its postings are found by
    # title through the role table, so the words that named it are not also
    # searched for. "AI" is in 81% of the owner's postings and "engineer" in
    # 39%; neither can pick a posting out, and what is left of the question
    # ("using Kafka") is what to look for among that role's postings.
    asked_roles = named_in(question)
    if asked_roles:
        typed_aliases = set().union(*asked_roles.values())
        role_words = {word for alias in typed_aliases for word in alias.split()}
        terms = _search_terms(question, frequencies, exclude=company_words | role_words | aside)

    outside = 0
    # By id, because one posting can be found two ways (its role and its exact
    # title) and is still one posting the area left out.
    left_out: set[uuid.UUID] = set()
    role_pool: list[_Hit] | None = None
    role_population_ids: list[uuid.UUID] | None = None
    kinds: list[tuple[str, int]] = []
    label_of: dict[uuid.UUID, str] = {}
    title_words: tuple[str, ...] = ()
    # The tier of each posting in a list that asked for more than a role or a
    # word (`tiers.py`), and what else a role question asked, as typed.
    tier_of: dict[uuid.UUID, int] = {}
    beyond: list[str] = []
    related_total = 0
    if asked_roles:
        of_the_role = await _role_hits(session, set(asked_roles), companies)
        if remote_only and remote_share_roles and remote_share_roles == set(asked_roles):
            # Save the complete role population before the requested work mode.
            # The independent count below reapplies its area/place/level scope.
            role_population_ids = [hit.posting_id for hit in of_the_role]
        role_pool = [hit for hit in of_the_role if not (area and _outside_area(hit))]
        left_out |= {hit.posting_id for hit in of_the_role} - {hit.posting_id for hit in role_pool}
        role_pool = [hit for hit in role_pool if in_work_mode(hit)]
        role_pool, level_count = _at_level(role_pool, level, place_filter=place_filter)
        label_of = _kind_labels(role_pool)
        typed_kinds = {alias_label(alias) for alias in typed_aliases}
        kinds = _kinds(label_of, lambda label: int(label in typed_kinds), set(label_of.values()))
        # Every word, however common: "AI" is not searched for in descriptions,
        # and is still what "software engineer roles in AI" asks for.
        beyond = [
            word
            for word in dict.fromkeys(tokenize(question))
            if word not in _FRAMING_WORDS
            and word not in role_words
            and word not in company_words
            and word not in aside
        ]
    elif not beyond_the_name:
        # Nothing in the question is rare enough to look for in descriptions.
        # "any roles with AI" was answered from vectors, which found employers
        # with AI in their name. Its words are looked for in titles instead,
        # and only if no title has them does the old search stand.
        asked_words = [
            word
            for word in dict.fromkeys(tokenize(question))
            if word not in _FRAMING_WORDS
            and word not in company_words
            and word not in aside
            # "software development jobs" includes "Software Developer".
            and not (reads_titles and word in job_qualifiers)
        ]
        stems = {_stem(word) for word in asked_words}
        if stems:
            of_the_title = await _title_word_hits(session, stems, companies)
        elif level is not None:
            # Nothing but a level was asked for: "internships", "any senior
            # roles". Every title at that level is the answer, and a title
            # naming no level is not one of them whatever the setting says:
            # with nothing else to narrow by, that is half the corpus.
            asked = level
            of_the_title = await _title_word_hits(
                session, set(), companies, keep=lambda title: at_the_level(title, asked)
            )
        else:
            of_the_title = []
        if of_the_title:
            role_pool = [hit for hit in of_the_title if not (area and _outside_area(hit))]
            left_out |= {hit.posting_id for hit in of_the_title} - {
                hit.posting_id for hit in role_pool
            }
            role_pool = [hit for hit in role_pool if in_work_mode(hit)]
            role_pool, level_count = _at_level(role_pool, level, place_filter=place_filter)
            title_words = tuple(_as_typed(question, word) for word in asked_words)
            label_of = _kind_labels(role_pool)
            kinds = _kinds(
                label_of,
                lambda label: len(stems & {_stem(word) for word in tokenize(label)}),
                {kind for hit in role_pool if (kind := _kind_of(hit.title or "")) is not None},
            )
            related_pool = await _related_titles(
                session, frozenset(stems), companies, found=of_the_title, area=area, level=level
            )
            related_pool = [hit for hit in related_pool if in_work_mode(hit)]
            if place_filter is not None:
                related_pool = place_filter.narrow(related_pool)
            if related_pool:
                related_labels = {
                    posting_id: f"{tiers.RELATED_PREFIX}{label}"
                    for posting_id, label in _kind_labels(related_pool).items()
                }
                kinds = kinds + _kinds(related_labels, lambda _: 0, set(related_labels.values()))
                label_of = {**label_of, **related_labels}
                tier_of = {
                    **{hit.posting_id: tiers.IN_TITLE for hit in role_pool},
                    **{hit.posting_id: tiers.REST for hit in related_pool},
                }
                related_total = len(related_pool)
                role_pool = role_pool + related_pool
            # With a company named, `terms` fell back to its name. The titles
            # are the search now, so that must not become a keyword scan.
            terms = []
    # The kind that was typed goes first, then the others by size: asked for
    # "AI engineer", the eighteen titled that are not behind forty-one titled
    # "machine learning engineer" because those happen to be newer.
    kind_rank = {kind: rank for rank, (kind, _) in enumerate(kinds)}

    def by_kind(hits: list[_Hit]) -> list[_Hit]:
        if not kind_rank:
            return hits
        return sorted(
            hits,
            key=lambda hit: kind_rank.get(label_of.get(hit.posting_id, ""), len(kind_rank)),
        )

    # "jobs at Astranis" says nothing to order by: the re-ranker would shuffle
    # one company's postings by their likeness to its name, and take 1.5 s.
    only_names_a_company = (
        bool(companies) and not beyond_the_name and not asked_roles and not title_words
    )
    count_simple = role_pool is None and (
        only_names_a_company or only_mode or (not companies and len(terms) == 1)
    )
    matching_ids: list[uuid.UUID] | None = None
    # Loading the model blocks for seconds the first time, so off the loop.
    reranker = (
        None if only_names_a_company or lexical_only else await asyncio.to_thread(get_reranker)
    )
    reranked_by: str | None = None
    more_hits: list[_Hit] = []
    if terms or titled or role_pool is not None or only_constraints:
        pool = _AREA_POOL if area else KEYWORD_POOL
        if level is not None:
            pool = max(pool, _LEVEL_POOL)
        if role_pool is None and filtering:
            # At least `pool`, as before, and on until thirty are kept. At the
            # level asked by title, not only kept: a title naming no level is
            # listed after them (below), so it cannot stand in for one.
            asked_for = level
            set_apart = {hit.posting_id for hit in titled}

            def counts(hit: _Hit) -> bool:
                return (
                    hit.posting_id not in set_apart
                    and in_area(hit)
                    and in_place(hit)
                    and (asked_for is None or at_the_level(hit.title, asked_for))
                )

            ranking = (
                list(
                    (
                        await session.scalars(
                            select(Posting.id)
                            .where(
                                Posting.closed_at.is_(None),
                                *([Posting.company_id.in_(companies)] if companies else []),
                            )
                            .order_by(Posting.first_seen_at.desc(), Posting.id)
                        )
                    ).all()
                )
                if only_constraints
                else await _keyword_ranking(session, terms, frequencies, companies, limit=None)
            )
            if count_simple or place_filter is not None:
                matching_ids = ranking
            scanned = await _read_until(
                session,
                ranking,
                first=pool,
                counts=counts,
                want=KEYWORD_POOL,
            )
        elif role_pool is None:
            if count_simple:
                matching_ids = await _keyword_ranking(
                    session, terms, frequencies, companies, limit=None
                )
                scanned = await _read_until(session, matching_ids[:pool], first=pool)
            else:
                scanned = (
                    await _keyword_hits(session, terms, frequencies, companies, pool=pool)
                    if terms
                    else []
                )
        else:
            # Among the role's postings only. If none of them says what else
            # was asked, the role alone is the better answer than nothing.
            among_role = [hit.posting_id for hit in role_pool]
            saying_it = (
                await _keyword_hits(
                    session, terms, frequencies, companies, pool=len(among_role), only=among_role
                )
                if terms and among_role
                else []
            )
            # Never only the ones that say it: they are listed first, then
            # the rest of the role (`tiers.py`). In the keyword scan's order,
            # best match first, since that order is one of the ranks fused
            # below: the role's own order is newest first, and fusing that
            # put "software engineer jobs in London"'s first relevant posting
            # third in the owner's grades, from first.
            said = {hit.posting_id for hit in saying_it}
            scanned = saying_it + [hit for hit in role_pool if hit.posting_id not in said]
            if beyond:
                tier_of = tiers.assign(
                    {hit.posting_id: _title_stems(hit.title or "") for hit in role_pool},
                    frozenset(_stem(word) for word in beyond),
                    (hit.posting_id for hit in saying_it),
                )
            if beyond and tiers.matched(tier_of):
                # A title that is the role's own name is in every question
                # about the role, so it goes first whatever else was asked:
                # "software engineer jobs in London" opened with three
                # postings titled "Software Engineer" in San Jose that say
                # nothing of London. When something more was asked and some
                # of the role's postings say it, a posting goes first for its
                # title only if it is one of them.
                titled = [hit for hit in titled if tier_of.get(hit.posting_id) != tiers.REST]
                base_of = label_of
                label_of = tiers.relabel(
                    base_of,
                    tier_of,
                    in_title=" ".join(_as_typed(question, word) for word in beyond),
                    mentioned=", ".join(_as_typed(question, term) for term in terms),
                )
                typed_label = {label_of[i]: base_of[i] for i in label_of}
                kinds = tiers.order_kinds(
                    _kinds(
                        label_of,
                        lambda label: int(typed_label[label] in typed_kinds),
                        set(label_of.values()),
                    ),
                    label_of,
                    tier_of,
                )
                kind_rank = {kind: rank for rank, (kind, _) in enumerate(kinds)}
            elif beyond:
                tier_of = {}
        already = {hit.posting_id for hit in titled}
        scanned = [hit for hit in scanned if hit.posting_id not in already]
        if area:
            # Before the re-ranking, so a foreign posting never takes a place
            # in the pool that an in-area one could have had.
            kept_titled = [hit for hit in titled if not _outside_area(hit)]
            kept_scanned = [hit for hit in scanned if not _outside_area(hit)]
            left_out |= {hit.posting_id for hit in titled + scanned} - {
                hit.posting_id for hit in kept_titled + kept_scanned
            }
            titled, scanned = kept_titled, kept_scanned
        if place_filter is not None:
            titled = [hit for hit in titled if in_place(hit)]
            scanned = [hit for hit in scanned if in_place(hit)]
        elif remote_only:
            titled = [hit for hit in titled if in_work_mode(hit)]
            scanned = [hit for hit in scanned if in_work_mode(hit)]
        if level is not None:
            # After the area and before the cut. A posting asked for by its
            # whole title is held to it too: "Data Engineer" is the whole of a
            # title inside "junior data engineer jobs", and names no level.
            if role_pool is None:
                at_level, level_count = _at_level(titled + scanned, level)
                kept_ids = {hit.posting_id for hit in at_level}
                scanned = [hit for hit in scanned if hit.posting_id in kept_ids]
            else:
                kept_ids = {hit.posting_id for hit in role_pool}
            titled = [hit for hit in titled if hit.posting_id in kept_ids]
        if role_pool is None and filtering:
            # A role's postings are all listed, so they are not cut to a pool.
            if level is not None:
                # The level asked ahead of no level, before the cut and not
                # only after it: thirty postings naming no level are otherwise
                # what is kept, and the junior one is thirty-first.
                asked = level
                scanned = sorted(scanned, key=lambda hit: not at_the_level(hit.title, asked))
            scanned = scanned[:KEYWORD_POOL]
        keyword = titled + scanned
        keyword_ids = [hit.posting_id for hit in keyword]
        semantic: list[_Hit] = []
        semantic_spans: dict[uuid.UUID, tuple[int, int]] = {}
        if (
            settings.chat_semantic_candidates
            and role_pool is None
            and not only_names_a_company
            # Only beside what the keywords found (§20), and only by Qwen: the
            # chunk vectors are Qwen's, and bge-small's, which once filled an
            # empty keyword pool here, went on 2026-11-22.
            and bool(keyword)
            and qwen_enabled
        ):
            # Unlike the lexical subject, sentence meaning includes the
            # relationships between words. Preserve those for discovery.
            semantic_queries = await discovery()
            semantic_vectors = semantic_queries.vectors
            semantic, semantic_spans, excluded = await _semantic_candidates(
                session,
                semantic_vectors,
                companies,
                area,
                in_place=passes if chunk_queries.qwen else in_place,
            )
            left_out |= excluded
            known = set(keyword_ids)
            # Preserve the old excerpts for literal matches. A new semantic
            # match needs the chunk that justified it, not a keyword excerpt
            # cut from a posting that never contained that keyword.
            chunk_spans.update(
                {pid: span for pid, span in semantic_spans.items() if pid not in known}
            )
        # What the keywords found, in the order they are given with the
        # experiment off: the keyword rank fused with each posting's vector
        # rank among themselves. Semantic candidates are merged in below, and
        # never into this. Qwen-only orders them by the question's one Qwen
        # vector, the one discovery uses; a match with none takes the middle.
        if strict and keyword_ids:
            chunk_vectors = (await discovery()).vectors
        by_space = [
            await _order_in_space(session, space, vector, keyword_ids)
            for space, vector in vectors.items()
            if keyword_ids
        ]
        # Last, so that in `_fuse` a posting with chunks is ranked by its best
        # chunk rather than by its one truncated vector.
        among_spans: dict[uuid.UUID, tuple[int, int]] = {}
        for model, vector in chunk_vectors.items():
            if keyword_ids:
                best = await _best_chunks(session, model, vector, among=keyword_ids)
                by_space.append([posting_id for posting_id, _, _ in best])
                among_spans.update({pid: (start, length) for pid, start, length in best})
        fused = _fuse(keyword_ids, by_space)
        # A posting asked for by its title goes first, longest title first.
        # Then the fused order; the sort is stable, so a tie keeps the keyword
        # order.
        by_title = {hit.posting_id: len(hit.title or "") for hit in titled}
        # Between postings with the same title, the one located where the
        # question says. They are found by title and never scored by the
        # keyword scan, so "software engineer jobs in London" put three in
        # San Jose first: the title was all that had been compared.
        there = {
            hit.posting_id: (
                sum(_located_at(hit, [term]) for term in terms)
                if place_filter is not None
                else int(_located_at(hit, terms))
            )
            for hit in titled
        }
        ordered = sorted(
            keyword,
            key=lambda hit: (
                -by_title.get(hit.posting_id, 0),
                -there.get(hit.posting_id, 0),
                -fused[hit.posting_id],
            ),
        )
        # The re-ranker orders the rest. A posting named by its title was
        # asked for outright, and no model's opinion of its text outranks that.
        named = [hit for hit in ordered if hit.posting_id in by_title]
        loose = [hit for hit in ordered if hit.posting_id not in by_title]
        # Nor does it outrank a posting whose title the question describes
        # (`_named_by_its_title`). Held only when something could move it: a
        # second list, or a model that scores likeness. With neither, this is
        # the order above and nothing is taken out of it. A role's postings
        # are sorted by kind and are not held either.
        #
        # Not from a model that judges. Holding was measured with a likeness
        # model, which re-orders outright and reads no title. The judge was
        # measured the other way: shown every keyword match under its title,
        # its order fused with the search's (`rerank.fuse`), which is its own
        # answer to the same damage. When the two met in one merge the title
        # was held from the judge as well, a third arrangement nobody ran.
        judging = reranker is not None and reranker.judges
        held: list[_Hit] = []
        if role_pool is None and (semantic or (reranker is not None and not judging)):
            held = [
                hit for hit in loose if _named_by_its_title(hit, terms, said_words, frequencies)
            ]
            kept = {hit.posting_id for hit in held}
            loose = [hit for hit in loose if hit.posting_id not in kept]
        if semantic:
            # The two lists know different things and are merged by rank. The
            # first version merged the whole keyword list this way, so a
            # semantic candidate at rank 1 tied with the best keyword match
            # and the fifth keyword match fell to about tenth.
            set_aside = {hit.posting_id for hit in named + held}
            beside = [hit for hit in semantic if hit.posting_id not in set_aside]
            merged = _fuse_candidates(
                [hit.posting_id for hit in loose], [hit.posting_id for hit in beside]
            )
            seen = {hit.posting_id for hit in loose}
            loose = sorted(
                loose + [hit for hit in beside if hit.posting_id not in seen],
                key=lambda hit: -merged[hit.posting_id],
            )
            # The chunk that found a semantic candidate is the one to read.
            among_spans.update(semantic_spans)
        # A model that judges is also handed the postings nearest the
        # question that the keywords did not find: the same work under
        # another name, and the one the owner's machine has measured. Only
        # where the keywords found something. A vector search cannot say
        # "none" (§20), so candidates are added to what was found and never
        # in its place. And never to a role's own list, which is that role's
        # postings, counted and listed by kind.
        added: list[_Hit] = []
        if reranker is not None and reranker.judges and role_pool is None and keyword:
            unfound = await discovery() if qwen_enabled else chunk_queries
            added, added_spans = await _nearest_unfound(
                session,
                unfound.vectors,
                companies,
                in_area=bool(area),
                found=set(keyword_ids),
                in_place=passes if chunk_queries.qwen else in_place,
            )
            among_spans.update(added_spans)
            # Quoted where it matched: it has none of the question's keywords,
            # so a keyword excerpt of it would be its opening.
            chunk_spans.update(added_spans)
        # By kind before the re-ranker, so its thirty places go to what was
        # typed, and again after it, so it orders within a kind and not across.
        handed = by_kind(loose)
        rest, reranked_by = await _reranked(reranker, question, handed, among_spans, added)
        rest = held + by_kind(rest)
        everything = named + rest
        # Apply city preference to all candidate paths, including a loose role
        # title behind an exact title elsewhere in the region. Level and real
        # skill tiers still take precedence through their stable sorts below.
        everything = prefer_place(everything)
        if level is not None:
            # Last, and stable: the word typed, then its rung, then the titles
            # naming no level when the owner has them listed. Within each the
            # order above stands.
            asked = level
            # A role's or a title search's postings have no order of their own
            # but kind and age, so the word typed leads its rung there. What a
            # keyword found is ordered by what it says, and keeps that order.
            everything = sorted(
                everything,
                key=lambda hit: (
                    standing(hit.title, asked)
                    if role_pool is not None
                    else int(not at_the_level(hit.title, asked))
                ),
            )
        if tier_of:
            # Ordered by tier, and the model handed the first tiers only: an
            # answer must not cite a posting for a word it does not say.
            by_id = {hit.posting_id: hit for hit in everything}
            shown_ids, more_ids = tiers.split(
                [hit.posting_id for hit in everything], tier_of, limit
            )
            chosen = [by_id[posting_id] for posting_id in shown_ids]
            more_hits = [by_id[posting_id] for posting_id in more_ids]
        else:
            chosen = everything[:limit]
            more_hits = everything[limit:]
        ranked_total = len(everything)
        # What the second model read: the head of what it was handed, which
        # leaves out the postings held ahead of it, and for one that judges,
        # the unfound postings it was handed beside them.
        reranked_total = min(_rerank_pool(), len(handed)) + len(added) if reranked_by else 0
        outside = len(left_out)
        searched, unsearchable = open_total, 0
    else:
        width = limit * _AREA_WIDEN if area else limit
        if reranker is not None:
            # Enough candidates for the re-ranker to have something to order.
            width = max(width, _rerank_pool())
        per_space: list[list[_Hit]] = []
        # `width` from each space, as before, and on until the answer's
        # `limit` are ones the area and the level keep: forty postings abroad
        # are otherwise an answer of none.
        chunk_queries = await search.queries(
            subject,
            enabled=qwen_enabled,
            session=session,
            posting_spaces=list(vectors),
            strict=strict,
        )
        chunk_vectors = chunk_queries.vectors
        for model, vector in chunk_vectors.items():
            read, spans = await _nearest_kept(
                session,
                model,
                vector,
                companies=companies,
                want=limit,
                counts=passes,
                at_least=width,
            )
            chunk_spans.update(spans)
            per_space.append(read)
        per_space += [
            await _nearest(
                session,
                space,
                vector,
                width,
                companies,
                counts=passes,
                want=limit,
                without_qwen=chunk_queries.qwen,
            )
            for space, vector in vectors.items()
            # With Qwen covering every posting, these could only find nothing.
            if chunk_queries.bge_needed
        ]
        # Rank 1 of every space before rank 2 of any: distances from different
        # models share no scale, and ranks are all they have in common. A
        # posting in both a chunk space and a posting space is taken once.
        ranked = chunk_search.interleave(per_space, key=lambda hit: hit.posting_id)
        ranked, level_count = _at_level(prefer_place(ranked), level)
        reranked_total = 0
        if reranker is None:
            chosen = []
            for hit in ranked:
                if len(chosen) == limit:
                    break
                if area and _outside_area(hit):
                    outside += 1
                    continue
                if not in_place(hit):
                    continue
                chosen.append(hit)
        else:
            # The area first, so the re-ranker never spends a place on a
            # posting that would be left out anyway.
            eligible = [hit for hit in ranked if in_area(hit) and in_place(hit)]
            outside += sum(1 for hit in ranked if not in_area(hit))
            eligible, reranked_by = await _reranked(reranker, question, eligible, chunk_spans)
            chosen = prefer_place(eligible)[:limit]
            reranked_total = min(_rerank_pool(), len(eligible)) if reranked_by else 0
        shown = {hit.posting_id for hit in chosen}
        in_area_rest = [
            hit for hit in ranked if hit.posting_id not in shown and in_area(hit) and in_place(hit)
        ]
        more_hits = in_area_rest
        ranked_total = len(chosen) + len(in_area_rest)
        searched = await _reachable(session, list(chunk_vectors), list(vectors))
        unsearchable = max(0, open_total - searched)
        if place_filter is not None:
            place_filter.narrow([hit for hit in ranked if in_area(hit)])

    match_total = company_total = None
    matched_term = None
    # What the count covers past the ranked list, listed in the search's order.
    counted_rest: tuple[Listed, ...] = ()
    if count_simple or (
        place_filter is not None and role_pool is None and matching_ids is not None
    ):
        if count_simple:
            matched_term = (
                None if only_names_a_company or only_mode else _as_typed(question, terms[0])
            )
        if only_names_a_company:
            # A company filter needs no text scan. Also covers a registry
            # name composed entirely of framing words, with no keyword IDs.
            matching_ids = list(
                (
                    await session.scalars(
                        select(Posting.id)
                        .where(Posting.closed_at.is_(None), Posting.company_id.in_(companies))
                        .order_by(Posting.first_seen_at.desc(), Posting.id)
                    )
                ).all()
            )
        counted_ids = list(dict.fromkeys([*(matching_ids or []), *place_ids]))
        counted = await _matching_totals(
            session,
            counted_ids,
            area=bool(area),
            level=level,
            allow_unknown=allow_unknown,
            place_filter=place_filter,
            remote_only=remote_only,
        )
        match_total, company_total, outside = counted.total, counted.companies, counted.outside
        if not count_simple:
            match_total = company_total = None
        else:
            already = {hit.posting_id for hit in (*chosen, *more_hits)}
            counted_rest = await _listed(
                session,
                [i for i in counted_ids if i in counted.kept and i not in already],
            )
    share = None
    if wants_share:
        # A role/title pool is complete; a keyword pool is not. The exact simple
        # search total is usable too, but never a role's unfiltered fallback.
        exact = (
            len(role_pool) - related_total
            if role_pool is not None and not beyond
            else match_total
            if role_pool is None
            else None
        )
        if exact is not None:
            denominator = (
                await _matching_totals(
                    session,
                    role_population_ids,
                    area=bool(area),
                    level=level if role_population_ids is not None else None,
                    allow_unknown=allow_unknown if role_population_ids is not None else True,
                    # Independent accounting: do not alter the query's omitted counts.
                    place_filter=_PlaceFilter(cities=place_filter.cities)
                    if place_filter is not None
                    else None,
                )
            ).total
            scope = (
                place_filter.scope
                if place_filter is not None
                else "your search area"
                if area
                else "the full open-posting corpus"
            )
            if role_population_ids is not None:
                role = " or ".join(display_name(key) for key in sorted(asked_roles))
                if level is not None:
                    role = f"{level.spoken} {role}"
                scope = f"the {role} role population in {scope}"
            share = PostingShare(
                matching=exact,
                open_total=denominator,
                scope=scope,
            )

    def snippet(hit: _Hit) -> str:
        if hit.posting_id in chunk_spans:
            return _chunk_excerpt(hit.description or "", *chunk_spans[hit.posting_id])
        return excerpt(
            hit.description or "",
            question,
            ignore=company_words,
            terms=terms if (terms or role_pool is not None) else None,
        )

    statuses = await _application_statuses(session, [hit.posting_id for hit in chosen])
    passages = tuple(
        Passage(
            label=f"P{index}",
            posting_id=hit.posting_id,
            title=hit.title or "(untitled)",
            company=hit.company,
            location=hit.location,
            url=hit.url,
            excerpt=snippet(hit),
            application_status=statuses.get(hit.posting_id),
            kind=label_of.get(hit.posting_id),
            tier=tier_of.get(hit.posting_id, 0),
        )
        for index, hit in enumerate(chosen, start=1)
    )
    qwen_searched, without_qwen = (
        chunk_queries.covered
        if chunk_queries.covered is not None
        else await chunk_search.coverage(session, list(vectors), uncovered=strict)
        if chunk_queries.qwen
        else (None, 0)
    )
    return Retrieval(
        attempted=True,
        passages=passages,
        qwen_searched=qwen_searched,
        # Under Qwen-only nothing searched them; they are counted, not searched.
        bge_fallback_searched=0 if strict else without_qwen,
        qwen_only=strict,
        qwen_uncovered=without_qwen if strict else 0,
        embedding_fallback=chunk_queries.fallback_reason,
        searched=searched,
        unsearchable=unsearchable,
        companies=tuple(sorted(company_names)),
        match_total=match_total,
        company_total=company_total,
        matched_term=matched_term,
        share=share,
        share_requested=wants_share,
        not_hiring=tuple(sorted(not_hiring)),
        area=area,
        area_waived=area is None and get_settings().search_us_only,
        outside_area=outside,
        work_mode="remote" if remote_only else None,
        place_name=place_filter.name if place_filter is not None else "Bay Area",
        place_total=len(place_filter.bay) if place_filter is not None else None,
        place_counts_complete=role_pool is not None or matching_ids is not None,
        search_area_total=len(place_filter.inside) if place_filter is not None else None,
        remote_or_unplaced_not_listed=len(place_filter.omitted) if place_filter is not None else 0,
        reranked_by=reranked_by,
        ranked=ranked_total,
        reranked=reranked_total,
        roles=tuple(display_name(key) for key in sorted(asked_roles)),
        role_keys=tuple(sorted(asked_roles)),
        role_total=len(role_pool) if role_pool is not None and asked_roles else None,
        title_words=title_words,
        title_total=(
            len(role_pool) - related_total if role_pool is not None and title_words else None
        ),
        related_total=related_total,
        beyond_role=tuple(_as_typed(question, word) for word in beyond),
        beyond_in_title=sum(1 for tier in tier_of.values() if tier == tiers.IN_TITLE)
        if beyond
        else 0,
        beyond_mentioned=(
            sum(1 for tier in tier_of.values() if tier == tiers.MENTIONED)
            if beyond and terms
            else None
        ),
        more=(
            *(
                Listed(
                    posting_id=hit.posting_id,
                    title=hit.title or "(untitled)",
                    company=hit.company,
                    location=hit.location,
                    url=hit.url,
                    kind=label_of.get(hit.posting_id),
                    tier=tier_of.get(hit.posting_id, 0),
                    excerpt=snippet(hit),
                )
                for hit in more_hits
            ),
            *counted_rest,
        ),
        kinds=tuple(kinds),
        level=level_count,
        related=tuple(
            dict.fromkeys(
                neighbour
                for key in sorted(asked_roles)
                for neighbour in related_to(key)
                if neighbour not in asked_roles
            )
        ),
    )


async def _posting_spaces(session: AsyncSession) -> list[tuple[str, int | None]]:
    """The open postings' one-vector spaces, largest first.

    Largest first, so rank ties go to the space holding more of the corpus and
    the merge order is reproducible.
    """
    rows = await session.execute(
        select(Posting.embedding_model, Posting.embedding_revision, func.count())
        .where(
            Posting.closed_at.is_(None),
            Posting.description_embedding.is_not(None),
            Posting.embedding_model.is_not(None),
        )
        .group_by(Posting.embedding_model, Posting.embedding_revision)
        .order_by(func.count().desc(), Posting.embedding_model)
    )
    return [(str(model), revision) for model, revision, _ in rows.all()]


async def _reachable(
    session: AsyncSession, chunk_models: list[Space], spaces: list[tuple[str, int | None]]
) -> int:
    """Open postings a vector search could reach: chunked, or in a usable space."""
    reach: list[ColumnElement[bool]] = []
    reach.extend(chunk_search.reachable(space) for space in chunk_models)
    reach += [and_(*_space_filter(model, revision)) for model, revision in spaces]
    if not reach:
        return 0
    return int(
        await session.scalar(
            select(func.count())
            .select_from(Posting)
            .where(Posting.closed_at.is_(None), or_(*reach))
        )
        or 0
    )


async def _application_statuses(
    session: AsyncSession, posting_ids: list[uuid.UUID]
) -> dict[uuid.UUID, str]:
    if not posting_ids:
        return {}
    rows = await session.execute(
        select(Application.posting_id, Application.status)
        .where(Application.posting_id.in_(posting_ids))
        .order_by(Application.created_at)
    )
    # Later rows overwrite earlier ones, so a re-application reads as the
    # latest status.
    return {posting_id: status for posting_id, status in rows.all() if posting_id}


#: Occurrences of one term that may seed a window. A posting repeating a word
#: forty times needs one window near it, not forty.
_NEAR_PER_TERM = 20


def _starts_near(body: str, terms: set[str], width: int) -> list[int]:
    """Word-aligned window starts a quarter-window before each term occurrence."""
    lowered = body.lower()
    starts: list[int] = []
    for term in terms:
        pattern = rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])"
        for match in list(re.finditer(pattern, lowered))[:_NEAR_PER_TERM]:
            at = max(0, match.start() - width // 4)
            space = body.find(" ", at) if at else -1
            starts.append(space + 1 if 0 <= space < match.start() else at)
    return starts


def _requirements_start(text: str) -> int | None:
    """Where a posting's requirements heading begins, in whitespace-collapsed text.

    `experience.heading_kind` is the reader of headings ("Requirements", "What
    we look for", "Minimum qualifications"); on a sample of 1,500 of the
    owner's postings it found one in 1,057. None when there is none.
    """
    from packages.matching.experience import Demand, heading_kind

    offset = 0
    for line in text.splitlines():
        collapsed = " ".join(line.split())
        if not collapsed:
            continue
        if heading_kind(collapsed) is Demand.MANDATORY:
            return offset
        offset += len(collapsed) + 1
    return None


def excerpt(
    text: str,
    question: str,
    *,
    width: int = EXCERPT_CHARS,
    ignore: set[str] | frozenset[str] = frozenset(),
    terms: Iterable[str] | None = None,
) -> str:
    """The `width`-character window of `text` that shares most with the question.

    Descriptions open with the employer describing itself, so the first
    `width` characters are the same paragraph for every posting from one
    company. Windows start at sentence boundaries and are scored by how many
    *distinct* question terms they contain — distinct, so a word the posting
    repeats forty times does not outvote the one line naming the skill.

    Among windows with the same count, one that *opens* on a matching sentence
    wins. Otherwise the earliest window reaching the count does, which is the
    one that ends on the match with a paragraph of preamble in front of it.

    `ignore` is for words every candidate contains. Asked about "remote roles
    at Stripe", "stripe" opens every Stripe posting's preamble, and scoring on
    it quoted "Who we are… About Stripe" for all five results.

    `terms` is what the search looked for, when it looked for something. The
    question's own words include ones the search drops for being in most
    postings, and scoring on those quoted "easy to use" for "Which open roles
    use Kafka?" — two of five Kafka postings were handed to the model without
    the word, and it said they did not mention it.

    A window may also start a little before each place a term occurs, not only
    at a sentence. A requirements list without full stops gave Starburst's RAG
    line no sentence start within 600 characters, so no window could quote it.
    """
    body = " ".join(text.split())
    if len(body) <= width:
        return body

    terms = (set(terms) if terms is not None else set(tokenize(question))) - _FRAMING_WORDS - ignore
    sentences = [0] + [match.end() for match in _SENTENCE_START.finditer(body)]
    starts = sorted(set(sentences) | set(_starts_near(body, terms, width)))
    best_start, best_key = 0, (0, False)
    if terms:
        for start, following in zip(starts, [*starts[1:], len(body)], strict=True):
            hits = len(terms & set(tokenize(body[start : start + width])))
            opens_on_match = bool(terms & set(tokenize(body[start:following])))
            if (hits, opens_on_match) > best_key:
                best_start, best_key = start, (hits, opens_on_match)

    if best_key == (0, False):
        # Nothing to quote on, so the opening would be chosen, and a posting
        # opens with the employer describing itself. What it asks for is the
        # more useful 600 characters, when it has a heading to find them by.
        best_start = _requirements_start(text) or 0

    window = body[best_start : best_start + width]
    if best_start + len(window) < len(body):
        # End on a word, not inside one.
        window = window.rsplit(" ", 1)[0] + "…"
    return ("…" if best_start > 0 else "") + window


__all__ = [
    "DEFAULT_LIMIT",
    "EXCERPT_CHARS",
    "LIST_BATCH",
    "Listed",
    "Passage",
    "Retrieval",
    "excerpt",
    "retrieve",
]
