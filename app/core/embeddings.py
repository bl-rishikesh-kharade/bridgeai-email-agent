"""Shared Gemini embedding utility (768-dim vectors) used by memory and email indexing."""

from typing import Any

from app.core.config import settings
from app.core.logger import logger

try:
    from google import genai
    from google.genai import types
    HAS_GENAI = True
except ImportError:
    genai = None  # type: ignore[assignment]
    types = None  # type: ignore[assignment]
    HAS_GENAI = False

EMBEDDING_DIM = 768
EMBEDDING_MODEL = "gemini-embedding-001"


def create_genai_client() -> Any:
    if not HAS_GENAI or genai is None:
        return None
    api_key = settings.gemini_api_key
    return genai.Client(api_key=api_key) if api_key else genai.Client()


def generate_single_embedding(text: str, client: Any = None) -> list[float] | None:
    if not text or not text.strip():
        return None
    active_client = client or create_genai_client()
    if not active_client or types is None:
        return None
    try:
        res = active_client.models.embed_content(
            model=EMBEDDING_MODEL,
            contents=text.strip()[:2000],
            config=types.EmbedContentConfig(output_dimensionality=EMBEDDING_DIM),
        )
        if res and res.embeddings:
            return res.embeddings[0].values
    except Exception as exc:
        logger.debug("Single embedding generation failed: %s", exc)
    return None


def generate_embeddings_batch(texts: list[str], client: Any = None, chunk_size: int = 50) -> list[list[float] | None]:
    """Generate 768-dim embeddings in chunks with graceful single-item fallback."""
    if not texts:
        return []
    active_client = client or create_genai_client()
    if not active_client or types is None:
        return [None] * len(texts)

    results: list[list[float] | None] = [None] * len(texts)
    for start in range(0, len(texts), chunk_size):
        chunk = [t.strip()[:1800] if t and t.strip() else "empty" for t in texts[start : start + chunk_size]]
        try:
            res = active_client.models.embed_content(
                model=EMBEDDING_MODEL,
                contents=chunk,
                config=types.EmbedContentConfig(output_dimensionality=EMBEDDING_DIM),
            )
            if res and res.embeddings and len(res.embeddings) == len(chunk):
                for offset, emb in enumerate(res.embeddings):
                    results[start + offset] = emb.values
                continue
        except Exception as exc:
            logger.debug("Batch embedding chunk failed, falling back to single items: %s", exc)

        for offset, single_text in enumerate(chunk):
            results[start + offset] = generate_single_embedding(single_text, client=active_client)
    return results
