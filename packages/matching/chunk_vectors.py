"""Import chunk vectors made elsewhere onto the chunks they were made from.

The owner embedded the whole index with Qwen3-Embedding-4B on a Colab TPU
(224,361 chunks in 27 minutes, 2026-11-02), from an export of each open
posting's chunk text. This attaches those vectors to `posting_chunks` rows as
`posting_chunk_vectors`. Nothing searches them yet.

**A vector goes only onto the text it was made from.** Between the export and
the import a posting can be edited, re-chunked, closed or deleted. A posting's
vectors are imported only when its chunk rows are current (their
`content_hash` is the posting's) and each one cuts exactly the exported text
out of today's description. Otherwise the posting is skipped and counted, and
a later export picks it up.

The vectors file is read row by row in the export's order: posting after
posting, each posting's chunks in reading order.

**One text is embedded once** (2026-11-18). Boards list one job many times
word for word (Accenture's "AI Native Software Engineer" 49 times), and 1,502
open postings had been embedded again for text already embedded, about 23,000
vectors. The export now sends each text once and leaves out text another
posting already has vectors for; `copy_vectors` gives the others the same
vectors, with no model, only when the descriptions are equal and every chunk
sits at the same offsets in both.
"""

from __future__ import annotations

import gzip
import json
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import numpy as np
import structlog
from sqlalchemy import String, and_, column, exists, func, literal, or_, select, values
from sqlalchemy.dialects.postgresql import UUID, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

if TYPE_CHECKING:
    from sqlalchemy.engine import CursorResult

from packages.core.models import Posting
from packages.core.models_chunks import LARGE_EMBEDDING_DIM, PostingChunk, PostingChunkVector
from packages.matching.chunks import OVERLAP, normalize
from packages.matching.locality import california_or_us_remote

log = structlog.get_logger(__name__)

#: The stamp Qwen3-Embedding-4B's vectors are stored under.
QWEN_4B = "Qwen/Qwen3-Embedding-4B"
#: Postings checked and written per transaction, so a stopped import keeps
#: what it wrote and a second run carries on.
BATCH_POSTINGS = 200
#: Pairs copied per statement (two bound parameters each).
COPY_BATCH = 1000
#: Postings that already have vectors, put first in an export so the import
#: can compare a new batch with what is stored before it writes anything.
CALIBRATION_POSTINGS = 10
#: The least cosine a re-made vector may have with its stored one. Chosen,
#: not measured: float16 against bfloat16 should sit near 0.999, and a wrong
#: pooling, padding or prompt far below. The first Kaggle run reports the
#: real value.
MIN_AGREEMENT = 0.98


@dataclass(frozen=True)
class Exported:
    """One posting as the export wrote it: its id and its chunk texts in order."""

    id: str
    chunks: tuple[str, ...]


@dataclass(frozen=True)
class ImportReport:
    postings: int = 0
    #: Postings whose chunks matched the export, so their vectors apply.
    imported: int = 0
    #: Edited since the export, or chunked from another version of the text.
    changed: int = 0
    #: Open, with text, and no chunk rows yet.
    not_chunked: int = 0
    #: Closed, deleted, or never in this database.
    absent: int = 0
    chunks_imported: int = 0
    #: Already imported for this model.
    chunks_present: int = 0
    #: Cosine between each stored vector and the file's vector for the same
    #: chunk: the calibration postings an export puts first (`pending(calibrate=)`).
    agreement_chunks: int = 0
    agreement_min: float | None = None
    agreement_mean: float | None = None


class DisagreementError(ValueError):
    """The file's vectors are not the stored vectors' kind: a setting changed."""


def load_export(path: Path) -> tuple[Exported, ...]:
    """The export file's postings, in its order."""
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        data = json.load(handle)
    return tuple(
        Exported(id=str(posting["id"]), chunks=tuple(posting["chunks"]))
        for posting in data["postings"]
    )


def _check_shape(exported: Sequence[Exported], vectors: np.ndarray) -> None:
    if vectors.ndim != 2 or vectors.shape[1] != LARGE_EMBEDDING_DIM:
        raise ValueError(f"vectors must be N x {LARGE_EMBEDDING_DIM}; got {vectors.shape}")
    expected = sum(len(posting.chunks) for posting in exported)
    if vectors.shape[0] != expected:
        raise ValueError(
            f"the export has {expected:,} chunks and the vectors file {vectors.shape[0]:,} rows; "
            "they are not from the same run"
        )


