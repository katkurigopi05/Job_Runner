"""The local 2560-wide model and legacy keyword column never share a vector space."""

from types import SimpleNamespace

import pytest

from packages.matching import query_vectors, qwen_scoring, retrieve
from packages.matching.chunk_vectors import QWEN_4B
from packages.matching.embed import LexicalEmbedder
from packages.matching.idf import DocumentFrequencies

BUILD = "hf.co/Qwen/Qwen3-Embedding-4B-GGUF:Q4_K_M"


def test_retired_vectors_are_ignored_even_if_they_remain_in_postgres():
    lexical = LexicalEmbedder()
    encoders = retrieve._encoders(
        [("sentence-transformers", None), (lexical.name, None)],
        DocumentFrequencies.from_texts([]),
        None,
    )
    assert set(encoders) == {(lexical.name, None)}
    assert lexical.dim == 384


@pytest.mark.parametrize("setting", ["qwen", "sentence-transformers"])
def test_old_semantic_setting_maps_only_to_qwen(monkeypatch, setting):
    monkeypatch.setattr(
        qwen_scoring, "get_settings", lambda: SimpleNamespace(embedding_backend=setting)
    )
    assert qwen_scoring.enabled()


async def test_profile_is_a_query_and_documents_are_deduplicated(monkeypatch):
    requests = []

    async def query(text):
        assert text == "my profile"
        return query_vectors.QueryVector(QWEN_4B, BUILD, tuple([1.0] + [0.0] * 2559), 0.1)

    async def docs(texts):
        requests.extend(texts)
        return [tuple([0.0, 1.0] + [0.0] * 2558) for _ in texts]

    monkeypatch.setattr(query_vectors, "embed_question", query)
    monkeypatch.setattr(query_vectors, "embed_passages", docs)
    monkeypatch.setattr(
        qwen_scoring, "get_settings", lambda: SimpleNamespace(query_embed_model=BUILD)
    )
    batch = qwen_scoring.QwenBatch()
    await batch.prepare([("Developer", "Python")] * 2)
    assert requests == ["Developer", "Python"]
    assert len(await batch.query("my profile")) == 2560
    assert batch.encode(["Python"])[0][1] == 1.0
    assert batch.name == QWEN_4B


async def test_wrong_dimensions_never_relabelled_as_qwen(monkeypatch):
    async def wrong(texts):
        return [tuple([1.0] * 384) for _ in texts]

    monkeypatch.setattr(query_vectors, "embed_passages", wrong)
    with pytest.raises(query_vectors.QueryEmbeddingError):
        await qwen_scoring.documents(["Fake vector"])


async def test_no_fallback_when_model_offline(monkeypatch):
    async def unavailable(text):
        raise query_vectors.QueryEmbeddingError("offline")

    monkeypatch.setattr(query_vectors, "embed_question", unavailable)
    with pytest.raises(query_vectors.QueryEmbeddingError, match="offline"):
        await qwen_scoring.QwenBatch().query("developer")
