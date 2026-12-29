"""Score postings against a profile, and persist the results as Matches.

Score is cosine similarity between the posting text and the profile's own
material (résumé plus projects), *after* the hard filters have removed
anything disqualifying. A filtered-out posting scores 0.0 and records why —
it never gets a middling score that might sneak past a threshold.

`reasons_json` on every Match carries the breakdown, because a match feed you
cannot interrogate is one you end up ignoring.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from time import perf_counter
from typing import TYPE_CHECKING, Any

import structlog
from sqlalchemy import any_, literal, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from packages.core.models import Match, MatchCheck, Posting, Profile, Project, Resume
from packages.core.models_evidence import Certification, Internship
from packages.evals.telemetry import observe

if TYPE_CHECKING:
    from packages.matching.eligibility import PostingEligibility
    from packages.matching.experience import PostingExperience
    from packages.matching.legitimacy import Assessment, SiblingIndex

from packages.matching.embed import Embedder, _tokenize_tuple, cosine, get_embedder
from packages.matching.filters import apply_filters, experience_of
from packages.matching.idf import DocumentFrequencies
from packages.matching.roles import canonical, roles_in
from packages.matching.salary import compare
from packages.matching.titles import expand as expand_title

log = structlog.get_logger(__name__)

#: Weight of title overlap. A title is short but highly indicative — "Staff
#: Backend Engineer" says more per word than a paragraph of boilerplate.
#: What the title half scores when the posting's role is one the profile
#: actually evidences. A floor, not a bonus: it never lowers a cosine that
#: already read the title correctly, and it does not touch the body half.
#:
#: It is high because the claim behind it is strong — an alias in
#: matching/roles.py asserts two titles are the same job, which is more than a
#: cosine over three words can establish either way. Short titles embed badly
#: enough that an unrelated healthcare title scored 0.582 against "Software
#: Engineer" while "SDE II" scored 0.645; a curated match is the more reliable
#: signal of the two, so where one exists it decides.
ROLE_MATCH_FLOOR = 0.9

TITLE_WEIGHT = 0.35
BODY_WEIGHT = 0.65


@dataclass
class ScoredPosting:
    posting_id: str
    score: float
    title_similarity: float = 0.0
    body_similarity: float = 0.0
    #: The canonical role the title and the profile agreed on, when they did.
    #: Recorded because a floored title similarity is otherwise indistinguishable
    #: from a genuinely high cosine, and the owner should be able to tell which
    #: of the two ranked a posting.
    role_match: str | None = None
    excluded_by: list[str] = field(default_factory=list)

    matched_terms: list[str] = field(default_factory=list)
    #: What the posting asks for that the profile does not evidence.
    missing_terms: list[str] = field(default_factory=list)
    #: Legitimacy, from packages/matching/legitimacy.py. Reported beside the
    #: score and never folded into it — "does this fit" and "is this real"
    #: are different questions, and a ghost job written well would otherwise
    #: rank highly *because* it is written well.
    legitimacy: dict[str, object] = field(default_factory=dict)
    #: The score broken into dimensions — packages/matching/rubric.py. An
    #: explanation of the ranking, never an input to it.
    rubric: dict[str, object] = field(default_factory=dict)
    #: Advertised pay against the profile's expectation. A report, never an
    #: answer — §2.2 keeps salary_expectation verbatim for forms.
    salary: dict[str, object] = field(default_factory=dict)
    #: Years of experience the posting demands, from
    #: `packages/matching/experience.py`. Carried even when the owner set no
    #: bound: the rubric only renders a *scored* dimension, so without this a
    #: posting demanding twelve years would show nothing at all to an owner who
    #: has not set a limit — which is the "weak match" / "never looked at it"
    #: confusion §15 keeps finding, in its quietest form.
    experience: dict[str, object] = field(default_factory=dict)
    #: A stale `Match` row was removed because this posting now fails a hard
    #: filter. Only ever set for an excluded posting, and only when the row
    #: carried nothing of the owner's — see `score_and_store`.
    withdrawn: bool = False

    @property
    def excluded(self) -> bool:
        return bool(self.excluded_by)

    def reasons(self) -> dict[str, object]:
        return {
            "title_similarity": round(self.title_similarity, 4),
            "body_similarity": round(self.body_similarity, 4),
            "role_match": self.role_match,
            "excluded_by": self.excluded_by,
            "matched_terms": self.matched_terms,
            "missing_terms": self.missing_terms,
            "legitimacy": self.legitimacy,
            "rubric": self.rubric,
            "salary": self.salary,
            "experience": self.experience,
        }


async def profile_text(session: AsyncSession, profile: Profile) -> str:
    """Everything the owner has that describes them.

    Résumé, projects, and the internships and certifications the owner
    confirmed — the same material the fabrication guard and the Resume Studio
    treat as source facts, for the same reason: none of it is anything a
    model produced.
    """
    parts: list[str] = []

    if profile.base_resume_id:
        resume = await session.get(Resume, profile.base_resume_id)
        if resume and resume.parsed_json:
            lines = resume.parsed_json.get("raw_lines") or []
            parts.extend(str(line) for line in lines)

    projects = (
        await session.scalars(select(Project).where(Project.candidate_id == profile.candidate_id))
    ).all()
    for project in projects:
        parts.append(project.name)
        if project.description:
            parts.append(project.description)
        if project.language:
            parts.append(project.language)
        parts.extend(project.topics_json or [])

    parts.extend(await _confirmed_evidence_text(session, profile))

    for value in (profile.location, profile.work_auth):
        if value:
            parts.append(str(value))

    return "\n".join(parts)


async def _confirmed_evidence_text(session: AsyncSession, profile: Profile) -> list[str]:
    """The internships and certifications the owner confirmed, as the studio prints them.

    Only confirmed ones, for the reason the studio reads only those: an
    unconfirmed record is a draft still being typed.
    """
    parts: list[str] = []
    internships = await session.scalars(
        select(Internship).where(
            Internship.candidate_id == profile.candidate_id, Internship.verified.is_(True)
        )
    )
    for internship in internships.all():
        parts += [internship.role, internship.company, *internship.stack, *internship.bullets]
    certifications = await session.scalars(
        select(Certification).where(
            Certification.candidate_id == profile.candidate_id, Certification.verified.is_(True)
        )
    )
    for certification in certifications.all():
        parts += [certification.name, certification.issuer, *certification.skills]
    return [part for part in parts if part and part.strip()]


def _rubric(
    posting: Posting,
    profile: Profile,
    scored: ScoredPosting,
    *,
    target_seniority: str | None,
    experience: PostingExperience,
    eligibility: PostingEligibility | None,
) -> dict[str, object]:
    """Lazy for the same reason `_assess` is: rubric reads this module's
    ScoredPosting, so a top-level import would be a cycle."""
    from packages.matching.rubric import evaluate

    return evaluate(
        posting,
        profile,
        scored,
        target_seniority=target_seniority,
        experience=experience,
        eligibility=eligibility,
    ).as_dict()


def _assess(
    posting: Posting,
    *,
    siblings: list[Posting] | None,
    sibling_ids: SiblingIndex | None = None,
    frequencies: DocumentFrequencies | None = None,
) -> Assessment:
    """Imported here rather than at module scope.

    `legitimacy` reads `_BOILERPLATE` and `_proper_nouns` from this module, so
    a top-level import would be a cycle. The dependency runs one way — the
    legitimacy tier uses scoring's vocabulary, and scoring never uses the
    tier — and this keeps it that way.
    """
    from packages.matching.legitimacy import assess

    return assess(posting, siblings=siblings, sibling_ids=sibling_ids, frequencies=frequencies)


def score_posting(
    posting: Posting,
    profile: Profile,
    profile_vector: list[float],
    embedder: Embedder,
    *,
    target_seniority: str | None = None,
    profile_text_value: str = "",
    siblings: list[Posting] | None = None,
    sibling_ids: SiblingIndex | None = None,
    frequencies: DocumentFrequencies | None = None,
) -> ScoredPosting:
    """Score one posting. Filtered-out postings score exactly 0.0.

    `profile_text_value` is what the vector was built from. Passing it lets
    the score carry the human-readable half — which terms matched, and which
    the posting wants that the profile does not show.
    """
    # Read once and shared: the filter, the rubric dimension and the card all
    # want the same reading, and it is a regex pass over the whole description.
    demanded = experience_of(posting)
    verdict = apply_filters(
        profile, posting, target_seniority=target_seniority, experience=demanded
    )
    if not verdict.passed:
        # An excluded posting still gets a rubric. This is the case where the
        # owner most wants to know *why* — a bare 0.0 with no reason reads as
        # a bad match rather than a filtered one.
        excluded = ScoredPosting(
            posting_id=str(posting.id),
            score=0.0,
            excluded_by=verdict.reasons,
            experience=demanded.as_dict(),
        )
        excluded.rubric = _rubric(
            posting,
            profile,
            excluded,
            target_seniority=target_seniority,
            experience=demanded,
            eligibility=verdict.eligibility,
        )
        return excluded

    # Abbreviations expanded on both sides. Measured, "Site Reliability
    # Engineer" against "SRE" scored 0.000 — the same as against "Pastry
    # Chef" — because an abbreviation shares no tokens with what it stands
    # for. See packages/matching/titles.py.
    title_vector = embedder.encode([expand_title(posting.title)])[0]
    body_vector = embedder.encode([posting.description_raw or ""])[0]

    title_similarity = cosine(profile_vector, title_vector)
    body_similarity = cosine(profile_vector, body_vector)

    role = canonical(posting.title or "")
    role_match = role if role is not None and role in roles_in(profile_text_value) else None
    if role_match is not None:
        title_similarity = max(title_similarity, ROLE_MATCH_FLOOR)

    combined = TITLE_WEIGHT * title_similarity + BODY_WEIGHT * body_similarity

    result = ScoredPosting(
        posting_id=str(posting.id),
        score=round(combined, 6),
        title_similarity=title_similarity,
        body_similarity=body_similarity,
        role_match=role_match,
        matched_terms=keyword_overlap(profile_text_value, posting) if profile_text_value else [],
        missing_terms=(
            missing_terms(profile_text_value, posting, frequencies=frequencies)
            if profile_text_value
            else []
        ),
        legitimacy=_assess(
            posting, siblings=siblings, sibling_ids=sibling_ids, frequencies=frequencies
        ).as_dict(),
        experience=demanded.as_dict(),
    )
    # Built from the result rather than inside it: every dimension reads
    # fields the scoring above has already filled in.
    result.rubric = _rubric(
        posting,
        profile,
        result,
        target_seniority=target_seniority,
        experience=demanded,
        eligibility=verdict.eligibility,
    )
    result.salary = compare(posting.description_raw or "", profile.salary_expectation).as_dict()
    return result


async def closed_listings(session: AsyncSession, postings: Sequence[Posting]) -> Sequence[Any]:
    """The closed listings of these postings' companies, for the repost check.

    Asked for by itself because a batch is the open postings, and a job listed
    again can only be told by the one that closed.
    """
    companies = list({p.company_id for p in postings if p.company_id is not None})
    if not companies:
        return []
    found = await session.execute(
        select(
            Posting.id, Posting.company_id, Posting.title, Posting.location, Posting.closed_at
        ).where(
            Posting.closed_at.is_not(None),
            Posting.company_id == any_(literal(companies, ARRAY(Posting.company_id.type))),
        )
    )
    return found.all()


#: Postings handled before other work gets a turn. Scoring is plain arithmetic, about
#: 7 ms a posting, and every claimant shares one event loop with the task that renews
#: this one's lease. On 2026-12-28 a rescore of 88,126 postings held the loop past the
#: five-minute lease three times and was failed.
YIELD_EVERY = 20


async def score_and_store(
    session: AsyncSession,
    profile: Profile,
    postings: list[Posting],
    *,
    embedder: Embedder | None = None,
    target_seniority: str | None = None,
    store_excluded: bool = False,
    frequencies: DocumentFrequencies | None = None,
) -> list[ScoredPosting]:
    """Score postings for a profile and upsert Match rows. Does not commit.

    Excluded postings are not stored by default — the feed is for things worth
    looking at, and a table of zeros is noise. Pass `store_excluded=True` when
    debugging why something never appeared.

    `frequencies` is how a *subset* of the corpus can be scored safely. Term
    weights are computed from the postings passed in when this is not given,
    which is right when that is the whole corpus and quietly wrong when it is
    not. It changes the *explanation*, not the number — similarity comes from
    the embedder — but `missing_terms` and the legitimacy assessment both go
    into `Match.reasons_json`, and the owner reads those.

    A batch is usually smaller than `MIN_DOCUMENTS`, so its own statistics are
    not `usable` and the report falls back to the hand-written stopword list
    rather than measuring. The incrementally scored postings would then be
    explained by one standard and the rest of the feed by another.
    """
    from packages.matching import qwen_scoring

    active: Embedder = embedder or get_embedder()
    # Kept, not discarded after encoding: the same text is what the matched
    # and missing term lists are computed against, so the vector and the
    # explanation can never describe different inputs.
    # Expanded once and used for everything downstream. The other side of the
    # title comparison needs it — a résumé written "SRE" has to reach a
    # posting titled "Site Reliability Engineer" — and so does the gap report:
    # unexpanded, a résumé saying "ML" was told it was missing "machine".
    text = expand_title(await profile_text(session, profile))
    if embedder is None and qwen_scoring.enabled() and postings and text.strip():
        semantic = qwen_scoring.QwenBatch()
        profile_vector = await semantic.query(text)
        active = semantic
    else:
        profile_vector = active.encode([text])[0]

    # One pass over the corpus, reused for every posting in it. Built here
    # rather than cached anywhere because it is cheap at this size and a
    # stale copy would silently describe a corpus that no longer exists.
    #
    # Unless the caller supplied corpus-wide statistics, which is the only way
    # scoring a subset can mean the same thing as scoring the whole.
    if frequencies is None:
        frequencies = DocumentFrequencies.from_texts(
            f"{p.title or ''}\n{p.description_raw or ''}" for p in postings
        )

    existing = {
        str(match.posting_id): match
        for match in (
            await session.scalars(select(Match).where(Match.profile_id == profile.id))
        ).all()
    }
    # A refusal is recorded so the next pass can reach past it, under the digest
    # of what decided it (`match_checks.py`). Read for this batch only.
    from packages.matching.match_checks import filters_digest

    digest = filters_digest(profile, target_seniority=target_seniority)
    checks = await _checks_for(session, profile, [p.id for p in postings])

    from packages.matching.legitimacy import sibling_index

    indexed_siblings = sibling_index(await closed_listings(session, postings))
    scored: list[ScoredPosting] = []
    for index, posting in enumerate(postings):
        if index % YIELD_EVERY == 0:
            await asyncio.sleep(0)
        if isinstance(active, qwen_scoring.QwenBatch) and index % 32 == 0:
            # Release document vectors between groups, even on a full rescore.
            await active.prepare(
                ((p.title or "", p.description_raw or "") for p in postings[index : index + 32]),
                replace=True,
            )
        started = perf_counter()
        result = score_posting(
            posting,
            profile,
            profile_vector,
            active,
            target_seniority=target_seniority,
            profile_text_value=text,
            sibling_ids=indexed_siblings,
            frequencies=frequencies,
        )
        scored.append(result)
        observe(
            session,
            "match",
            model=active.name,
            prompt="score_posting/v1",
            inputs=(text, posting.content_hash, digest, target_seniority),
            start=started,
            job_id=posting.id,
            profile_id=profile.id,
            score=result.score,
            status="BLOCK" if result.excluded else "PASS",
        )

        if result.excluded and not store_excluded:
            # A posting that *newly* fails a hard filter leaves its old Match
            # row behind, and re-scoring silently kept it: rescore reported
            # "0 kept" while its own top-1 line still printed the posting it
            # had just excluded. The feed re-filters on read so nothing
            # user-facing showed it, but a summary that contradicts itself is
            # how a filter change gets believed to have not worked.
            #
            # Withdrawn only when the row holds nothing of the owner's.
            # `decision` is their swipe and `tailored_resume_id` is a résumé
            # some provider call already paid for; deleting either to tidy up
            # a score would destroy the more valuable half of the row. Those
            # stay, and the read-time filter goes on hiding them.
            stale = existing.get(result.posting_id)
            if stale is not None and stale.decision is None and stale.tailored_resume_id is None:
                await session.delete(stale)
                result.withdrawn = True
            _record_refusal(session, checks, profile, posting, digest, result.excluded_by)
            continue

        refusal = checks.pop(posting.id, None)
        if refusal is not None:
            await session.delete(refusal)
        match = existing.get(result.posting_id)
        if match is None:
            session.add(
                Match(
                    profile_id=profile.id,
                    posting_id=posting.id,
                    score=result.score,
                    reasons_json=result.reasons(),
                    content_hash=posting.content_hash,
                )
            )
        else:
            match.score = result.score
            match.reasons_json = result.reasons()
            match.content_hash = posting.content_hash

    await session.flush()
    # The posting id second, or equal scores come out in the order they went in.
    scored.sort(key=lambda s: (-s.score, s.posting_id))
    log.info(
        "scored_postings",
        profile_id=str(profile.id),
        total=len(postings),
        excluded=sum(1 for s in scored if s.excluded),
        withdrawn=sum(1 for s in scored if s.withdrawn),
        embedder=active.name,
    )
    return scored


#: Posting ids per `IN` list when reading a batch's checks. asyncpg takes at most
#: 32,767 arguments a query, and `make rescore` passes every open posting at once:
#: 43,424 on 2026-11-29, which stopped the first rescore after `match_checks` existed.
_IN_CHUNK = 10_000


async def _checks_for(
    session: AsyncSession, profile: Profile, posting_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, MatchCheck]:
    """The profile's `MatchCheck` for each of these postings that has one."""
    checks: dict[uuid.UUID, MatchCheck] = {}
    for start in range(0, len(posting_ids), _IN_CHUNK):
        rows = await session.scalars(
            select(MatchCheck).where(
                MatchCheck.profile_id == profile.id,
                MatchCheck.posting_id.in_(posting_ids[start : start + _IN_CHUNK]),
            )
        )
        checks.update((check.posting_id, check) for check in rows.all())
    return checks


