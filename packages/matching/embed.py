"""Keyword vectors for offline matching and the legacy 384-dimensional storage column.

Semantic scoring uses the separate local Qwen adapter in qwen_scoring.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from functools import lru_cache
from typing import TYPE_CHECKING, Protocol

import structlog

log = structlog.get_logger(__name__)

if TYPE_CHECKING:
    from packages.matching.idf import DocumentFrequencies

#: Matches the Vector(384) column.
EMBEDDING_DIM = 384

_TOKEN_RE = re.compile(r"[a-z0-9+#.]+")

#: Words too common in job text to carry signal. Kept as text so the
#: formatter leaves it readable.
_STOPWORDS_TEXT = """
a ability an and applicant apply are as at be by candidate candidates
company excellent experience for from good great has have help in
including is it its job like new of on opportunity or other our own part
please position role strong team that the to using we will with work
working year years you your
"""

_STOPWORDS = frozenset(_STOPWORDS_TEXT.split())


class Embedder(Protocol):
    name: str
    dim: int

    def encode(self, texts: list[str]) -> list[list[float]]: ...


#: Bumped whenever `tokenize` changes what it produces.
#:
#: The tokenizer is part of the embedder's identity, not an implementation
#: detail: change it and every stored vector was built from different terms,
#: which is the same silent drift as swapping models. The name carries this so
#: `embed_postings` re-embeds instead of comparing across the change.
#:
#: v2 — thousands separators. "150,000" tokenized as "150" and "000", so every
#: posting stating a salary contributed a meaningless high-frequency "000" to
#: its vector, and the gap report told owners they were missing "000".
TOKENIZER_VERSION = 2

#: Digit groups split by a comma are one number, not two tokens. Matching the
#: comma first lets `re` jump between commas instead of testing the lookbehind
#: at every character (8.45s -> 6.69s over 20,573 open descriptions).
_THOUSANDS_RE = re.compile(r",(?<=\d,)(?=\d{3}(?:\D|$))")


def _tokenize_uncached(text: str) -> tuple[str, ...]:
    lowered = text.lower()
    if "," in lowered:
        lowered = _THOUSANDS_RE.sub("", lowered)
    return tuple(
        stripped
        for token in _TOKEN_RE.findall(lowered)
        if len(token) > 1
        and (stripped := token.rstrip("."))
        and len(stripped) > 1
        and stripped not in _STOPWORDS
    )


@lru_cache(maxsize=512)
def _tokenize_tuple(text: str) -> tuple[str, ...]:
    """Bounded cache of immutable token tuples.

    `score_posting` tokenizes the profile on every posting and each posting's
    description across `encode_one`, `missing_terms`, `_description_quality`
    and `specificity`; callers of `tokenize` still receive a fresh list.
    """
    return _tokenize_uncached(text)


@lru_cache(maxsize=131_072)
def _bucket_for(token: str, dim: int) -> int:
    """Deterministic sha256 bucket for `(token, dim)`.

    Sized past the ~70k distinct tokens in the open corpus so full-corpus
    re-embeds and scoring passes hash each term once instead of per posting.
    """
    digest = hashlib.sha256(token.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") % dim


def tokenize(text: str) -> list[str]:
    """Words, lowercased, minus stopwords.

    The trailing dot is stripped, and that is not cosmetic. `.` is in the
    token pattern on purpose — "node.js", "asp.net", "3.11" are single terms —
    but it also swallowed sentence-ending punctuation, so "Go." and "Go"
    indexed as two different tokens. That splits a term's count in half, keeps
    it out of any frequency-ranked list, and lands the same word in two
    different buckets of the lexical embedding depending on where the sentence
    ended. Only the trailing dot goes: ".net" keeps its leading one.
    """
    return list(_tokenize_tuple(text))


def cosine(a: list[float], b: list[float]) -> float:
    """Cosine similarity, clamped to [0, 1] for non-negative vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (norm_a * norm_b)))


class LexicalEmbedder:
    """Hashed bag of words with sublinear term weighting.

    Deterministic across processes and machines — the hash is sha256, not
    Python's randomized `hash()`, so vectors written on one run still match on
    the next.

    Given `frequencies`, terms are weighted tf-idf rather than tf alone: a word
    in every posting stops dominating the vector it appears in, which is the
    whole reason "collaborative" and "Kubernetes" should not count the same.

    The name changes to `lexical-idf` when weighted, and that is load-bearing
    rather than cosmetic. The name is stamped onto every vector this produces,
    and a tf vector compared against a tf-idf one is noise wearing the shape of
    a similarity score. Two embedders, two names.
    """

    def __init__(
        self, dim: int = EMBEDDING_DIM, *, frequencies: DocumentFrequencies | None = None
    ) -> None:
        self.dim = dim
        #: Only used when the corpus is large enough to describe a
        #: distribution — see idf.MIN_DOCUMENTS.
        self.frequencies = frequencies if (frequencies and frequencies.usable) else None
        base = "lexical-idf" if self.frequencies else "lexical"
        self.name = f"{base}@{TOKENIZER_VERSION}"

    def _bucket(self, token: str) -> int:
        return _bucket_for(token, self.dim)

    def encode_one(self, text: str) -> list[float]:
        counts = Counter(_tokenize_tuple(text))
        if not counts:
            return [0.0] * self.dim

        dim = self.dim
        vector = [0.0] * dim
        frequencies = self.frequencies
        if frequencies is not None:
            idf_by_term, unseen_idf = frequencies.idf_table()
            get_idf = idf_by_term.get
            log = math.log
            for token, count in counts.items():
                # tf-idf, with the same sublinear tf and float addition order.
                term_idf = get_idf(token, unseen_idf)
                weight = term_idf if count == 1 else (1.0 + log(count)) * term_idf
                vector[_bucket_for(token, dim)] += weight
        else:
            log = math.log
            for token, count in counts.items():
                # Sublinear scaling: the tenth "Python" says little the first did not.
                weight = 1.0 if count == 1 else 1.0 + log(count)
                vector[_bucket_for(token, dim)] += weight

        norm = math.sqrt(sum(v * v for v in vector))
        if norm > 0:
            vector = [v / norm for v in vector]
        return vector

    def encode(self, texts: list[str]) -> list[list[float]]:
        return [self.encode_one(text) for text in texts]


_embedder: Embedder | None = None


def get_embedder() -> Embedder:
    """The synchronous keyword encoder. Semantic inference is batched asynchronously."""
    global _embedder
    if _embedder is None:
        _embedder = LexicalEmbedder()
    return _embedder


def set_embedder(embedder: Embedder | None) -> None:
    global _embedder
    _embedder = embedder
