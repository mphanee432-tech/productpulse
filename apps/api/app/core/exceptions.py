"""Typed exceptions for the ProductPulse LLM gateway and model adapter."""

from __future__ import annotations


class ProductPulseLLMError(Exception):
    """Base exception for all LLM gateway and adapter failures."""

    code: str = "LLM_ERROR"
    retryable: bool = False

    def __init__(self, message: str, *, retryable: bool | None = None) -> None:
        super().__init__(message)
        if retryable is not None:
            self.retryable = retryable


class GatewayConfigError(ProductPulseLLMError):
    """Raised when environment gateway configuration is missing or unsafe."""

    code = "GATEWAY_CONFIG_INVALID"
    retryable = False


class GatewayConnectivityError(ProductPulseLLMError):
    """Raised when the configured LLM gateway cannot be reached."""

    code = "GATEWAY_UNREACHABLE"
    retryable = True


class GatewayTimeoutError(ProductPulseLLMError):
    """Raised when an LLM gateway request exceeds the configured timeout."""

    code = "MODEL_TIMEOUT"
    retryable = True


class GatewayRateLimitError(ProductPulseLLMError):
    """Raised when the gateway returns HTTP 429 and retries are exhausted."""

    code = "MODEL_RATE_LIMITED"
    retryable = True

    def __init__(
        self,
        message: str,
        *,
        retry_after_seconds: float | None = None,
        attempts: int = 1,
    ) -> None:
        super().__init__(message, retryable=True)
        self.retry_after_seconds = retry_after_seconds
        self.attempts = attempts


class GatewayUpstreamError(ProductPulseLLMError):
    """Raised when the gateway returns an unexpected HTTP/API error."""

    code = "MODEL_UPSTREAM_ERROR"

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message, retryable=retryable)
        self.status_code = status_code


class IncompleteGenerationError(ProductPulseLLMError):
    """Raised when a model response or stream terminates incompletely."""

    code = "MODEL_GENERATION_INCOMPLETE"
    retryable = True

    def __init__(
        self,
        message: str,
        *,
        finish_reason: str | None = None,
        stream_completed: bool = False,
    ) -> None:
        super().__init__(message, retryable=True)
        self.finish_reason = finish_reason
        self.stream_completed = stream_completed


class StructuredOutputError(ProductPulseLLMError):
    """Raised when a model output fails Pydantic schema validation."""

    code = "STRUCTURED_OUTPUT_INVALID"
    retryable = False


class ModelAdapterError(ProductPulseLLMError):
    """Base exception for the multi-provider Internal Model Adapter."""

    code = "MODEL_ADAPTER_ERROR"
    retryable = False


class IncompleteModelResponseError(ModelAdapterError):
    """Raised when a provider returns empty or truncated output (e.g. finish_reason='length')."""

    code = "MODEL_GENERATION_INCOMPLETE"
    retryable = True

    def __init__(
        self,
        message: str,
        *,
        provider: str | None = None,
        finish_reason: str | None = None,
    ) -> None:
        super().__init__(message, retryable=True)
        self.provider = provider
        self.finish_reason = finish_reason


class AllProvidersFailedError(ModelAdapterError):
    """Raised when every configured provider in the fallback chain fails."""

    code = "ALL_PROVIDERS_FAILED"
    retryable = False

    def __init__(
        self,
        message: str,
        *,
        attempts: list[dict[str, object]] | None = None,
    ) -> None:
        super().__init__(message, retryable=False)
        self.attempts = attempts or []

