"""Environment-driven settings for the V0 multi-provider Internal Model Adapter."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.exceptions import ModelAdapterError

ProviderName = Literal["mistral", "gemini", "openrouter", "nvidia"]

SUPPORTED_PROVIDERS: tuple[ProviderName, ...] = ("mistral", "gemini", "openrouter", "nvidia")
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
NVIDIA_ALLOWED_HOST = "integrate.api.nvidia.com"
APPROVED_OPENROUTER_MODEL = "nvidia/nemotron-3.5-super-vl:free"
DEFAULT_NVIDIA_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"
DEFAULT_API_DIR = Path(__file__).resolve().parents[3]
DEFAULT_ENV_FILE = DEFAULT_API_DIR / ".env"
_USE_DEFAULT_ENV_FILE: Any = object()


def _has_real_secret(secret: SecretStr | None) -> bool:
    if secret is None:
        return False
    value = secret.get_secret_value().strip()
    if not value:
        return False
    lowered = value.lower()
    return not (
        lowered.startswith("replace-with-")
        or lowered.startswith("your_")
        or lowered.startswith("your-")
    )


class FallbackModelSettings(BaseSettings):
    """Validated settings for Gemini -> NVIDIA -> OpenRouter fallback chain."""

    model_config = SettingsConfigDict(
        env_file=str(DEFAULT_ENV_FILE),
        env_file_encoding="utf-8-sig",
        extra="ignore",
        populate_by_name=True,
    )

    mistral_api_key: SecretStr | None = Field(default=None, alias="MISTRAL_API_KEY")
    mistral_model_id: str = Field(default="mistral-small-2603", alias="MISTRAL_MODEL_ID")

    gemini_api_key: SecretStr | None = Field(default=None, alias="GEMINI_API_KEY")
    gemini_model_id: str = Field(default="gemini-3.5-flash-lite", alias="GEMINI_MODEL_ID")

    openrouter_api_key: SecretStr | None = Field(default=None, alias="OPENROUTER_API_KEY")
    openrouter_model_id: str = Field(
        default=APPROVED_OPENROUTER_MODEL,
        alias="OPENROUTER_MODEL_ID",
    )

    nvidia_api_key: SecretStr | None = Field(default=None, alias="NVIDIA_API_KEY")
    nvidia_model_id: str = Field(
        default=DEFAULT_NVIDIA_MODEL,
        alias="NVIDIA_MODEL_ID",
    )
    nvidia_base_url: str = Field(
        default=NVIDIA_BASE_URL,
        alias="NVIDIA_BASE_URL",
    )

    model_timeout_seconds: float = Field(
        default=30.0,
        alias="MODEL_TIMEOUT_SECONDS",
        gt=0.0,
        le=150.0,
    )
    model_max_tokens: int | None = Field(
        default=None,
        alias="MODEL_MAX_TOKENS",
        ge=64,
        le=16384,
    )
    model_fallback_order: str = Field(
        default="gemini,nvidia,openrouter",
        alias="MODEL_FALLBACK_ORDER",
    )

    @field_validator("model_max_tokens", mode="before")
    @classmethod
    def _empty_max_tokens_to_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def validate_settings(self) -> FallbackModelSettings:
        """Validate provider order and enforce approved free-tier OpenRouter model."""
        parsed_order = self.parsed_fallback_order()
        if not parsed_order:
            raise ValueError("MODEL_FALLBACK_ORDER must contain at least one provider.")

        or_model = self.openrouter_model_id.strip()
        if or_model == "openrouter/free":
            raise ValueError(
                "OPENROUTER_MODEL_ID='openrouter/free' is prohibited; "
                f"use '{APPROVED_OPENROUTER_MODEL}'."
            )
        if or_model != APPROVED_OPENROUTER_MODEL:
            raise ValueError(
                f"Unapproved OPENROUTER_MODEL_ID='{or_model}'. "
                f"Only '{APPROVED_OPENROUTER_MODEL}' is permitted in V0."
            )
        self.openrouter_model_id = or_model
        self.mistral_model_id = self.mistral_model_id.strip()
        self.gemini_model_id = self.gemini_model_id.strip()
        self.nvidia_model_id = self.nvidia_model_id.strip()

        nvidia_url = self.nvidia_base_url.strip().rstrip("/")
        parsed_nv = urlparse(nvidia_url)
        if parsed_nv.scheme != "https" or (parsed_nv.hostname or "").lower() != NVIDIA_ALLOWED_HOST:
            raise ValueError(
                f"NVIDIA_BASE_URL must use https on host '{NVIDIA_ALLOWED_HOST}'."
            )
        self.nvidia_base_url = nvidia_url
        return self

    def parsed_fallback_order(self) -> list[ProviderName]:
        """Return deduplicated, validated provider order."""
        items = [p.strip().lower() for p in self.model_fallback_order.split(",") if p.strip()]
        seen: set[str] = set()
        result: list[ProviderName] = []
        for item in items:
            if item not in SUPPORTED_PROVIDERS:
                raise ValueError(
                    f"Unsupported provider '{item}' in MODEL_FALLBACK_ORDER. "
                    f"Allowed: {', '.join(SUPPORTED_PROVIDERS)}."
                )
            if item in seen:
                raise ValueError(f"Duplicate provider '{item}' in MODEL_FALLBACK_ORDER.")
            seen.add(item)
            result.append(item)
        return result

    def is_provider_configured(self, provider: ProviderName) -> bool:
        if provider == "mistral":
            return _has_real_secret(self.mistral_api_key) and bool(self.mistral_model_id)
        if provider == "gemini":
            return _has_real_secret(self.gemini_api_key) and bool(self.gemini_model_id)
        if provider == "openrouter":
            return _has_real_secret(self.openrouter_api_key) and bool(self.openrouter_model_id)
        if provider == "nvidia":
            return _has_real_secret(self.nvidia_api_key) and bool(self.nvidia_model_id)
        return False

    def get_model_id(self, provider: ProviderName) -> str:
        if provider == "mistral":
            return self.mistral_model_id
        if provider == "gemini":
            return self.gemini_model_id
        if provider == "openrouter":
            return self.openrouter_model_id
        return self.nvidia_model_id

    def safe_summary(self) -> dict[str, Any]:
        """Return a non-secret configuration summary for diagnostics and logging."""
        order = self.parsed_fallback_order()
        return {
            "fallback_order": order,
            "configured_providers": [p for p in order if self.is_provider_configured(p)],
            "mistral_model_id": self.mistral_model_id,
            "gemini_model_id": self.gemini_model_id,
            "openrouter_model_id": self.openrouter_model_id,
            "nvidia_model_id": self.nvidia_model_id,
            "nvidia_base_url": self.nvidia_base_url,
            "model_timeout_seconds": self.model_timeout_seconds,
            "model_max_tokens": self.model_max_tokens,
        }


def load_fallback_settings(
    *,
    env_file: str | Path | None = _USE_DEFAULT_ENV_FILE,
    overrides: dict[str, Any] | None = None,
) -> FallbackModelSettings:
    """Load and validate multi-provider fallback settings safely."""
    kwargs: dict[str, Any] = {}
    if env_file is not _USE_DEFAULT_ENV_FILE:
        kwargs["_env_file"] = str(env_file) if env_file is not None else None
    if overrides:
        kwargs.update(overrides)
    try:
        return FallbackModelSettings(**kwargs)
    except ValidationError as exc:
        messages = [
            f"{'.'.join(str(p) for p in err['loc']) or 'config'}: {err['msg']}"
            for err in exc.errors()
        ]
        raise ModelAdapterError("; ".join(messages)) from exc