def _as_uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _matches(posting: Any, chunks: dict[int, Any], exported: Exported) -> bool:
    """Whether today's chunk rows cut exactly the exported text."""
    if set(chunks) != set(range(len(exported.chunks))):
        return False
    if any(row.content_hash != posting.content_hash for row in chunks.values()):
        return False
    body = normalize(posting.description_raw or "")
    return all(
        body[row.start : row.start + row.length] == exported.chunks[ordinal]
        for ordinal, row in chunks.items()
    )


async def _import_group(
    session: AsyncSession,
    group: Sequence[Exported],
    offsets: Sequence[int],
    vectors: np.ndarray,
    *,
    model: str,
    dry_run: bool,
) -> tuple[Counter[str], list[float]]:
    """Counts for one transaction, and the cosine of each already-stored chunk."""
    ids = {posting.id: _as_uuid(posting.id) for posting in group}
    wanted = [value for value in ids.values() if value is not None]
    postings = {
        row.id: row
        for row in (
            await session.execute(
                select(
                    Posting.id, Posting.description_raw, Posting.content_hash, Posting.closed_at
                ).where(Posting.id.in_(wanted))
            )
        ).all()
    }
    chunk_rows = (
        await session.execute(
            select(
                PostingChunk.id,
                PostingChunk.posting_id,
                PostingChunk.ordinal,
                PostingChunk.start,
                PostingChunk.length,
                PostingChunk.content_hash,
            ).where(PostingChunk.posting_id.in_(wanted))
        )
    ).all()
    chunks_of: dict[uuid.UUID, dict[int, Any]] = defaultdict(dict)
    for row in chunk_rows:
        chunks_of[row.posting_id][row.ordinal] = row
    present = {
        chunk_id: _as_array(embedding)
        for chunk_id, embedding in (
            await session.execute(
                select(PostingChunkVector.chunk_id, PostingChunkVector.embedding).where(
                    PostingChunkVector.embedding_model == model,
                    PostingChunkVector.chunk_id.in_([row.id for row in chunk_rows]),
                )
            )
        ).all()
    }

    counts: Counter[str] = Counter()
    agreement: list[float] = []
    rows: list[dict[str, Any]] = []
    for exported, offset in zip(group, offsets, strict=True):
        posting = postings.get(ids[exported.id]) if ids[exported.id] else None
        if posting is None or posting.closed_at is not None:
            counts["absent"] += 1
            continue
        chunks = chunks_of.get(posting.id)
        if not chunks:
            counts["not_chunked"] += 1
            continue
        if not _matches(posting, chunks, exported):
            counts["changed"] += 1
            continue
        block = np.asarray(vectors[offset : offset + len(exported.chunks)])
        if not np.isfinite(block).all():
            raise ValueError(f"posting {exported.id} has a vector that is not finite")
        counts["imported"] += 1
        for ordinal in range(len(exported.chunks)):
            chunk_id = chunks[ordinal].id
            if chunk_id in present:
                counts["chunks_present"] += 1
                agreement.append(_cosine(present[chunk_id], block[ordinal]))
            else:
                rows.append(
                    {"chunk_id": chunk_id, "embedding_model": model, "embedding": block[ordinal]}
                )
    counts["chunks_imported"] += len(rows)
    if agreement and min(agreement) < MIN_AGREEMENT:
        raise DisagreementError(
            f"a re-made vector has cosine {min(agreement):.4f} with its stored one "
            f"(at least {MIN_AGREEMENT} expected): the notebook's model, precision, "
            "padding or pooling differs from the whole-index run, so nothing was imported"
        )
    if rows and not dry_run:
        await session.execute(insert(PostingChunkVector).on_conflict_do_nothing(), rows)
    return counts, agreement


def _as_array(embedding: Any) -> np.ndarray:
    values = embedding.to_numpy() if hasattr(embedding, "to_numpy") else embedding
    return np.asarray(values, dtype=np.float32)


def _cosine(stored: np.ndarray, made: np.ndarray) -> float:
    made32 = np.asarray(made, dtype=np.float32)
    return float(np.dot(stored, made32) / (np.linalg.norm(stored) * np.linalg.norm(made32)))


