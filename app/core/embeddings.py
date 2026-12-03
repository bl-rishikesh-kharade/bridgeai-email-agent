"""Shared local CPU embedding utility (384-dim vectors) powered by FastEmbed + BAAI/bge-small-en-v1.5."""

import os
import tempfile
import threading
from typing import Any

from app.core.config import settings
from app.core.logger import logger

try:
    from fastembed import TextEmbedding
    HAS_FASTEMBED = True
except ImportError:
    TextEmbedding = None  # type: ignore[assignment]
    HAS_FASTEMBED = False

EMBEDDING_DIM = 384
EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"

_model_lock = threading.Lock()
_default_embedder: Any = None


def _resolve_cache_dir() -> str | None:
    """Use /tmp on read-only serverless runtimes like Vercel; respect FASTEMBED_CACHE_PATH if set."""
    explicit = (os.environ.get("FASTEMBED_CACHE_PATH") or "").strip()
    if explicit:
        return explicit
    if os.environ.get("VERCEL"):
        path = os.path.join(tempfile.gettempdir(), "fastembed_cache")
        os.makedirs(path, exist_ok=True)
        return path
    return None


def create_embedding_model() -> Any:
    """Lazily load and cache the thread-safe FastEmbed BAAI/bge-small-en-v1.5 CPU model."""
    global _default_embedder
    if not HAS_FASTEMBED or TextEmbedding is None:
        return None
    if _default_embedder is not None:
        return _default_embedder
    with _model_lock:
        if _default_embedder is None:
            model_name = (settings.embedding_model or EMBEDDING_MODEL).strip()
            cache_dir = _resolve_cache_dir()
            kwargs: dict[str, Any] = {"model_name": model_name}
            if cache_dir:
                kwargs["cache_dir"] = cache_dir
            _default_embedder = TextEmbedding(**kwargs)
            logger.info("Initialized local FastEmbed model: %s", model_name)
    return _default_embedder


def _to_float_list(vec: Any) -> list[float] | None:
    if vec is None:
        return None
    if hasattr(vec, "tolist"):
        vec = vec.tolist()
    return [float(v) for v in vec]


def generate_single_embedding(
    text: str,
    client: Any = None,
    *,
    is_query: bool = False,
) -> list[float] | None:
    if not text or not text.strip():
        return None
    active_model = client or create_embedding_model()
    if not active_model:
        return None
    clean = text.strip()[:2000]
    try:
        if is_query and hasattr(active_model, "query_embed"):
            vecs = list(active_model.query_embed([clean]))
        elif not is_query and hasattr(active_model, "passage_embed"):
            vecs = list(active_model.passage_embed([clean]))
        else:
            vecs = list(active_model.embed([clean]))
        if vecs:
            return _to_float_list(vecs[0])
    except Exception as exc:
        logger.debug("Single embedding generation failed: %s", exc)
    return None


def generate_embeddings_batch(
    texts: list[str],
    client: Any = None,
    chunk_size: int = 50,
    *,
    is_query: bool = False,
) -> list[list[float] | None]:
    """Generate 384-dim embeddings locally on CPU in chunks with graceful per-item fallback."""
    if not texts:
        return []
    active_model = client or create_embedding_model()
    if not active_model:
        return [None] * len(texts)

    results: list[list[float] | None] = [None] * len(texts)
    for start in range(0, len(texts), chunk_size):
        raw_chunk = texts[start : start + chunk_size]
        non_empty_indices = [idx for idx, t in enumerate(raw_chunk) if t and t.strip()]
        if not non_empty_indices:
            continue
        chunk_texts = [raw_chunk[idx].strip()[:1800] for idx in non_empty_indices]
        try:
            if is_query and hasattr(active_model, "query_embed"):
                vecs = list(active_model.query_embed(chunk_texts))
            elif not is_query and hasattr(active_model, "passage_embed"):
                vecs = list(active_model.passage_embed(chunk_texts))
            else:
                vecs = list(active_model.embed(chunk_texts))

            if len(vecs) == len(non_empty_indices):
                for pos, vec in zip(non_empty_indices, vecs):
                    results[start + pos] = _to_float_list(vec)
                continue
        except Exception as exc:
            logger.debug("Batch embedding chunk failed, falling back to single items: %s", exc)

        for pos in non_empty_indices:
            results[start + pos] = generate_single_embedding(
                raw_chunk[pos],
                client=active_model,
                is_query=is_query,
            )
    return results
