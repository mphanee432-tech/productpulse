"""Normalized Pydantic schemas for LLM gateway responses, tracking, and usage."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ModelInfo(BaseModel):
    """Normalized model entry returned by GET /v1/models."""

    id: str
    owned_by: str | None = None
    object: str | None = None
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


class GatewayHealthResult(BaseModel):
    """Connectivity and model-availability check result."""

    ok: bool
    gateway: str
    base_url: str
    status_code: int | None = None
    latency_ms: float
    model_count: int = 0
    configured_model: str
    configured_model_available: bool = False
    error: str | None = None


class TokenUsage(BaseModel):
    """Normalized token usage reported by the gateway/provider."""

    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None

    def add(self, other: TokenUsage) -> TokenUsage:
        """Aggregate token usage across multiple LLM calls."""
        def _sum(a: int | None, b: int | None) -> int | None:
            if a is None and b is None:
                return None
            return (a or 0) + (b or 0)

        return TokenUsage(
            prompt_tokens=_sum(self.prompt_tokens, other.prompt_tokens),
            completion_tokens=_sum(self.completion_tokens, other.completion_tokens),
            total_tokens=_sum(self.total_tokens, other.total_tokens),
        )


class ProviderMetadata(BaseModel):
    """Tracks requested vs. actual served model and upstream routing metadata."""

    configured_gateway: str
    requested_model: str
    actual_model: str | None = None
    routed_via: str | None = None
    provider_name: str | None = None
    response_id: str | None = None
    finish_reason: str | None = None
    raw_headers: dict[str, str] = Field(default_factory=dict)


class UsageRecord(BaseModel):
    """Audit/usage record matching ProductPulse's model_calls / usage_ledger contract."""

    operation: str
    timestamp_utc: str
    gateway: str
    requested_model: str
    actual_model: str | None = None
    routed_via: str | None = None
    status: Literal["success", "error", "incomplete"]
    latency_ms: float
    attempts: int
    usage: TokenUsage = Field(default_factory=TokenUsage)
    error_code: str | None = None


class LLMTextResponse(BaseModel):
    """Normalized non-streaming chat completion result."""

    content: str
    finish_reason: str | None = None
    completed: bool
    provider: ProviderMetadata
    usage: TokenUsage
    latency_ms: float
    attempts: int


class LLMStructuredResponse[T: BaseModel](BaseModel):
    """Normalized Pydantic-validated structured output result."""

    data: T
    strategy_used: str
    finish_reason: str | None = None
    provider: ProviderMetadata
    usage: TokenUsage
    latency_ms: float
    attempts: int


class ToolCallRecord(BaseModel):
    """Auditable record of a tool invocation executed during an LLM turn."""

    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    result: Any = None


class LLMToolResponse(BaseModel):
    """Normalized tool-calling loop result."""

    content: str
    tool_calls: list[ToolCallRecord] = Field(default_factory=list)
    finish_reason: str | None = None
    provider: ProviderMetadata
    usage: TokenUsage
    latency_ms: float
    attempts: int


class LLMStreamResponse(BaseModel):
    """Normalized streaming response with explicit completion tracking."""

    content: str
    chunk_count: int
    chunks: list[str] = Field(default_factory=list)
    finish_reason: str | None = None
    stream_completed: bool
    provider: ProviderMetadata
    usage: TokenUsage
    latency_ms: float
    attempts: int
