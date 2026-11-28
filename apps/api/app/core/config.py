"""Environment-specific LLM gateway configuration with fail-closed safety guards."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import Field, SecretStr, ValidationError, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.exceptions import GatewayConfigError

AppEnv = Literal["development", "test", "staging", "production"]
LLMProvider = Literal["freellmapi", "openrouter"]

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
OPENROUTER_HOST = "openrouter.ai"
DEFAULT_API_DIR = Path(__file__).resolve().parents[2]


class LLMGatewaySettings(BaseSettings):
    """Validated gateway configuration loaded strictly from environment variables.

    Credentials and model identifiers are never hardcoded. Switching between
    FreeLLMAPI (local development) and OpenRouter (production) is controlled
    purely through environment variables with fail-closed validation.
    """

    model_config = SettingsConfigDict(
        env_file=str(DEFAULT_API_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    app_env: AppEnv = Field(default="development", alias="APP_ENV")
    llm_provider: LLMProvider = Field(alias="LLM_PROVIDER")
    llm_base_url: str = Field(alias="LLM_BASE_URL")
    llm_api_key: SecretStr = Field(alias="LLM_API_KEY")
    llm_model: str = Field(alias="LLM_MODEL")

    llm_timeout_seconds: float = Field(
        default=30.0,
        alias="LLM_TIMEOUT_SECONDS",
        gt=0.0,
        le=150.0,
    )
    llm_max_retries: int = Field(
        default=1,
        alias="LLM_MAX_RETRIES",
        ge=0,
        le=3,
    )
    llm_retry_base_delay_seconds: float = Field(
        default=1.0,
        alias="LLM_RETRY_BASE_DELAY_SECONDS",
        ge=0.0,
        le=30.0,
    )
    llm_retry_max_delay_seconds: float = Field(
        default=10.0,
        alias="LLM_RETRY_MAX_DELAY_SECONDS",
        ge=0.0,
        le=60.0,
    )
    llm_allow_paid_fallback: Literal[False] = Field(
        default=False,
        alias="LLM_ALLOW_PAID_FALLBACK",
    )

    @model_validator(mode="after")
    def validate_gateway_safety(self) -> LLMGatewaySettings:
        """Enforce environment isolation, loopback restriction, and non-empty values."""
        api_key_value = self.llm_api_key.get_secret_value().strip()
        if not api_key_value:
            raise ValueError("LLM_API_KEY must be a non-empty credential.")

        model_value = self.llm_model.strip()
        if not model_value:
            raise ValueError("LLM_MODEL must be a non-empty model identifier.")
        self.llm_model = model_value

        base_url = self.llm_base_url.strip().rstrip("/")
        parsed = urlparse(base_url)
        if not parsed.scheme or not parsed.hostname:
            raise ValueError("LLM_BASE_URL must be a valid absolute URL.")
        self.llm_base_url = base_url

        if self.llm_provider == "freellmapi":
            if self.app_env == "production":
                raise ValueError(
                    "Unsafe configuration: LLM_PROVIDER=freellmapi is prohibited when APP_ENV=production."
                )
            if parsed.scheme not in {"http", "https"}:
                raise ValueError("FreeLLMAPI LLM_BASE_URL must use http or https.")
            if parsed.hostname.lower() not in LOOPBACK_HOSTS:
                raise ValueError(
                    "Unsafe configuration: FreeLLMAPI must only bind to loopback hosts "
                    "(127.0.0.1, localhost, or ::1); public or LAN URLs are prohibited."
                )
        elif self.llm_provider == "openrouter":
            if parsed.scheme != "https":
                raise ValueError("OpenRouter LLM_BASE_URL must use https.")
            if parsed.hostname.lower() != OPENROUTER_HOST:
                raise ValueError(
                    f"OpenRouter LLM_BASE_URL host must be '{OPENROUTER_HOST}'."
                )

        if self.llm_retry_max_delay_seconds < self.llm_retry_base_delay_seconds:
            raise ValueError(
                "LLM_RETRY_MAX_DELAY_SECONDS must be >= LLM_RETRY_BASE_DELAY_SECONDS."
            )

        return self

    def safe_summary(self) -> dict[str, Any]:
        """Return a non-secret summary suitable for logs and diagnostics."""
        return {
            "app_env": self.app_env,
            "llm_provider": self.llm_provider,
            "llm_base_url": self.llm_base_url,
            "llm_model": self.llm_model,
            "llm_timeout_seconds": self.llm_timeout_seconds,
            "llm_max_retries": self.llm_max_retries,
            "llm_allow_paid_fallback": self.llm_allow_paid_fallback,
            "api_key_configured": bool(self.llm_api_key.get_secret_value().strip()),
        }


def load_gateway_settings(
    *,
    env_file: str | Path | None = None,
    overrides: dict[str, Any] | None = None,
) -> LLMGatewaySettings:
    """Load and validate LLM gateway settings, raising GatewayConfigError on failure."""
    kwargs: dict[str, Any] = {}
    if env_file is not None:
        kwargs["_env_file"] = str(env_file)
    if overrides:
        kwargs.update(overrides)

    try:
        return LLMGatewaySettings(**kwargs)
    except ValidationError as exc:
        # Sanitize validation errors so secret values are never echoed
        messages = [f"{'.'.join(str(p) for p in err['loc']) or 'config'}: {err['msg']}" for err in exc.errors()]
        raise GatewayConfigError("; ".join(messages)) from exc
