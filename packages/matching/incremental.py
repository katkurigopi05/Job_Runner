"""Score what changed, rather than everything, every time.

`handle_crawl` ends a cycle by loading every open posting and scoring all of
them for every profile. At 29 companies that is a few hundred rows. At 3,500
it is the whole corpus — descriptions and a 384-dimension vector each — pulled
into memory on any cycle where a single board moved.

The set that actually needs work is small and, more usefully, it is derivable
in SQL rather than something the crawler has to hand over:

- a posting with no vector — new, or edited, since `_store` drops the vector
  along with the text it was built from;
- a posting stamped with a different embedder or corpus revision, which is
  already how `embed_postings` defines staleness;
- a posting with no `Match` row for this profile, which is what a new posting
  and a newly added profile have in common;
- a posting whose `Match` was scored from other text (`Match.content_hash`):
  a Workday, Oracle or Rippling list carries no description, so its posting is
  first scored on the title, and the text that arrives later has to reach it.

Deriving it beats being told it. A posting missed because a worker died, a
cycle was interrupted, or a profile was added between runs still appears in
the next pass — where a list handed over by the crawler would have dropped it
silently, and a feed missing a posting looks exactly like a feed with nothing
new in it.

**Corpus statistics come from the corpus, never from the batch.** This does
not move the score — similarity comes from the embedder — it moves the
*explanation*: `missing_terms` and the legitimacy assessment, both written
into `Match.reasons_json` and read by the owner when deciding whether to
apply.

The failure is quieter than "the weights are slightly off". A batch is
normally smaller than `MIN_DOCUMENTS`, so statistics derived from it are not
`usable` at all, and the gap report falls back to the hand-written stopword
list that IDF exists to replace. So the postings scored incrementally would be
explained by one standard and the rest of the feed by another, with nothing
saying which. docs/REFERENCE.md §3.6 is about exactly this shape: a measure
computed against its own sample.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy import and_, func, literal_column, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.expression import ColumnClause

from packages.core.config import get_settings
from packages.core.models import Match, MatchCheck, Posting, Profile
from packages.crawler.retention import prune
from packages.matching.embed import Embedder, LexicalEmbedder, get_embedder
from packages.matching.idf import DocumentFrequencies, refresh_corpus_stats
from packages.matching.match_checks import filters_digest
from packages.matching.score import embed_postings, score_and_store

log = structlog.get_logger(__name__)

#: Postings handled in one pass. Bounds the memory a single task needs; what
#: is left over is picked up by the next pass, because the set is derived
#: rather than consumed.
DEFAULT_BATCH = 2000


@dataclass
class MatchingReport:
    #: Closed or out-of-window postings deleted before anything else ran.
    pruned: int = 0
    embedded: int = 0
    scored: int = 0
    #: Scored postings given a `Match` row. The rest failed a hard filter and get
    #: a `MatchCheck` instead, which the next pass moves past for as long as what
    #: decided it holds. A posting with no `content_hash` gets none and is taken
    #: again every pass, so `scored` can stay above 0 while `kept` says whether a
    #: pass changed anything.
    kept: int = 0
    #: Postings split into chunks and embedded for search (`chunks.py`).
    chunked: int = 0
    #: Whether the corpus statistics were rebuilt, which invalidates every
    #: stored vector and makes this pass a full one.
    rebuilt: bool = False
    revision: int | None = None
    per_profile: dict[str, int] = field(default_factory=dict)

    def summary(self) -> str:
        scope = "full (corpus rebuilt)" if self.rebuilt else "incremental"
        return (
            f"{scope}: {self.pruned} pruned, {self.embedded} embedded, "
            f"{self.scored} scored ({self.kept} kept), {self.chunked} chunked"
        )


def keyword_embedder(frequencies: DocumentFrequencies) -> Embedder | None:
    """Writes `Posting.description_embedding`, weighted by the corpus once there is one."""
    return LexicalEmbedder(frequencies=frequencies) if frequencies.usable else None


def scoring_embedder(frequencies: DocumentFrequencies) -> Embedder | None:
    """What the feed is scored with. None is Qwen, which `score_and_store` batches itself.

    Every path that writes a `Match` asks here. Two embedders give two scales, and the
    feed sorts them together without a word.
    """
    from packages.matching import qwen_scoring

    return None if qwen_scoring.enabled() else keyword_embedder(frequencies) or get_embedder()


async def postings_needing_embedding(
    session: AsyncSession, *, revision: int | None, limit: int, full: bool = False
) -> list[Posting]:
    """Open postings whose vector is missing or from another space.

    `full` takes every open posting, which is what a corpus rebuild requires:
    a new revision means every stored vector was weighted by statistics that
    no longer exist, and cosine across those two spaces does not fail — it
    returns a plausible number.
    """
    # Only a posting with a description: `embed_postings` skips the rest, so
    # selecting them only took a place in the batch. On the owner's database
    # 7,846 Workday postings arrive with no body (the list endpoint has none),
    # filled the newest-first batch of 2,000 on every pass, and 536 older
    # postings with text were never reached. Same rule as `embed_postings`
    # and `chunks.chunk_postings`: no text, no vector.
    query = select(Posting).where(
        Posting.closed_at.is_(None),
        Posting.description_raw.is_not(None),
        Posting.description_raw != "",
    )
    if not full:
        query = query.where(
            or_(
                Posting.description_embedding.is_(None),
                Posting.embedding_revision.is_distinct_from(revision),
            )
        )
    rows = await session.scalars(query.order_by(Posting.first_seen_at.desc()).limit(limit))
    return list(rows.all())


async def postings_needing_scoring(
    session: AsyncSession, profile: Profile, *, limit: int, full: bool = False
) -> list[Posting]:
    """Open postings this profile has no current `Match` and no standing refusal for.

    A `Match` is current while its `content_hash` is the posting's. One scored from
    other text is taken again: on 2026-11-30, 287 matches had been scored on a title
    before the backfill brought their description, and nothing ever rescored them.
    11 failed a hard filter once their text was read.

    A refused posting gets no `Match` row, so this took every refused posting
    again on every pass, newest first. On the owner's database (2026-11-28) the
    newest 2,000 unmatched postings were all refused, and 11,631 that would
    qualify sat behind them, never scored. The scoring twin of the embedding jam
    `postings_needing_embedding` records. A `MatchCheck` counts only while it
    agrees with the profile's filter digest and the posting as it is now;
    `full` takes every open posting regardless.

    Outer joins rather than `NOT IN (SELECT ...)`: the subquery form builds the
    profile's entire match set to answer a question about absence, which is the
    shape of read this module exists to stop doing.
    """
    query = select(Posting).where(Posting.closed_at.is_(None))
    if not full:
        # SQL NULL and a JSON null both mean "no offices"; either may be stored.
        no_offices: ColumnClause[Any] = literal_column("'null'::jsonb")
        held = and_(
            MatchCheck.posting_id == Posting.id,
            MatchCheck.profile_id == profile.id,
            MatchCheck.filters_digest == filters_digest(profile),
            MatchCheck.content_hash == Posting.content_hash,
            MatchCheck.country_code.is_not_distinct_from(Posting.country_code),
            MatchCheck.state_code.is_not_distinct_from(Posting.state_code),
            MatchCheck.is_remote.is_not_distinct_from(Posting.is_remote),
            func.coalesce(MatchCheck.locations_json, no_offices)
            == func.coalesce(Posting.locations_json, no_offices),
        )
        # A match scored from other text is stale: a description that arrived after
        # a title-only score, or an edit. Not when the posting has no hash: nothing
        # could then say it changed, and it would be taken every pass.
        stale_match = and_(
            Posting.content_hash.is_not(None),
            Match.content_hash.is_distinct_from(Posting.content_hash),
        )
        query = (
            query.outerjoin(
                Match,
                (Match.posting_id == Posting.id) & (Match.profile_id == profile.id),
            )
            .outerjoin(MatchCheck, held)
            .where(or_(Match.id.is_(None), stale_match), MatchCheck.id.is_(None))
        )
    rows = await session.scalars(query.order_by(Posting.first_seen_at.desc()).limit(limit))
    return list(rows.all())


async def run_matching_pass(
    session: AsyncSession, *, limit: int = DEFAULT_BATCH, full: bool = False
) -> MatchingReport:
    """Prune, then embed and score whatever is outstanding. Does not commit."""
    # First, so nothing below embeds, scores or chunks a posting about to go,
    # and the corpus statistics describe the postings that stay. The rules are
    # `make prune-postings`' own (`retention.py`); only the VACUUM FULL is
    # left to the command, since it locks the tables search reads.
    settings = get_settings()
    pruned = 0
    if settings.posting_auto_prune:
        pruned = (
            await prune(
                session,
                max_age_days=settings.posting_max_age_days,
                now=datetime.now(UTC),
                apply=True,
            )
        ).deleted

    view = await refresh_corpus_stats(session)
    # A rebuild restamps the whole corpus, so the pass has to be a full one
    # whatever the caller asked for.
    full = full or view.rebuilt
    report = MatchingReport(pruned=pruned, rebuilt=view.rebuilt, revision=view.revision)

    pending = await postings_needing_embedding(
        session, revision=view.revision, limit=limit, full=full
    )
    if pending:
        report.embedded = await embed_postings(
            session, pending, embedder=keyword_embedder(view.frequencies), revision=view.revision
        )

    embedder = scoring_embedder(view.frequencies)
    profiles = list((await session.scalars(select(Profile))).all())
    for profile in profiles:
        batch = await postings_needing_scoring(session, profile, limit=limit, full=full)
        if not batch:
            continue
        results = await score_and_store(
            session,
            profile,
            batch,
            embedder=embedder,
            # Never from `batch`. See the module docstring.
            frequencies=view.frequencies if view.frequencies.usable else None,
        )
        report.per_profile[profile.label] = len(batch)
        report.scored += len(batch)
        report.kept += sum(1 for result in results if not result.excluded)

    # Search reads chunks, scoring does not, so this runs last. It only cuts
    # offsets now; their Qwen vectors come from a Colab or Kaggle batch.
    # Bounded separately, since a posting is about seventeen chunks;
    # `make chunk-postings` clears a backlog.
    from packages.matching.chunks import chunk_postings

    report.chunked = await chunk_postings(session)

    log.info("matching_pass", summary=report.summary(), revision=view.revision)
    return report
