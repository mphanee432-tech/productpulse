"""Shared internal LLM gateway and model adapter package."""

from app.integrations.llm.adapter import ModelAdapter
from app.integrations.llm.fallback_adapter import (
    ExecutionMetadata,
    FallbackModelAdapter,
    MultiProviderModelAdapter,
)
from app.integrations.llm.fallback_config import (
    APPROVED_OPENROUTER_MODEL,
    DEFAULT_NVIDIA_MODEL,
    NVIDIA_BASE_URL,
    FallbackModelSettings,
    load_fallback_settings,
)
from app.integrations.llm.gateway import GatewayClient, UsageRecorder
from app.integrations.llm.providers import RETRYABLE_EXCEPTIONS, ProviderEntry
from app.integrations.llm.schemas import (
    GatewayHealthResult,
    LLMStreamResponse,
    LLMStructuredResponse,
    LLMTextResponse,
    LLMToolResponse,
    ModelInfo,
    ProviderMetadata,
    TokenUsage,
    ToolCallRecord,
    UsageRecord,
)

__all__ = [
    "APPROVED_OPENROUTER_MODEL",
    "DEFAULT_NVIDIA_MODEL",
    "ExecutionMetadata",
    "FallbackModelAdapter",
    "FallbackModelSettings",
    "GatewayClient",
    "GatewayHealthResult",
    "LLMStreamResponse",
    "LLMStructuredResponse",
    "LLMTextResponse",
    "LLMToolResponse",
    "ModelAdapter",
    "ModelInfo",
    "MultiProviderModelAdapter",
    "NVIDIA_BASE_URL",
    "ProviderEntry",
    "ProviderMetadata",
    "RETRYABLE_EXCEPTIONS",
    "TokenUsage",
    "ToolCallRecord",
    "UsageRecord",
    "UsageRecorder",
    "load_fallback_settings",
]