async def import_vectors(
    session: AsyncSession,
    exported: Sequence[Exported],
    vectors: np.ndarray,
    *,
    model: str = QWEN_4B,
    dry_run: bool = False,
    batch_postings: int = BATCH_POSTINGS,
) -> ImportReport:
    """Attach `vectors` to the chunks of each exported posting that still matches.

    `vectors` holds one row per exported chunk, in export order; a memory-mapped
    file is read a batch at a time. A dry run checks and counts, and writes
    nothing.
    """
    _check_shape(exported, vectors)
    offsets = np.cumsum([0, *(len(posting.chunks) for posting in exported)])[:-1]
    totals: Counter[str] = Counter()
    agreement: list[float] = []
    for first in range(0, len(exported), batch_postings):
        group = exported[first : first + batch_postings]
        counts, cosines = await _import_group(
            session,
            group,
            [int(offset) for offset in offsets[first : first + len(group)]],
            vectors,
            model=model,
            dry_run=dry_run,
        )
        totals += counts
        agreement = [*agreement, *cosines]
        if not dry_run:
            await session.commit()
        log.info(
            "chunk_vectors.batch",
            done=min(first + batch_postings, len(exported)),
            of=len(exported),
            chunks_imported=totals["chunks_imported"],
        )
    return ImportReport(
        postings=len(exported),
        **totals,
        agreement_chunks=len(agreement),
        agreement_min=min(agreement) if agreement else None,
        agreement_mean=float(np.mean(agreement)) if agreement else None,
    )


@dataclass(frozen=True)
class PendingReport:
    #: Exported: open, with text, chunked from today's text, a chunk without a vector.
    postings: int = 0
    chunks: int = 0
    #: Open postings whose every current chunk has a vector already.
    covered: int = 0
    #: Open postings with text whose chunks are missing or cut from an older
    #: text. The matching pass (or `make chunk-postings`) chunks them first.
    not_chunked: int = 0
    #: Postings the export's scope left out, chunked or not.
    out_of_scope: int = 0
    #: Postings with vectors already, put first for the import's check.
    calibration: int = 0
    #: Left out: another posting's vectors are for the same text (`copy_vectors`).
    copyable: int = 0
    #: Left out: the same text as a posting this export already holds.
    repeats: int = 0
    #: Title and description pairs that need a verdict before export.
    needs_review: tuple[tuple[str | None, str | None], ...] = ()


#: Which postings an export may hold, read from title, location, description
#: and the employer's own remote field.
Scope = Callable[[str | None, str | None, str | None, bool | None], bool]
TitleFilter = Callable[[str | None, str | None], bool | None]


def _owner_area(
    title: str | None, location: str | None, description: str | None, is_remote: bool | None
) -> bool:
    return california_or_us_remote(
        title=title, location=location, description=description, is_remote=is_remote
    )


#: What gets Qwen vectors (owner, 2026-11-05): a California office in any
#: working mode, Workday's "2 Locations", else remote in the United States.
OWNER_AREA: Scope = _owner_area


def _keeps(scope: Scope | None, row: Any) -> bool:
    """`row` holds the four posting columns a scope reads."""
    return scope is None or scope(row.title, row.location, row.description_raw, row.is_remote)


async def _not_chunked(session: AsyncSession, scope: Scope | None) -> tuple[int, int]:
    """Postings waiting to be chunked: how many the scope keeps, and how many it leaves out."""
    if scope is None:
        waiting = await session.scalar(select(func.count()).where(_with_text(), ~_chunked()))
        return int(waiting or 0), 0
    rows = (
        await session.execute(
            select(
                Posting.title, Posting.location, Posting.description_raw, Posting.is_remote
            ).where(_with_text(), ~_chunked())
        )
    ).all()
    kept = sum(1 for row in rows if _keeps(scope, row))
    return kept, len(rows) - kept


def _with_text() -> Any:
    return and_(
        Posting.closed_at.is_(None),
        Posting.description_raw.is_not(None),
        func.btrim(Posting.description_raw) != "",
    )


