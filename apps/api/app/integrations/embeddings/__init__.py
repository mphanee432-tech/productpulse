"""Embedding adapters for ProductPulse AI (V0 POC-07)."""

from app.integrations.embeddings.gemini_embedding import (
    DEFAULT_GEMINI_EMBEDDING_DIMS,
    DEFAULT_GEMINI_EMBEDDING_MODEL,
    EmbeddingAdapter,
    EmbeddingAdapterError,
    EmbeddingConfigError,
    EmbeddingSettings,
    GeminiEmbeddingAdapter,
    load_embedding_settings,
    normalize_and_validate_vector,
)

__all__ = [
    "DEFAULT_GEMINI_EMBEDDING_DIMS",
    "DEFAULT_GEMINI_EMBEDDING_MODEL",
    "EmbeddingAdapter",
    "EmbeddingAdapterError",
    "EmbeddingConfigError",
    "EmbeddingSettings",
    "GeminiEmbeddingAdapter",
    "load_embedding_settings",
    "normalize_and_validate_vector",
]
