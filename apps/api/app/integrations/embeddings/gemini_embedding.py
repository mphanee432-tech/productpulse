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
from typing import Any, Literal, Protocol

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


EmbeddingErrorCategory = Literal[
    "invalid_request",
    "auth_error",
    "model_not_found",
    "quota_exhausted",
    "service_error",
    "unknown_error",
]

_SAFE_API_STATUS_RE = re.compile(r"^[A-Z0-9_]{2,40}$")


def format_document_for_embedding(text: str, *, title: str | None = None) -> str:
    """Format a document using Google's official `gemini-embedding-2` text prompt prefix.

    `gemini-embedding-2` does not support the legacy `task_type` config parameter.
    Per https://ai.google.dev/gemini-api/docs/embeddings:
    - With title:    `title: {title} | text: {content}`
    - Without title: `title: none | text: {content}`

    Idempotent when passed a string already formatted as `title: ... | text: ...`.
    """
    cleaned = text.strip()
    if not cleaned:
        raise EmbeddingAdapterError("Cannot embed empty document text.")
    if title is None and cleaned.startswith("title: ") and " | text: " in cleaned:
        return cleaned
    clean_title = title.strip() if title is not None else ""
    title_part = clean_title if clean_title else "none"
    return f"title: {title_part} | text: {cleaned}"


def format_query_for_embedding(query: str) -> str:
    """Format a search query using Google's official `gemini-embedding-2` text prompt prefix.

    Per https://ai.google.dev/gemini-api/docs/embeddings:
    - Search query: `task: search result | query: {query}`

    Idempotent when passed a string already formatted as `task: ... | query: ...`.
    """
    cleaned = query.strip()
    if not cleaned:
        raise EmbeddingAdapterError("Cannot embed empty query text.")
    if cleaned.startswith("task: ") and " | query: " in cleaned:
        return cleaned
    return f"task: search result | query: {cleaned}"


def _classify_embedding_error(
    exc: Exception,
) -> tuple[EmbeddingErrorCategory, int | None, str | None]:
    """Classify a provider exception into a sanitized category/status without leaking secrets."""
    raw_code = getattr(exc, "code", None)
    if not isinstance(raw_code, int):
        raw_code = getattr(exc, "status_code", None)
    http_status = raw_code if isinstance(raw_code, int) else None

    raw_status = getattr(exc, "status", None)
    api_status: str | None = None
    if isinstance(raw_status, str):
        candidate = raw_status.strip().upper()
        if _SAFE_API_STATUS_RE.match(candidate):
            api_status = candidate

    upper_msg = str(exc).upper()

    if http_status in {401, 403} or api_status in {"UNAUTHENTICATED", "PERMISSION_DENIED"}:
        return ("auth_error", http_status, api_status)
    if http_status == 404 or api_status == "NOT_FOUND":
        return ("model_not_found", http_status, api_status)
    if http_status == 429 or api_status == "RESOURCE_EXHAUSTED" or _is_rate_limit_error(exc):
        return ("quota_exhausted", http_status, api_status)
    if http_status == 400 or api_status == "INVALID_ARGUMENT":
        if "API_KEY_INVALID" in upper_msg or "API KEY NOT VALID" in upper_msg:
            return ("auth_error", http_status, api_status)
        return ("invalid_request", http_status, api_status)
    if (http_status is not None and 500 <= http_status <= 599) or api_status in {
        "INTERNAL",
        "UNAVAILABLE",
        "DEADLINE_EXCEEDED",
    }:
        return ("service_error", http_status, api_status)
    return ("unknown_error", http_status, api_status)


def _format_sanitized_embedding_error(
    model_id: str,
    exc: Exception,
    *,
    completed_items: int = 0,
    completed_batches: int = 0,
    api_attempts: int = 0,
    retries_executed: int = 0,
) -> EmbeddingAdapterError:
    """Build an EmbeddingAdapterError with sanitized diagnostics (no keys, headers, or text)."""
    category, http_status, api_status = _classify_embedding_error(exc)
    parts: list[str] = [category]
    if http_status is not None:
        parts.append(f"HTTP {http_status}")
    if api_status is not None:
        parts.append(api_status)
    detail = ", ".join(parts)
    return EmbeddingAdapterError(
        f"Gemini embedding call failed for model '{model_id}' [{detail}]: {type(exc).__name__}",
        error_category=category,
        http_status=http_status,
        completed_items=completed_items,
        completed_batches=completed_batches,
        api_attempts=api_attempts,
        retries_executed=retries_executed,
    )


class EmbeddingConfigError(ValueError):
    """Raised when embedding configuration is missing or invalid."""