def _chunked() -> Any:
    """Chunk rows exist, and every one was cut from today's text at today's overlap."""
    current = exists().where(
        PostingChunk.posting_id == Posting.id,
        PostingChunk.content_hash.is_not_distinct_from(Posting.content_hash),
        PostingChunk.overlap == OVERLAP,
    )
    stale = exists().where(
        PostingChunk.posting_id == Posting.id,
        or_(
            PostingChunk.content_hash.is_distinct_from(Posting.content_hash),
            PostingChunk.overlap != OVERLAP,
        ),
    )
    return and_(current, ~stale)


def _missing_vector(model: str) -> Any:
    """At least one current chunk has no vector from `model`."""
    vector = and_(
        PostingChunkVector.chunk_id == PostingChunk.id, PostingChunkVector.embedding_model == model
    )
    return exists(
        select(1)
        .select_from(PostingChunk)
        .outerjoin(PostingChunkVector, vector)
        .where(PostingChunk.posting_id == Posting.id, PostingChunkVector.chunk_id.is_(None))
        .correlate(Posting)
    )


async def pending(
    session: AsyncSession,
    *,
    model: str = QWEN_4B,
    scope: Scope | None = None,
    calibrate: int = 0,
    title_filter: TitleFilter | None = None,
) -> tuple[tuple[Exported, ...], PendingReport]:
    """Every open posting whose current chunks are missing a vector, as the importer reads them.

    A posting is exported whole, so its rows in the vectors file line up with
    its chunks; chunks that already have a vector are skipped on import. A
    posting not chunked from today's text is counted and left for the
    matching pass, which computes the current chunk offsets first. `scope` keeps only
    the postings it accepts (`OWNER_AREA`); the rest are counted, not exported.
    `calibrate` puts that many postings that already have vectors first, so
    the import can compare the new batch with what is stored (`MIN_AGREEMENT`).
    A title filter can reject a candidate or return None to request a verdict.
    """
    found = (
        await session.execute(
            select(
                Posting.id,
                Posting.title,
                Posting.location,
                Posting.description_raw,
                Posting.is_remote,
            )
            .where(_with_text(), _chunked(), _missing_vector(model))
            .order_by(Posting.first_seen_at, Posting.id)
        )
    ).all()
    waiting = [row for row in found if _keeps(scope, row)]
    # A text already embedded is copied, and one text is sent once.
    copyable = await _copy_targets(session, model)
    seen: set[str | None] = set()
    unique: list[tuple[uuid.UUID, str | None]] = []
    needs_review: list[tuple[str | None, str | None]] = []
    copies = repeats = rejected = 0
    for row in waiting:
        if row.id in copyable:
            copies += 1
            continue
        if row.description_raw in seen:
            repeats += 1
            continue
        verdict = title_filter(row.title, row.description_raw) if title_filter else True
        if verdict is False:
            rejected += 1
            continue
        seen.add(row.description_raw)
        if verdict is None:
            needs_review.append((row.title, row.description_raw))
        else:
            unique.append((row.id, row.description_raw))
    calibration = await _calibration(session, model, calibrate, scope, title_filter)
    exported = await _chunk_texts(session, [*calibration, *unique])
    covered = await session.scalar(
        select(func.count()).where(_with_text(), _chunked(), ~_missing_vector(model))
    )
    not_chunked, unchunked_out = await _not_chunked(session, scope)
    new = exported[len(calibration) :]
    report = PendingReport(
        postings=len(new),
        chunks=sum(len(posting.chunks) for posting in new),
        covered=int(covered or 0),
        not_chunked=not_chunked,
        out_of_scope=len(found) - len(waiting) + unchunked_out + rejected,
        calibration=len(calibration),
        copyable=copies,
        repeats=repeats,
        needs_review=tuple(needs_review),
    )
    return exported, report


async def _calibration(
    session: AsyncSession,
    model: str,
    count: int,
    scope: Scope | None,
    title_filter: TitleFilter | None,
) -> list[tuple[uuid.UUID, str | None]]:
    """The newest eligible postings whose every current chunk already has a vector."""
    if count <= 0:
        return []
    query = (
        select(Posting.id, Posting.description_raw)
        .where(_with_text(), _chunked(), ~_missing_vector(model))
        .order_by(Posting.first_seen_at.desc(), Posting.id)
    )
    if title_filter is None:
        result = await session.execute(query.limit(count))
        return [(row.id, row.description_raw) for row in result.all()]

    eligible: list[tuple[uuid.UUID, str | None]] = []
    rows = await session.stream(
        query.add_columns(Posting.title, Posting.location, Posting.is_remote)
    )
    try:
        async for row in rows:
            if _keeps(scope, row) and title_filter(row.title, row.description_raw) is True:
                eligible.append((row.id, row.description_raw))
                if len(eligible) == count:
                    break
    finally:
        await rows.close()
    return eligible


