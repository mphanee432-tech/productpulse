"""Provider-specific LangChain chat model builders for the V0 fallback chain.

All provider SDK imports are strictly isolated inside this module so LangGraph
nodes and application services never depend on provider-specific classes.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx
import openai
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_mistralai import ChatMistralAI
from langchain_openai import ChatOpenAI
from pydantic import ValidationError

from app.core.exceptions import IncompleteModelResponseError, ModelAdapterError
from app.integrations.llm.fallback_config import (
    OPENROUTER_BASE_URL,
    FallbackModelSettings,
    ProviderName,
)

logger = logging.getLogger(__name__)

_EXTRA_PROVIDER_ERRORS: tuple[type[Exception], ...] = ()
try:
    from google.genai.errors import APIError as GoogleGenAIAPIError

    _EXTRA_PROVIDER_ERRORS = (GoogleGenAIAPIError,)
except Exception:  # pragma: no cover - defensive import guard
    _EXTRA_PROVIDER_ERRORS = ()


RETRYABLE_EXCEPTIONS: tuple[type[Exception], ...] = (
    IncompleteModelResponseError,
    httpx.TimeoutException,
    httpx.ConnectError,
    httpx.HTTPStatusError,
    openai.APITimeoutError,
    openai.APIConnectionError,
    openai.RateLimitError,
    openai.InternalServerError,
    openai.APIStatusError,
    TimeoutError,
    ConnectionError,
    ValidationError,
    *_EXTRA_PROVIDER_ERRORS,
)


@dataclass(frozen=True)
class ProviderEntry:
    """Pairs a provider identity and configured model ID with its runnable model."""

    provider: ProviderName
    model_id: str
    model: Any


def build_provider_model(
    provider: ProviderName,
    settings: FallbackModelSettings,
    *,
    temperature: float = 0.0,
) -> Any:
    """Construct a single provider's LangChain chat model with fast-fail retries."""
    timeout = settings.model_timeout_seconds
    max_tokens = settings.model_max_tokens

    if provider == "mistral":
        if settings.mistral_api_key is None:
            raise ModelAdapterError("MISTRAL_API_KEY is not configured.")
        kwargs: dict[str, Any] = {
            "mistral_api_key": settings.mistral_api_key.get_secret_value(),
            "model": settings.mistral_model_id,
            "temperature": temperature,
            "timeout": timeout,
            "max_retries": 0,
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        return ChatMistralAI(**kwargs)

    if provider == "gemini":
        if settings.gemini_api_key is None:
            raise ModelAdapterError("GEMINI_API_KEY is not configured.")
        kwargs = {
            "google_api_key": settings.gemini_api_key.get_secret_value(),
            "model": settings.gemini_model_id,
            "temperature": temperature,
            "timeout": timeout,
            "max_retries": 0,
        }
        if max_tokens is not None:
            kwargs["max_output_tokens"] = max_tokens
        return ChatGoogleGenerativeAI(**kwargs)

    if provider == "openrouter":
        if settings.openrouter_api_key is None:
            raise ModelAdapterError("OPENROUTER_API_KEY is not configured.")
        kwargs = {
            "base_url": OPENROUTER_BASE_URL,
            "api_key": settings.openrouter_api_key.get_secret_value(),
            "model": settings.openrouter_model_id,
            "temperature": temperature,
            "timeout": timeout,
            "max_retries": 0,
            "use_responses_api": False,
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        return ChatOpenAI(**kwargs)

    if provider == "nvidia":
        if settings.nvidia_api_key is None:
            raise ModelAdapterError("NVIDIA_API_KEY is not configured.")
        kwargs = {
            "base_url": settings.nvidia_base_url,
            "api_key": settings.nvidia_api_key.get_secret_value(),
            "model": settings.nvidia_model_id,
            "temperature": temperature,
            "timeout": timeout,
            "max_retries": 0,
            "use_responses_api": False,
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        return ChatOpenAI(**kwargs)

    raise ModelAdapterError(f"Unsupported provider: {provider}")


def build_configured_providers(
    settings: FallbackModelSettings,
    *,
    temperature: float = 0.0,
    provider_factory: Callable[[ProviderName, FallbackModelSettings], Any] | None = None,
) -> list[ProviderEntry]:
    """Build ordered provider entries, skipping unconfigured providers with a warning."""
    factory = provider_factory or (
        lambda p, s: build_provider_model(p, s, temperature=temperature)
    )
    entries: list[ProviderEntry] = []

    for provider in settings.parsed_fallback_order():
        if not settings.is_provider_configured(provider):
            logger.warning(
                "Skipping unconfigured LLM provider in fallback chain",
                extra={"provider": provider},
            )
            continue
        model = factory(provider, settings)
        entries.append(
            ProviderEntry(
                provider=provider,
                model_id=settings.get_model_id(provider),
                model=model,
            )
        )

    if not entries:
        raise ModelAdapterError(
            "Zero LLM providers are configured. Set at least one of "
            "MISTRAL_API_KEY, GEMINI_API_KEY, OPENROUTER_API_KEY, or NVIDIA_API_KEY."
        )

    return entries