def _record_refusal(
    session: AsyncSession,
    checks: dict[uuid.UUID, MatchCheck],
    profile: Profile,
    posting: Posting,
    digest: str,
    reasons: Sequence[str],
) -> None:
    """Remember a hard filter's refusal, so `postings_needing_scoring` moves past it.

    Not for a posting with no `content_hash`: nothing could then say it changed, so
    it is checked on every pass, as every refused posting was before.
    """
    if posting.content_hash is None:
        return
    held = {
        "filters_digest": digest,
        "content_hash": posting.content_hash,
        "country_code": posting.country_code,
        "state_code": posting.state_code,
        "is_remote": posting.is_remote,
        "locations_json": posting.locations_json,
        "reasons_json": list(reasons),
    }
    check = checks.get(posting.id)
    if check is None:
        check = MatchCheck(profile_id=profile.id, posting_id=posting.id, **held)
        checks[posting.id] = check
        session.add(check)
        return
    for name, value in held.items():
        setattr(check, name, value)
    check.checked_at = datetime.now(UTC)


async def embed_postings(
    session: AsyncSession,
    postings: list[Posting],
    *,
    embedder: Embedder | None = None,
    revision: int | None = None,
    force: bool = False,
) -> int:
    """Embed postings that lack a vector, or whose vector is from elsewhere.

    "Elsewhere" is the important half. A vector's identity is the embedder that
    produced it *and* the corpus statistics it was weighted by, both recorded
    on the row. A posting embedded by a different model, or under different IDF
    weights, is not in the same space — and cosine across spaces does not fail,
    it returns a plausible number that ranks the feed wrongly and reports
    nothing.

    So a stamp mismatch means re-embed, not compare. Switching
    `EMBEDDING_BACKEND`, or rebuilding the corpus statistics, quietly costs one
    pass over the postings rather than silently costing the ranking.

    `force=True` re-embeds regardless of what the stamps say. The stamp check
    subsumes what this flag was originally for — a backend switch is now
    detected rather than declared — but it stays because `rescore.py` passes
    it to mean "redo this pass whatever the rows claim", which is the honest
    reading when the corpus statistics were rebuilt under a revision number
    that did not change.
    """
    active = embedder or get_embedder()
    stamp = getattr(active, "name", "unknown")

    pending = [
        p
        for p in postings
        if p.description_raw
        and (
            force
            or p.description_embedding is None
            or p.embedding_model != stamp
            or p.embedding_revision != revision
        )
    ]
    if not pending:
        return 0

    restamped = sum(1 for p in pending if p.description_embedding is not None)
    if restamped:
        log.info(
            "re_embedding_stale_vectors",
            count=restamped,
            model=stamp,
            revision=revision,
        )

    for start in range(0, len(pending), YIELD_EVERY):
        await asyncio.sleep(0)
        group = pending[start : start + YIELD_EVERY]
        vectors = active.encode([f"{p.title or ''}\n{p.description_raw or ''}" for p in group])
        for posting, vector in zip(group, vectors, strict=True):
            posting.description_embedding = vector
            posting.embedding_model = stamp
            posting.embedding_revision = revision

    await session.flush()
    return len(pending)


