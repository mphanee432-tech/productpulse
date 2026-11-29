"""Gemini Embedding Adapter (`gemini-embedding-2`, 1536 dimensions) for V0 POC-07.

Encapsulates embedding generation behind an `EmbeddingAdapter` protocol so vector
index compatibility (`VECTOR(1536)`) is strictly enforced and never silently falls
back to an incompatible embedding space.
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

from google import genai
from google.genai import types as genai_types
from pydantic import Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_API_DIR = Path(__file__).resolve().parents[3]
DEFAULT_ENV_FILE = DEFAULT_API_DIR / ".env"
_USE_DEFAULT_ENV_FILE: Any = object()

DEFAULT_GEMINI_EMBEDDING_MODEL = "gemini-embedding-2"
DEFAULT_GEMINI_EMBEDDING_DIMS = 1536
DEFAULT_EMBED_BATCH_SIZE = 50
DEFAULT_MAX_RATE_LIMIT_RETRIES = 1
DEFAULT_RETRY_DELAY_SECONDS = 15.0
MAX_RETRY_DELAY_SECONDS = 65.0

_RETRY_DELAY_RE = re.compile(
    r"(?:retryDelay['\"]?\s*[:=]\s*['\"]?|retry\s+in\s+)(\d+(?:\.\d+)?)s?",
    re.IGNORECASE,
)


def _is_rate_limit_error(exc: Exception) -> bool:
    """Return True only for HTTP 429 / RESOURCE_EXHAUSTED rate-limit errors."""
    status = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if status == 429:
        return True
    msg = str(exc)
    upper = msg.upper()
    return "RESOURCE_EXHAUSTED" in upper or "429" in upper and "RATE" in upper


def _parse_retry_delay_seconds(
    exc: Exception,
    *,
    default_delay: float = DEFAULT_RETRY_DELAY_SECONDS,
    max_delay: float = MAX_RETRY_DELAY_SECONDS,
) -> float:
    """Extract retryDelay seconds from a 429 error message, clamped to [0.5, max_delay]."""
    match = _RETRY_DELAY_RE.search(str(exc))
    if match:
        try:
            parsed = float(match.group(1))
            if math.isfinite(parsed) and parsed > 0:
                return min(max(parsed, 0.5), max_delay)
        except ValueError:
            pass
    return min(max(default_delay, 0.5), max_delay)


class EmbeddingConfigError(ValueError):
    """Raised when embedding configuration is missing or invalid."""


class EmbeddingAdapterError(RuntimeError):
    """Raised when embedding generation fails or returns invalid dimensions."""


class EmbeddingAdapter(Protocol):
    """Protocol for embedding providers producing fixed-dimension vectors."""

    @property
    def model_id(self) -> str: ...

    @property
    def dimensions(self) -> int: ...

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


def _is_usable_secret(secret: SecretStr | None) -> bool:
    if secret is None:
        return False
    raw = secret.get_secret_value().strip()
    if not raw:
        return False
    lowered = raw.lower()
    return not (
        lowered.startswith("replace-with-")
        or lowered.startswith("your_")
        or lowered.startswith("your-")
    )


class EmbeddingSettings(BaseSettings):
    """Validated settings for Gemini embeddings (`gemini-embedding-2`, 1536 dims)."""

    model_config = SettingsConfigDict(
        env_file=str(DEFAULT_ENV_FILE),
        env_file_encoding="utf-8-sig",
        extra="ignore",
        populate_by_name=True,
    )

    gemini_api_key: SecretStr | None = Field(default=None, alias="GEMINI_API_KEY")
    gemini_embedding_model: str = Field(
        default=DEFAULT_GEMINI_EMBEDDING_MODEL,
        alias="GEMINI_EMBEDDING_MODEL",
    )
    gemini_embedding_dims: int = Field(
        default=DEFAULT_GEMINI_EMBEDDING_DIMS,
        alias="GEMINI_EMBEDDING_DIMS",
        ge=1,
        le=3072,
    )

    def has_api_key(self) -> bool:
        return _is_usable_secret(self.gemini_api_key)

    def safe_summary(self) -> dict[str, Any]:
        return {
            "gemini_api_key_configured": self.has_api_key(),
            "gemini_embedding_model": self.gemini_embedding_model,
            "gemini_embedding_dims": self.gemini_embedding_dims,
        }


def load_embedding_settings(
    *,
    env_file: str | Path | None = _USE_DEFAULT_ENV_FILE,
    overrides: dict[str, Any] | None = None,
) -> EmbeddingSettings:
    """Load and validate embedding settings safely without exposing secrets."""
    kwargs: dict[str, Any] = {}
    if env_file is not _USE_DEFAULT_ENV_FILE:
        kwargs["_env_file"] = str(env_file) if env_file is not None else None
    if overrides:
        kwargs.update(overrides)
    try:
        return EmbeddingSettings(**kwargs)
    except ValidationError as exc:
        messages = [
            f"{'.'.join(str(p) for p in err['loc']) or 'config'}: {err['msg']}"
            for err in exc.errors()
        ]
        raise EmbeddingConfigError("; ".join(messages)) from exc


def normalize_and_validate_vector(
    values: Sequence[float] | None,
    *,
    expected_dims: int = DEFAULT_GEMINI_EMBEDDING_DIMS,
    normalize: bool = True,
) -> list[float]:
    """Validate vector length/finiteness and defensively L2-normalize truncated vectors."""
    if not values:
        raise EmbeddingAdapterError(
            f"Embedding provider returned an empty vector; expected {expected_dims} dimensions."
        )
    vec = [float(v) for v in values]
    if len(vec) != expected_dims:
        raise EmbeddingAdapterError(
            f"Embedding dimension mismatch: got {len(vec)}, expected {expected_dims}."
        )
    if not all(math.isfinite(v) for v in vec):
        raise EmbeddingAdapterError("Embedding vector contains non-finite values (NaN/Inf).")

    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 0.0:
        raise EmbeddingAdapterError("Embedding vector has zero L2 norm.")
    if normalize and not math.isclose(norm, 1.0, rel_tol=1e-5, abs_tol=1e-5):
        vec = [v / norm for v in vec]
    return vec


class GeminiEmbeddingAdapter:
    """Adapter for Google Gemini `gemini-embedding-2` truncated to 1536 dimensions.

    Never silently falls back to another embedding model with a different vector space.
    """

    def __init__(
        self,
        settings: EmbeddingSettings | None = None,
        *,
        client: Any | None = None,
        batch_size: int = DEFAULT_EMBED_BATCH_SIZE,
        max_rate_limit_retries: int = DEFAULT_MAX_RATE_LIMIT_RETRIES,
        max_retry_delay_seconds: float = MAX_RETRY_DELAY_SECONDS,
        default_retry_delay_seconds: float = DEFAULT_RETRY_DELAY_SECONDS,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._settings = settings or load_embedding_settings()
        if batch_size < 1:
            raise EmbeddingConfigError("batch_size must be >= 1.")
        if max_rate_limit_retries < 0:
            raise EmbeddingConfigError("max_rate_limit_retries must be >= 0.")
        self._batch_size = batch_size
        self._max_rate_limit_retries = max_rate_limit_retries
        self._max_retry_delay_seconds = max_retry_delay_seconds
        self._default_retry_delay_seconds = default_retry_delay_seconds
        self._sleep_fn = sleep_fn
        self._model_id = self._settings.gemini_embedding_model.strip()
        if not self._model_id:
            raise EmbeddingConfigError("GEMINI_EMBEDDING_MODEL must be non-empty.")
        self._dimensions = self._settings.gemini_embedding_dims

        if client is not None:
            self._client = client
        else:
            if not self._settings.has_api_key() or self._settings.gemini_api_key is None:
                raise EmbeddingConfigError(
                    "GEMINI_API_KEY is required for GeminiEmbeddingAdapter."
                )
            self._client = genai.Client(
                api_key=self._settings.gemini_api_key.get_secret_value().strip()
            )

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def dimensions(self) -> int:
        return self._dimensions

    @staticmethod
    def _to_content_items(texts: Sequence[str]) -> list[genai_types.Content]:
        """Wrap each text as an explicit Content item so multimodal models keep 1:1 batching.

        In `google-genai`, `Models.embed_content` runs `t_contents(contents)` for
        multimodal embedding models (`gemini-embedding-2`), which collapses a bare
        `list[str]` into a single multi-part `Content` (returning 1 vector instead of N).
        Passing `list[Content]` preserves one distinct `Content` per input string.
        """
        return [
            genai_types.Content(parts=[genai_types.Part.from_text(text=text)])
            for text in texts
        ]

    def _call_embed_content(
        self,
        *,
        contents: list[genai_types.Content],
        config: genai_types.EmbedContentConfig,
    ) -> Any:
        """Invoke `embed_content` with bounded retry on HTTP 429 / RESOURCE_EXHAUSTED only."""
        for attempt in range(self._max_rate_limit_retries + 1):
            try:
                return self._client.models.embed_content(
                    model=self._model_id,
                    contents=contents,
                    config=config,
                )
            except Exception as exc:
                if _is_rate_limit_error(exc) and attempt < self._max_rate_limit_retries:
                    delay = _parse_retry_delay_seconds(
                        exc,
                        default_delay=self._default_retry_delay_seconds,
                        max_delay=self._max_retry_delay_seconds,
                    )
                    self._sleep_fn(delay)
                    continue
                raise EmbeddingAdapterError(
                    f"Gemini embedding call failed for model '{self._model_id}': {type(exc).__name__}"
                ) from exc
        raise EmbeddingAdapterError(
            f"Gemini embedding call failed for model '{self._model_id}': retries exhausted"
        )

    def _embed_single(self, text: str, *, config: genai_types.EmbedContentConfig) -> list[float]:
        response = self._call_embed_content(
            contents=self._to_content_items([text]),
            config=config,
        )
        embeddings = getattr(response, "embeddings", None)
        if not embeddings or len(embeddings) != 1:
            got = len(embeddings) if embeddings else 0
            raise EmbeddingAdapterError(
                f"Gemini embedding response count mismatch: got {got} vectors for 1 input."
            )
        return normalize_and_validate_vector(
            getattr(embeddings[0], "values", None),
            expected_dims=self._dimensions,
            normalize=True,
        )

    def _embed_batch(self, texts: list[str], *, task_type: str) -> list[list[float]]:
        config = genai_types.EmbedContentConfig(
            output_dimensionality=self._dimensions,
            task_type=task_type,
        )
        if len(texts) == 1:
            return [self._embed_single(texts[0], config=config)]

        response = self._call_embed_content(
            contents=self._to_content_items(texts),
            config=config,
        )

        embeddings = getattr(response, "embeddings", None)
        if embeddings and len(embeddings) == len(texts):
            return [
                normalize_and_validate_vector(
                    getattr(item, "values", None),
                    expected_dims=self._dimensions,
                    normalize=True,
                )
                for item in embeddings
            ]

        # Defensive fallback if an endpoint collapses multi-item requests into 1 vector
        if embeddings and len(embeddings) == 1:
            return [self._embed_single(text, config=config) for text in texts]

        got = len(embeddings) if embeddings else 0
        raise EmbeddingAdapterError(
            f"Gemini embedding response count mismatch: got {got} vectors for {len(texts)} inputs."
        )

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed a sequence of document strings into normalized 1536-dim vectors."""
        cleaned = [t.strip() for t in texts]
        if not cleaned:
            return []
        if any(not t for t in cleaned):
            raise EmbeddingAdapterError("Cannot embed empty document text.")

        results: list[list[float]] = []
        for idx in range(0, len(cleaned), self._batch_size):
            batch = cleaned[idx : idx + self._batch_size]
            results.extend(self._embed_batch(batch, task_type="RETRIEVAL_DOCUMENT"))
        return results

    def embed_query(self, text: str) -> list[float]:
        """Embed a single search query into a normalized 1536-dim vector."""
        cleaned = text.strip()
        if not cleaned:
            raise EmbeddingAdapterError("Cannot embed empty query text.")
        vectors = self._embed_batch([cleaned], task_type="RETRIEVAL_QUERY")
        return vectors[0]