async def _chunk_texts(
    session: AsyncSession, rows: Sequence[tuple[uuid.UUID, str | None]]
) -> tuple[Exported, ...]:
    """Each posting's chunk texts in reading order, cut from today's text."""
    spans: dict[uuid.UUID, list[tuple[int, int, int]]] = defaultdict(list)
    ids = [posting_id for posting_id, _ in rows]
    for first in range(0, len(ids), 1000):
        for chunk in (
            await session.execute(
                select(
                    PostingChunk.posting_id,
                    PostingChunk.ordinal,
                    PostingChunk.start,
                    PostingChunk.length,
                ).where(PostingChunk.posting_id.in_(ids[first : first + 1000]))
            )
        ).all():
            spans[chunk.posting_id].append((chunk.ordinal, chunk.start, chunk.length))
    exported = []
    for posting_id, description in rows:
        body = normalize(description or "")
        exported.append(
            Exported(
                id=str(posting_id),
                chunks=tuple(
                    body[start : start + length] for _, start, length in sorted(spans[posting_id])
                ),
            )
        )
    return tuple(exported)


def _copy_pairs(model: str) -> Any:
    """(target, donor): a posting missing vectors, and one with them for the same text.

    The donor's description equals the target's, its current chunks all have a
    vector, and every target chunk has a donor chunk at the same ordinal and
    offsets. The oldest such donor is chosen.
    """
    target = (
        select(
            Posting.id, Posting.description_raw, func.md5(Posting.description_raw).label("digest")
        )
        .where(_with_text(), _chunked(), _missing_vector(model))
        .cte("copy_target")
    )
    donor = (
        select(
            Posting.id,
            Posting.description_raw,
            Posting.first_seen_at,
            func.md5(Posting.description_raw).label("digest"),
        )
        .where(
            Posting.description_raw.is_not(None),
            func.md5(Posting.description_raw).in_(select(target.c.digest)),
            _chunked(),
            ~_missing_vector(model),
        )
        .cte("copy_donor")
    )
    target_chunk, donor_chunk = aliased(PostingChunk), aliased(PostingChunk)
    donor_vector = aliased(PostingChunkVector)
    twin = (
        select(1)
        .select_from(donor_chunk)
        .join(
            donor_vector,
            and_(donor_vector.chunk_id == donor_chunk.id, donor_vector.embedding_model == model),
        )
        .where(
            donor_chunk.posting_id == donor.c.id,
            donor_chunk.ordinal == target_chunk.ordinal,
            donor_chunk.start == target_chunk.start,
            donor_chunk.length == target_chunk.length,
        )
        .correlate_except(donor_chunk, donor_vector)
    )
    unmatched = (
        select(1)
        .select_from(target_chunk)
        .where(target_chunk.posting_id == target.c.id, ~twin.exists())
        .correlate_except(target_chunk)
    )
    same_text = and_(
        donor.c.digest == target.c.digest,
        donor.c.description_raw == target.c.description_raw,
        donor.c.id != target.c.id,
    )
    return (
        select(target.c.id.label("target_id"), donor.c.id.label("donor_id"))
        .select_from(target.join(donor, same_text))
        .where(~unmatched.exists())
        .distinct(target.c.id)
        .order_by(target.c.id, donor.c.first_seen_at, donor.c.id)
    )


async def _copy_targets(session: AsyncSession, model: str) -> set[uuid.UUID]:
    pairs = _copy_pairs(model).subquery("pairs")
    return set((await session.scalars(select(pairs.c.target_id))).all())


@dataclass(frozen=True)
class CopyReport:
    postings: int = 0
    chunks: int = 0


