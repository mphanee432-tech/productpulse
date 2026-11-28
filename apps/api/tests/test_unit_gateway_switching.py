"""Offline deterministic tests for gateway config, safe switching, retries, and tracking.

Covers POC items:
  1. Environment-based gateway configuration
  8. Incomplete stream/response rejection (guardrail)
  9. Timeout and rate-limit (HTTP 429) handling
 10. Actual model and provider tracking
 11. Token usage recording
 12. Safe switching between FreeLLMAPI and OpenRouter (zero code changes, no paid calls)
"""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from app.core.config import load_gateway_settings
from app.core.exceptions import (
    GatewayConfigError,
    GatewayRateLimitError,
    GatewayTimeoutError,
    IncompleteGenerationError,
)
from app.integrations.llm.adapter import ModelAdapter


def _make_settings(overrides: dict[str, object]):
    # Pass a nonexistent env_file so unit tests are 100% isolated from apps/api/.env
    return load_gateway_settings(env_file="__nonexistent_unit_test__.env", overrides=overrides)


def _chat_completion_payload(
    *,
    content: str = "Synthetic churn insight.",
    model: str = "upstream-served-model-v1",
    finish_reason: str = "stop",
    prompt_tokens: int = 42,
    completion_tokens: int = 18,
) -> dict[str, object]:
    return {
        "id": "chatcmpl-syn-001",
        "object": "chat.completion",
        "created": 1764150000,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish_reason,
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


class TestEnvironmentConfigAndSafeSwitching:
    """Validates POC #1 and #12: env-driven config and fail-closed switching."""

    def test_local_development_freellmapi_config_valid(self) -> None:
        settings = _make_settings(
            {
                "APP_ENV": "development",
                "LLM_PROVIDER": "freellmapi",
                "LLM_BASE_URL": "http://127.0.0.1:31415/v1",
                "LLM_API_KEY": "synthetic-local-key",
                "LLM_MODEL": "synthetic-local-model",
            }
        )
        summary = settings.safe_summary()
        assert summary["app_env"] == "development"
        assert summary["llm_provider"] == "freellmapi"
        assert summary["llm_base_url"] == "http://127.0.0.1:31415/v1"
        assert summary["llm_allow_paid_fallback"] is False
        assert "synthetic-local-key" not in json.dumps(summary)

    def test_production_openrouter_config_valid(self) -> None:
        settings = _make_settings(
            {
                "APP_ENV": "production",
                "LLM_PROVIDER": "openrouter",
                "LLM_BASE_URL": "https://openrouter.ai/api/v1",
                "LLM_API_KEY": "synthetic-openrouter-key",
                "LLM_MODEL": "synthetic-openrouter-model",
            }
        )
        assert settings.app_env == "production"
        assert settings.llm_provider == "openrouter"
        assert settings.llm_base_url == "https://openrouter.ai/api/v1"

    def test_blocks_freellmapi_in_production(self) -> None:
        with pytest.raises(GatewayConfigError, match="prohibited when APP_ENV=production"):
            _make_settings(
                {
                    "APP_ENV": "production",
                    "LLM_PROVIDER": "freellmapi",
                    "LLM_BASE_URL": "http://127.0.0.1:31415/v1",
                    "LLM_API_KEY": "synthetic-local-key",
                    "LLM_MODEL": "synthetic-local-model",
                }
            )

    @pytest.mark.parametrize(
        "bad_url",
        [
            "http://0.0.0.0:31415/v1",
            "http://192.168.1.50:31415/v1",
            "https://public-gateway.example.com/v1",
        ],
    )
    def test_blocks_non_loopback_freellmapi_url(self, bad_url: str) -> None:
        with pytest.raises(GatewayConfigError, match="loopback"):
            _make_settings(
                {
                    "APP_ENV": "development",
                    "LLM_PROVIDER": "freellmapi",
                    "LLM_BASE_URL": bad_url,
                    "LLM_API_KEY": "synthetic-local-key",
                    "LLM_MODEL": "synthetic-local-model",
                }
            )

    def test_blocks_insecure_http_openrouter_url(self) -> None:
        with pytest.raises(GatewayConfigError, match="must use https"):
            _make_settings(
                {
                    "APP_ENV": "production",
                    "LLM_PROVIDER": "openrouter",
                    "LLM_BASE_URL": "http://openrouter.ai/api/v1",
                    "LLM_API_KEY": "synthetic-openrouter-key",
                    "LLM_MODEL": "synthetic-openrouter-model",
                }
            )

    def test_blocks_paid_fallback_flag(self) -> None:
        with pytest.raises(GatewayConfigError):
            _make_settings(
                {
                    "APP_ENV": "development",
                    "LLM_PROVIDER": "freellmapi",
                    "LLM_BASE_URL": "http://127.0.0.1:31415/v1",
                    "LLM_API_KEY": "synthetic-local-key",
                    "LLM_MODEL": "synthetic-local-model",
                    "LLM_ALLOW_PAID_FALLBACK": True,
                }
            )

    def test_blocks_missing_credentials_or_model(self) -> None:
        with pytest.raises(GatewayConfigError):
            _make_settings(
                {
                    "APP_ENV": "development",
                    "LLM_PROVIDER": "freellmapi",
                    "LLM_BASE_URL": "http://127.0.0.1:31415/v1",
                    "LLM_API_KEY": "   ",
                    "LLM_MODEL": "synthetic-model",
                }
            )

    @respx.mock
    def test_same_adapter_switches_between_freellmapi_and_openrouter(self) -> None:
        """Verifies zero-code-change switching between FreeLLMAPI and OpenRouter via mocked HTTP."""
        local_route = respx.post("http://127.0.0.1:31415/v1/chat/completions").mock(
            return_value=httpx.Response(
                200,
                json=_chat_completion_payload(
                    content="Local response", model="local-actual-model"
                ),
                headers={"x-routed-via": "groq"},
            )
        )
        prod_route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
            return_value=httpx.Response(
                200,
                json=_chat_completion_payload(
                    content="Prod response", model="openrouter-actual-model"
                ),
                headers={"x-openrouter-provider": "google-ai-studio"},
            )
        )

        local_adapter = ModelAdapter(
            _make_settings(
                {
                    "APP_ENV": "development",
                    "LLM_PROVIDER": "freellmapi",
                    "LLM_BASE_URL": "http://127.0.0.1:31415/v1",
                    "LLM_API_KEY": "synthetic-local-key",
                    "LLM_MODEL": "synthetic-local-model",
                }
            )
        )
        prod_adapter = ModelAdapter(
            _make_settings(
                {
                    "APP_ENV": "production",
                    "LLM_PROVIDER": "openrouter",
                    "LLM_BASE_URL": "https://openrouter.ai/api/v1",
                    "LLM_API_KEY": "synthetic-openrouter-key",
                    "LLM_MODEL": "synthetic-openrouter-model",
                }
            )
        )

        try:
            local_resp = local_adapter.invoke_text("Synthetic prompt")
            prod_resp = prod_adapter.invoke_text("Synthetic prompt")
        finally:
            local_adapter.close()
            prod_adapter.close()

        assert local_route.called and prod_route.called
        assert local_resp.provider.configured_gateway == "freellmapi"
        assert local_resp.provider.actual_model == "local-actual-model"
        assert local_resp.provider.routed_via == "groq"
        assert prod_resp.provider.configured_gateway == "openrouter"
        assert prod_resp.provider.actual_model == "openrouter-actual-model"
        assert prod_resp.provider.routed_via == "google-ai-studio"


