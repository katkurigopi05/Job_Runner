"""Posting chunks: one vector per 500 characters of a posting, not per posting.

The text is not stored. A chunk is its offsets into the posting's
whitespace-normalised description, which the posting already holds once; the
owner pruned postings to save space, and 80,000 copies of 500 characters
would have added 40 MB back. `content_hash` says which version of the text
the offsets point into, so an edited posting is re-chunked rather than read
at the wrong place.

Chunk vectors live in `posting_chunk_vectors`, stored as 2,560-dimensional halfvecs.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from pgvector.sqlalchemy import BIT, HALFVEC
from sqlalchemy import (
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

#: Qwen3-Embedding-4B's width.
#:
#: Bound before `models` is imported, on purpose. `models.py` imports its
#: feature modules at its end, and `models_interview` reads this name from
#: here; when this module is the first one a process imports, that read
#: happens while this module is still loading, at the line below.
#: `tests/test_models_import_order.py`.
LARGE_EMBEDDING_DIM = 2560

from packages.core.models import Base  # noqa: E402  (after LARGE_EMBEDDING_DIM, see above)


class PostingChunk(Base):
    """One fixed-size window of a posting's description; its vectors are `PostingChunkVector`."""

    __tablename__ = "posting_chunks"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    posting_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("postings.id", ondelete="CASCADE"), nullable=False
    )
    #: 0, 1, 2 … in reading order.
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    #: Character offsets into the whitespace-normalised description.
    start: Mapped[int] = mapped_column(Integer, nullable=False)
    length: Mapped[int] = mapped_column(Integer, nullable=False)
    #: The posting's `content_hash` when it was chunked.
    content_hash: Mapped[str | None] = mapped_column(String(64))
    #: Characters each chunk shares with the next when it was cut
    #: (`chunks.OVERLAP`). Rows from before 2026-11-06 were cut at 25; a row cut
    #: at any other overlap than today's is stale, like one cut from old text.
    overlap: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default=text("25"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("posting_id", "ordinal", name="uq_posting_chunks_posting_ordinal"),
        Index("ix_posting_chunks_posting_id", "posting_id"),
    )


class PostingChunkVector(Base):
    """A chunk's vector, made by Qwen3-Embedding-4B on a Colab or Kaggle batch.

    A row belongs to one chunk and goes with it: a re-chunked posting loses
    its old chunks and their vectors together, so a vector never outlives the
    text it was made from.
    """

    __tablename__ = "posting_chunk_vectors"

    chunk_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("posting_chunks.id", ondelete="CASCADE"),
        primary_key=True,
    )
    #: Which model made the vector; only vectors of one model are compared.
    embedding_model: Mapped[str] = mapped_column(String(64), primary_key=True)
    embedding: Mapped[list[float]] = mapped_column(HALFVEC(LARGE_EMBEDDING_DIM), nullable=False)
    #: The vector's sign bits, kept by Postgres, for a fast first pass: 320
    #: bytes a chunk against 5 KB, so the whole column is 85 MB against 1.3 GB.
    #: Search shortlists by Hamming distance here and re-ranks those chunks
    #: with `embedding` (`chunk_search.ShortlistRanking`).
    embedding_bits: Mapped[str] = mapped_column(
        BIT(LARGE_EMBEDDING_DIM),
        Computed(f"binary_quantize(embedding)::bit({LARGE_EMBEDDING_DIM})", persisted=True),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


__all__ = ["LARGE_EMBEDDING_DIM", "PostingChunk", "PostingChunkVector"]
