"""Low-level OpenAI-compatible gateway client, model discovery, retry, and usage recorder."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any, TypeVar

import httpx
import openai

from app.core.config import LLMGatewaySettings
from app.core.exceptions import (
    GatewayConnectivityError,
    GatewayRateLimitError,
    GatewayTimeoutError,
    GatewayUpstreamError,
)
from app.integrations.llm.schemas import (
    GatewayHealthResult,
    ModelInfo,
    TokenUsage,
    UsageRecord,
)

R = TypeVar("R")

SAFE_TRACKING_HEADERS = frozenset(
    {
        "x-routed-via",
        "x-provider",
        "x-openrouter-provider",
        "x-model",
        "x-request-id",
        "openai-processing-ms",
        "retry-after",
        "x-ratelimit-limit-requests",
        "x-ratelimit-remaining-requests",
        "x-ratelimit-reset-requests",
    }
)


class UsageRecorder:
    """Thread-safe in-memory recorder for LLM call metadata and token usage."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._records: list[UsageRecord] = []

    def record(
        self,
        *,
        operation: str,
        gateway: str,
        requested_model: str,
        actual_model: str | None,
        routed_via: str | None,
        status: str,
        latency_ms: float,
        attempts: int,
        usage: TokenUsage | None = None,
        error_code: str | None = None,
    ) -> UsageRecord:
        entry = UsageRecord(
            operation=operation,
            timestamp_utc=datetime.now(UTC).isoformat(),
            gateway=gateway,
            requested_model=requested_model,
            actual_model=actual_model,
            routed_via=routed_via,
            status=status,  # type: ignore[arg-type]
            latency_ms=round(latency_ms, 2),
            attempts=attempts,
            usage=usage or TokenUsage(),
            error_code=error_code,
        )
        with self._lock:
            self._records.append(entry)
        return entry

    @property
    def records(self) -> list[UsageRecord]:
        with self._lock:
            return list(self._records)

    def clear(self) -> None:
        with self._lock:
            self._records.clear()

    def summary(self) -> dict[str, Any]:
        with self._lock:
            recs = list(self._records)
        total_prompt = sum(r.usage.prompt_tokens or 0 for r in recs)
        total_completion = sum(r.usage.completion_tokens or 0 for r in recs)
        total_tokens = sum(r.usage.total_tokens or 0 for r in recs)
        return {
            "total_calls": len(recs),
            "success_calls": sum(1 for r in recs if r.status == "success"),
            "error_calls": sum(1 for r in recs if r.status == "error"),
            "incomplete_calls": sum(1 for r in recs if r.status == "incomplete"),
            "prompt_tokens": total_prompt,
            "completion_tokens": total_completion,
            "total_tokens": total_tokens,
            "actual_models_seen": sorted({r.actual_model for r in recs if r.actual_model}),
            "routed_via_seen": sorted({r.routed_via for r in recs if r.routed_via}),
        }


class HeaderCaptureHook:
    """Captures safe gateway routing/rate-limit headers from httpx responses."""

    def __init__(self) -> None:
        self._local = threading.local()

    def reset(self) -> None:
        self._local.headers = {}

    def on_response(self, response: httpx.Response) -> None:
        captured: dict[str, str] = {}
        for key, value in response.headers.items():
            lower_key = key.lower()
            if lower_key in SAFE_TRACKING_HEADERS or lower_key.startswith("x-freellmapi-") or lower_key.startswith("x-openrouter-"):
                captured[lower_key] = value
        self._local.headers = captured

    @property
    def last_headers(self) -> dict[str, str]:
        return dict(getattr(self._local, "headers", {}))


def _parse_retry_after(headers: Mapping[str, str] | None) -> float | None:
    if not headers:
        return None
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if raw is None:
        return None
    try:
        value = float(str(raw).strip())
        return max(0.0, value)
    except ValueError:
        return None