async def copy_vectors(
    session: AsyncSession,
    *,
    model: str = QWEN_4B,
    scope: Scope | None = None,
    dry_run: bool = False,
) -> CopyReport:
    """Give each posting missing vectors those of a posting with the same text. Does not commit.

    `scope` copies only onto what the export would send (`OWNER_AREA`). A dry
    run counts and writes nothing.
    """
    pairs = _copy_pairs(model).subquery("pairs")
    found = (
        await session.execute(
            select(
                pairs.c.target_id,
                pairs.c.donor_id,
                Posting.title,
                Posting.location,
                Posting.description_raw,
                Posting.is_remote,
            ).join(Posting, Posting.id == pairs.c.target_id)
        )
    ).all()
    kept = [(row.target_id, row.donor_id) for row in found if _keeps(scope, row)]
    chunks = 0
    for first in range(0, len(kept), COPY_BATCH):
        chosen = values(
            column("target_id", UUID(as_uuid=True)),
            column("donor_id", UUID(as_uuid=True)),
            name="chosen",
        ).data(kept[first : first + COPY_BATCH])
        target_chunk, donor_chunk = aliased(PostingChunk), aliased(PostingChunk)
        donor_vector, own = aliased(PostingChunkVector), aliased(PostingChunkVector)
        target, donor = aliased(Posting), aliased(Posting)
        has_own = (
            select(1)
            .where(own.chunk_id == target_chunk.id, own.embedding_model == model)
            .correlate_except(own)
        )
        rows = (
            select(target_chunk.id, literal(model, String), donor_vector.embedding)
            .select_from(chosen)
            # Checked again in the write itself: the pairs were read in an
            # earlier statement, and a crawl may have edited either posting
            # since. A vector goes only onto the text it was made from.
            .join(target, target.id == chosen.c.target_id)
            .join(
                donor,
                and_(
                    donor.id == chosen.c.donor_id,
                    donor.description_raw == target.description_raw,
                ),
            )
            .join(
                target_chunk,
                and_(
                    target_chunk.posting_id == target.id,
                    target_chunk.content_hash.is_not_distinct_from(target.content_hash),
                    target_chunk.overlap == OVERLAP,
                ),
            )
            .join(
                donor_chunk,
                and_(
                    donor_chunk.posting_id == donor.id,
                    donor_chunk.content_hash.is_not_distinct_from(donor.content_hash),
                    donor_chunk.overlap == OVERLAP,
                    donor_chunk.ordinal == target_chunk.ordinal,
                    donor_chunk.start == target_chunk.start,
                    donor_chunk.length == target_chunk.length,
                ),
            )
            .join(
                donor_vector,
                and_(
                    donor_vector.chunk_id == donor_chunk.id,
                    donor_vector.embedding_model == model,
                ),
            )
            .where(target.closed_at.is_(None), ~has_own.exists())
        )
        if dry_run:
            chunks += int(
                await session.scalar(select(func.count()).select_from(rows.subquery())) or 0
            )
            continue
        result = await session.execute(
            insert(PostingChunkVector)
            .from_select(["chunk_id", "embedding_model", "embedding"], rows)
            .on_conflict_do_nothing()
        )
        chunks += int(cast("CursorResult[Any]", result).rowcount)
    return CopyReport(postings=len(kept), chunks=chunks)


#: What an export's postings were chosen from, recorded so the import's copies match it.
OWNER_AREA_SCOPE, ALL_SCOPE = "owner_area", "all"


def export_scope(path: Path) -> str:
    """The scope an export was written for. Older files were all the owner's area."""
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return str(json.load(handle).get("scope") or OWNER_AREA_SCOPE)


def write_export(
    path: Path,
    exported: Sequence[Exported],
    *,
    scope: str = OWNER_AREA_SCOPE,
    made: datetime | None = None,
) -> None:
    """The file the Colab notebook embeds and `import_vectors` checks against.

    `made` is the time the file names were stamped from, so the notebook names its
    vectors from the same minute; now when not given.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "made": (made or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds"),
        "about": "Chunks of open postings without a Qwen vector, cut 500/25 as the app "
        "cuts them. Public posting text only.",
        "scope": scope,
        "postings": [{"id": posting.id, "chunks": list(posting.chunks)} for posting in exported],
        "questions": [],
    }
    with gzip.open(path, "wt", encoding="utf-8", compresslevel=9) as handle:
        json.dump(data, handle, ensure_ascii=False)


__all__ = [
    "BATCH_POSTINGS",
    "QWEN_4B",
    "CopyReport",
    "Exported",
    "ImportReport",
    "PendingReport",
    "copy_vectors",
    "export_scope",
    "import_vectors",
    "load_export",
    "pending",
    "write_export",
]