class TestReliabilityAndUsageTracking:
    """Validates POC #9 (timeout & 429), #10 (tracking), #11 (usage), and incomplete-output rejection."""

    @respx.mock
    def test_rate_limit_429_retries_bounded_and_succeeds(self) -> None:
        sleeps: list[float] = []
        route = respx.post("http://127.0.0.1:31415/v1/chat/completions").mock(
            side_effect=[
                httpx.Response(
                    429,
                    json={"error": {"message": "Rate limited"}},
                    headers={"Retry-After": "2"},
                ),
                httpx.Response(
                    200,
                    json=_chat_completion_payload(
                        content="Recovered after 429",
                        model="actual-model-after-retry",
                        prompt_tokens=30,
                        completion_tokens=15,
                    ),
                    headers={"x-routed-via": "cerebras"},
                ),
            ]
        )

        adapter = ModelAdapter(
            _make_settings(
                {
                    "APP_ENV": "development",
                    "LLM_PROVIDER": "freellmapi",
                    "LLM_BASE_URL": "http://127.0.0.1:31415/v1",
                    "LLM_API_KEY": "synthetic-local-key",
                    "LLM_MODEL": "synthetic-local-model",
                    "LLM_MAX_RETRIES": 1,
                    "LLM_RETRY_MAX_DELAY_SECONDS": 5.0,
                }
            ),
            sleep_fn=sleeps.append,
        )
        try:
            resp = adapter.invoke_text("Synthetic prompt")
            summary = adapter.usage_recorder.summary()
        finally:
            adapter.close()

        assert route.call_count == 2
        assert sleeps == [2.0]
        assert resp.attempts == 2
        assert resp.provider.routed_via == "cerebras"
        assert resp.provider.actual_model == "actual-model-after-retry"
        assert resp.usage.total_tokens == 45
        assert summary["total_calls"] == 1
        assert summary["total_tokens"] == 45

    @respx.mock
    def test_rate_limit_429_exhausted_raises_typed_error_without_paid_fallback(self) -> None:
        sleeps: list[float] = []
        route = respx.post("http://127.0.0.1:31415/v1/chat/completions").mock(
            return_value=httpx.Response(
                429,
                json={"error": {"message": "Quota exhausted"}},
                headers={"Retry-After": "30"},
            )
        )

        adapter = ModelAdapter(
            _make_settings(
                {
                    "APP_ENV": "development",
                    "LLM_PROVIDER": "freellmapi",
                    "LLM_BASE_URL": "http://127.0.0.1:31415/v1",
                    "LLM_API_KEY": "synthetic-local-key",
                    "LLM_MODEL": "synthetic-local-model",
                    "LLM_MAX_RETRIES": 1,
                    "LLM_RETRY_MAX_DELAY_SECONDS": 5.0,
                }
            ),
            sleep_fn=sleeps.append,
        )
        try:
            with pytest.raises(GatewayRateLimitError) as exc_info:
                adapter.invoke_text("Synthetic prompt")
            records = adapter.usage_recorder.records
        finally:
            adapter.close()

        assert route.call_count == 2
        # Retry-After=30s must be capped to LLM_RETRY_MAX_DELAY_SECONDS=5.0s
        assert sleeps == [5.0]
        assert exc_info.value.attempts == 2
        assert records[-1].status == "error"
        assert records[-1].error_code == "MODEL_RATE_LIMITED"

    @respx.mock
    def test_timeout_raises_typed_gateway_timeout_error(self) -> None:
        respx.post("http://127.0.0.1:31415/v1/chat/completions").mock(
            side_effect=httpx.ReadTimeout("Simulated read timeout")
        )
        adapter = ModelAdapter(
            _make_settings(
                {
                    "APP_ENV": "development",
                    "LLM_PROVIDER": "freellmapi",
                    "LLM_BASE_URL": "http://127.0.0.1:31415/v1",
                    "LLM_API_KEY": "synthetic-local-key",
                    "LLM_MODEL": "synthetic-local-model",
                    "LLM_TIMEOUT_SECONDS": 2.0,
                }
            )
        )
        try:
            with pytest.raises(GatewayTimeoutError):
                adapter.invoke_text("Synthetic prompt")
            records = adapter.usage_recorder.records
        finally:
            adapter.close()

        assert records[-1].status == "error"
        assert records[-1].error_code == "MODEL_TIMEOUT"

    @respx.mock
    def test_incomplete_finish_reason_is_rejected(self) -> None:
        respx.post("http://127.0.0.1:31415/v1/chat/completions").mock(
            return_value=httpx.Response(
                200,
                json=_chat_completion_payload(
                    content="Partial truncated output...",
                    finish_reason="other",
                ),
                headers={"x-routed-via": "google"},
            )
        )
        adapter = ModelAdapter(
            _make_settings(
                {
                    "APP_ENV": "development",
                    "LLM_PROVIDER": "freellmapi",
                    "LLM_BASE_URL": "http://127.0.0.1:31415/v1",
                    "LLM_API_KEY": "synthetic-local-key",
                    "LLM_MODEL": "synthetic-local-model",
                }
            )
        )
        try:
            with pytest.raises(IncompleteGenerationError) as exc_info:
                adapter.invoke_text("Synthetic prompt", require_complete=True)
            records = adapter.usage_recorder.records
        finally:
            adapter.close()

        assert exc_info.value.finish_reason == "other"
        assert records[-1].status == "incomplete"