#: Words that appear in nearly every posting and describe no skill. Without
#: this, "missing" fills up with boilerplate the owner cannot act on.
#:
#: The last group is seniority, which `filters.py` already gates on. Reporting
#: it here too would tell the owner through a second channel about something
#: the hard filters have either passed or excluded on already.
_BOILERPLATE_TEXT = """
about across against all also any around back based benefits best better
build building career culture day design develop developing development
different drive each end ensure environment equal every first focus full
future global grow growth help high impact including insurance join
knowledge lead learn learning level life look make many may more most move
must need needs next now offer one only open others out over own people
plan platform product products provide range remote requirements
responsibilities right scale set skills solutions some support sure take
technology their them these they think time together tools two up us use
user users value values want way well what when where which while who why
within without would write familiarity plus bonus nice

paid time off medical dental vision equity salary compensation

senior junior staff principal mid entry intern internship apprentice
apprenticeship trainee
"""

_BOILERPLATE = frozenset(_BOILERPLATE_TEXT.split())

#: A term the posting says once may be an aside. Twice is emphasis. A term in
#: the title counts regardless — a title has no room for asides.
_MIN_MENTIONS = 2


_PROPER_NOUN_RE = re.compile(r"[A-Za-z][A-Za-z0-9+#.-]*")


@lru_cache(maxsize=512)
def _proper_nouns_cached(text: str) -> frozenset[str]:
    seen: dict[str, int] = {}
    capitalized: dict[str, int] = {}

    for raw in _PROPER_NOUN_RE.findall(text):
        bare = raw.rstrip(".")
        if len(bare) < 2:
            continue
        key = bare.lower()
        seen[key] = seen.get(key, 0) + 1
        if bare[0].isupper():
            capitalized[key] = capitalized.get(key, 0) + 1

    return frozenset(token for token, total in seen.items() if capitalized.get(token, 0) == total)


