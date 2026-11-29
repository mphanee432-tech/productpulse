"""POC-11: Fail-open Langfuse observability tracer with deterministic secret/PII redaction.

Implements System Design Part 15 and NFR-20 / NFR-23:
- Zero-overhead no-op when `LANGFUSE_PUBLIC_KEY` or `LANGFUSE_SECRET_KEY` is unset.
- Deterministic redaction of Authorization headers, Bearer tokens, API keys, passwords,
  and PostgreSQL connection credentials before any payload leaves the process.
- Strictly fail-open: SDK/network errors are caught, logged safely, and NEVER fail an investigation.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from langfuse import Langfuse
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.tools.contracts import ExecutionTraceSummary

logger = logging.getLogger(__name__)

DEFAULT_API_DIR = Path(__file__).resolve().parents[2]
DEFAULT_ENV_FILE = DEFAULT_API_DIR / ".env"
_USE_DEFAULT_ENV_FILE: Any = object()

_REDACTED = "[REDACTED]"
_SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    "authorization",
    "bearer",
    "api_key",
    "apikey",
    "secret",
    "password",
    "token",
    "database_url",
    "checkpoint_database_url",
)
_BEARER_RE = re.compile(r"Bearer\s+[A-Za-z0-9._\-+/=]+", re.IGNORECASE)
_PG_URL_RE = re.compile(r"postgres(?:ql)?(?:\+\w+)?://[^\s\"']+", re.IGNORECASE)


def _has_real_key(secret: SecretStr | None) -> bool:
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


def _redact_string(value: str) -> str:
    masked = _BEARER_RE.sub(f"Bearer {_REDACTED}", value)
    masked = _PG_URL_RE.sub(f"postgresql://{_REDACTED}", masked)
    return masked


def redact_sensitive_payload(data: Any) -> Any:
    """Recursively mask sensitive keys, Bearer tokens, API keys, and DB URLs (NFR-23)."""
    if isinstance(data, dict):
        sanitized: dict[str, Any] = {}
        for key, val in data.items():
            key_str = str(key)
            key_lower = key_str.lower()
            if any(tok in key_lower for tok in _SENSITIVE_KEY_TOKENS):
                sanitized[key_str] = _REDACTED
            else:
                sanitized[key_str] = redact_sensitive_payload(val)
        return sanitized
    if isinstance(data, list):
        return [redact_sensitive_payload(item) for item in data]
    if isinstance(data, tuple):
        return [redact_sensitive_payload(item) for item in data]
    if isinstance(data, str):
        return _redact_string(data)
    return data


class LangfuseSettings(BaseSettings):
    """Optional Langfuse observability settings (disabled cleanly when keys are unset)."""

    model_config = SettingsConfigDict(
        env_file=str(DEFAULT_ENV_FILE),
        env_file_encoding="utf-8-sig",
        extra="ignore",
        populate_by_name=True,
    )

    langfuse_public_key: SecretStr | None = Field(default=None, alias="LANGFUSE_PUBLIC_KEY")
    langfuse_secret_key: SecretStr | None = Field(default=None, alias="LANGFUSE_SECRET_KEY")
    langfuse_host: str = Field(default="https://cloud.langfuse.com", alias="LANGFUSE_HOST")

    def is_configured(self) -> bool:
        return _has_real_key(self.langfuse_public_key) and _has_real_key(self.langfuse_secret_key)


def load_langfuse_settings(
    *,
    env_file: str | Path | None = _USE_DEFAULT_ENV_FILE,
    overrides: dict[str, Any] | None = None,
) -> LangfuseSettings:
    """Load optional Langfuse settings without ever raising on missing keys."""
    kwargs: dict[str, Any] = {}
    if env_file is not _USE_DEFAULT_ENV_FILE:
        kwargs["_env_file"] = str(env_file) if env_file is not None else None
    if overrides:
        kwargs.update(overrides)
    return LangfuseSettings(**kwargs)


class LangfuseTracer:
    """Fail-open Langfuse tracer recording correlation-ID-linked investigation spans."""

    def __init__(
        self,
        settings: LangfuseSettings | None = None,
        *,
        client: Any | None = None,
    ) -> None:
        self._settings = settings or load_langfuse_settings()
        self._client: Any | None = None
        self._enabled = False

        if client is not None:
            self._client = client
            self._enabled = True
        elif self._settings.is_configured():
            assert self._settings.langfuse_public_key is not None
            assert self._settings.langfuse_secret_key is not None
            try:
                self._client = Langfuse(
                    public_key=self._settings.langfuse_public_key.get_secret_value().strip(),
                    secret_key=self._settings.langfuse_secret_key.get_secret_value().strip(),
                    host=self._settings.langfuse_host.strip(),
                )
                self._enabled = True
            except Exception as exc:
                logger.warning(
                    "Langfuse client initialization failed (fail-open): %s",
                    type(exc).__name__,
                )
                self._client = None
                self._enabled = False

    @property
    def enabled(self) -> bool:
        return self._enabled

    def record_investigation(
        self,
        *,
        investigation_id: str,
        workspace_id: str,
        query: str,
        execution_trace: ExecutionTraceSummary,
        extra_metadata: dict[str, Any] | None = None,
    ) -> None:
        """Export sanitized investigation trace & tool spans to Langfuse (strictly fail-open)."""
        if not self._enabled or self._client is None:
            return

        base_metadata: dict[str, Any] = {
            "investigation_id": investigation_id,
            "workspace_id": workspace_id,
            "execution_mode": execution_trace.execution_mode,
            "outcome": execution_trace.outcome,
            "loop_exit_reason": execution_trace.loop_exit_reason,
            "synthesis_retries": execution_trace.synthesis_retries,
            "total_latency_ms": execution_trace.total_latency_ms,
            "llm_calls": execution_trace.llm_calls.model_dump(),
            "frozen_nodes_reused": execution_trace.frozen_nodes_reused,
        }
        if extra_metadata:
            base_metadata.update(extra_metadata)

        safe_metadata = redact_sensitive_payload(base_metadata)
        safe_input = redact_sensitive_payload({"query": query, "workspace_id": workspace_id})
        safe_tools = redact_sensitive_payload(
            [tool.model_dump() for tool in execution_trace.tools_called]
        )

        try:
            with self._client.start_as_current_observation(
                name="productpulse.v0.investigation",
                as_type="span",
                input=safe_input,
                metadata=safe_metadata,
            ) as root_span:
                for tool_item in safe_tools:
                    with self._client.start_as_current_observation(
                        name=f"tool.{tool_item.get('tool_name', 'unknown')}",
                        as_type="span",
                        metadata=tool_item,
                    ):
                        pass
                if hasattr(root_span, "update"):
                    root_span.update(
                        output={
                            "outcome": execution_trace.outcome,
                            "loop_exit_reason": execution_trace.loop_exit_reason,
                            "tools_count": len(safe_tools),
                        }
                    )
            if hasattr(self._client, "flush"):
                self._client.flush()
        except Exception as exc:
            logger.warning(
                "Langfuse trace export failed for investigation %s (fail-open): %s",
                investigation_id,
                type(exc).__name__,
            )