class EmbeddingAdapterError(RuntimeError):
    """Raised when embedding generation fails or returns invalid dimensions."""

    def __init__(
        self,
        message: str,
        *,
        error_category: EmbeddingErrorCategory = "unknown_error",
        http_status: int | None = None,
        completed_items: int = 0,
        completed_batches: int = 0,
        api_attempts: int = 0,
        retries_executed: int = 0,
    ) -> None:
        super().__init__(message)
        self.error_category: EmbeddingErrorCategory = error_category
        self.http_status: int | None = http_status
        self.completed_items: int = completed_items
        self.completed_batches: int = completed_batches
        self.api_attempts: int = api_attempts
        self.retries_executed: int = retries_executed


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
        self._last_run_stats: tuple[int, int, int] = (0, 0, 0)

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
    ) -> tuple[Any, int, int]:
        """Invoke `embed_content` with bounded retry on HTTP 429 / RESOURCE_EXHAUSTED only."""
        attempts = 0
        retries = 0
        for attempt in range(self._max_rate_limit_retries + 1):
            attempts += 1
            try:
                response = self._client.models.embed_content(
                    model=self._model_id,
                    contents=contents,
                    config=config,
                )
                return (response, attempts, retries)
            except Exception as exc:
                if _is_rate_limit_error(exc) and attempt < self._max_rate_limit_retries:
                    retries += 1
                    delay = _parse_retry_delay_seconds(
                        exc,
                        default_delay=self._default_retry_delay_seconds,
                        max_delay=self._max_retry_delay_seconds,
                    )
                    self._sleep_fn(delay)
                    continue
                raise _format_sanitized_embedding_error(
                    self._model_id,
                    exc,
                    api_attempts=attempts,
                    retries_executed=retries,
                ) from exc
        raise EmbeddingAdapterError(
            f"Gemini embedding call failed for model '{self._model_id}' [quota_exhausted]: retries exhausted",
            error_category="quota_exhausted",
            http_status=429,
            api_attempts=attempts,
            retries_executed=retries,
        )

    def _embed_single(
        self, text: str, *, config: genai_types.EmbedContentConfig
    ) -> tuple[list[float], int, int]:
        response, attempts, retries = self._call_embed_content(
            contents=self._to_content_items([text]),
            config=config,
        )
        embeddings = getattr(response, "embeddings", None)
        if not embeddings or len(embeddings) != 1:
            got = len(embeddings) if embeddings else 0
            raise EmbeddingAdapterError(
                f"Gemini embedding response count mismatch: got {got} vectors for 1 input.",
                api_attempts=attempts,
                retries_executed=retries,
            )
        vec = normalize_and_validate_vector(
            getattr(embeddings[0], "values", None),
            expected_dims=self._dimensions,
            normalize=True,
        )
        return (vec, attempts, retries)

    def _embed_batch(self, texts: list[str]) -> tuple[list[list[float]], int, int]:
        config = genai_types.EmbedContentConfig(
            output_dimensionality=self._dimensions,
        )
        if len(texts) == 1:
            vec, attempts, retries = self._embed_single(texts[0], config=config)
            return ([vec], attempts, retries)

        response, attempts, retries = self._call_embed_content(
            contents=self._to_content_items(texts),
            config=config,
        )

        embeddings = getattr(response, "embeddings", None)
        if embeddings and len(embeddings) == len(texts):
            vectors = [
                normalize_and_validate_vector(
                    getattr(item, "values", None),
                    expected_dims=self._dimensions,
                    normalize=True,
                )
                for item in embeddings
            ]
            return (vectors, attempts, retries)

        # Defensive fallback if an endpoint collapses multi-item requests into 1 vector
        if embeddings and len(embeddings) == 1:
            fallback_vecs: list[list[float]] = []
            total_attempts = attempts
            total_retries = retries
            for text in texts:
                vec, s_attempts, s_retries = self._embed_single(text, config=config)
                fallback_vecs.append(vec)
                total_attempts += s_attempts
                total_retries += s_retries
            return (fallback_vecs, total_attempts, total_retries)

        got = len(embeddings) if embeddings else 0
        raise EmbeddingAdapterError(
            f"Gemini embedding response count mismatch: got {got} vectors for {len(texts)} inputs.",
            api_attempts=attempts,
            retries_executed=retries,
        )

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        """Embed a sequence of document strings into normalized 1536-dim vectors."""
        if not texts:
            self._last_run_stats = (0, 0, 0)
            return []
        formatted = [format_document_for_embedding(t) for t in texts]

        results: list[list[float]] = []
        completed_items = 0
        completed_batches = 0
        total_attempts = 0
        total_retries = 0
        for idx in range(0, len(formatted), self._batch_size):
            batch = formatted[idx : idx + self._batch_size]
            try:
                batch_vecs, b_attempts, b_retries = self._embed_batch(batch)
            except EmbeddingAdapterError as exc:
                exc.completed_items = completed_items
                exc.completed_batches = completed_batches
                exc.api_attempts = total_attempts + exc.api_attempts
                exc.retries_executed = total_retries + exc.retries_executed
                self._last_run_stats = (
                    completed_batches,
                    exc.api_attempts,
                    exc.retries_executed,
                )
                raise
            results.extend(batch_vecs)
            completed_items += len(batch)
            completed_batches += 1
            total_attempts += b_attempts
            total_retries += b_retries
        self._last_run_stats = (completed_batches, total_attempts, total_retries)
        return results

    def embed_query(self, text: str) -> list[float]:
        """Embed a single search query into a normalized 1536-dim vector."""
        formatted = format_query_for_embedding(text)
        vectors, attempts, retries = self._embed_batch([formatted])
        self._last_run_stats = (1, attempts, retries)
        return vectors[0]
