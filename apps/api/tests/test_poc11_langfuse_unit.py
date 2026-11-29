"""Offline unit tests for POC-11 (Langfuse Observability, Fail-Open & Secret Redaction)."""

from __future__ import annotations

from typing import Any

from app.observability.langfuse_tracer import (
    LangfuseSettings,
    LangfuseTracer,
    redact_sensitive_payload,
)
from app.tools.contracts import ExecutionTraceSummary, LlmCallsTrace, ToolCallTrace


class TestPoc11LangfuseObservability:
    """Verify deterministic secret/PII redaction and fail-open LangfuseTracer behavior."""

    def test_redact_sensitive_payload_masks_tokens_keys_and_db_urls(self) -> None:
        raw = {
            "workspace_id": "00000000-0000-4000-8000-000000000001",
            "Authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.supersecret.sig",
            "api_key": "AIzaSySecretKey123",
            "nested": {
                "database_url": "postgresql://postgres:TopSecretPw@aws-1.pooler.supabase.com:5432/postgres",
                "note": "Bearer another-secret-token and postgresql://user:pw123@host:5432/db",
                "safe_metric": 6.17,
            },
            "password": "my-password",
        }
        cleaned = redact_sensitive_payload(raw)
        serialized = str(cleaned)

        assert cleaned["workspace_id"] == "00000000-0000-4000-8000-000000000001"
        assert cleaned["nested"]["safe_metric"] == 6.17
        assert "eyJhbGciOiJIUzI1NiJ9" not in serialized
        assert "AIzaSySecretKey123" not in serialized
        assert "TopSecretPw" not in serialized
        assert "another-secret-token" not in serialized
        assert "pw123" not in serialized
        assert "my-password" not in serialized

    def test_tracer_is_noop_when_keys_unset(self) -> None:
        settings = LangfuseSettings(
            _env_file=None,  # type: ignore[call-arg]
            LANGFUSE_PUBLIC_KEY=None,
            LANGFUSE_SECRET_KEY=None,
        )
        tracer = LangfuseTracer(settings=settings)
        assert tracer.enabled is False

        # Must execute cleanly with zero errors
        tracer.record_investigation(
            investigation_id="inv-1",
            workspace_id="ws-1",
            query="Why did churn rise?",
            execution_trace=ExecutionTraceSummary(
                tools_called=[
                    ToolCallTrace(tool_name="get_monthly_churn", status="ok", latency_ms=4.1)
                ],
                llm_calls=LlmCallsTrace(count=2, provider="gemini", actual_model="gemini-3.5-flash-lite"),
                total_latency_ms=120.5,
            ),
        )

    def test_tracer_is_fail_open_when_sdk_raises_and_exports_redacted_metadata(self) -> None:
        settings = LangfuseSettings(
            _env_file=None,  # type: ignore[call-arg]
            LANGFUSE_PUBLIC_KEY="pk-lf-test",
            LANGFUSE_SECRET_KEY="sk-lf-test",
        )

        # 1. Failing client must NEVER raise out of record_investigation
        class _BrokenClient:
            def start_as_current_observation(self, *args: Any, **kwargs: Any) -> Any:
                raise RuntimeError("Langfuse network unreachable")

            def flush(self) -> None:
                raise RuntimeError("Flush failed")

        broken_tracer = LangfuseTracer(settings=settings, client=_BrokenClient())
        assert broken_tracer.enabled is True
        broken_tracer.record_investigation(
            investigation_id="inv-fail-open",
            workspace_id="ws-1",
            query="Why did churn rise?",
            execution_trace=ExecutionTraceSummary(),
        )

        # 2. Healthy client receives sanitized metadata with zero leaked secrets
        captured: list[dict[str, Any]] = []

        class _FakeSpan:
            def __enter__(self) -> _FakeSpan:
                return self

            def __exit__(self, *_args: Any) -> None:
                return None

            def update(self, **kwargs: Any) -> None:
                captured.append(kwargs)

        class _HealthyClient:
            def start_as_current_observation(self, *args: Any, **kwargs: Any) -> _FakeSpan:
                captured.append(kwargs)
                return _FakeSpan()

            def flush(self) -> None:
                captured.append({"flushed": True})

        healthy_tracer = LangfuseTracer(settings=settings, client=_HealthyClient())
        healthy_tracer.record_investigation(
            investigation_id="inv-ok",
            workspace_id="ws-1",
            query="Why did churn rise?",
            execution_trace=ExecutionTraceSummary(
                tools_called=[
                    ToolCallTrace(tool_name="get_monthly_churn", status="ok", latency_ms=3.5)
                ],
                llm_calls=LlmCallsTrace(count=2, provider="gemini", actual_model="gemini-3.5-flash-lite"),
                total_latency_ms=88.0,
            ),
            extra_metadata={"Authorization": "Bearer secret-jwt-value"},
        )
        assert any(item.get("flushed") is True for item in captured)
        assert "secret-jwt-value" not in str(captured)
