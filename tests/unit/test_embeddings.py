"""Unit tests for local FastEmbed embedding utilities (BAAI/bge-small-en-v1.5, 384-dim)."""

import os
import tempfile

from app.core import embeddings


class _FakeVector:
    def __init__(self, values: list[float]):
        self._values = values

    def tolist(self) -> list[float]:
        return list(self._values)


class _FakeEmbedder:
    def __init__(self, *, fail_batch: bool = False):
        self.fail_batch = fail_batch
        self.calls: list[tuple[str, list[str]]] = []

    def query_embed(self, texts: list[str]):
        self.calls.append(("query_embed", list(texts)))
        if self.fail_batch and len(texts) > 1:
            raise RuntimeError("simulated batch failure")
        return [_FakeVector([0.25] * 384) for _ in texts]

    def passage_embed(self, texts: list[str]):
        self.calls.append(("passage_embed", list(texts)))
        if self.fail_batch and len(texts) > 1:
            raise RuntimeError("simulated batch failure")
        return [_FakeVector([0.5] * 384) for _ in texts]


def test_embedding_constants():
    assert embeddings.EMBEDDING_DIM == 384
    assert embeddings.EMBEDDING_MODEL == "BAAI/bge-small-en-v1.5"


def test_resolve_cache_dir(monkeypatch, tmp_path):
    monkeypatch.delenv("FASTEMBED_CACHE_PATH", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    assert embeddings._resolve_cache_dir() is None

    monkeypatch.setenv("VERCEL", "1")
    vercel_cache = embeddings._resolve_cache_dir()
    assert vercel_cache == os.path.join(tempfile.gettempdir(), "fastembed_cache")
    assert os.path.isdir(vercel_cache)

    custom = str(tmp_path / "custom_fastembed")
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", custom)
    assert embeddings._resolve_cache_dir() == custom


def test_generate_single_embedding_routes_query_vs_passage():
    fake = _FakeEmbedder()

    assert embeddings.generate_single_embedding("   ", client=fake) is None
    assert fake.calls == []

    doc_vec = embeddings.generate_single_embedding("Invoice from AWS", client=fake, is_query=False)
    assert doc_vec is not None
    assert len(doc_vec) == 384
    assert all(isinstance(v, float) for v in doc_vec)
    assert doc_vec[0] == 0.5

    query_vec = embeddings.generate_single_embedding("AWS billing", client=fake, is_query=True)
    assert query_vec is not None
    assert len(query_vec) == 384
    assert query_vec[0] == 0.25

    assert [c[0] for c in fake.calls] == ["passage_embed", "query_embed"]


def test_generate_embeddings_batch_handles_empty_and_chunk_fallback():
    fake = _FakeEmbedder(fail_batch=True)
    inputs = ["First email summary", "   ", "Second email summary"]

    vectors = embeddings.generate_embeddings_batch(inputs, client=fake, is_query=False)

    assert len(vectors) == 3
    assert vectors[0] is not None and len(vectors[0]) == 384
    assert vectors[1] is None
    assert vectors[2] is not None and len(vectors[2]) == 384
    # First batch call raises -> falls back to individual passage_embed calls
    assert fake.calls == [
        ("passage_embed", ["First email summary", "Second email summary"]),
        ("passage_embed", ["First email summary"]),
        ("passage_embed", ["Second email summary"]),
    ]