class GatewayClient:
    """Handles gateway connectivity, /v1/models discovery, and bounded retries."""

    def __init__(
        self,
        settings: LLMGatewaySettings,
        *,
        http_client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings
        self.header_hook = HeaderCaptureHook()
        self._sleep_fn = sleep_fn
        self._owns_client = http_client is None
        if http_client is not None:
            self.http_client = http_client
            existing = list(self.http_client.event_hooks.get("response", []))
            if self.header_hook.on_response not in existing:
                existing.append(self.header_hook.on_response)
                self.http_client.event_hooks["response"] = existing
        else:
            self.http_client = httpx.Client(
                timeout=httpx.Timeout(settings.llm_timeout_seconds),
                event_hooks={"response": [self.header_hook.on_response]},
            )

    def close(self) -> None:
        if self._owns_client:
            self.http_client.close()

    def _auth_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.settings.llm_api_key.get_secret_value()}",
            "Accept": "application/json",
        }

    def execute_with_retry(
        self,
        fn: Callable[[], R],
        *,
        operation: str,
    ) -> tuple[R, int]:
        """Execute an LLM/gateway operation with bounded retries on HTTP 429 only.

        Never performs automatic paid fallback or exceeds configured retry bounds.
        """
        max_attempts = 1 + self.settings.llm_max_retries
        last_rate_limit_error: GatewayRateLimitError | None = None

        for attempt in range(1, max_attempts + 1):
            self.header_hook.reset()
            try:
                return fn(), attempt
            except (httpx.TimeoutException, openai.APITimeoutError) as exc:
                raise GatewayTimeoutError(
                    f"{operation} timed out after {self.settings.llm_timeout_seconds}s "
                    f"(gateway={self.settings.llm_provider}, attempt={attempt})."
                ) from exc
            except openai.RateLimitError as exc:
                resp_headers = exc.response.headers if getattr(exc, "response", None) is not None else None
                retry_after = _parse_retry_after(resp_headers) or _parse_retry_after(self.header_hook.last_headers)
                last_rate_limit_error = GatewayRateLimitError(
                    f"{operation} rate-limited (HTTP 429) on gateway={self.settings.llm_provider} "
                    f"after {attempt} attempt(s).",
                    retry_after_seconds=retry_after,
                    attempts=attempt,
                )
                if attempt >= max_attempts:
                    raise last_rate_limit_error from exc
                delay = self._compute_backoff(attempt, retry_after)
                if delay > 0:
                    self._sleep_fn(delay)
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status == 429:
                    retry_after = _parse_retry_after(exc.response.headers)
                    last_rate_limit_error = GatewayRateLimitError(
                        f"{operation} rate-limited (HTTP 429) on gateway={self.settings.llm_provider} "
                        f"after {attempt} attempt(s).",
                        retry_after_seconds=retry_after,
                        attempts=attempt,
                    )
                    if attempt >= max_attempts:
                        raise last_rate_limit_error from exc
                    delay = self._compute_backoff(attempt, retry_after)
                    if delay > 0:
                        self._sleep_fn(delay)
                else:
                    raise GatewayUpstreamError(
                        f"{operation} failed with HTTP {status} on gateway={self.settings.llm_provider}.",
                        status_code=status,
                        retryable=status >= 500,
                    ) from exc
            except (httpx.ConnectError, openai.APIConnectionError) as exc:
                raise GatewayConnectivityError(
                    f"Could not connect to {self.settings.llm_provider} at {self.settings.llm_base_url}."
                ) from exc
            except openai.APIStatusError as exc:
                api_status: int | None = getattr(exc, "status_code", None)
                detail = str(getattr(exc, "message", "") or "").strip()
                suffix = f" ({detail[:300]})" if detail else ""
                raise GatewayUpstreamError(
                    f"{operation} failed with API status {api_status} on gateway={self.settings.llm_provider}{suffix}.",
                    status_code=api_status,
                    retryable=bool(api_status and api_status >= 500),
                ) from exc

        assert last_rate_limit_error is not None
        raise last_rate_limit_error

    def _compute_backoff(self, attempt: int, retry_after: float | None) -> float:
        base = self.settings.llm_retry_base_delay_seconds * (2 ** (attempt - 1))
        chosen = retry_after if retry_after is not None else base
        return min(chosen, self.settings.llm_retry_max_delay_seconds)

    def discover_models(self) -> list[ModelInfo]:
        """Fetch available models from GET /v1/models."""
        url = f"{self.settings.llm_base_url}/models"

        def _fetch() -> httpx.Response:
            response = self.http_client.get(url, headers=self._auth_headers())
            response.raise_for_status()
            return response

        response, _ = self.execute_with_retry(_fetch, operation="discover_models")
        payload = response.json()
        raw_models = payload.get("data", []) if isinstance(payload, dict) else []
        models: list[ModelInfo] = []
        for item in raw_models:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            models.append(
                ModelInfo(
                    id=str(item["id"]),
                    owned_by=item.get("owned_by"),
                    object=item.get("object"),
                    raw_metadata={k: v for k, v in item.items() if k not in {"id", "owned_by", "object"}},
                )
            )
        return models

    def check_connectivity(self) -> GatewayHealthResult:
        """Verify gateway reachability, auth, and configured model presence."""
        start = time.perf_counter()
        try:
            models = self.discover_models()
            latency_ms = (time.perf_counter() - start) * 1000.0
            model_ids = {m.id for m in models}
            return GatewayHealthResult(
                ok=True,
                gateway=self.settings.llm_provider,
                base_url=self.settings.llm_base_url,
                status_code=200,
                latency_ms=round(latency_ms, 2),
                model_count=len(models),
                configured_model=self.settings.llm_model,
                configured_model_available=self.settings.llm_model in model_ids,
            )
        except Exception as exc:
            latency_ms = (time.perf_counter() - start) * 1000.0
            status_code = getattr(exc, "status_code", None)
            return GatewayHealthResult(
                ok=False,
                gateway=self.settings.llm_provider,
                base_url=self.settings.llm_base_url,
                status_code=status_code,
                latency_ms=round(latency_ms, 2),
                model_count=0,
                configured_model=self.settings.llm_model,
                configured_model_available=False,
                error=str(exc),
            )
