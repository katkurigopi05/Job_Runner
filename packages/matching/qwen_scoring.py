"""Batch local Qwen inference ahead of the synchronous scoring loop.

Profile queries use the search instruction. Titles and descriptions are documents.
These vectors are never written into the 384-dimensional lexical column.
"""

from __future__ import annotations

import math
from collections.abc import Iterable

from packages.core.config import get_settings
from packages.core.models_chunks import LARGE_EMBEDDING_DIM
from packages.matching import query_vectors
from packages.matching.chunk_vectors import QWEN_4B
from packages.matching.chunks import normalize, spans
from packages.matching.titles import expand


def enabled() -> bool:
    # Old .env files selected the retired semantic feed backend with this spelling.
    return get_settings().embedding_backend.lower() in {"qwen", "sentence-transformers"}


def require_local_model() -> str:
    model = get_settings().query_embed_model
    if "qwen3-embedding-4b" not in model.lower().split(":")[0].split("/")[-1]:
        raise query_vectors.QueryEmbeddingError(
            "Set QUERY_EMBED_MODEL to local Qwen3-Embedding-4B."
        )
    return model


def _parts(text: str) -> list[str]:
    body = normalize(text)
    return [body[i : i + n] for i, n in spans(body)]


async def documents(texts: list[str]) -> list[list[float]]:
    """Pool normalized overlapping chunks for one vector per long document."""
    require_local_model()
    pieces = [_parts(text) for text in texts]
    unique = list(dict.fromkeys(part for group in pieces for part in group))
    by_text: dict[str, tuple[float, ...]] = {}
    for i in range(0, len(unique), 16):
        group = unique[i : i + 16]
        vectors = await query_vectors.embed_passages(group)
        by_text.update(zip(group, vectors, strict=True))
    result = []
    for parts in pieces:
        if not parts:
            result.append([0.0] * LARGE_EMBEDDING_DIM)
            continue
        values = [sum(coords) for coords in zip(*(by_text[part] for part in parts), strict=True)]
        length = math.hypot(*values)
        if len(values) != LARGE_EMBEDDING_DIM or not math.isfinite(length) or not length:
            raise query_vectors.QueryEmbeddingError("Invalid pooled Qwen document vector")
        result.append([v / length for v in values])
    return result


class QwenBatch:
    """Prepared document lookup shared by the feed and release harness."""

    name = QWEN_4B
    dim = LARGE_EMBEDDING_DIM

    def __init__(self) -> None:
        self.build = require_local_model()
        self._documents: dict[str, list[float]] = {}
        self.queries: dict[str, list[float]] = {}

    async def prepare(
        self, postings: Iterable[tuple[str, str]], *, retrieval: bool = False, replace: bool = False
    ) -> None:
        if replace:
            self._documents.clear()
        texts: dict[str, None] = {}
        for title, body in postings:
            texts[expand(title)] = None
            texts[body] = None
            if retrieval:
                texts[title] = None
                texts[f"{title}\n{body}"] = None
                texts[f"{title} {body}"] = None
        missing = [text for text in texts if text not in self._documents]
        for i in range(0, len(missing), 32):
            group = missing[i : i + 32]
            self._documents.update(zip(group, await documents(group), strict=True))

    async def query(self, profile: str) -> list[float]:
        response = await query_vectors.embed_question(profile)
        if (
            response.space != self.name
            or response.build != self.build
            or len(response.values) != self.dim
        ):
            raise query_vectors.QueryEmbeddingError("Qwen query space or model build changed")
        self.queries[profile] = list(response.values)
        return self.queries[profile]

    def encode(self, texts: list[str]) -> list[list[float]]:
        return [self._documents[text] for text in texts]