def _proper_nouns(text: str) -> set[str]:
    """Terms the posting always writes capitalized.

    Position is the obvious signal and the wrong one. Splitting into sentences
    to skip the first word breaks on job descriptions, which are wrapped and
    bulleted, so "the first word of a line" is usually mid-sentence — that is
    how "Experience with\n Prometheus monitoring" hid Prometheus.

    Capitalization *ratio* needs no position. A proper noun is capitalized
    every time it appears; an ordinary word in a posting of any length shows
    up lowercase somewhere. Words that appear once at a sentence start are the
    residual false positive, and stopwords plus boilerplate absorb most of
    those.
    """
    return set(_proper_nouns_cached(text))


def missing_terms(
    profile_text_value: str,
    posting: Posting,
    *,
    limit: int = 12,
    frequencies: DocumentFrequencies | None = None,
) -> list[str]:
    """What the posting emphasizes that the profile does not evidence.

    The complement of `keyword_overlap`, and the more actionable half. §2.1
    forbids the tailorer from adding a skill the résumé does not support, so
    the guard's answer to a gap is a refusal. This turns that refusal into
    information: here is what the posting wants and your résumé does not show,
    for *you* to decide whether it is true of you and worth writing in.

    Nothing here goes near the résumé. It is a report, not an edit.

    With `frequencies`, boilerplate is *measured* rather than read off a hand
    list, and terms are ranked by tf-idf — so a term this corpus puts in every
    posting stops being reported as a gap, which a fixed list cannot know.
    Without it, or when the corpus is too small to be a distribution rather
    than a sample, the hand list stands in.
    """
    profile_tokens = set(_tokenize_tuple(profile_text_value))
    title_tokens = set(_tokenize_tuple(posting.title or ""))
    body_tokens = _tokenize_tuple(posting.description_raw or "")

    counts: dict[str, int] = {}
    order: dict[str, int] = {}
    for position, token in enumerate(body_tokens):
        counts[token] = counts.get(token, 0) + 1
        order.setdefault(token, position)
    for token in title_tokens:
        counts.setdefault(token, 0)
        order.setdefault(token, -1)

    # A named tool said once is still a requirement — "experience with
    # Prometheus" appears one time in most postings. Capitalization mid-text
    # is the same proper-noun signal the fabrication guard reads, so a
    # capitalized term counts at a single mention where an ordinary word
    # needs the repetition to prove it was not an aside.
    proper = _proper_nouns_cached(posting.description_raw or "")

    measured = frequencies is not None and frequencies.usable

    def is_furniture(token: str) -> bool:
        if measured:
            assert frequencies is not None
            return frequencies.is_boilerplate(token)
        return token in _BOILERPLATE

    def is_worth_reporting(token: str) -> bool:
        # Repetition and capitalization are proxies for "does this term carry
        # weight". With a corpus that question is answered directly, so a rare
        # term counts at one mention without needing to be shouted or
        # capitalized — which is how a lowercase tool named once used to slip
        # through unreported.
        if measured:
            assert frequencies is not None
            if frequencies.is_distinguishing(token):
                return True
        return counts[token] >= _MIN_MENTIONS or token in title_tokens or token in proper

    candidates = [
        token
        for token in counts
        if token not in profile_tokens and not is_furniture(token) and is_worth_reporting(token)
    ]

    if measured:
        assert frequencies is not None
        # tf-idf: emphasized *here* and rare across the corpus. A term the
        # posting repeats but every other posting also repeats is not a gap.
        candidates.sort(
            key=lambda token: (-frequencies.weigh(token, max(counts[token], 1)), order[token])
        )
    else:
        # Most-emphasized first; ties broken by where the posting first says it.
        candidates.sort(key=lambda token: (-counts[token], order[token]))
    return candidates[:limit]


def keyword_overlap(profile_text_value: str, posting: Posting) -> list[str]:
    """Terms shared by profile and posting — the human-readable 'why'."""
    profile_tokens = set(_tokenize_tuple(profile_text_value))
    seen: list[str] = []
    for part in (
        _tokenize_tuple(posting.title or ""),
        _tokenize_tuple(posting.description_raw or ""),
    ):
        for token in part:
            if token in profile_tokens and token not in seen:
                seen.append(token)
                if len(seen) == 20:
                    return seen
    return seen
